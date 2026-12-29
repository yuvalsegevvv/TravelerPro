"""The team's tools: facts from the data, and proofs that a veto is real. No model calls here.

Agents get these facts instead of doing arithmetic, and each builder leaves out what that agent must not see.
This code does not use the official validate.py, so the validator stays an independent check of the result.
"""
from __future__ import annotations

import calendar as cal_mod
import datetime as dt
import itertools
import math
import re
import statistics

import place_limits as P
from place_limits import load, mins, hhmm

QUIET, NATURE, NIGHTLIFE = "שקט", "טבע", "חיי לילה"


# ---------------------------------------------------------------- scenario helpers

def ids(scn: dict) -> list[str]:
    return [t["id"] for t in scn["travelers"]]


def caps(scn: dict) -> dict[str, int]:
    return {t["id"]: t["personal_budget_ils"] for t in scn["travelers"] if t["personal_budget_ils"] is not None}


def dates_of(scn: dict) -> list[str]:
    a, b = (dt.date.fromisoformat(scn["trip"][k]) for k in ("start_date", "end_date"))
    return [(a + dt.timedelta(n)).isoformat() for n in range((b - a).days + 1)]


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return dt.date(y, m, min(d.day, cal_mod.monthrange(y, m)[1]))


# ---------------------------------------------------------------- vacation_timeframe

def destination_facts(scn: dict) -> list[dict]:
    rules, transport, hotels = load("rules"), load("transport"), load("hotels")
    days, n = dates_of(scn), len(scn["travelers"])
    nights = len(days) - 1
    end = dt.date.fromisoformat(days[-1])
    weekday = P.calendar(scn["trip"])
    out = []
    for code in scn["destinations_allowed"]:
        d = rules["destinations"][code]
        until = None
        if d["passport"]:
            until = add_months(end, d["passport"].get("min_validity_months_after_departure", 0)).isoformat()
        fees = sum(rules["documents"][x]["fee_pp_ils"] for x in d["documents"])
        local = d["local_transport_pp_per_day"] * len(days)
        price = {k: min(h["room_price_per_night"][k] for h in hotels if h["city"] == code) for k in ("single", "double")}
        beds = min(price["double"] * k + price["single"] * max(n - 2 * k, 0) for k in range(math.ceil(n / 2) + 1))
        bed_pp = min(price["double"] / 2, price["single"])
        legs = {k: [t for t in transport if t["city"] == code and t["direction"] == k and weekday[day] in t["days"]]
                for k, day in (("outbound", days[0]), ("return", days[-1]))}
        pairs = []
        for o in legs["outbound"]:
            for r in legs["return"]:
                buf = rules["timing"]["flight_checkin_buffer_min" if r["mode"] == "flight" else "bus_buffer_min"]
                pp = o["price_pp"] + r["price_pp"] + fees + local
                pairs.append({"outbound": o["id"], "return": r["id"],
                              "available_from": hhmm(mins(o["arrive"]) + d["transfer_min"]),
                              "available_until": hhmm(mins(r["depart"]) - buf - d["transfer_min"]),
                              "travel_per_person_ils": pp, "min_total_ils": pp * n + beds * nights,
                              "min_per_person_ils": round(pp + bed_pp * nights)})
        out.append({"code": code, "name": d["name"], "abroad": d["abroad"], "passport_must_be_valid_until": until,
                    "documents": d["documents"], "pairs": pairs})
    return out


def destination_problems(scn: dict, f: dict) -> list[str]:
    out = []
    if scn["abroad_only"] and not f["abroad"]:
        out.append("abroad_only")
    if f["passport_must_be_valid_until"] and passport_blocked(scn, f):
        out.append("passport")
    if min((p["min_total_ils"] for p in f["pairs"]), default=math.inf) > scn["group_budget_ils"]:
        out.append("budget")
    if caps(scn) and min((p["min_per_person_ils"] for p in f["pairs"]), default=math.inf) > min(caps(scn).values()):
        out.append("personal_cap")
    return out


def passport_blocked(scn: dict, f: dict) -> list[str]:
    need = f["passport_must_be_valid_until"]
    return [t["id"] for t in scn["travelers"] if need and t["passport_expires"] < need]


# ---------------------------------------------------------------- people_limits: fit

def fit_problems(item: dict, t: dict, scn: dict) -> dict[str, str]:
    """{problem: kind} that the data proves for one traveler and one place."""
    out = {}
    if [t["id"], item["id"]] in scn.get("relaxed", []):  # the client approved exactly this traveler and item
        return out
    if t["max_steps"] is not None and item["steps"] > t["max_steps"]:
        out["steps"] = "hard"
    if t["dietary"] == "vegetarian" and item.get("category") == "food" and not item["vegetarian_ok"]:
        out["diet"] = "hard"
    if QUIET in t["wishes"] and item.get("category") == "nightlife":
        out["quiet"] = "wish"
    return out


def places() -> dict[str, dict]:
    return {x["id"]: x for x in load("activities") + load("hotels")}


def fit_message(scn: dict, item_ids: list[str], rows: list[dict]) -> dict:
    """No prices, budgets or opening hours."""
    world = places()
    show = lambda i: {k: world[i].get(k) for k in ("steps", "category", "vegetarian_ok")} if i in world else {}
    return {"travelers": [{"traveler_id": t["id"], "max_steps": t["max_steps"], "dietary": t["dietary"],
                           "wants_quiet": QUIET in t["wishes"]} for t in scn["travelers"]],
            "items": [{"item_id": i, "name": world[i]["name"], **show(i)} for i in item_ids],
            "proposal": [{**r, **show(r["item_id"])} for r in rows]}


def fit_rows(plan: dict) -> list[dict]:
    rows = [{"item_id": i["activity_id"], "date": d["date"], "start": i["start"], "end": i["end"],
             "traveler_ids": i["traveler_ids"]} for d in plan["days"] for i in d["items"]]
    rows += [{"item_id": lo["hotel_id"], "date": None, "start": None, "end": None,
              "traveler_ids": [t for r in lo["rooms"] for t in r["traveler_ids"]]} for lo in plan["lodging"]]
    return [{"n": n, **r} for n, r in enumerate(rows, 1)]


def fit_proven(scn: dict, rows: list[dict]) -> dict[tuple, str]:
    """{(n, traveler, problem): kind} for a finished plan."""
    world, who, out = places(), {t["id"]: t for t in scn["travelers"]}, {}
    for r in rows:
        for t in r["traveler_ids"]:
            if r["item_id"] in world:
                out.update({(r["n"], t, p): kind for p, kind in fit_problems(world[r["item_id"]], who[t], scn).items()})
            for q in rows:
                if r["date"] and q["date"] == r["date"] and t in q["traveler_ids"] and q["n"] != r["n"] \
                        and mins(q["start"]) < mins(r["end"]) and mins(r["start"]) < mins(q["end"]) \
                        and (mins(q["start"]), q["n"]) < (mins(r["start"]), r["n"]):
                    out[(r["n"], t, "overlap")] = "hard"
    return out


# ---------------------------------------------------------------- people_limits: budget

def plan_cost(scn: dict, plan: dict) -> dict:
    rules, world = load("rules"), places()
    transport = {t["id"]: t for t in load("transport")}
    nights, who = len(dates_of(scn)) - 1, plan["traveler_ids"]
    each = {t: 0.0 for t in who}
    cat = dict.fromkeys(("transport", "lodging", "activities", "documents", "local_transport"), 0)

    def add(kind, t, amount):
        each[t] += amount
        cat[kind] += amount
    for x in plan["transport"]:
        for t in x["traveler_ids"]:
            add("transport", t, transport[x["transport_id"]]["price_pp"])
    for x in plan["documents"]:
        for t in x["traveler_ids"]:
            add("documents", t, rules["documents"][x["doc_id"]]["fee_pp_ils"])
    for t in who:
        add("local_transport", t, rules["destinations"][plan["destination"]]["local_transport_pp_per_day"] * (nights + 1))
    for lo in plan["lodging"]:
        for r in lo["rooms"]:
            for t in r["traveler_ids"]:
                add("lodging", t, world[lo["hotel_id"]]["room_price_per_night"][r["room_type"]] * nights / len(r["traveler_ids"]))
    for d in plan["days"]:
        for i in d["items"]:
            for t in i["traveler_ids"]:
                add("activities", t, world.get(i["activity_id"], {}).get("price_pp", 0))
    return {"total_ils": round(sum(cat.values())), "by_category": {k: round(v) for k, v in cat.items()},
            "per_traveler": {t: round(v) for t, v in each.items()}}


def budget_message(scn: dict, plan: dict) -> dict:
    c = plan_cost(scn, plan)
    return {"total_ils": c["total_ils"], "group_budget_ils": scn["group_budget_ils"],
            "travelers": [{"traveler_id": t, "cost_ils": v, "cap_ils": caps(scn).get(t)} for t, v in c["per_traveler"].items()]}


def budget_proven(m: dict) -> dict[tuple, int]:
    out = {}
    if m["total_ils"] > m["group_budget_ils"]:
        out[("group_budget", "group")] = m["total_ils"] - m["group_budget_ils"]
    for t in m["travelers"]:
        if t["cap_ils"] is not None and t["cost_ils"] > t["cap_ils"]:
            out[("personal_cap", t["traveler_id"])] = t["cost_ils"] - t["cap_ils"]
    return out


# ---------------------------------------------------------------- planner

def planner_message(scn: dict, frame: dict, place: dict, blocks: list[dict]) -> dict:
    """The filtered list only: what place_limits allows, and who people_limits did not block."""
    world, everyone = places(), ids(scn)

    def people(item_id):
        no = {b["traveler_id"]: b["reason"] for b in blocks if b["item_id"] == item_id}
        return {"who_can": [t for t in everyone if t not in no], "cannot": no}
    acts = []
    for a in place["activities"]:
        w, x = {d["date"]: [d["from"], d["to"]] for d in a["dates"] if d["allowed"]}, world[a["activity_id"]]
        if w:
            acts.append({"activity_id": x["id"], "name": x["name"], "category": x["category"], "price_ils": x["price_pp"],
                         "duration_min": x["duration_min"], "fixed_start": a["fixed_start"], "windows": w, **people(x["id"])})
    nights = len(dates_of(scn)) - 1
    hotels = [{"hotel_id": h["hotel_id"], "name": world[h["hotel_id"]]["name"], "quiet": world[h["hotel_id"]]["quiet"], "stars": world[h["hotel_id"]]["stars"],
               "room_cost_all_nights_ils": {k: v * nights for k, v in world[h["hotel_id"]]["room_price_per_night"].items()},
               **people(h["hotel_id"])}
              for h in place["hotels"]]
    days = dates_of(scn)
    open_to_all = lambda d: all(any(d in a["windows"] and t in a["who_can"] for a in acts) for t in everyone)
    # the first and last day count as full when the group has at least 6 useful hours there (08:00 to 20:00)
    hours = {days[0]: mins("20:00") - mins(frame["timeframe"]["available_from"]),
             days[-1]: mins(frame["timeframe"]["available_until"]) - mins("08:00")}
    full = [d for d in days if d not in hours or (hours[d] >= 6 * 60 and open_to_all(d))]
    msg = {"dates": days, "full_days": full, "timeframe": frame["timeframe"],
           "group_money_left_ils": frame["money_left"]["group"],
           "travelers": [{"traveler_id": t["id"], "name": t["name"], "wishes": t["wishes"],
                           "money_left_ils": frame["money_left"]["personal"].get(t["id"])} for t in scn["travelers"]],
            "hotels": hotels, "activities": acts}
    return {**msg, "room_options": room_options(msg)}


def room_options(msg: dict) -> list[dict]:
    """Up to 3 complete room arrangements with the arithmetic done: what is left for activities, and the most one person can spend.

    The planner chooses between them or makes its own. For each spending level: a quiet hotel for whoever asked, then stars.
    """
    people = {t["traveler_id"]: t for t in msg["travelers"]}

    def groups(left):
        if not left:
            yield []
            return
        first, rest = left[0], left[1:]
        for g in groups(rest):
            yield [[first]] + g
        for k, other in enumerate(rest):
            for g in groups(rest[:k] + rest[k + 1:]):
                yield [[first, other]] + g

    def arrangements(gs):
        choices = [[(h, g) for h in msg["hotels"] if set(g) <= set(h["who_can"])] for g in gs]
        return itertools.product(*choices)
    size = lambda g: "double" if len(g) == 2 else "single"
    ranked = []
    for gs in groups(list(people)):
        for rooms in arrangements(gs):
            share = {t: h["room_cost_all_nights_ils"][size(g)] / len(g) for h, g in rooms for t in g}
            used = max([share[t] / max(1, p["money_left_ils"]) for t, p in people.items() if p["money_left_ils"] is not None], default=0)
            if used > 1:
                continue
            quiet = sum(h["quiet"] for h, g in rooms for t in g if QUIET in people[t]["wishes"])
            ranked.append((sum(share.values()), quiet, sum(h["stars"] for h, g in rooms for t in g), rooms, share, used))
    out, money = [], msg["group_money_left_ils"]
    # a comfortable option must leave enough for a typical meal and a typical activity per person on every full day
    price = lambda food: statistics.median([a["price_ils"] for a in msg["activities"] if (a["category"] == "food") == food] or [0])
    need = (price(True) + price(False)) * len(people) * len(msg["full_days"])
    for limit in (money - need, money - 1.3 * need, None):
        # the cheapest option is always offered; a comfortable one must also leave a capped traveler 30% for activities
        fits = [r for r in ranked if limit is None or (r[0] <= limit and r[5] <= 0.7)]
        if not fits:
            continue
        cost, _, _, rooms, share, _ = min(fits, key=lambda r: (r[0], -r[1], -r[2]) if limit is None else (-r[1], -r[2], r[0]))
        left = money - cost
        option = {"rooms": [{"hotel_id": h["hotel_id"], "room_type": size(g), "traveler_ids": g} for h, g in rooms],
                  "rooms_cost_ils": round(cost), "left_for_activities_ils": round(left),
                  "max_per_person_whole_trip_ils": int(0.95 * left / len(people)),
                  "max_for_capped_travelers_ils": {t: int(min(0.95 * left / len(people), p["money_left_ils"] - share[t]))
                                                   for t, p in people.items() if p["money_left_ils"] is not None}}
        if option not in out:
            out.append(option)
    return out


def planner_view(msg: dict) -> dict:
    """What the model reads: the same facts, sorted by date and part of the day instead of windows it would have to compare."""
    part = lambda a, w: "meals" if a["category"] == "food" else "evening" if mins(w[0]) >= 17 * 60 else "daytime"
    by_date = {d: {"daytime": [], "meals": [], "evening": []} for d in msg["dates"]}
    for a in msg["activities"]:
        for d, w in a["windows"].items():
            by_date[d][part(a, w)].append(a["activity_id"])
    slim = [{k: v for k, v in a.items() if k not in ("windows", "fixed_start", "cannot")}
            | {"cannot": {t: str(why)[:60] for t, why in a["cannot"].items()}} for a in msg["activities"]]
    return {k: v for k, v in msg.items() if k not in ("activities", "timeframe", "dates")} | {"activities": slim, "open_by_date": by_date}


def full_ids(msg: dict, draft: dict) -> None:
    """A-01 -> A-ETH-01, when exactly one approved item can be meant. A slip of format, not of choice."""
    known = [a["activity_id"] for a in msg["activities"]] + [h["hotel_id"] for h in msg["hotels"]]

    def fix(x):
        if x in known or not isinstance(x, str) or "-" not in x:
            return x
        same = [k for k in known if k[0] == x[0] and k.split("-")[-1].lstrip("0") == x.split("-")[-1].lstrip("0")]
        return same[0] if len(same) == 1 and len(x.split("-")) == 2 else x
    for d in draft["days"]:
        for i in d["items"]:
            i["activity_id"] = fix(i["activity_id"])
    for r in draft["rooms"]:
        r["hotel_id"] = fix(r["hotel_id"])


def set_times(msg: dict, days: list[dict]) -> None:
    """Give every item its hours: inside its window, full length, 30 minutes between two activities of one traveler."""
    acts = {a["activity_id"]: a for a in msg["activities"]}
    for day in days:
        jobs = []
        for i in day["items"]:
            a = acts.get(i["activity_id"])
            if not a or day["date"] not in a["windows"]:  # not allowed at all: the checkers will veto it
                i.update(start="10:00", end="12:00")
                continue
            lo, hi = (mins(x) for x in a["windows"][day["date"]])
            length = a["duration_min"]
            starts = [mins(a["fixed_start"])] if a["fixed_start"] else sorted({lo, *range(-(-lo // 30) * 30, hi - length + 1, 30)})
            starts = [s for s in starts if lo <= s and s + length <= hi]
            # meals at normal hours, everything else as early as possible, but not before 09:00 if there is a choice
            meal = lambda s: min(abs(s - 750), abs(s - 1140) + 45)
            starts.sort(key=meal if a["category"] == "food" else lambda s: s if s >= 540 else 1080 - s)
            jobs.append((i, starts, length))
        jobs.sort(key=lambda j: (len(j[1]), -j[2]))
        placed, steps = [], [0]

        def fit(k):
            steps[0] += 1
            if k == len(jobs):
                return True
            item, starts, length = jobs[k]
            for s in starts:
                if steps[0] > 20000:
                    return False
                if all(s >= e + 30 or b >= s + length + 30 or not set(item["traveler_ids"]) & who for b, e, who in placed):
                    placed.append((s, s + length, set(item["traveler_ids"])))
                    if fit(k + 1):
                        return True
                    placed.pop()
            return False
        if not fit(0):
            busy = {}
            for item, _, length in jobs:
                for t in item["traveler_ids"]:
                    busy.setdefault(t, []).append(item["activity_id"])
            raise ValueError(f"{day['date']}: these activities do not fit into one day without overlapping: "
                             f"{ {t: a for t, a in busy.items() if len(a) > 1} }. Remove one of them for these travelers")
        for (item, _, _), (s, e, _) in zip(jobs, placed):
            item.update(start=hhmm(s), end=hhmm(e))


def nothing_allowed(msg: dict) -> set[tuple[str, str]]:
    """(date, traveler) pairs with no approved activity at all on a full day."""
    return {(d, t["traveler_id"]) for d in msg["full_days"] for t in msg["travelers"]
            if not any(d in a["windows"] and t["traveler_id"] in a["who_can"] for a in msg["activities"])}


def build_plan(scn: dict, frame: dict, p: dict) -> dict:
    who, days = ids(scn), dates_of(scn)
    hotels: dict[str, list] = {}
    for r in p["rooms"]:
        hotels.setdefault(r["hotel_id"], []).append({"room_type": r["room_type"], "traveler_ids": r["traveler_ids"]})
    by_date = {d["date"]: d["items"] for d in p["days"]}
    plan = {"destination": frame["destination"], "traveler_ids": who,
            "transport": [{"transport_id": frame["transport"]["outbound"], "date": days[0], "traveler_ids": who},
                          {"transport_id": frame["transport"]["return"], "date": days[-1], "traveler_ids": who}],
            "lodging": [{"hotel_id": h, "check_in": days[0], "check_out": days[-1], "rooms": r} for h, r in hotels.items()],
            "days": [{"date": d, "items": sorted(by_date.get(d, []), key=lambda i: i["start"])} for d in days],
            "documents": [{"doc_id": x, "traveler_ids": who} for x in frame["documents"]],
            "tradeoffs": p["tradeoffs"]}
    c = plan_cost(scn, plan)
    plan["budget"] = {"total": c["total_ils"], "by_category": c["by_category"]}
    return plan


def hebrew(*texts: str, allow: str = "") -> None:
    """Text for the client is in Hebrew, except a name (`allow`). IDs are upper case, so lower case words are leftovers of another language."""
    for x in texts:
        if words := re.findall(r"[A-Za-z_]*[a-z]{2,}[A-Za-z_]*", x.replace(allow, "") if allow else x):
            raise ValueError(f"write in Hebrew only, without {words}: {x[:120]}")
        if "צעדים" in x:
            raise ValueError(f"steps are stairs: write מדרגות, not צעדים: {x[:120]}")


def planner_shape(scn: dict, p: dict) -> None:
    """Refuse a reply other code cannot read. Bad choices are not refused here: that is the checkers' job."""
    who, days = set(ids(scn)), dates_of(scn)
    hotels = {h["id"]: h for h in load("hotels")}
    slept = [t for r in p["rooms"] for t in r["traveler_ids"]]
    if sorted(slept) != sorted(who):
        raise ValueError(f"every traveler must be in exactly one room; rooms have {sorted(slept)}")
    for r in p["rooms"]:
        if r["hotel_id"] not in hotels or r["room_type"] not in ("single", "double"):
            raise ValueError(f"unknown hotel or room type: {r}")
    for d in p["days"]:
        if d["date"] not in days:
            raise ValueError(f"date {d['date']} is not in the trip")
        for i in d["items"]:
            if not i["traveler_ids"] or not set(i["traveler_ids"]) <= who:
                raise ValueError(f"{i['activity_id']}: traveler_ids {i['traveler_ids']}")
            if mins(i["end"]) <= mins(i["start"]) or not isinstance(i["activity_id"], str):
                raise ValueError(f"{i['activity_id']}: {i['start']}-{i['end']}")
    for t in p["tradeoffs"]:
        if not all(isinstance(t.get(k), str) and t[k] for k in ("issue", "decision", "reason")):
            raise ValueError(f"tradeoff without issue, decision or reason: {t}")
        hebrew(t["issue"], t["decision"], t["reason"])
        if re.search(r"₪|ש\"ח|\d\d:\d\d", " ".join((t["issue"], t["decision"], t["reason"]))):
            raise ValueError(f"no amounts of money and no hours in tradeoffs: {t['traveler_id']}")
    for c in p["cannot_fill"]:
        c["date"], c["traveler_id"]


# ---------------------------------------------------------------- travel_agent

def wish_facts(scn: dict, plan: dict) -> list[dict]:
    world, out = places(), []
    hotel = {t: lo["hotel_id"] for lo in plan["lodging"] for r in lo["rooms"] for t in r["traveler_ids"]}
    for t in scn["travelers"]:
        if t["id"] not in hotel:
            continue
        joins = {c: [i["activity_id"] for d in plan["days"] for i in d["items"]
                     if t["id"] in i["traveler_ids"] and world.get(i["activity_id"], {}).get("category") == c]
                 for c in ("nature", "nightlife")}
        for w in t["wishes"]:
            if w == QUIET:
                ok = world[hotel[t["id"]]]["quiet"] and not joins["nightlife"]
                ev = {"hotel": hotel[t["id"]], "hotel_quiet": world[hotel[t["id"]]]["quiet"], "nightlife": joins["nightlife"]}
            else:
                kind = {NATURE: "nature", NIGHTLIFE: "nightlife"}[w]
                ok, ev = bool(joins[kind]), {kind: joins[kind]}
            out.append({"traveler_id": t["id"], "wish": w, "fulfilled": ok, "evidence": ev})
    return out


def place_input(scn: dict, frame: dict, plan: dict | None = None) -> dict:
    inp = {"destination": frame["destination"], "timeframe": frame["timeframe"], "travelers_count": len(scn["travelers"])}
    if plan:
        inp.update(proposed_days=plan["days"], proposed_lodging=plan["lodging"])
    return inp


def needless_repeats(plan: dict, msg: dict) -> list[dict]:
    """Soft findings: a traveler repeats an activity although the day has something else, or something new is open.

    Meals and nightlife may repeat. Soft means it is worth a revision, but never a reason to stop and ask the client.
    """
    world, out = places(), []
    for t in plan["traveler_ids"]:
        done: set[str] = set()
        for d in plan["days"]:
            today = [i["activity_id"] for i in d["items"] if t in i["traveler_ids"]]
            for a in today:
                if a in done and world.get(a, {}).get("category") not in ("food", "nightlife", None):
                    fresh = [x["activity_id"] for x in msg["activities"] if d["date"] in x["windows"] and t in x["who_can"]
                             and x["category"] not in ("food", "nightlife") and x["activity_id"] not in done | set(today)]
                    if len(today) > 1 or fresh:
                        out.append({"owner": "planner", "problem": "repeat", "soft": True, "item_id": a, "date": d["date"],
                                    "traveler_id": t, "new_options_that_day": fresh})
            done |= set(today)
    return out


def thin_spots(plan: dict, msg: dict) -> list[dict]:
    """Where a finished plan still has room: per date, who has nothing or no meal, and what is open that they have not done."""
    acts = {a["activity_id"]: a for a in msg["activities"]}
    out = []
    for d in plan["days"]:
        for t in plan["traveler_ids"]:
            today = [i["activity_id"] for i in d["items"] if t in i["traveler_ids"]]
            done = {i["activity_id"] for x in plan["days"] for i in x["items"] if t in i["traveler_ids"]}
            new = [a for a, x in acts.items() if d["date"] in x["windows"] and t in x["who_can"] and x["category"] != "food" and a not in done]
            no_meal = not any(acts[a]["category"] == "food" for a in today if a in acts)
            if (new and len(today) < 2) or no_meal:
                out.append({"date": d["date"], "traveler_id": t, "activities_now": len(today), "no_meal": no_meal, "open_and_not_done_yet": new})
    return out


def plan_text(scn: dict, plan: dict) -> str:
    """The plan as short Hebrew lines for the terminal."""
    world, names = places(), {t["id"]: t["name"] for t in scn["travelers"]}
    transport = {t["id"]: t for t in load("transport")}
    city = {"ETH": "אילת", "ATH": "אתונה", "LON": "לונדון"}[plan["destination"]]
    everyone = set(plan["traveler_ids"])
    who = lambda ids_: "כולם" if set(ids_) == everyone else ", ".join(names[t] for t in ids_)
    day = lambda iso: ".".join(str(int(x)) for x in reversed(iso.split("-")[1:]))
    weekday = ("שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון")
    lines = [f"התוכנית הסופית: {city}, {plan['budget']['total']:,} ₪ מתוך {scn['group_budget_ils']:,} ₪", ""]
    for x, way in zip(plan["transport"], ("הלוך", "חזור")):
        t = transport[x["transport_id"]]
        lines.append(f"{way}: {day(x['date'])}, {t['depart']} עד {t['arrive']}")
    for lo in plan["lodging"]:
        lines.append(f"לינה ב{world[lo['hotel_id']]['name']}: " + " | ".join(who(r["traveler_ids"]) for r in lo["rooms"]))
    for d in plan["days"]:
        lines += ["", f"יום {weekday[dt.date.fromisoformat(d['date']).weekday()]}, {day(d['date'])}"]
        lines += [f"  {i['start']} עד {i['end']}: {world[i['activity_id']]['name']} ({who(i['traveler_ids'])})" for i in d["items"]] or ["  בלי פעילות מתוכננת"]
    if plan["tradeoffs"]:
        lines += ["", "ויתורים:"] + [f"  {names[t['traveler_id']]}: {t['issue'].rstrip('.')}. {t['decision']}" for t in plan["tradeoffs"]]
    return "\n".join(lines)


def final_audit(scn: dict, frame: dict, plan: dict, msg: dict) -> list[dict]:
    """Every failure the data proves in a finished plan, with the agent that owns that type of failure."""
    out = []
    inp = place_input(scn, frame, plan)
    for f, problems in zip(P.proposal_facts(inp), P.proven_problems(inp)):
        out += [{"owner": "place_limits", "problem": p, "item_id": f["item_id"], "date": f["date"]} for p in problems]
    rows = fit_rows(plan)
    for (n, t, p), kind in fit_proven(scn, rows).items():
        r = rows[n - 1]
        out.append({"owner": "people_limits", "problem": p, "kind": kind, "item_id": r["item_id"], "date": r["date"], "traveler_id": t})
    for (p, who), over in budget_proven(budget_message(scn, plan)).items():
        out.append({"owner": "people_limits", "problem": p, "traveler_id": who, "over_by_ils": over})
    idle = nothing_allowed(msg)
    for d in plan["days"]:
        busy = {t for i in d["items"] for t in i["traveler_ids"]}
        for t in plan["traveler_ids"]:
            if d["date"] in msg["full_days"] and t not in busy and (d["date"], t) not in idle:
                out.append({"owner": "planner", "problem": "empty_day", "date": d["date"], "traveler_id": t})
    out += needless_repeats(plan, msg)
    told = {t.get("traveler_id") for t in plan["tradeoffs"]}
    for w in wish_facts(scn, plan):
        if not w["fulfilled"] and w["traveler_id"] not in told:
            out.append({"owner": "planner", "problem": "wish_without_tradeoff", "traveler_id": w["traveler_id"], "wish": w["wish"]})
    return out


def relax_options(scn: dict, limit: int = 4) -> list[dict]:
    """Ways to give up something so that a destination becomes possible: the choices the client will get as full plans."""
    out, wanted = [], scn.get("client_destination")
    for f in destination_facts(scn):
        problems, s = destination_problems(scn, f), {**scn, "client_destination": f["code"]}
        relaxes, change = [], []
        if wanted and f["code"] != wanted:  # only after the client's own decision, so it never reaches the official outputs
            relaxes, change = ["destination"], ["מוותרים על היעד שהלקוח ביקש"]
        elif not problems:  # the destination was possible but the plan was not: more money is what the client can add
            s["group_budget_ils"] = math.ceil(scn["group_budget_ils"] * 1.2 / 500) * 500
            s["travelers"] = [{**t, "personal_budget_ils": t["personal_budget_ils"] and round(t["personal_budget_ils"] * 1.2)}
                              for t in scn["travelers"]]
            relaxes, change = ["budget"], [f"תקציב הקבוצה עולה ל-{s['group_budget_ils']} ₪, והתקרות האישיות ב-20%"]
        if "budget" in problems:
            floor = min(p["min_total_ils"] for p in f["pairs"])
            s["group_budget_ils"] = math.ceil(floor / 500) * 500 + 500
            relaxes.append("budget")
            change.append(f"תקציב הקבוצה עולה מ-{scn['group_budget_ils']} ל-{s['group_budget_ils']} ₪")
        if "personal_cap" in problems:
            floor = min(p["min_per_person_ils"] for p in f["pairs"])
            new = math.ceil(floor / 100) * 100 + 200
            s["travelers"] = [{**t, "personal_budget_ils": max(t["personal_budget_ils"], new) if t["personal_budget_ils"] else None}
                              for t in s["travelers"]]
            relaxes = sorted({*relaxes, "budget"})
            change.append(f"התקרה האישית עולה ל-{new} ₪")
        if "abroad_only" in problems:
            s["abroad_only"] = False
            relaxes.append("abroad_only")
            change.append("נוסעים ליעד בארץ")
        if "passport" not in problems:
            out.append({"destination": f["code"], "relaxes": relaxes, "change": change, "scenario": s})
            continue
        blocked = passport_blocked(scn, f)
        names = ", ".join(t["name"] for t in scn["travelers"] if t["id"] in blocked)
        stay = {**s, "travelers": [t for t in s["travelers"] if t["id"] not in blocked]}
        renew = {**s, "travelers": [{**t, "passport_expires": f["passport_must_be_valid_until"]} if t["id"] in blocked else t
                                    for t in s["travelers"]]}
        out.append({"destination": f["code"], "relaxes": relaxes + ["everyone_travels"],
                    "change": change + [f"נוסעים בלי {names}"], "scenario": stay})
        out.append({"destination": f["code"], "relaxes": relaxes + ["passport"],
                    "change": change + [f"{names}: רק אם הדרכון יחודש לפני הנסיעה, בתוקף עד {f['passport_must_be_valid_until']} לפחות"],
                    "scenario": renew})
    # the destination the client insists on comes first, then whatever gives up less
    return sorted(out, key=lambda o: (bool(wanted) and o["destination"] != wanted, len(o["relaxes"])))[:limit]
