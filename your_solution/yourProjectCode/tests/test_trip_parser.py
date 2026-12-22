"""python -m unittest discover -s tests   (run from yourProjectCode/)"""
import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import render_plan  # noqa: E402
from trip_parser import DATA_ROOT, ParseError, extract_json, load_scenario, normalize_plan, parse_reply, schema_errors  # noqa: E402

EXAMPLE = json.loads((DATA_ROOT / "output-format" / "example_trip_plan.json").read_text(encoding="utf-8"))
TRACE = json.loads((DATA_ROOT / "output-format" / "example_trace.json").read_text(encoding="utf-8"))
S0 = load_scenario("s0")


def messy(plan):
    """The example plan as a sloppy agent might write it."""
    p = copy.deepcopy(plan)
    p.pop("scenario_id")
    p["status"] = "Feasible"
    p["travelers"] = "all"
    p.pop("traveler_ids")
    p["flights"] = [{"id": t["transport_id"], "date": t["date"], "travelers": t["traveler_ids"]} for t in p.pop("transport")]
    for lo in p["lodging"]:
        lo["hotel"] = lo.pop("hotel_id")
        for r in lo["rooms"]:
            r["type"] = r.pop("room_type").upper()
    day = p["days"][1]
    day["activities"] = day.pop("items")
    day["activities"][0]["start"] = "9:00"
    p["days"].reverse()
    p["budget"]["total"] = "17,475 ₪"
    return "Here is the plan you asked for:\n```json\n" + json.dumps(p, ensure_ascii=False, indent=2) + "\n```\nHave a nice trip!"


class Extract(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(extract_json(json.dumps(EXAMPLE)), EXAMPLE)

    def test_prose_and_fence(self):
        notes = []
        self.assertEqual(extract_json("blah\n```json\n" + json.dumps(EXAMPLE) + "\n```", notes)["destination"], "ETH")
        self.assertTrue(notes)

    def test_braces_without_fence_and_trailing_comma(self):
        txt = 'The answer {"note": "x"} and then {"scenario_id": "s0", "status": "feasible", "x": "a}b",}'
        self.assertEqual(extract_json(txt)["x"], "a}b")

    def test_no_plan(self):
        with self.assertRaises(ParseError):
            extract_json("sorry, I could not plan this trip")


class Normalize(unittest.TestCase):
    def test_messy_reply_becomes_the_example(self):
        plan, notes, errs = parse_reply(messy(EXAMPLE), S0)
        self.assertEqual(errs, [])
        self.assertEqual(json.dumps(plan, sort_keys=True), json.dumps(EXAMPLE, sort_keys=True))
        self.assertEqual(list(plan)[:3], ["scenario_id", "status", "destination"])
        self.assertTrue(any("9:00" in n for n in notes))

    def test_content_is_not_fixed(self):
        bad = copy.deepcopy(EXAMPLE)
        bad["days"][0]["items"][0]["activity_id"] = "A-ETH-77"
        bad["budget"]["total"] = 1
        plan, _, errs = parse_reply(json.dumps(bad), S0)
        self.assertEqual(plan["days"][0]["items"][0]["activity_id"], "A-ETH-77")
        self.assertEqual(plan["budget"]["total"], 1)
        self.assertEqual(errs, [])  # shape is fine; the validator catches the content

    def test_schema_errors(self):
        errs = schema_errors({"scenario_id": "s0", "status": "maybe"})
        self.assertTrue(any("status" in x for x in errs))
        errs = schema_errors({"scenario_id": "s4", "status": "infeasible"})
        self.assertEqual(len(errs), 3)

    def test_alternatives_normalized(self):
        alt = {"relaxes": "budget", "destination": "eth", "flights": []}
        p = normalize_plan({"status": "infeasible", "alternatives": [alt]}, S0)
        self.assertEqual(p["alternatives"][0]["relaxes"], ["budget"])
        self.assertEqual(p["alternatives"][0]["destination"], "ETH")
        self.assertEqual(p["alternatives"][0]["traveler_ids"], [t["id"] for t in S0["travelers"]])


class Render(unittest.TestCase):
    def test_example_renders_and_passes(self):
        page = render_plan.render(EXAMPLE, S0, TRACE)
        self.assertIn("עובר את הבודק העצמי", page)
        self.assertIn("17,475 ₪", page)
        self.assertIn('class="act c-nightlife"', page)

    def test_failures_are_marked(self):
        bad = copy.deepcopy(EXAMPLE)
        bad["days"][0]["items"].append({"activity_id": "A-ETH-03", "start": "13:00", "end": "15:00",
                                        "traveler_ids": ["dana"]})
        page = render_plan.render(bad, S0)
        self.assertIn("כשלים בבודק העצמי", page)
        self.assertIn("40 מדרגות (מקסימום 10)", page)

    def test_infeasible_with_alternatives(self):
        alt = copy.deepcopy(EXAMPLE)
        alt.pop("scenario_id"), alt.pop("status")
        alt["relaxes"] = ["budget"]
        plan = {"scenario_id": "s0", "status": "infeasible", "violated_constraints": ["x"],
                "question_for_human": "מה עדיף?", "alternatives": [alt, dict(alt, relaxes=["abroad_only"])]}
        page = render_plan.render(plan, S0, [{"step": 1, "agent": "a", "action": "escalate", "summary": "s", "round": 1},
                                             {"step": 2, "agent": "b", "action": "propose", "summary": "s", "round": 1}])
        self.assertIn("מה עדיף?", page)
        self.assertEqual(page.count('class="pane"'), 2)


if __name__ == "__main__":
    unittest.main()
