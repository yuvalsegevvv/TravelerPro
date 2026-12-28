"""Offline tests: the tools, the proof rule and the workflow, with scripted agents instead of model calls."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import render_plan
import run_team as R
import team_agents as A
import team_tools as T
import test_agents_live as L
from trip_parser import DATA_ROOT, load_scenario

V = render_plan.V
WORLD = V.World(str(DATA_ROOT / "data"))
S2, S4 = load_scenario("s2"), load_scenario("s4")


def good_draft(scn):
    d, item = T.dates_of(scn), lambda a, s, e, who: {"activity_id": a, "start": s, "end": e, "traveler_ids": who}
    who = T.ids(scn)
    return {"rooms": [{"hotel_id": "H-ETH-1", "room_type": "single", "traveler_ids": ["noa"]},
                      {"hotel_id": "H-ETH-2", "room_type": "double", "traveler_ids": ["dana", "yael"]},
                      {"hotel_id": "H-ETH-2", "room_type": "double", "traveler_ids": ["itai", "ran"]}],
            "days": [{"date": d[0], "items": [item("A-ETH-04", "17:00", "19:00", who)]},
                     {"date": d[4], "items": [item("A-ETH-06", "12:00", "13:30", who)]},
                     {"date": d[1], "items": [item("A-ETH-06", "12:00", "13:30", who)]},
                     {"date": d[2], "items": [item("A-ETH-01", "09:00", "12:00", who), item("A-ETH-07", "20:30", "23:30", ["itai"])]},
                     {"date": d[3], "items": [item("A-ETH-08", "10:00", "12:00", who)]}],
            "tradeoffs": [], "cannot_fill": []}


def tmp_log():
    return A.Log(Path(tempfile.mkdtemp()))


class Tools(unittest.TestCase):
    def test_cost_matches_the_official_validator(self):
        for scn, plan in ((S2, L.flawed_plan(S2, L.true_frame(S2, "ETH"))),
                          (S2, T.build_plan(S2, L.true_frame(S2, "ETH"), good_draft(S2)))):
            p = {**copy.deepcopy(plan), "scenario_id": "s2", "status": "feasible"}
            V.check_trip_plan(WORLD, scn, p)
            c = T.plan_cost(scn, plan)
            self.assertEqual((c["total_ils"], c["per_traveler"]), (p["_computed"]["total"], p["_computed"]["per_traveler"]))

    def test_destinations(self):
        got = {s: {f["code"]: T.destination_problems(load_scenario(s), f) for f in T.destination_facts(load_scenario(s))}
               for s in ("s2", "s3", "s4")}
        self.assertEqual(got["s2"], {"ETH": [], "ATH": ["passport"], "LON": ["budget", "personal_cap"]})
        self.assertEqual(got["s3"], {"ETH": [], "ATH": ["passport"], "LON": []})
        self.assertEqual(got["s4"], {"ETH": ["abroad_only"], "ATH": ["passport"], "LON": ["budget"]})

    def test_audit_finds_what_the_validator_finds(self):
        frame = L.true_frame(S2, "ETH")
        plan = L.flawed_plan(S2, frame)
        msg = T.planner_message(S2, frame, L.true_place(S2, frame), [])
        found = {f["problem"] for f in T.final_audit(S2, frame, plan, msg)}
        self.assertLessEqual({"steps", "diet", "quiet", "overlap", "personal_cap", "empty_day"}, found)

    def test_long_travel_days_count_as_full_days(self):
        frame = L.true_frame(S2, "ETH")                                           # 08:55 on day 1, until 16:00 on day 5
        self.assertEqual(len(T.planner_message(S2, frame, L.true_place(S2, frame), [])["full_days"]), 5)
        frame["timeframe"].update(available_from="18:55", available_until="09:00")
        self.assertEqual(len(T.planner_message(S2, frame, L.true_place(S2, frame), [])["full_days"]), 3)

    def test_text_for_noa_is_hebrew(self):
        T.hebrew("אי אפשר להיכנס ל-A-ETH-03, יש 40 מדרגות")
        for x in ("נועה also לא", "עד 10 צעדים"):
            self.assertRaises(ValueError, T.hebrew, x)

    def test_each_agent_sees_only_its_part(self):
        frame = L.true_frame(S2, "ETH")
        plan = L.flawed_plan(S2, frame)
        fit = json.dumps(T.fit_message(S2, ["A-ETH-01"], T.fit_rows(plan)))
        self.assertFalse([w for w in ("price", "budget", "open", "cap_ils") if w in fit])
        money = json.dumps(T.budget_message(S2, plan))
        self.assertFalse([w for w in ("wishes", "max_steps", "dietary", "open", "A-ETH") if w in money])

    def test_insisting_on_london_offers_more_budget_or_another_destination(self):
        first, second, *_ = T.relax_options({**S2, "client_destination": "LON"})
        self.assertEqual((first["destination"], first["relaxes"]), ("LON", ["budget"]))
        self.assertGreater(first["scenario"]["group_budget_ils"], S2["group_budget_ils"])
        self.assertEqual((second["destination"], second["relaxes"]), ("ETH", ["destination"]))
        self.assertEqual(second["scenario"]["group_budget_ils"], S2["group_budget_ils"])     # Eilat fits, no extra money

    def test_official_scenarios_use_only_the_official_relaxes(self):
        for o in T.relax_options(S4):
            self.assertLessEqual(set(o["relaxes"]), {"budget", "passport", "abroad_only", "everyone_travels"})

    def test_noa_relaxes_one_traveler_and_one_place(self):
        scn = {**S2, "relaxed": [["dana", "A-ETH-03"]]}
        world, dana = T.places(), next(t for t in S2["travelers"] if t["id"] == "dana")
        self.assertEqual(T.fit_problems(world["A-ETH-03"], dana, scn), {})
        self.assertEqual(T.fit_problems(world["H-ETH-3"], dana, scn), {"steps": "hard"})


class Team(unittest.TestCase):
    """The workflow with scripted agents."""

    def play(self, scn, drafts, bad_tradeoffs=()):
        drafts, looks = iter(drafts), iter(list(bad_tradeoffs) + [[]] * 9)
        frame = L.true_frame(scn, "ETH")
        fake = {
            "vacation_timeframe": lambda log, s: {**frame, "blocked_destinations": {}, "why": "x"},
            "place_limits": lambda log, inp: {**L.true_place(scn, frame), "vetoes": [
                {"item_id": f["item_id"], "date": f["date"], "problem": p}
                for f, ps in zip(T.P.proposal_facts(inp), T.P.proven_problems(inp)) for p in ps]},
            "people_fit": lambda log, s, item_ids=(), rows=(): {"blocks": L.true_blocks(s, list(item_ids)), "vetoes": []},
            "people_budget": lambda log, s, plan: {"total_ils": 1, "vetoes": [
                {"problem": p, "who": w, "over_by_ils": o} for (p, w), o in T.budget_proven(T.budget_message(s, plan)).items()]},
            "planner": lambda log, s, msg, previous=None, feedback=(): next(drafts),
            "review": lambda log, s, plan, audit: (lambda b: {"approve": not audit and not b, "bad_tradeoffs": b, "summary": "ok", "notes": []})(next(looks)),
        }
        tr = R.Trace()
        with mock.patch.multiple(A, **fake):
            return R.make_plan(tmp_log(), scn, tr), tr

    def test_good_plan_passes_first_time_and_the_official_validator(self):
        res, tr = self.play(S2, [good_draft(S2)])
        plan = {"scenario_id": "s2", "status": "feasible", **res["plan"]}
        self.assertEqual(V.check_trip_plan(WORLD, S2, plan)[0], [])
        self.assertEqual(tr[-1]["action"], "approve")

    def test_missed_failure_is_vetoed_and_fixed_in_round_2(self):
        bad = good_draft(S2)
        bad["days"][4]["items"][0].update(activity_id="A-ETH-03")                 # 40 steps, Dana is in the group
        res, tr = self.play(S2, [bad, good_draft(S2)])
        self.assertIn("plan", res)
        self.assertIn(("travel_agent", "veto", 1), [(e["agent"], e["action"], e["round"]) for e in tr])  # people_limits missed it
        self.assertEqual(tr[-1]["round"], 2)

    def test_closed_place_goes_to_place_limits(self):
        bad = good_draft(S2)
        bad["days"][3]["items"][0].update(activity_id="A-ETH-08", start="10:00")  # the spa on Saturday
        _, tr = self.play(S2, [bad, good_draft(S2)])
        self.assertIn(("place_limits", "veto"), [(e["agent"], e["action"]) for e in tr])

    def test_repeats_are_revised_but_never_stop_the_trip(self):
        d = good_draft(S2)
        d["days"][1]["items"].append({"activity_id": "A-ETH-08", "start": "10:00", "end": "12:00", "traveler_ids": ["noa"]})
        res, tr = self.play(S2, [d] * 3)
        self.assertIn("plan", res)
        self.assertIn("veto", [e["action"] for e in tr])

    def test_three_bad_rounds_stop_for_noa(self):
        bad = good_draft(S2)
        bad["days"][4]["items"][0].update(activity_id="A-ETH-03")
        res, tr = self.play(S2, [bad] * 3)
        self.assertEqual(res["stop"], "B")
        self.assertEqual(max(e["round"] for e in tr), 3)

    def test_wording_left_after_round_3_uses_the_corrected_text(self):
        d = good_draft(S2)
        d["tradeoffs"] = [{"traveler_id": "ran", "issue": "a", "decision": "b", "reason": "false"}]
        wrong = [{"index": 0, "why": "x", "correction": None}]
        res, _ = self.play(S2, [d] * 3, [wrong] * 3)
        self.assertEqual(res["plan"]["tradeoffs"], [])

    def test_no_destination_stops_before_planning(self):
        with mock.patch.object(A, "vacation_timeframe", lambda log, s: {"destination": None, "blocked_destinations": {
                "LON": {"problems": ["budget"], "reason": "יקר"}}}):
            self.assertEqual(R.make_plan(tmp_log(), S4, R.Trace())["stop"], "A")


class ProofRule(unittest.TestCase):
    def answer(self, reply):
        return mock.patch.object(A, "call_claude", lambda *a: {"result": json.dumps(reply)})

    def test_unproven_fit_veto_is_dropped(self):
        rows = [{"n": 1, "item_id": "A-ETH-02", "date": "2027-03-12", "start": "08:00", "end": "13:00", "traveler_ids": ["dana"]}]
        with self.answer({"checked_items": [], "blocks": [], "checked_rows": [1],
                          "vetoes": [{"n": 1, "traveler_id": "dana", "problem": "steps", "value": 2, "reason": "x"}]}):
            out = A.people_fit(tmp_log(), S2, rows=rows)                          # stage 1 failure 3: only 2 steps
        self.assertEqual((out["vetoes"], len(out["rejected"])), ([], 1))

    def test_blocked_destination_cannot_be_chosen(self):
        reply = {"destinations": [{"code": c, "ok": True, "problems": [], "reason": None} for c in ("ETH", "ATH", "LON")],
                 "destination": "ATH", "outbound": "T-ATH-F1", "return": "T-ATH-R2", "why": "x"}
        with self.answer(reply), self.assertRaises(RuntimeError):
            A.vacation_timeframe(tmp_log(), S2)


if __name__ == "__main__":
    unittest.main()
