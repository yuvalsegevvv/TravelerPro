"""Stage 3: run one specialist alone and check its answer against the data (makes real model calls).

    python test_agents_live.py vacation_timeframe --scenario s3 --save
    python test_agents_live.py people_limits --scenario s2 --save
    python test_agents_live.py planner --scenario s2 --save

--save writes test_input.json (what the agent received) and test_output.json next to its agent.md.
place_limits has its own runner, place_limits.py.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import claude_calls
import place_limits as P
import team_agents as A
import team_tools as T
from trip_parser import load_scenario
from terminal import say

RUNS = Path(__file__).resolve().parent / "runs" / "stage3"


def true_frame(scn: dict, code: str) -> dict:
    """The longest stay in `code`, straight from the data, so an agent can be tested without the agents before it."""
    f = next(f for f in T.destination_facts(scn) if f["code"] == code)
    p = max(f["pairs"], key=lambda p: (-P.mins(p["available_from"]), P.mins(p["available_until"])))
    pp = p["travel_per_person_ils"]
    return {"destination": code, "transport": {k: p[k] for k in ("outbound", "return")}, "documents": f["documents"],
            "timeframe": {"start_date": scn["trip"]["start_date"], "end_date": scn["trip"]["end_date"],
                          "available_from": p["available_from"], "available_until": p["available_until"]},
            "money_left": {"group": scn["group_budget_ils"] - pp * len(scn["travelers"]),
                           "personal": {t: c - pp for t, c in T.caps(scn).items()}}}


def true_place(scn: dict, frame: dict) -> dict:
    inp = T.place_input(scn, frame)
    blocked = [{"activity_id": a["id"], "date": d, "reason": "חסום"} for a in P.load("activities") if a["city"] == frame["destination"]
               for d, wd in P.calendar(frame["timeframe"]).items() if P.window(a, d, wd, frame["timeframe"]) is None]
    hotels = [{"hotel_id": h["id"]} for h in P.load("hotels") if h["city"] == frame["destination"]]
    return P.merge(inp, {"blocked": blocked, "hotels": hotels, "checked_items": [], "vetoes": []})


def true_blocks(scn: dict, item_ids: list[str]) -> list[dict]:
    world = T.places()
    return [{"item_id": i, "traveler_id": t["id"], "kind": k, "problem": p, "reason": f"{p}"}
            for i in item_ids for t in scn["travelers"] for p, k in T.fit_problems(world[i], t, scn).items()]


def flawed_plan(scn: dict, frame: dict) -> dict:
    """An Eilat plan with planted mistakes: steps, diet, quiet, an overlap, and one traveler over the cap."""
    d, all_ = T.dates_of(scn), T.ids(scn)
    item = lambda a, s, e, who: {"activity_id": a, "start": s, "end": e, "traveler_ids": who}
    return T.build_plan(scn, frame, {"tradeoffs": [], "rooms": [
        {"hotel_id": "H-ETH-1", "room_type": "single", "traveler_ids": ["noa"]},
        {"hotel_id": "H-ETH-3", "room_type": "double", "traveler_ids": ["dana", "yael"]},
        {"hotel_id": "H-ETH-1", "room_type": "single", "traveler_ids": ["ran"]},
        {"hotel_id": "H-ETH-2", "room_type": "single", "traveler_ids": ["itai"]}], "days": [
        {"date": d[1], "items": [item("A-ETH-03", "10:00", "12:00", all_), item("A-ETH-06", "13:00", "14:30", all_)]},
        {"date": d[3], "items": [item("A-ETH-08", "10:00", "12:00", ["yael", "ran"]), item("A-ETH-01", "11:00", "14:00", ["yael", "noa", "dana"]),
                                 item("A-ETH-09", "19:00", "20:30", ["itai", "ran", "dana"]), item("A-ETH-10", "21:00", "23:30", ["itai", "noa"])]},
    ]})


def test_vacation_timeframe(log, scn):
    out = A.vacation_timeframe(log, scn)
    want = {f["code"]: set(p) for f in T.destination_facts(scn) if (p := T.destination_problems(scn, f))}
    got = {c: set(b["problems"]) for c, b in out["blocked_destinations"].items()}
    bad = [] if got == want else [f"blocked {got}, data says {want}"]
    return {k: scn[k] for k in ("scenario_id", "trip", "group_budget_ils", "abroad_only", "destinations_allowed")} | {
        "personal_caps": T.caps(scn), "travelers": [{k: t[k] for k in ("id", "passport_expires")} for t in scn["travelers"]]}, out, bad


def test_people_limits(log, scn):
    frame = true_frame(scn, "ETH")
    items = [x["id"] for x in P.load("activities") + P.load("hotels") if x["city"] == "ETH"]
    plan = flawed_plan(scn, frame)
    rows = T.fit_rows(plan)
    out = {"fit": A.people_fit(log, scn, items), "fit_review": A.people_fit(log, scn, rows=rows), "budget": A.people_budget(log, scn, plan)}
    bad, key = [], lambda b: (b["item_id"], b["traveler_id"], b["problem"])
    pairs = (("blocks", {key(b) for b in out["fit"]["blocks"]}, {key(b) for b in true_blocks(scn, items)}),
             ("vetoes", {(v["n"], v["traveler_id"], v["problem"]) for v in out["fit_review"]["vetoes"]}, set(T.fit_proven(scn, rows))),
             ("budget", {(v["problem"], v["who"]) for v in out["budget"]["vetoes"]}, set(T.budget_proven(T.budget_message(scn, plan)))))
    for name, got, want in pairs:
        bad += [f"{name}: missed {x}" for x in sorted(want - got, key=str)]
    return {"fit": T.fit_message(scn, items, []), "fit_review": T.fit_message(scn, [], rows), "budget": T.budget_message(scn, plan)}, out, bad


def test_planner(log, scn):
    frame = true_frame(scn, "ETH")
    place = true_place(scn, frame)
    items = [a["activity_id"] for a in place["activities"]] + [h["hotel_id"] for h in place["hotels"]]
    msg = T.planner_message(scn, frame, place, true_blocks(scn, items))
    out = A.planner(log, scn, msg)
    return T.planner_view(msg), out, [json.dumps(f, ensure_ascii=False) for f in T.final_audit(scn, frame, T.build_plan(scn, frame, out), msg)]


def rejected(out) -> list:
    if isinstance(out, dict):
        return list(out.get("rejected", [])) + [r for v in out.values() if isinstance(v, dict) for r in rejected(v)]
    return []


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    tests = {"vacation_timeframe": test_vacation_timeframe, "people_limits": test_people_limits, "planner": test_planner}
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("agent", choices=tests)
    ap.add_argument("--scenario", default="s2")
    ap.add_argument("--save", action="store_true")
    claude_calls.add_option(ap)
    a = ap.parse_args(argv)
    claude_calls.choose(a.via)
    n = 1
    while True:
        folder = RUNS / a.agent / f"{a.scenario}-{n}"
        try:
            folder.mkdir(parents=True)
            break
        except FileExistsError:
            n += 1
    log = A.Log(folder)
    inp, out, bad = tests[a.agent](log, load_scenario(a.scenario))
    lines = [f"✗ {b}" for b in bad] + [f"~ unproven, dropped: {json.dumps(r, ensure_ascii=False)}" for r in rejected(out)]
    (folder / "checks.txt").write_text("\n".join(lines or ["all correct"]) + "\n", encoding="utf-8")
    say(f"{a.agent} {folder.name}: {len(bad)} mistakes, {log.n} calls, ${log.cost:.3f}\n" + "\n".join("  " + x for x in lines))
    if a.save:
        for name, data in (("test_input", inp), ("test_output", out)):
            (A.SOLUTION / "stage3-agents" / a.agent / f"{name}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
