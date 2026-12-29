"""Turn an agent's raw reply into a trip_plan dict shaped like example_trip_plan.json.

The parser fixes *format* only, never content: it pulls the JSON out of prose or code fences,
renames common alias keys, pads times to HH:MM, expands "all" travelers and orders keys and days
like the example. Every fix is recorded in `notes`, so a stage-1 failure log stays honest.
Wrong IDs, prices or totals are left alone: that is what the validator should catch.

    python trip_parser.py raw_reply.txt --scenario s2 -o ../outputs/trip_plan_s2.json
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from terminal import say

REPO = Path(__file__).resolve().parents[2]
DATA_ROOT = REPO / "instructions_and_data"
SCHEMA_PATH = DATA_ROOT / "output-format" / "trip_plan.schema.json"

TOP_ORDER = [
    "scenario_id", "status", "destination", "traveler_ids", "transport", "lodging", "days",
    "documents", "tradeoffs", "budget", "violated_constraints", "question_for_human", "alternatives",
    "relaxes",
]
ALL_WORDS = {"all", "everyone", "everybody", "*", "כולם"}

# alias -> canonical key, per object kind
ALIASES = {
    "top": {"scenario": "scenario_id", "travelers": "traveler_ids", "plan_status": "status",
            "hotels": "lodging", "accommodation": "lodging", "itinerary": "days", "schedule": "days",
            "flights": "transport", "docs": "documents", "trade_offs": "tradeoffs",
            "violations": "violated_constraints", "question": "question_for_human",
            "options": "alternatives", "relax": "relaxes", "relaxed": "relaxes"},
    "transport": {"id": "transport_id", "transport": "transport_id", "flight_id": "transport_id",
                  "travelers": "traveler_ids", "who": "traveler_ids"},
    "lodging": {"id": "hotel_id", "hotel": "hotel_id", "checkin": "check_in", "checkout": "check_out"},
    "room": {"type": "room_type", "room": "room_type", "travelers": "traveler_ids", "who": "traveler_ids",
             "occupants": "traveler_ids"},
    "day": {"activities": "items", "plan": "items"},
    "item": {"id": "activity_id", "activity": "activity_id", "from": "start", "to": "end",
             "travelers": "traveler_ids", "who": "traveler_ids"},
    "document": {"id": "doc_id", "document": "doc_id", "travelers": "traveler_ids", "who": "traveler_ids"},
    "tradeoff": {"traveler": "traveler_id", "decided": "decision", "why": "reason"},
    "budget": {"total_ils": "total", "sum": "total", "categories": "by_category", "breakdown": "by_category"},
}


class ParseError(ValueError):
    pass


# ---------------------------------------------------------------- extraction

def _candidates(text: str):
    yield text.strip()
    for m in re.finditer(r"```(?:json|JSON)?\s*\n(.*?)```", text, re.S):
        yield m.group(1).strip()
    # first balanced {...} block, string-aware
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    yield text[start:i + 1]
                    break
        start = text.find("{", start + 1)


def _repair(s: str) -> str:
    s = s.replace("\u201c", '"').replace("\u201d", '"').replace("\u2019", "'")
    s = re.sub(r",\s*([}\]])", r"\1", s)  # trailing commas
    return s


def extract_json(text: str, notes: list[str] | None = None) -> dict:
    """Find the trip plan object in an agent reply. Raises ParseError if there is none."""
    notes = notes if notes is not None else []
    for i, cand in enumerate(_candidates(text)):
        for repaired in (False, True):
            try:
                obj = json.loads(_repair(cand) if repaired else cand)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and ("status" in obj or "scenario_id" in obj or "destination" in obj):
                if i > 0:
                    notes.append("format: ה-JSON חולץ מתוך טקסט חופשי או בלוק קוד")
                if repaired:
                    notes.append("format: תוקנו פסיקים מיותרים או מירכאות מעוצבות")
                return obj
    raise ParseError("לא נמצא אובייקט JSON של תוכנית טיול בתשובת הסוכן")


# ---------------------------------------------------------------- normalization

def _rename(obj: dict, kind: str, where: str, notes: list[str]) -> dict:
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        nk = ALIASES[kind].get(k, k)
        if nk != k:
            if nk in obj:
                out[k] = v  # both present: keep the alias untouched, canonical wins
                continue
            notes.append(f"format: {where}: השדה '{k}' שונה ל-'{nk}'")
        out[nk] = v
    return out


def _time(t, where: str, notes: list[str]):
    if isinstance(t, str):
        m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", t)
        if m:
            fixed = f"{int(m.group(1)):02d}:{m.group(2)}"
            if fixed != t:
                notes.append(f"format: {where}: השעה '{t}' שונתה ל-'{fixed}'")
            return fixed
    return t


def _ids(v, all_ids: list[str], where: str, notes: list[str]):
    if isinstance(v, str):
        if v.strip().lower() in ALL_WORDS:
            notes.append(f"format: {where}: '{v}' הורחב לכל המטיילים")
            return list(all_ids)
        notes.append(f"format: {where}: מזהה בודד הפך לרשימה")
        return [v]
    if isinstance(v, list) and any(isinstance(x, str) and x.lower() in ALL_WORDS for x in v):
        notes.append(f"format: {where}: 'all' הורחב לכל המטיילים")
        return list(all_ids)
    return v


def _order(d: dict, order: list[str]) -> dict:
    head = {k: d[k] for k in order if k in d}
    head.update({k: v for k, v in d.items() if k not in head})
    return head


def normalize_plan(raw: dict, scenario: dict | None = None, notes: list[str] | None = None,
                   _is_alt: bool = False) -> dict:
    """Return a copy of `raw` in the example_trip_plan shape. Appends every fix to `notes`."""
    notes = notes if notes is not None else []
    all_ids = [t["id"] for t in scenario["travelers"]] if scenario else []
    p = _rename(copy.deepcopy(raw), "top", "plan", notes)

    if scenario and not _is_alt and p.get("scenario_id") is None:
        p["scenario_id"] = scenario["scenario_id"]
        notes.append("format: חסר scenario_id, נלקח מהתרחיש")
    if isinstance(p.get("status"), str):
        s = p["status"].strip().lower()
        if s != p["status"]:
            notes.append(f"format: status '{p['status']}' שונה ל-'{s}'")
        p["status"] = s
    if isinstance(p.get("destination"), str):
        p["destination"] = p["destination"].strip().upper()

    if "traveler_ids" in p:
        p["traveler_ids"] = _ids(p["traveler_ids"], all_ids, "traveler_ids", notes)
    elif all_ids and (p.get("status") == "feasible" or _is_alt):
        p["traveler_ids"] = list(all_ids)  # same meaning as the validator's default
        notes.append("format: חסר traveler_ids, הושלם לכל המטיילים (ברירת המחדל)")

    if isinstance(p.get("transport"), list):
        p["transport"] = [
            _order({**t, "traveler_ids": _ids(t.get("traveler_ids", []), all_ids, f"transport[{i}]", notes)},
                   ["transport_id", "date", "traveler_ids"])
            for i, t in enumerate(_rename(x, "transport", f"transport[{n}]", notes) for n, x in enumerate(p["transport"]))
        ]

    if isinstance(p.get("lodging"), list):
        out = []
        for n, lo in enumerate(p["lodging"]):
            lo = _rename(lo, "lodging", f"lodging[{n}]", notes)
            rooms = []
            for r, room in enumerate(lo.get("rooms", []) or []):
                room = _rename(room, "room", f"lodging[{n}].rooms[{r}]", notes)
                if isinstance(room.get("room_type"), str):
                    room["room_type"] = room["room_type"].strip().lower()
                room["traveler_ids"] = _ids(room.get("traveler_ids", []), all_ids, f"lodging[{n}].rooms[{r}]", notes)
                rooms.append(_order(room, ["room_type", "traveler_ids"]))
            lo["rooms"] = rooms
            out.append(_order(lo, ["hotel_id", "check_in", "check_out", "rooms"]))
        p["lodging"] = out

    if isinstance(p.get("days"), dict):  # {"2027-03-14": [...]} -> list
        p["days"] = [{"date": k, "items": v} for k, v in p["days"].items()]
        notes.append("format: days הגיע כמילון לפי תאריך והומר לרשימה")
    if isinstance(p.get("days"), list):
        days = []
        for n, day in enumerate(p["days"]):
            day = _rename(day, "day", f"days[{n}]", notes)
            items = []
            for k, it in enumerate(day.get("items", []) or []):
                w = f"days[{day.get('date', n)}][{k}]"
                it = _rename(it, "item", w, notes)
                it["start"] = _time(it.get("start"), w, notes)
                it["end"] = _time(it.get("end"), w, notes)
                it["traveler_ids"] = _ids(it.get("traveler_ids", []), all_ids, w, notes)
                items.append(_order(it, ["activity_id", "start", "end", "traveler_ids"]))
            items.sort(key=lambda x: str(x.get("start")))
            day["items"] = items
            days.append(_order(day, ["date", "items"]))
        days.sort(key=lambda d: str(d.get("date")))
        p["days"] = days

    if isinstance(p.get("documents"), list):
        p["documents"] = [
            _order({**d, "traveler_ids": _ids(d.get("traveler_ids", []), all_ids, f"documents[{n}]", notes)},
                   ["doc_id", "traveler_ids"])
            for n, d in enumerate(_rename(x, "document", f"documents[{m}]", notes) for m, x in enumerate(p["documents"]))
        ]
    if isinstance(p.get("tradeoffs"), list):
        p["tradeoffs"] = [_order(_rename(t, "tradeoff", f"tradeoffs[{n}]", notes),
                                 ["traveler_id", "issue", "decision", "reason"])
                          for n, t in enumerate(p["tradeoffs"])]
    if isinstance(p.get("budget"), (int, float)):
        p["budget"] = {"total": p["budget"]}
        notes.append("format: budget הגיע כמספר והפך ל-{total}")
    if isinstance(p.get("budget"), dict):
        b = _rename(p["budget"], "budget", "budget", notes)
        if isinstance(b.get("total"), str):
            num = re.sub(r"[^\d.]", "", b["total"])
            if num:
                notes.append(f"format: budget.total '{b['total']}' הומר למספר")
                b["total"] = float(num) if "." in num else int(num)
        p["budget"] = _order(b, ["total", "by_category"])

    if p.get("status") == "feasible" or _is_alt:
        p.setdefault("documents", [])
        p.setdefault("tradeoffs", [])
    if isinstance(p.get("violated_constraints"), str):
        p["violated_constraints"] = [p["violated_constraints"]]
    if isinstance(p.get("relaxes"), str):
        p["relaxes"] = [p["relaxes"]]
    if isinstance(p.get("alternatives"), list):
        p["alternatives"] = [normalize_plan(a, scenario, notes, _is_alt=True) if isinstance(a, dict) else a
                             for a in p["alternatives"]]
    return _order(p, TOP_ORDER)


# ---------------------------------------------------------------- schema (no external deps)

def _check(node, schema, path, errs):
    if "enum" in schema and node not in schema["enum"]:
        errs.append(f"schema: {path or 'plan'}: הערך {node!r} לא מתוך {schema['enum']}")
        return
    typ = schema.get("type")
    py = {"object": dict, "array": list, "string": str, "number": (int, float)}.get(typ)
    if py and (not isinstance(node, py) or (typ == "number" and isinstance(node, bool))):
        errs.append(f"schema: {path or 'plan'}: צריך להיות {typ}")
        return
    if isinstance(node, dict):
        for req in schema.get("required", []):
            if req not in node:
                errs.append(f"schema: {path or 'plan'}: חסר השדה '{req}'")
        for k, sub in schema.get("properties", {}).items():
            if k in node:
                _check(node[k], sub, f"{path}.{k}" if path else k, errs)
    if isinstance(node, list) and "items" in schema:
        for i, x in enumerate(node):
            _check(x, schema["items"], f"{path}[{i}]", errs)


def schema_errors(plan: dict, schema: dict | None = None) -> list[str]:
    """Check the plan against trip_plan.schema.json (the subset of JSON Schema it uses)."""
    schema = schema or json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errs: list[str] = []
    _check(plan, schema, "", errs)
    if plan.get("status") == "infeasible":
        for k in ("violated_constraints", "question_for_human", "alternatives"):
            if not plan.get(k):
                errs.append(f"schema: חסר '{k}' (חובה כש-status הוא infeasible)")
    return errs


# ---------------------------------------------------------------- top level

def parse_reply(text: str, scenario: dict | None = None) -> tuple[dict, list[str], list[str]]:
    """Raw agent reply -> (plan, notes about format fixes, schema errors)."""
    notes: list[str] = []
    plan = normalize_plan(extract_json(text, notes), scenario, notes)
    return plan, notes, schema_errors(plan)


ORGANISER = ("מארגנת הטיול", "מארגן הטיול")


def load_scenario(ref: str) -> dict:
    """'s2' -> scenarios/s2.json, 's0' -> the example scenario, anything else is a path."""
    p = Path(ref)
    if not p.exists():
        p = (DATA_ROOT / "output-format" / "example_scenario.json" if ref == "s0"
             else DATA_ROOT / "scenarios" / f"{ref}.json")
    return json.loads(p.read_text(encoding="utf-8"))


def client_of(scn: dict) -> dict:
    """Who asked for the trip and takes the decisions: the one the user named, otherwise the traveler marked as organiser."""
    return scn.get("client") or next(({"id": t["id"], "name": t["name"]} for t in scn["travelers"]
                                      if t.get("notes") in ORGANISER), {"id": None, "name": "הלקוח"})


def with_client(scn: dict, who: str | None) -> dict:
    """A copy of the scenario with this client: a traveler (id or name), or any other name for someone who does not travel."""
    s = copy.deepcopy(scn)
    who = " ".join((who or "").split())
    if who:
        t = next((t for t in s["travelers"] if who.lower() in (t["id"], t["name"])), None)
        if not t and (len(who) > 40 or not re.fullmatch(r"[^\W\d_]+(?:[ '\"׳״.-]+[^\W\d_]+)*['׳.]?", who)):
            raise ValueError(f"not a name: {who}")
        s["client"] = {"id": t["id"], "name": t["name"]} if t else {"id": None, "name": who}
        for x in s["travelers"]:  # the scenario marks one traveler as organiser, which would contradict the user
            if x.get("notes") in ORGANISER and x is not t:
                x["notes"] = ""
    else:
        s["client"] = client_of(s)
    return s


def to_client(scn: dict) -> str:
    """'to <name>' in Hebrew. A name in Latin letters needs a hyphen."""
    name = client_of(scn)["name"]
    return ("ל-" if name[0].isascii() else "ל") + name


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # Hebrew on a Windows console
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("reply", help="file with the agent's raw reply (text or JSON)")
    ap.add_argument("--scenario", required=True, help="s1..s4, s0 (example) or a path")
    ap.add_argument("-o", "--out", help="write the normalized trip_plan JSON here")
    a = ap.parse_args(argv)
    scenario = load_scenario(a.scenario)
    try:
        plan, notes, errs = parse_reply(Path(a.reply).read_text(encoding="utf-8"), scenario)
    except ParseError as e:
        say(f"✗ {e}")
        return 2
    text = json.dumps(plan, ensure_ascii=False, indent=2)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")
        say(f"נשמר: {a.out}")
    else:
        say(text)
    for n in notes:
        say("  ~", n, file=sys.stderr)
    for e in errs:
        say("  ✗", e, file=sys.stderr)
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
