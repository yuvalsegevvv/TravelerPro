"""Stage 3: run the place_limits agent alone and check its answer against the data.

The prompt is the ```text block in stage3-agents/place_limits/agent.md, so there is one copy of it.
Code tools work out weekdays, hours and minutes (place_windows, proposal_facts) and leave out everything this agent
must not see (prices, steps, quiet, vegetarian_ok, traveler ids). The agent decides what is blocked and what to veto,
and merge() drops any block or veto that the data does not prove.
The check afterwards is for us: the agent never sees it.

    python place_limits.py                                     # the stage 3 test, saved under runs/stage3/
    python place_limits.py --input agent_inputs/place_limits_ath.json
    python place_limits.py --save                              # also write test_output.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import tempfile
from pathlib import Path

import claude_calls
from claude_calls import call_claude
from trip_parser import DATA_ROOT
from terminal import say

HERE = Path(__file__).resolve().parent
AGENT = HERE.parent / "stage3-agents" / "place_limits"
RUNS = HERE / "runs" / "stage3" / "place_limits"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def load(name: str):
    return json.loads((DATA_ROOT / "data" / f"{name}.json").read_text(encoding="utf-8"))


def mins(t: str) -> int:
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def hhmm(n: int) -> str:
    return f"{n // 60:02d}:{n % 60:02d}"


def guests(room: dict) -> int:
    return room["guests"] if "guests" in room else len(room["traveler_ids"])


def calendar(tf: dict) -> dict[str, str]:
    a, b = (dt.date.fromisoformat(tf[k]) for k in ("start_date", "end_date"))
    days = [a + dt.timedelta(n) for n in range((b - a).days + 1)]
    return {d.isoformat(): WEEKDAYS[d.weekday()] for d in days}


def prompt_text() -> str:
    m = re.search(r"```text\n(.*?)\n```", (AGENT / "agent.md").read_text(encoding="utf-8"), re.S)
    if not m:
        raise SystemExit("agent.md has no ```text prompt block")
    return m.group(1)


def place_windows(inp: dict) -> list[dict]:
    """The agent's tool: opening hours per place and date, already cut to the group's timeframe. Facts only, no verdicts."""
    out, tf = [], inp["timeframe"]
    for a in load("activities"):
        if a["city"] != inp["destination"]:
            continue
        row = {"activity_id": a["id"], "name": a["name"], "duration_min": a["duration_min"], "notes": a["notes"],
               "fixed_start": fixed_start(a), "dates": []}
        if row["fixed_start"]:
            row["fixed_end"] = hhmm(mins(row["fixed_start"]) + a["duration_min"])
        for date, wd in calendar(tf).items():
            if wd not in a["days"]:
                row["dates"].append({"date": date, "weekday": wd, "closed_all_day": True})
                continue
            o, c = hours(a, wd)
            lo, hi = cut(o, c, date, tf)
            row["dates"].append({"date": date, "weekday": wd, "open": o, "close": c,
                                 "window": [hhmm(lo), hhmm(hi)] if hi > lo else None, "window_min": max(hi - lo, 0)})
        out.append(row)
    return out


def proposal_facts(inp: dict) -> list[dict]:
    """The agent's second tool: the data that belongs to each proposed item, side by side. Traveler ids are dropped."""
    acts, hotels = {a["id"]: a for a in load("activities")}, {h["id"]: h for h in load("hotels")}
    cal, tf, cap, out = calendar(inp["timeframe"]), inp["timeframe"], load("rules")["room_types"], []
    for d in inp.get("proposed_days") or []:
        for i in d["items"]:
            a, wd = acts.get(i["activity_id"]), cal.get(d["date"])
            f = {"item_id": i["activity_id"], "date": d["date"], "start": i["start"], "end": i["end"],
                 "planned_min": mins(i["end"]) - mins(i["start"]), "found_in_activities": bool(a)}
            if a:
                f.update(city=a["city"], duration_min=a["duration_min"], fixed_start=fixed_start(a), weekday=wd)
                f["closed_all_day"] = wd not in a["days"]
                f["open"], f["close"] = (None, None) if f["closed_all_day"] else hours(a, wd)
            # explicit nulls: without them the model borrowed limits from neighbouring rows
            f["available_from"] = tf["available_from"] if d["date"] == tf["start_date"] else None
            f["available_until"] = tf["available_until"] if d["date"] == tf["end_date"] else None
            out.append(f)
    for lo in inp.get("proposed_lodging") or []:
        h = hotels.get(lo["hotel_id"])
        out.append({"item_id": lo["hotel_id"], "date": None, "found_in_hotels": bool(h), "city": h and h["city"],
                    "rooms": [{"room_type": r["room_type"], "guests": guests(r), "capacity": cap.get(r["room_type"])}
                              for r in lo["rooms"]]})
    return [{"n": n, **f} for n, f in enumerate(out, 1)]


def build_message(inp: dict) -> str:
    """What the agent sees: the request and the tool results. No prices, steps, quiet, diet or traveler ids."""
    req = {k: inp[k] for k in ("destination", "travelers_count")}  # the timeframe is already applied in the tools
    cap = load("rules")["room_types"]
    hotels = [{"hotel_id": h["id"], "room_types": {t: cap[t] for t in h["room_price_per_night"]}}
              for h in load("hotels") if h["city"] == inp["destination"]]
    parts = [("Request", req), ("place_windows", place_windows(inp)), ("hotels", hotels),
             ("proposal_facts", proposal_facts(inp))]
    return "\n\n".join(f"## {t}\n\n{json.dumps(v, ensure_ascii=False)}" for t, v in parts)


def merge(inp: dict, reply: dict) -> dict:
    """Agent verdicts + tool facts = the output other agents consume.

    The default is "allowed": a block or veto counts only if the data proves it. Unproven ones are dropped and kept in
    "rejected", so nothing disappears silently. A problem the agent did not report is never added here.
    """
    rejected, blocked = [], {}
    windows = place_windows(inp)
    provable = {(a["id"], date) for a in load("activities") if a["city"] == inp["destination"]
                for date, wd in calendar(inp["timeframe"]).items() if window(a, date, wd, inp["timeframe"]) is None}
    for b in reply["blocked"]:
        key = (b["activity_id"], b["date"])
        if key in provable:
            blocked[key] = b.get("reason")
        else:
            rejected.append({"kind": "block", "item_id": key[0], "date": key[1], "reason": b.get("reason")})
    out = {"agent": "place_limits", "destination": inp["destination"], "activities": []}
    for row in windows:
        dates = []
        for d in row["dates"]:
            key = (row["activity_id"], d["date"])
            no, w = key in blocked, d.get("window") or [None, None]
            dates.append({"date": d["date"], "allowed": not no, "from": None if no else w[0], "to": None if no else w[1],
                          "reason": blocked.get(key)})
        out["activities"].append({"activity_id": row["activity_id"], "min_duration_min": row["duration_min"],
                                  "fixed_start": row["fixed_start"], "dates": dates})
    out["hotels"] = reply["hotels"]

    facts, proven = proposal_facts(inp), proven_problems(inp)
    verdicts = {c["n"]: c["ok"] for c in reply["checked_items"]}
    if sorted(verdicts) != [f["n"] for f in facts]:
        raise ValueError(f"checked_items covers rows {sorted(verdicts)}, expected 1..{len(facts)}")
    vetoes, seen = [], set()
    for v in reply["vetoes"]:
        n, problem = v["n"], v["problem"]
        if n not in verdicts:
            raise ValueError(f"veto for row {n}, which does not exist")
        if (n, problem) in seen:
            continue
        seen.add((n, problem))
        where = {"item_id": facts[n - 1]["item_id"], "date": facts[n - 1]["date"], "problem": problem}
        if problem in proven[n - 1]:
            vetoes.append({**where, **{k: v.get(k) for k in ("field", "value", "allowed_instead")}})
        else:
            rejected.append({"kind": "veto", **where, "value": v.get("value")})
    vetoed_rows = {n for n, problem in seen if problem in proven[n - 1]}
    for n, ok in verdicts.items():
        if not ok and n not in {m for m, _ in seen}:  # "not ok" without saying why is not a veto
            rejected.append({"kind": "not_ok_without_veto", "item_id": facts[n - 1]["item_id"], "date": facts[n - 1]["date"]})
    out["checked_items"] = [{"item_id": f["item_id"], "date": f["date"], "ok": f["n"] not in vetoed_rows} for f in facts]
    out["vetoes"], out["rejected"] = vetoes, rejected
    return out


# ---------------------------------------------------------------- expected answer, from the data

def fixed_start(a: dict):
    m = re.search(r"יציאה אחת ביום, (\d\d:\d\d)", a["notes"])
    return m.group(1) if m else None


def hours(a: dict, wd: str):
    return a["hours_override"].get(wd) or [a["open"], a["close"]]


def cut(o: str, c: str, date: str, tf: dict) -> tuple[int, int]:
    """Opening hours in minutes, cut to when the group is there on the first and last day."""
    lo, hi = mins(o), mins(c)
    if date == tf["start_date"]:
        lo = max(lo, mins(tf["available_from"]))
    if date == tf["end_date"]:
        hi = min(hi, mins(tf["available_until"]))
    return lo, hi


def window(a: dict, date: str, wd: str, tf: dict):
    """Allowed (from, to) for this place on this date, or None."""
    if wd not in a["days"]:
        return None
    o, c = cut(*hours(a, wd), date, tf)
    fs = fixed_start(a)
    if c - o < a["duration_min"] or (fs and not (o <= mins(fs) and mins(fs) + a["duration_min"] <= c)):
        return None
    return hhmm(o), hhmm(c)


def activity_problems(a: dict | None, item: dict, date: str, wd: str | None, inp: dict) -> list[str]:
    if not a:
        return ["unknown_id"]
    if a["city"] != inp["destination"]:
        return ["wrong_destination"]
    tf, out = inp["timeframe"], []
    s, e = mins(item["start"]), mins(item["end"])
    if (wd is None or (date == tf["start_date"] and s < mins(tf["available_from"]))
            or (date == tf["end_date"] and e > mins(tf["available_until"]))):
        out.append("outside_timeframe")
    if wd and wd not in a["days"]:
        out.append("closed_day")
    elif wd and (s < mins(hours(a, wd)[0]) or e > mins(hours(a, wd)[1])):
        out.append("outside_hours")
    if e - s < a["duration_min"]:
        out.append("too_short")
    if fixed_start(a) and item["start"] != fixed_start(a):
        out.append("wrong_fixed_start")
    return out


def proven_problems(inp: dict) -> list[list[str]]:
    """For each row of proposal_facts, in the same order: the problems the data proves."""
    acts = {a["id"]: a for a in load("activities")}
    hotels = {h["id"]: h for h in load("hotels")}
    cap, cal = load("rules")["room_types"], calendar(inp["timeframe"])
    out = [activity_problems(acts.get(i["activity_id"]), i, d["date"], cal.get(d["date"]), inp)
           for d in inp.get("proposed_days") or [] for i in d["items"]]
    for lo in inp.get("proposed_lodging") or []:
        h = hotels.get(lo["hotel_id"])
        if not h or h["city"] != inp["destination"]:
            out.append(["wrong_destination" if h else "unknown_id"])
        else:
            out.append(["room_capacity"] if any(guests(r) > cap[r["room_type"]] for r in lo["rooms"]) else [])
    return out


def expected_vetoes(inp: dict) -> set:
    return {(f["item_id"], f["date"], p) for f, ps in zip(proposal_facts(inp), proven_problems(inp)) for p in ps}


def check(inp: dict, ans: dict) -> tuple[list[str], int]:
    """(mistakes, number of facts checked)."""
    bad, n = [], 0
    cal, tf, dest = calendar(inp["timeframe"]), inp["timeframe"], inp["destination"]
    got = {a.get("activity_id"): a for a in ans.get("activities", [])}
    here = {a["id"]: a for a in load("activities") if a["city"] == dest}
    for x in got:
        if x not in here:
            n += 1
            bad.append(f"activity {x}: not in {dest}")
    for aid, a in here.items():
        g = got.get(aid, {})
        for field, want in (("min_duration_min", a["duration_min"]), ("fixed_start", fixed_start(a))):
            n += 1
            if g.get(field) != want:
                bad.append(f"{aid}: {field} {g.get(field)}, data says {want}")
        dates = {d.get("date"): d for d in g.get("dates", [])}
        for date, wd in cal.items():
            n += 1
            d, w = dates.get(date), window(a, date, wd, tf)
            said = (d.get("from"), d.get("to")) if d and d.get("allowed") else None
            if d is None:
                bad.append(f"{aid} {date}: missing")
            elif said != w:
                bad.append(f"{aid} {date} ({wd}): agent {said or 'blocked'}, data {w or 'blocked'}")
            elif w is None and not d.get("reason"):
                bad.append(f"{aid} {date}: blocked without a reason")
    cap = load("rules")["room_types"]
    hotels = {h.get("hotel_id"): h for h in ans.get("hotels", [])}
    for h in load("hotels"):
        if h["city"] != dest:
            continue
        n += 1
        types = {t: cap[t] for t in h["room_price_per_night"]}
        want = {"room_types": types, "min_rooms": -(-inp["travelers_count"] // max(types.values()))}
        g = {k: hotels.get(h["id"], {}).get(k) for k in want}
        if g != want:
            bad.append(f"{h['id']}: {g}, data says {want}")
    want = expected_vetoes(inp)
    said = {(v.get("item_id"), v.get("date"), v.get("problem"))
            for v in ans.get("vetoes", [])}
    n += len(want | said)
    vetoed = {v[:2] for v in want}
    items = [(i["activity_id"], d["date"]) for d in inp.get("proposed_days") or [] for i in d["items"]]
    items += [(lo["hotel_id"], None) for lo in inp.get("proposed_lodging") or []]
    verdicts = {(c.get("item_id"), c.get("date")): c.get("ok")
                for c in ans.get("checked_items", [])}
    for key in items:
        n += 1
        if verdicts.get(key) is not (key not in vetoed):
            bad.append(f"checked_items {key}: agent {verdicts.get(key)}, data {key not in vetoed}")
    bad += [f"missed veto: {v}" for v in sorted(want - said, key=str)]
    bad += [f"wrong veto: {v}" for v in sorted(said - want, key=str)]
    return bad, n


def parse(raw: str) -> dict:
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b < a:
        raise ValueError("no JSON object in the reply")
    return json.loads(raw[a:b + 1])


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", type=Path, default=AGENT / "test_input.json")
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--effort", default="low")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--save", action="store_true", help="write the output to test_output.json")
    claude_calls.add_option(ap)
    a = ap.parse_args(argv)
    claude_calls.choose(a.via)
    inp = json.loads(a.input.read_text(encoding="utf-8"))
    system, user = prompt_text(), build_message(inp)
    name = "test" if a.input.resolve() == (AGENT / "test_input.json").resolve() else a.input.stem
    n = 1
    while True:  # mkdir is the lock, so runs can go in parallel
        folder = RUNS / f"{name}-{n}"
        try:
            folder.mkdir(parents=True)
            break
        except FileExistsError:
            n += 1
    (folder / "input.txt").write_text(
        f"===== SYSTEM PROMPT =====\n{system}\n\n===== USER MESSAGE =====\n{user}\n", encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        sp = Path(tmp) / "system.md"
        sp.write_text(system, encoding="utf-8")
        out = call_claude(sp, user, a.model, a.effort, a.timeout)
    raw = out.get("result") or ""
    (folder / "raw.txt").write_text(raw, encoding="utf-8")
    meta = {k: out.get(k) for k in ("is_error", "duration_ms", "num_turns", "total_cost_usd", "usage")}
    meta.update(model_requested=a.model, effort=a.effort)
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    ans = None
    try:
        ans = merge(inp, parse(raw))
        bad, total = check(inp, ans)
    except (ValueError, KeyError, AttributeError, TypeError) as ex:
        bad, total = [f"unreadable reply: {ex}"], 1
    text = "\n".join([f"{total - len(bad)}/{total} checks match the data"] + [f"✗ {b}" for b in bad])
    (folder / "checks.txt").write_text(text + "\n", encoding="utf-8")
    if ans and ans["rejected"]:
        text += "".join(f"\n~ unproven, dropped: {json.dumps(r, ensure_ascii=False)}" for r in ans["rejected"])
        (folder / "checks.txt").write_text(text + "\n", encoding="utf-8")
    say(f"{folder.name}: {text}\n  {(meta['duration_ms'] or 0) / 1000:.0f}s, ${meta['total_cost_usd'] or 0:.3f}")
    if ans is not None:
        out_text = json.dumps(ans, ensure_ascii=False, indent=2) + "\n"
        (folder / "output.json").write_text(out_text, encoding="utf-8")
        if a.save:
            (AGENT / "test_output.json").write_text(out_text, encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
