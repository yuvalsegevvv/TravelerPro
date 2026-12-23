import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import place_limits as P

INP = json.loads((P.AGENT / "test_input.json").read_text(encoding="utf-8"))
ACTS = {a["id"]: a for a in P.load("activities")}


class PlaceLimits(unittest.TestCase):
    def w(self, aid, date):
        return P.window(ACTS[aid], date, P.calendar(INP["timeframe"])[date], INP["timeframe"])

    def test_windows(self):
        self.assertIsNone(self.w("A-ETH-03", "2027-03-13"))                      # closed on Saturday
        self.assertEqual(self.w("A-ETH-08", "2027-03-12"), ("10:00", "14:00"))  # Friday override
        self.assertEqual(self.w("A-ETH-09", "2027-03-12"), ("12:00", "23:00"))  # no override on Friday
        self.assertIsNone(self.w("A-ETH-02", "2027-03-11"))                      # leaves 08:00, group free 08:55
        self.assertIsNone(self.w("A-ETH-04", "2027-03-15"))                      # opens after the group must leave

    def test_expected_vetoes(self):
        self.assertEqual(P.expected_vetoes(INP), {
            ("T-ETH-F1", "2027-03-11", "unknown_id"),
            ("A-ETH-02", "2027-03-12", "wrong_fixed_start"),
            ("A-ETH-08", "2027-03-12", "outside_hours"),
            ("A-ETH-03", "2027-03-13", "closed_day"),
            ("A-ETH-02", "2027-03-14", "outside_hours"),
            ("A-ATH-04", "2027-03-14", "wrong_destination"),
            ("A-ETH-01", "2027-03-15", "too_short"),
            ("A-ETH-06", "2027-03-15", "outside_timeframe"),
            ("H-ETH-2", None, "room_capacity"),
        })

    def test_agent_cannot_see_prices_or_travelers(self):
        inp = copy.deepcopy(INP)
        inp["proposed_days"][0]["items"][0]["traveler_ids"] = ["dana"]
        inp["travelers"] = [{"id": "dana", "max_steps": 10}]
        msg = P.build_message(inp)
        for word in ("price", "steps", "vegetarian_ok", '"quiet"', "dana"):
            self.assertNotIn(word, msg)

    def reply(self, vetoes=(), blocked=(), not_ok=()):
        rows = len(P.proposal_facts(INP))
        return {"blocked": list(blocked), "hotels": [], "vetoes": list(vetoes),
                "checked_items": [{"n": n, "ok": n not in not_ok} for n in range(1, rows + 1)]}

    def test_unproven_veto_and_block_are_dropped_and_logged(self):
        out = P.merge(INP, self.reply(
            vetoes=[{"n": 2, "problem": "outside_timeframe", "value": "23:30"},   # the bar on Thursday is fine
                    {"n": 7, "problem": "closed_day", "value": True}],            # the observatory is closed on Saturday
            blocked=[{"activity_id": "A-ETH-01", "date": "2027-03-13", "reason": "x"}], not_ok=(2, 5, 7)))
        self.assertEqual([(v["item_id"], v["date"], v["problem"]) for v in out["vetoes"]],
                         [("A-ETH-03", "2027-03-13", "closed_day")])
        self.assertEqual([r["kind"] for r in out["rejected"]], ["block", "veto", "not_ok_without_veto"])
        self.assertEqual([n for n, c in enumerate(out["checked_items"], 1) if not c["ok"]], [7])

    def test_missed_problems_are_not_filled_in(self):
        out = P.merge(INP, self.reply())
        self.assertEqual(out["vetoes"], [])
        self.assertTrue(any("missed veto" in b for b in P.check(INP, out)[0]))

    def test_incomplete_coverage_is_refused(self):
        r = self.reply()
        r["checked_items"].pop()
        with self.assertRaises(ValueError):
            P.merge(INP, r)

    def test_valid_plan_has_no_expected_vetoes(self):
        inp = json.loads((P.HERE / "agent_inputs" / "place_limits_valid_plan.json").read_text(encoding="utf-8"))
        self.assertEqual(P.expected_vetoes(inp), set())

    def test_check_catches_an_empty_answer(self):
        bad, _ = P.check(INP, {"activities": [], "hotels": [], "vetoes": []})
        self.assertTrue(any("missed veto" in b for b in bad))


if __name__ == "__main__":
    unittest.main()
