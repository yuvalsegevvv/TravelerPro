"""Stage 4: the travel agent runs the team on a scenario and returns a plan, or a question for Noa.

    python run_team.py                 # s1 to s4 in parallel, written to ../outputs/
    python run_team.py s2
    python run_team.py s4 --ask        # stop, show Noa's question and the alternatives, and save the chosen plan

Noa's decisions start a new run. It is saved under runs/stage4/ only, because the official files must answer the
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
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import team_agents as A
import team_tools as T
from trip_parser import load_scenario

HERE = Path(__file__).resolve().parent
OUT, RUNS = HERE.parent / "outputs", HERE / "runs" / "stage4"
MAX_ROUNDS = 3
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
    """The fixed workflow. Returns {"plan"} or {"stop": "A" | "B", ...}."""
    frame = A.vacation_timeframe(log, scn)
    names = {t["id"]: t["name"] for t in scn["travelers"]}
    named = lambda x: re.sub(r"\b(" + "|".join(names) + r")\b", lambda m: names[m[1]], x or "")
    for code, b in frame["blocked_destinations"].items():
        tr.add("vacation_timeframe", "veto", f"{code} נפסל: {named(b['reason'])}")
    if not frame["destination"]:
        return {"stop": "A", "blocked_destinations": frame["blocked_destinations"]}
    tf = frame["timeframe"]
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

    previous, feedback, open_failures = None, [], []
    for rnd in range(1, MAX_ROUNDS + 1):
        draft = A.planner(log, scn, msg, previous, feedback)
        plan = T.build_plan(scn, frame, draft)
        count = sum(len(d["items"]) for d in plan["days"])
        tr.add("planner", "revise" if previous else "propose",
               f"{count} פעילויות, לינה ב-{', '.join(lo['hotel_id'] for lo in plan['lodging'])}, עלות {plan['budget']['total']} ₪", rnd)
        stuck = [c for c in draft["cannot_fill"] if (c["date"], c["traveler_id"]) in T.nothing_allowed(msg)]
        if stuck:
            tr.add("planner", "veto", "אין פעילות מותרת: " + "; ".join(f"{names[c['traveler_id']]} ב-{c['date']}" for c in stuck), rnd)
            return {"stop": "B", "cannot_fill": stuck, "blocks": fit["blocks"]}

        previous, feedback = draft, []
        money = A.people_budget(log, scn, plan)
        if money["vetoes"]:
            open_failures = [label(scn, v) for v in money["vetoes"]]
            tr.add("people_limits", "veto", "; ".join(open_failures), rnd)
            feedback = money["vetoes"]
        else:
            tr.add("people_limits", "approve", f"העלות {money['total_ils']} ₪ מתוך {scn['group_budget_ils']} ₪, וכל התקרות האישיות נשמרות", rnd)
            audit = T.final_audit(scn, frame, plan, msg)
            look = A.review(log, scn, plan, audit)
            if look["approve"]:
                tr.add("travel_agent", "approve", look["summary"], rnd)
                return {"plan": plan, "frame": frame, "notes": look["notes"]}
            open_failures = [label(scn, f) for f in audit] + [f"הסבר שלא תואם את התוכנית: {b['why']}" for b in look["bad_tradeoffs"]]
            if rnd == MAX_ROUNDS and all(f.get("soft") for f in audit):  # only wording or repeats are left: the plan itself is valid
                fixed = {b["index"]: b["correction"] for b in look["bad_tradeoffs"]}
                plan["tradeoffs"] = [t for t in (fixed.get(i, t) for i, t in enumerate(plan["tradeoffs"])) if t]
                left = [f for f in T.final_audit(scn, frame, plan, msg) if not f.get("soft")]
                if not left:
                    if look["bad_tradeoffs"]:
                        tr.add("travel_agent", "revise", "תיקון נוסח ב-tradeoffs בלבד: " + "; ".join(b["why"] for b in look["bad_tradeoffs"]), rnd)
                    tr.add("travel_agent", "approve", "לוח הזמנים והעלות אושרו, וההסברים תואמים את התוכנית"
                           + (". נשארו חזרות על פעילויות, שאינן כשל" if audit else ""), rnd)
                    return {"plan": plan, "frame": frame, "notes": look["notes"]}
            feedback = owners_veto(log, scn, frame, plan, audit, tr, rnd)
            feedback += [{"problem": "tradeoff contradicts the plan", **b} for b in look["bad_tradeoffs"]]
            for b in look["bad_tradeoffs"]:
                tr.add("travel_agent", "veto", f"הסבר שלא תואם את התוכנית: {b['why']}", rnd)
        if rnd < MAX_ROUNDS:
            tr.add("travel_agent", "revise", f"מחזיר ל-planner לתיקון: {len(feedback)} נקודות", rnd + 1)
    return {"stop": "B", "open_failures": open_failures, "blocks": fit["blocks"]}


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
    tr.add("travel_agent", "revise", f"אי אפשר לעמוד בכל האילוצים. מכין {len(options)} חלופות מלאות לנועה")

    def develop(o):
        sub = Trace()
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
        raise RuntimeError(f"{sid}: only {len(ready)} alternative could be completed, Noa needs at least 2")
    stopped = {k: v for k, v in res.items() if k != "stop"}
    q = A.escalate(log, scn, stopped, ready)
    chosen = [ready[n - 1] for n in q["present"]]
    tr.add("travel_agent", "escalate", f"{q['summary']} השאלה לנועה: {q['question']}")
    return {"scenario_id": sid, "status": "infeasible", "violated_constraints": q["violated_constraints"],
            "question_for_human": q["question"],
            "alternatives": [{"relaxes": o["relaxes"], **o["plan"]} for o in chosen]}, tr, chosen


def write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def one(sid: str, a, change: list[str]) -> tuple[str, dict | None]:
    scn = apply_decisions(load_scenario(sid), a)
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
    write(folder / "meta.json", {"seconds": round(time.time() - t0), "calls": log.n, "cost_usd": round(log.cost, 4), "decisions": change})
    if not change:
        write(OUT / f"trip_plan_{sid}.json", plan)
        write(OUT / f"trace_{sid}.json", trace.numbered())
    acts = [e["action"] for e in trace]
    line = (f"{sid}: {plan['status']} {plan.get('destination', '')} {plan.get('budget', {}).get('total', '')} | {acts.count('veto')} vetoes, "
            f"last round {max(e['round'] for e in trace)} | {log.n} calls, {time.time() - t0:.0f}s, ${log.cost:.2f} | {folder.name}")
    return line, {"plan": plan, "chosen": chosen, "folder": folder}


def apply_decisions(scn: dict, a) -> dict:
    """Noa's answers, applied to a copy of the scenario."""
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


def ask_noa(sid: str, res: dict) -> None:
    plan = res["plan"]
    if plan["status"] == "feasible":
        return
    print("\n" + plan["question_for_human"] + "\n")
    for n, o in enumerate(res["chosen"], 1):
        print(f"  {n}. {o['destination']}: {'; '.join(o['change'])}. סה\"כ {o['plan']['budget']['total']} ₪")
    try:
        pick = int(input("\nההחלטה של נועה (מספר חלופה, 0 לביטול): ") or 0)
    except (EOFError, ValueError):
        pick = 0
    if 1 <= pick <= len(res["chosen"]):
        path = res["folder"] / "noa_choice.json"
        write(path, {"relaxes": res["chosen"][pick - 1]["relaxes"], "change": res["chosen"][pick - 1]["change"], **plan["alternatives"][pick - 1]})
        print(f"נשמר: {path}")
    else:
        print("לא נבחרה חלופה. התוכנית נשארת infeasible.")


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scenarios", nargs="*", default=["s1", "s2", "s3", "s4"])
    ap.add_argument("--ask", action="store_true", help="human in the loop: ask Noa in the terminal when the team stops")
    ap.add_argument("--budget", type=int, help="new group budget, the cap Noa sets")
    ap.add_argument("--destination", choices=["ETH", "ATH", "LON"], help="the client insists on this destination")
    ap.add_argument("--domestic-ok", action="store_true", help='give up "abroad only"')
    ap.add_argument("--without", action="append", default=[], metavar="TRAVELER")
    ap.add_argument("--passport-renewed", action="append", default=[], metavar="TRAVELER")
    ap.add_argument("--allow", action="append", default=[], metavar="TRAVELER:ITEM", help="relax steps, diet or quiet for one place")
    a = ap.parse_args(argv)
    change = [f"{k}={v}" for k, v in vars(a).items() if v and k not in ("scenarios", "ask")]
    OUT.mkdir(exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda sid: one(sid, a, change), a.scenarios))
    for line, _ in results:
        print(line)
    if a.ask:
        for sid, (_, res) in zip(a.scenarios, results):
            if res:
                ask_noa(sid, res)
    return 0 if all(res for _, res in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
