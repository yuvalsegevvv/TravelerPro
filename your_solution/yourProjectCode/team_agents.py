"""One function per agent: build its message, call the model, keep only what the data proves.

Prompts live in the agents' own agent.md files (```text blocks). A reply that cannot be read, or that skips items,
is sent back once with the reason. Vetoes and blocks without proof go to "rejected" and have no effect.
"""
from __future__ import annotations

import json
import re
import tempfile
import threading
from pathlib import Path

import place_limits as P
import team_tools as T
import claude_calls
from claude_calls import call_claude
from terminal import progress
from trip_parser import client_of

SOLUTION = Path(__file__).resolve().parents[1]
SPECIALIST = ("claude-haiku-5-5", "low")
LEAD = ("claude-sonnet-5-6", "medium")
PLANNER = SPECIALIST  # run_team.py --planner sonnet changes it
SONNET_PLANNER = ("claude-sonnet-5-6", "low")
DOING = {"vacation_timeframe": "checking flights, passports and prices", "place_limits": "checking opening days and hours",
         "people_limits-fit": "checking stairs, food and quiet for each traveler", "people_limits-budget": "adding up the costs",
         "planner": "choosing rooms and filling the days", "travel_agent-review": "checking the finished plan",
         "travel_agent-escalate": "writing the question for the client"}


class Log:
    """Saves every model call of a run, one file per call."""

    def __init__(self, folder: Path):
        self.folder, self.lock, self.n, self.cost = folder, threading.Lock(), 0, 0.0
        folder.mkdir(parents=True, exist_ok=True)

    def save(self, name: str, record: dict) -> None:
        with self.lock:
            self.n += 1
            self.cost += record.get("cost_usd") or 0
            path = self.folder / f"{self.n:02d}-{name}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")


def prompt(agent: str, part: str = "") -> str:
    path = SOLUTION / ("stage4-travel-agent/travel-agent.md" if agent == "travel_agent" else f"stage3-agents/{agent}/agent.md")
    m = re.search(rf"```text{' ' + part if part else ''}\n(.*?)\n```", path.read_text(encoding="utf-8"), re.S)
    if not m:
        raise SystemExit(f"{path} has no prompt block '{part}'")
    return m.group(1)


def dump(parts: dict) -> str:
    return "\n\n".join(f"## {k}\n\n{json.dumps(v, ensure_ascii=False)}" for k, v in parts.items())


def ask(log: Log, agent: str, message: str, convert, part: str = "", model=SPECIALIST, tries: int = 2):
    """Call the agent and return convert(reply)."""
    text, error = message, None
    for attempt in range(1, tries + 1):
        with tempfile.TemporaryDirectory() as tmp:
            system = Path(tmp) / "system.md"
            system.write_text(prompt(agent, part), encoding="utf-8")
            again = " (again, the first answer could not be used)" if attempt > 1 else ""
            with progress.step(f"{agent} is {DOING[agent + ('-' + part if part else '')]}{again}"):
                out = call_claude(system, text, *model, 600)
        raw = out.get("result") or ""
        record = {"agent": agent, "part": part, "attempt": attempt, "via": claude_calls.VIA, "model": model[0], "effort": model[1],
                  "seconds": round((out.get("duration_ms") or 0) / 1000, 1), "cost_usd": out.get("total_cost_usd"),
                  "error": None, "message": text, "reply": raw}
        try:
            if out.get("is_error"):
                raise ValueError(f"the call failed: {raw[:200]}")
            return convert(P.parse(raw))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as ex:
            error = f"{type(ex).__name__}: {ex}"
            record["error"] = error
            text = f"{message}\n\n## Your previous reply could not be used\n\n{error}\nAnswer again, in full, in the required format."
        finally:
            log.save(f"{agent}{'-' + part if part else ''}", record)
    raise RuntimeError(f"{agent}: no usable reply after {tries} tries ({error})")


# ---------------------------------------------------------------- specialists

def vacation_timeframe(log: Log, scn: dict) -> dict:
    facts = {f["code"]: f for f in T.destination_facts(scn)}
    if scn.get("client_destination"):
        facts = {k: v for k, v in facts.items() if k == scn["client_destination"]}
    request = {"trip": {k: scn["trip"][k] for k in ("start_date", "end_date")}, "group_budget_ils": scn["group_budget_ils"],
               "personal_caps": T.caps(scn), "abroad_only": scn["abroad_only"],
               "client_destination": scn.get("client_destination"),
               "travelers": [{"traveler_id": t["id"], "passport_expires": t["passport_expires"]} for t in scn["travelers"]]}

    def convert(r):
        said = {d["code"]: d for d in r["destinations"]}
        if set(said) != set(facts):
            raise ValueError(f"destinations must cover {sorted(facts)}")
        blocked, rejected = {}, []
        for code, f in facts.items():
            proven = T.destination_problems(scn, f)
            real = [p for p in said[code]["problems"] if p in proven]
            rejected += [{"kind": "destination", "code": code, "problem": p} for p in said[code]["problems"] if p not in proven]
            if real:
                blocked[code] = {"problems": real, "reason": said[code]["reason"]}
        code = r["destination"]
        out = {"agent": "vacation_timeframe", "destination": None, "blocked_destinations": blocked, "why": r["why"], "rejected": rejected}
        possible = [c for c, f in facts.items() if not T.destination_problems(scn, f)]
        if code is None:
            if possible:
                raise ValueError(f"destination is null, but no value proves a problem with {possible}")
            return out
        if code not in possible:
            raise ValueError(f"{code} cannot be chosen: {T.destination_problems(scn, facts[code]) if code in facts else 'not allowed'}")
        pair = next((p for p in facts[code]["pairs"] if (p["outbound"], p["return"]) == (r["outbound"], r["return"])), None)
        if not pair:
            raise ValueError(f"{r['outbound']} and {r['return']} are not a pair of {code}")
        if pair["min_total_ils"] > scn["group_budget_ils"] or any(pair["min_per_person_ils"] > c for c in T.caps(scn).values()):
            raise ValueError("this pair costs more than the budget or a personal cap allows")
        pp = pair["travel_per_person_ils"]
        out.update(destination=code, transport={k: pair[k] for k in ("outbound", "return")}, documents=facts[code]["documents"],
                   timeframe={**request["trip"], **{k: pair[k] for k in ("available_from", "available_until")}},
                   money_left={"group": scn["group_budget_ils"] - pp * len(scn["travelers"]),
                               "personal": {t: c - pp for t, c in T.caps(scn).items()}})
        return out
    return ask(log, "vacation_timeframe", dump({"Request": request, "destination_facts": list(facts.values())}), convert)


def place_limits(log: Log, inp: dict) -> dict:
    return ask(log, "place_limits", P.build_message(inp), lambda r: P.merge(inp, r))


def people_fit(log: Log, scn: dict, item_ids=(), rows=()) -> dict:
    item_ids, rows = list(item_ids), list(rows)
    world, who = T.places(), {t["id"]: t for t in scn["travelers"]}
    proven = T.fit_proven(scn, rows)

    def convert(r):
        if sorted(r["checked_items"]) != sorted(item_ids):
            raise ValueError(f"checked_items must be exactly {item_ids}")
        if sorted(r["checked_rows"]) != [x["n"] for x in rows]:
            raise ValueError(f"checked_rows must be exactly {[x['n'] for x in rows]}")
        out = {"agent": "people_limits", "blocks": [], "vetoes": [], "rejected": []}
        for b in r["blocks"]:
            kinds = T.fit_problems(world[b["item_id"]], who[b["traveler_id"]], scn) if b["item_id"] in item_ids else {}
            ok = b["problem"] in kinds
            out["blocks" if ok else "rejected"].append({**b, "kind": kinds[b["problem"]]} if ok else {"kind": "block", **b})
        for v in r["vetoes"]:
            key = (v["n"], v["traveler_id"], v["problem"])
            row = rows[v["n"] - 1]
            v = {**v, "item_id": row["item_id"], "date": row["date"]}
            if key in proven:
                out["vetoes"].append({**v, "kind": proven[key]})
            else:
                out["rejected"].append({**v, "kind": "veto"})
        return out
    return ask(log, "people_limits", dump(T.fit_message(scn, item_ids, rows)), convert, "fit")


def people_budget(log: Log, scn: dict, plan: dict) -> dict:
    msg = T.budget_message(scn, plan)
    proven = T.budget_proven(msg)

    def convert(r):
        good = [v for v in r["vetoes"] if (v["problem"], v["who"]) in proven]
        if r["ok"] != (not r["vetoes"]):
            raise ValueError("ok must be true exactly when vetoes is empty")
        return {"agent": "people_limits", "ok": not good, "total_ils": msg["total_ils"],
                "vetoes": [{**v, "over_by_ils": proven[(v["problem"], v["who"])]} for v in good],
                "rejected": [v for v in r["vetoes"] if v not in good]}
    return ask(log, "people_limits", dump({"Sums": msg}), convert, "budget")


def planner(log: Log, scn: dict, msg: dict, previous: dict | None = None, feedback=()) -> dict:
    parts = {"Approved": T.planner_view(msg)}
    if previous:
        no_hours = [{**d, "items": [{k: i[k] for k in ("activity_id", "traveler_ids")} for i in d["items"]]} for d in previous["days"]]
        parts.update(previous_plan={**previous, "days": no_hours}, feedback=list(feedback))

    def convert(r):
        r = {k: r[k] for k in ("rooms", "days", "tradeoffs", "cannot_fill")}
        for t in r["tradeoffs"]:
            t.update({k: t[k].replace("צעדים", "מדרגות") for k in ("issue", "decision", "reason")})
        T.full_ids(msg, r)
        T.set_times(msg, r["days"])
        T.planner_shape(scn, r)
        return r
    return ask(log, "planner", dump(parts), convert, model=PLANNER)


# ---------------------------------------------------------------- travel_agent (the lead)

def review(log: Log, scn: dict, plan: dict, audit: list[dict]) -> dict:
    world = T.places()
    used = {i["activity_id"] for d in plan["days"] for i in d["items"]} | {lo["hotel_id"] for lo in plan["lodging"]}
    message = dump({
        "travelers": [{k: t[k] for k in ("id", "name", "max_steps", "dietary", "personal_budget_ils", "wishes")} for t in scn["travelers"]],
        "group_budget_ils": scn["group_budget_ils"],
        "plan": {k: plan[k] for k in ("destination", "transport", "lodging", "days", "tradeoffs", "budget")},
        "places in this city": [{k: x.get(k) for k in ("id", "name", "category", "steps", "quiet", "vegetarian_ok", "days", "open", "close",
                                                      "hours_override", "price_pp", "room_price_per_night")} | {"in_plan": x["id"] in used}
                                for x in world.values() if x["city"] == plan["destination"]],
        "cost per traveler": T.plan_cost(scn, plan)["per_traveler"],
        "wish_facts": T.wish_facts(scn, plan), "audit": audit})

    def convert(r):
        bad = {}
        for b in r["bad_tradeoffs"]:
            plan["tradeoffs"][b["index"]]
            c = b.get("correction")
            if c is not None and not all(c.get(k) for k in ("issue", "decision", "reason")):
                raise ValueError("a correction needs issue, decision and reason")
            if c is not None:
                T.hebrew(c["issue"], c["decision"], c["reason"])
            bad[b["index"]] = {"index": b["index"], "why": b["why"], "correction": c}
        return {"approve": not audit and not bad, "bad_tradeoffs": list(bad.values()), "summary": r["summary"], "notes": r.get("notes", [])}
    return ask(log, "travel_agent", message, convert, "review", LEAD)


def escalate(log: Log, scn: dict, stopped: dict, alternatives: list[dict]) -> dict:
    show = [{"n": n, "relaxes": a["relaxes"], "change": a["change"], "destination": a["plan"]["destination"],
             "travelers": a["plan"]["traveler_ids"], "total_ils": a["plan"]["budget"]["total"],
             "per_traveler_ils": T.plan_cost(a["scenario"], a["plan"])["per_traveler"], "lodging": a["plan"]["lodging"],
             "days": a["plan"]["days"], "tradeoffs": a["plan"]["tradeoffs"]} for n, a in enumerate(alternatives, 1)]
    client = client_of(scn)
    message = dump({"client": {**client, "travels": client["id"] in T.ids(scn)}, "scenario": {k: scn[k] for k in ("title", "story", "trip", "group_budget_ils", "abroad_only", "travelers")}
                    | {"client_destination": scn.get("client_destination")},
                    "why the team stopped": stopped, "alternatives": show})

    def convert(r):
        present = list(dict.fromkeys(r["present"]))
        if set(present) != set(range(1, len(show) + 1)):  # hiding a choice would be deciding for the client
            raise ValueError(f"present must hold every alternative, 1 to {len(show)}")
        if not r["violated_constraints"] or not r["question"].strip():
            raise ValueError("violated_constraints and question are required")
        if client["name"] not in r["question"]:
            raise ValueError(f"address the question to {client['name']}, with the name written exactly like this")
        T.hebrew(r["question"], *r["violated_constraints"], allow=client["name"])
        if re.search(r"\(\d\)|חלופה \d", r["question"]):
            raise ValueError("do not number the alternatives in the question, name them by destination")
        return {k: r[k] for k in ("violated_constraints", "question", "summary")} | {"present": present}
    return ask(log, "travel_agent", message, convert, "escalate", LEAD)
