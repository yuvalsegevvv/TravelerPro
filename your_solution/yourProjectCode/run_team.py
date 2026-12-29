"""Stage 4: the travel agent runs the team on a scenario and returns a plan, or a question for the client.

    python run_team.py                 # s1 to s4 in parallel, written to ../outputs/
    python run_team.py s2
    python run_team.py --planner sonnet    # faster, costs more
    python run_team.py s4              # no plan fits every rule: asks the client, and goes on from the chosen plan
    python run_team.py s4 --ask        # also asks at the start who the client is and how to call Claude
    python run_team.py s4 --client dana    # who asked for the trip: a traveler, or any other name
    python run_team.py --via api           # call Claude with an API key instead of Claude Code

A different client or a decision starts a new run. It is saved under runs/stage4/ only, because the official files must answer the
original scenario:
    python run_team.py s4 --destination LON --budget 23000
    python run_team.py s4 --domestic-ok
    python run_team.py s4 --destination ATH --without yael
    python run_team.py s3 --destination ATH --passport-renewed yael
    python run_team.py s3 --allow dana:A-ETH-03       # one traveler, one place

Every model call is saved under runs/stage4/<scenario>-<n>/calls/.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import claude_calls
import team_agents as A
import team_tools as T
from render_plan import render
from trip_parser import client_of, load_scenario, to_client, with_client
from terminal import progress, say, where

HERE = Path(__file__).resolve().parent
OUT, RUNS = HERE.parent / "outputs", HERE / "runs" / "stage4"
MAX_ROUNDS = 3
CITY = {"ETH": "Eilat", "ATH": "Athens", "LON": "London"}
CITY_HE = {"ETH": "אילת", "ATH": "אתונה", "LON": "לונדון"}
GIVES_UP = {"budget": "bigger budget", "passport": "renewed passport", "abroad_only": "not abroad", "everyone_travels": "not everyone travels"}
HE = {"unknown_id": "מזהה שלא קיים", "wrong_destination": "יעד אחר", "closed_day": "סגור באותו יום", "outside_hours": "מחוץ לשעות הפתיחה",
      "outside_timeframe": "מחוץ למסגרת הזמן", "too_short": "קצר מדי", "wrong_fixed_start": "שעת יציאה שגויה", "room_capacity": "יותר מדי אנשים בחדר",
      "steps": "יותר מדי מדרגות", "diet": "אוכל לא צמחוני", "quiet": "חיי לילה למי שביקש שקט", "overlap": "שתי פעילויות באותו זמן",
      "group_budget": "חריגה מתקציב הקבוצה", "personal_cap": "חריגה מהתקרה האישית", "empty_day": "יום מלא בלי פעילות",
      "repeat": "חזרה על פעילות בלי צורך", "wish_without_tradeoff": "רצון שלא התמלא ולא הוסבר"}


class Trace(list):
    def add(self, agent: str, action: str, summary: str, rnd: int = 1) -> None:
        self.append({"agent": agent, "action": action, "summary": " ".join(summary.split()), "round": rnd})

    def numbered(self) -> list[dict]:
        return [{"step": n, **e} for n, e in enumerate(self, 1)]


def label(scn: dict, f: dict) -> str:
    """One proven failure as a Hebrew phrase."""
    names = {t["id"]: t["name"] for t in scn["travelers"]} | {"group": "הקבוצה"}
    place = T.places().get(f.get("item_id"), {}).get("name")
    where = f"{f['item_id']} ({place})" if place else f.get("item_id")
    over = f"{f['over_by_ils']} ₪ מעל" if f.get("over_by_ils") else None
    parts = [where, f.get("date"), names.get(f.get("traveler_id") or f.get("who")), f.get("wish"), over]
    return f"{HE.get(f['problem'], f['problem'])}: " + ", ".join(p for p in parts if p)


def make_plan(log: A.Log, scn: dict, tr: Trace) -> dict:
    """The fixed workflow. Returns {"plan", ...} or {"stop": "A" | "B", ...}."""
    names = {t["id"]: t["name"] for t in scn["travelers"]}
    frame = A.vacation_timeframe(log, scn)
    named = lambda x: re.sub(r"\b(" + "|".join(names) + r")\b", lambda m: names[m[1]], x or "")
    for code, b in frame["blocked_destinations"].items():
        tr.add("vacation_timeframe", "veto", f"{code} נפסל: {named(b['reason'])}")
    if not frame["destination"]:
        progress.line("no destination meets every rule: " + ", ".join(
            f"{CITY[c]} ({', '.join(b['problems'])})" for c, b in frame["blocked_destinations"].items()))
        return {"stop": "A", "blocked_destinations": frame["blocked_destinations"]}
    tf = frame["timeframe"]
    progress.line(f"destination: {CITY[frame['destination']]}")
    tr.add("vacation_timeframe", "propose", f"{frame['destination']}, {frame['transport']['outbound']} ו-{frame['transport']['return']}, "
           f"פנויים מ-{tf['available_from']} ביום הראשון עד {tf['available_until']} ביום האחרון. {named(frame['why'])}")

    place = A.place_limits(log, T.place_input(scn, frame))
    open_ids = [a["activity_id"] for a in place["activities"] if any(d["allowed"] for d in a["dates"])]
    shut = [f"{a['activity_id']} ב-{d['date']}" for a in place["activities"] for d in a["dates"] if not d["allowed"]]
    tr.add("place_limits", "propose", f"{len(open_ids)} פעילויות אפשריות. חסום: {', '.join(shut) or 'כלום'}")

    fit = A.people_fit(log, scn, open_ids + [h["hotel_id"] for h in place["hotels"]])
    tr.add("people_limits", "propose", "חסום: " + ("; ".join(f"{b['item_id']} ל{names[b['traveler_id']]} ({HE[b['problem']]})"
                                                          for b in fit["blocks"]) or "כלום"))
    msg = T.planner_message(scn, frame, place, fit["blocks"])
    return plan_and_check(log, scn, tr, {"frame": frame, "msg": msg, "blocks": fit["blocks"]})


def plan_and_check(log: A.Log, scn: dict, tr: Trace, base: dict, previous: dict | None = None, feedback=()) -> dict:
    """Up to 3 rounds of planner, budget check and final check. `base` holds what the first three checks allowed."""
    frame, msg, names = base["frame"], base["msg"], {t["id"]: t["name"] for t in scn["travelers"]}
    open_failures = []
    for rnd in range(1, MAX_ROUNDS + 1):
        draft = A.planner(log, scn, msg, previous, feedback)
        plan = T.build_plan(scn, frame, draft)
        count = sum(len(d["items"]) for d in plan["days"])
        tr.add("planner", "revise" if previous else "propose",
               f"{count} פעילויות, לינה ב-{', '.join(lo['hotel_id'] for lo in plan['lodging'])}, עלות {plan['budget']['total']} ₪", rnd)
        progress.line(f"round {rnd}: the planner proposes {count} activities, {plan['budget']['total']:,} ILS")
        stuck = [c for c in draft["cannot_fill"] if (c["date"], c["traveler_id"]) in T.nothing_allowed(msg)]
        if stuck:
            tr.add("planner", "veto", "אין פעילות מותרת: " + "; ".join(f"{names[c['traveler_id']]} ב-{c['date']}" for c in stuck), rnd)
            return {"stop": "B", "cannot_fill": stuck, "blocks": base["blocks"]}

        previous, feedback = draft, []
        money = A.people_budget(log, scn, plan)
        if money["vetoes"]:
            open_failures = [label(scn, v) for v in money["vetoes"]]
            progress.line("veto: over the budget, back to the planner")
            tr.add("people_limits", "veto", "; ".join(open_failures), rnd)
            feedback = money["vetoes"]
        else:
            tr.add("people_limits", "approve", f"העלות {money['total_ils']} ₪ מתוך {scn['group_budget_ils']} ₪, וכל התקרות האישיות נשמרות", rnd)
            audit = T.final_audit(scn, frame, plan, msg)
            look = A.review(log, scn, plan, audit)
            if look["approve"]:
                progress.line("plan approved")
                tr.add("travel_agent", "approve", look["summary"], rnd)
                return {"plan": plan, "draft": draft, "base": base}
            open_failures = [label(scn, f) for f in audit] + [f"הסבר שלא תואם את התוכנית: {b['why']}" for b in look["bad_tradeoffs"]]
            # only wording is wrong, or round 3 with repeats left: the plan itself is valid, so use the lead's corrected text
            if not audit or (rnd == MAX_ROUNDS and all(f.get("soft") for f in audit)):
                fixed = {b["index"]: b["correction"] for b in look["bad_tradeoffs"]}
                plan["tradeoffs"] = [t for t in (fixed.get(i, t) for i, t in enumerate(plan["tradeoffs"])) if t]
                left = [f for f in T.final_audit(scn, frame, plan, msg) if not f.get("soft")]
                if not left:
                    progress.line("plan approved, the lead corrected the explanations")
                    if look["bad_tradeoffs"]:
                        tr.add("travel_agent", "revise", "תיקון נוסח ב-tradeoffs בלבד: " + "; ".join(b["why"] for b in look["bad_tradeoffs"]), rnd)
                    tr.add("travel_agent", "approve", "לוח הזמנים והעלות אושרו, וההסברים תואמים את התוכנית"
                           + (". נשארו חזרות על פעילויות, שאינן כשל" if audit else ""), rnd)
                    return {"plan": plan, "draft": {**draft, "tradeoffs": plan["tradeoffs"]}, "base": base}
            progress.line(f"veto: {', '.join(sorted({f['problem'].replace('_', ' ') for f in audit}) or ['explanations'])}, back to the planner")
            feedback = owners_veto(log, scn, frame, plan, audit, tr, rnd)
            feedback += [{"problem": "tradeoff contradicts the plan", **b} for b in look["bad_tradeoffs"]]
            for b in look["bad_tradeoffs"]:
                tr.add("travel_agent", "veto", f"הסבר שלא תואם את התוכנית: {b['why']}", rnd)
        if rnd < MAX_ROUNDS:
            tr.add("travel_agent", "revise", f"מחזיר ל-planner לתיקון: {len(feedback)} נקודות", rnd + 1)
    return {"stop": "B", "open_failures": open_failures, "blocks": base["blocks"]}


def owners_veto(log: A.Log, scn: dict, frame: dict, plan: dict, audit: list[dict], tr: Trace, rnd: int) -> list[dict]:
    """Call the agent that owns each type of failure. What it still misses, the travel agent vetoes itself."""
    out = []
    mine = lambda who: [f for f in audit if f["owner"] == who]
    if mine("place_limits"):
        found = A.place_limits(log, T.place_input(scn, frame, plan))["vetoes"]
        out += found
        if found:
            tr.add("place_limits", "veto", "; ".join(label(scn, v) for v in found), rnd)
    if any("over_by_ils" not in f for f in mine("people_limits")):
        found = A.people_fit(log, scn, rows=T.fit_rows(plan))["vetoes"]
        out += found
        if found:
            tr.add("people_limits", "veto", "; ".join(label(scn, v) for v in found), rnd)
    if any("over_by_ils" in f for f in mine("people_limits")):
        out += (found := A.people_budget(log, scn, plan)["vetoes"])
        if found:
            tr.add("people_limits", "veto", "; ".join(label(scn, v) for v in found), rnd)
    key = lambda f: (f["problem"], f.get("item_id"), f.get("date"), f.get("traveler_id") or f.get("who"))
    have = {key(v) for v in out}
    missed = [f for f in audit if key(f) not in have]
    if missed:
        tr.add("travel_agent", "veto", "; ".join(label(scn, f) for f in missed), rnd)
    return out + missed


def run(scn: dict, log: A.Log) -> tuple[dict, Trace, list[dict]]:
    sid, tr = scn["scenario_id"], Trace()
    tr.add("travel_agent", "propose", f"פותח את {scn['title']}: {len(scn['travelers'])} מטיילים, תקציב {scn['group_budget_ils']} ₪")
    res = make_plan(log, scn, tr)
    if "plan" in res:
        return {"scenario_id": sid, "status": "feasible", **res["plan"]}, tr, []

    options = T.relax_options(scn)
    tr.add("travel_agent", "revise", f"אי אפשר לעמוד בכל האילוצים. מכין {len(options)} חלופות מלאות {to_client(scn)}")

    progress.line(f"planning {len(options)} complete alternatives for the client, at the same time")

    def develop(o):
        sub = Trace()
        where.set(f"{sid}, {CITY[o['destination']]} ({', '.join(GIVES_UP[r] for r in o['relaxes'] if r in GIVES_UP) or 'other destination'})")
        try:
            return {**o, **make_plan(log, o["scenario"], sub)}, sub
        except RuntimeError as ex:
            sub.add("travel_agent", "veto", f"החלופה לא הושלמה: {ex}")
            return dict(o), sub
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(develop, options))
    for n, (o, sub) in enumerate(done, 1):
        for e in sub:
            tr.append({**e, "summary": f"[חלופה {n}: {o['destination']}, {'; '.join(o['change'])}] {e['summary']}"})
    ready = [o for o, _ in done if "plan" in o]
    if len(ready) < 2:
        raise RuntimeError(f"{sid}: only {len(ready)} alternative could be completed, the client needs at least 2")
    stopped = {k: v for k, v in res.items() if k != "stop"}
    q = A.escalate(log, scn, stopped, ready)
    chosen = [ready[n - 1] for n in q["present"]]
    tr.add("travel_agent", "escalate", f"{q['summary']} השאלה {to_client(scn)}: {q['question']}")
    return {"scenario_id": sid, "status": "infeasible", "violated_constraints": q["violated_constraints"],
            "question_for_human": q["question"],
            "alternatives": [{"relaxes": o["relaxes"], **o["plan"]} for o in chosen]}, tr, chosen


def write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def save_page(path: Path, plan: dict, scn: dict, trace: Trace) -> Path | None:
    """The visual page of a plan. The plan itself is already saved, so a problem here never loses a run."""
    try:
        path.write_text(render({k: v for k, v in plan.items() if k not in ("relaxes", "change")}, scn, trace.numbered()), encoding="utf-8")
        return path
    except Exception as ex:
        say(f"the visual page could not be made ({type(ex).__name__}: {ex})")
        return None


def show_page(path: Path | None, open_it: bool) -> None:
    if path:
        say(f"visual page: {path}")
        if open_it:
            webbrowser.open(path.resolve().as_uri())


def one(sid: str, a, change: list[str]) -> tuple[str, dict | None]:
    scn = apply_decisions(with_client(load_scenario(sid), a.client), a)
    where.set(sid)
    n = 1
    while True:  # mkdir is the lock, so scenarios can run in parallel
        folder = RUNS / f"{sid}-{n}"
        try:
            folder.mkdir(parents=True)
            break
        except FileExistsError:
            n += 1
    log, t0 = A.Log(folder / "calls"), time.time()
    try:
        plan, trace, chosen = run(scn, log)
    except Exception as ex:
        write(folder / "meta.json", {"error": f"{type(ex).__name__}: {ex}", "cost_usd": round(log.cost, 4), "decisions": change})
        return f"{sid}: failed, {type(ex).__name__}: {ex} ({folder})", None
    write(folder / f"trip_plan_{sid}.json", plan)
    write(folder / f"trace_{sid}.json", trace.numbered())
    page = save_page(folder / f"trip_plan_{sid}.html", plan, scn, trace)
    write(folder / "meta.json", {"seconds": round(time.time() - t0), "calls": log.n, "cost_usd": round(log.cost, 4), "planner": A.PLANNER[0], "via": claude_calls.VIA, "client": client_of(scn), "decisions": change})
    if not change:
        write(OUT / f"trip_plan_{sid}.json", plan)
        write(OUT / f"trace_{sid}.json", trace.numbered())
    acts = [e["action"] for e in trace]
    line = (f"{sid}: {plan['status']} {plan.get('destination', '')} {plan.get('budget', {}).get('total', '')} | {acts.count('veto')} vetoes, "
            f"last round {max(e['round'] for e in trace)} | {log.n} calls, {time.time() - t0:.0f}s, ${log.cost:.2f} | {folder.name}")
    return line, {"scenario": scn, "plan": plan, "chosen": chosen, "folder": folder, "page": page}


def apply_decisions(scn: dict, a) -> dict:
    """The client's answers, applied to a copy of the scenario."""
    s = copy.deepcopy(scn)
    if a.budget:
        s["group_budget_ils"] = a.budget
    if a.domestic_ok:
        s["abroad_only"] = False
    if a.destination:
        s["client_destination"] = a.destination
    unknown = {x for x in a.without + a.passport_renewed + [y.split(":")[0] for y in a.allow]} - set(T.ids(s))
    if unknown:
        raise SystemExit(f"unknown traveler: {', '.join(sorted(unknown))}")
    s["travelers"] = [t for t in s["travelers"] if t["id"] not in a.without]
    for t in s["travelers"]:
        if t["id"] in a.passport_renewed:
            t["passport_expires"] = "2099-12-31"
    s["relaxed"] = [x.split(":", 1) for x in a.allow]
    return s


def continue_from(sid: str, option: dict, folder: Path, open_it: bool = False) -> dict:
    """The client chose an alternative: the team goes on from exactly that plan, fills its thin days and checks everything again."""
    scn, chosen, tr = option["scenario"], option["plan"], Trace()
    log = A.Log(folder / "calls_after_choice")
    tr.add("travel_agent", "propose", f"הבחירה של {client_of(scn)['name']}: {CITY_HE[option['destination']]}, {'; '.join(option['change'])}. ממשיכים מהתוכנית הזאת, {chosen['budget']['total']} ₪")
    where.set(f"{sid}, {CITY[option['destination']]}")
    note = {"problem": "client_chose_this_plan", "what_to_do": "The client chose previous_plan. Keep its rooms and everything that works. Use the money "
            "that is left to fill thin_spots, free activities first. Change nothing else, and return it unchanged if nothing can be improved.",
            "money_left_ils": scn["group_budget_ils"] - chosen["budget"]["total"], "thin_spots": T.thin_spots(chosen, option["base"]["msg"])}
    final = None
    with progress.running():
        progress.line("The client has decided. The team goes on with this plan")
        try:
            final = plan_and_check(log, scn, tr, option["base"], option["draft"], [note]).get("plan")
        except RuntimeError as ex:
            tr.add("travel_agent", "veto", f"השיפור לא הושלם: {ex}")
        if not final:  # the chosen plan already passed every check
            progress.line("the changes did not pass the checks, so the chosen plan stays as it was")
            tr.add("travel_agent", "approve", "השינויים לא עברו את הבדיקות. נשארת התוכנית שנבחרה, שכבר אושרה", max(e["round"] for e in tr))
            final = chosen
    out = {"scenario_id": sid, "status": "feasible", "relaxes": option["relaxes"], "change": option["change"], **final}
    write(folder / f"final_plan_{sid}.json", out)
    write(folder / f"final_trace_{sid}.json", tr.numbered())
    page = save_page(folder / f"final_plan_{sid}.html", out, scn, tr)
    say("\n" + T.plan_text(scn, final) + "\n")
    say(f"saved: {folder / f'final_plan_{sid}.json'}")
    show_page(page, open_it)
    return out


def someone_is_there() -> bool:
    """A person can answer: a terminal, or PyCharm's Run window, which does not count as a terminal but does accept typing."""
    return sys.stdin.isatty() and sys.stdout.isatty() or bool(os.environ.get("PYCHARM_HOSTED"))


def read_choice(count: int, name: str) -> int:
    """Ask until the answer is a number from 0 to count, so that a stray Enter does not throw the run away."""
    while True:
        say(f"\nההחלטה של {name} (מספר חלופה, 0 לביטול):")
        try:
            answer = input("> ").strip()
        except EOFError:
            return 0
        if answer.isdecimal() and int(answer) <= count:
            return int(answer)
        say(f"צריך להקליד מספר מ-0 עד {count}.")


def ask_client(sid: str, res: dict, open_it: bool = False) -> None:
    show_page(res["page"], open_it)
    plan = res["plan"]
    if plan["status"] == "feasible":
        return
    say("\n" + "=" * 60)
    say(f"{sid}: אין תוכנית שעומדת בכל הדרישות. צריך החלטה של {client_of(res['scenario'])['name']}.")
    say("\n" + plan["question_for_human"] + "\n")
    for n, o in enumerate(res["chosen"], 1):
        say(f"  {n}. {CITY_HE[o['destination']]}: {'; '.join(o['change'])}. סה\"כ {o['plan']['budget']['total']} ₪")
    pick = read_choice(len(res["chosen"]), client_of(res["scenario"])["name"])
    if pick:
        option = res["chosen"][pick - 1]
        write(res["folder"] / "client_choice.json", {"relaxes": option["relaxes"], "change": option["change"], **plan["alternatives"][pick - 1]})
        continue_from(sid, option, res["folder"], open_it)
    else:
        say("לא נבחרה חלופה. התוכנית נשארת infeasible.")


def who_is_client(scn: dict) -> str | None:
    """Let the user say in the terminal who they are. Enter keeps the scenario's organiser."""
    say("\nמי מזמין את הטיול?")
    for n, t in enumerate(scn["travelers"], 1):
        say(f"  {n}. {t['name']}")
    say(f"מספר, שם אחר, או Enter כדי להשאיר את {client_of(scn)['name']}:")
    while True:
        try:
            answer = input("> ").strip()
        except EOFError:
            return None
        if answer.isdecimal() and 1 <= int(answer) <= len(scn["travelers"]):
            answer = scn["travelers"][int(answer) - 1]["id"]
        try:
            return with_client(scn, answer)["client"]["name"] if answer else None
        except ValueError:
            say(f"צריך להקליד מספר מ-1 עד {len(scn['travelers'])}, או שם.")


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scenarios", nargs="*", default=["s1", "s2", "s3", "s4"], help="which scenarios to run: s1 s2 s3 s4. Default: all four")
    how = ap.add_argument_group("how to run")
    how.add_argument("--ask", action="store_true", help="add questions at the start: who the client is and how to reach Claude. Also opens the page of every plan. Not needed for the client's decision")
    how.add_argument("--no-ask", action="store_true", help="never stop to ask the client. Without it, the client is always asked when no plan fits every rule")
    how.add_argument("--client", metavar="NAME", help="who ordered the trip and decides: a traveler (dana) or any other name. Default: the scenario's organiser")
    claude_calls.add_option(how)
    how.add_argument("--planner", choices=["haiku", "sonnet"], default="haiku", help="model for the planner. sonnet is faster and costs more. Default: haiku")
    how.add_argument("--no-open", action="store_true", help="do not open the visual pages in the browser")
    what = ap.add_argument_group("what the client agrees to change")
    what.add_argument("--destination", choices=["ETH", "ATH", "LON"], help="insist on Eilat, Athens or London")
    what.add_argument("--budget", type=int, metavar="AMOUNT", help="new group budget, in ILS")
    what.add_argument("--domestic-ok", action="store_true", help='give up "abroad only"')
    what.add_argument("--without", action="append", default=[], metavar="NAME", help="plan without this traveler")
    what.add_argument("--passport-renewed", action="append", default=[], metavar="NAME", help="assume this traveler renews their passport")
    what.add_argument("--allow", action="append", default=[], metavar="NAME:ITEM", help="accept one place despite this traveler's steps, diet or quiet limit (dana:A-ETH-03)")
    a = ap.parse_args(argv)
    if a.ask and not a.client:
        a.client = who_is_client(load_scenario(a.scenarios[0]))
    try:
        same = with_client(load_scenario(a.scenarios[0]), a.client)["client"] == client_of(load_scenario(a.scenarios[0]))
    except ValueError as ex:
        ap.error(str(ex))
    if same:
        a.client = None  # the official client, so the official files may be written
    way = claude_calls.choose(a.via or (claude_calls.ask_way() if a.ask else None))
    A.PLANNER = A.SONNET_PLANNER if a.planner == "sonnet" else A.SPECIALIST
    change = [f"{k}={v}" for k, v in vars(a).items() if v and k not in ("scenarios", "ask", "planner", "via", "no_open", "no_ask")]
    OUT.mkdir(exist_ok=True)
    say(f"calling Claude through {'the API' if way == 'api' else 'Claude Code'}")
    with progress.running(), ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda sid: one(sid, a, change), a.scenarios))
    for line, _ in results:
        say(line)
    there = someone_is_there()
    for sid, (_, res) in zip(a.scenarios, results):
        if not res:
            continue
        decision = res["plan"]["status"] == "infeasible"
        if a.ask or (decision and there and not a.no_ask):
            ask_client(sid, res, open_it=not a.no_open and there)
        else:
            show_page(res["page"], False)
            if decision:
                say(f"{sid} needs the client's decision. To be asked, run it in a terminal: python run_team.py {sid}")
    return 0 if all(res for _, res in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
