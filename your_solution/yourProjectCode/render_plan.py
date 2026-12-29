"""Render a trip_plan (and optionally its trace) as one self-contained HTML page.

The page shows the plan the way a person reads a trip: travelers and their limits, budget against
the caps, tickets, who sleeps where, a per-traveler timeline for each day, tradeoffs, and for an
infeasible plan the question for the client plus every alternative. Every check comes from the official
validator (instructions_and_data/selfValidationTool/validate.py, imported read-only), so what is red
here is what grading would flag.

    python render_plan.py reply_or_plan.(txt|json) --scenario s2 [--trace trace_s2.json] [-o view.html]
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import html
import importlib.util
import json
import sys
from pathlib import Path

from trip_parser import DATA_ROOT, ParseError, client_of, load_scenario, parse_reply, to_client
from terminal import say

_spec = importlib.util.spec_from_file_location("trip_validate", DATA_ROOT / "selfValidationTool" / "validate.py")
V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(V)

CATEGORIES = ["nature", "culture", "relax", "food", "nightlife"]  # fixed order -> palette slots 1..5
CAT_HE = {"nature": "טבע", "culture": "תרבות", "relax": "רגיעה", "food": "אוכל", "nightlife": "חיי לילה"}
CAT_DARK_TEXT = {"food"}  # slot 4 (yellow) takes dark ink
AXIS_START, AXIS_END = 6 * 60, 24 * 60
RELAX_HE = {"budget": "הגדלת התקציב", "passport": "בתנאי שהדרכון יחודש", "abroad_only": "יעד בארץ",
            "everyone_travels": "לא כולם נוסעים"}
ACTION_UI = {"propose": ("•", "neutral", "מציע"), "approve": ("✓", "good", "מאשר"),
             "veto": ("✗", "critical", "פוסל"), "revise": ("↻", "warning", "מתקן"),
             "escalate": ("⇧", "serious", "מעביר להחלטה")}

e = lambda x: html.escape(str(x), quote=True)  # noqa: E731


def money(x) -> str:
    return f"{round(x):,} ₪" if isinstance(x, (int, float)) else "—"


def tmin(t):
    try:
        return V.tmin(t)
    except Exception:
        return None


def hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


# ---------------------------------------------------------------- checks (official validator)

def check(world, scn, plan, relaxes=None) -> dict:
    """Run the validator on a copy. Returns fails, warns and the validator's own cost numbers."""
    p = copy.deepcopy(plan)
    if relaxes is None:
        fails, warns = V.check_trip_plan(world, scn, p)
    else:
        fails = []
        p = dict(p, _relax=relaxes, scenario_id=scn["scenario_id"])
        try:
            V.compute(world, scn, p, fails)
        except Exception as ex:  # malformed alternative: report, don't crash the page
            fails.append(f"הבודק נכשל על החלופה: {ex}")
        warns = V.soft_checks(world, scn, p)
    return {"fails": fails, "warns": warns, "computed": p.get("_computed")}


def block_issues(world, scn, date, item, tid, arrive, depart) -> list[str]:
    """Problems of one activity for one traveler, to mark the block on the timeline."""
    a = world.acts.get(item.get("activity_id"))
    if not a:
        return ["מזהה לא קיים בחבילה (הזיה)"]
    out, day = [], V.dow(date)
    t = {x["id"]: x for x in scn["travelers"]}.get(tid, {})
    s, en = tmin(item.get("start", "")), tmin(item.get("end", ""))
    if day not in a["days"]:
        out.append(f"סגור ביום {world.rules['days'][day]}")
    else:
        o, c = V.hours_for(a, day)
        if s is not None and en is not None and (s < V.tmin(o) or en > V.tmin(c)):
            out.append(f"פתוח רק {o}–{c}")
    if s is not None and en is not None and en - s < a["duration_min"]:
        out.append(f"צריך לפחות {a['duration_min']} דקות")
    if t.get("max_steps") is not None and a["steps"] > t["max_steps"]:
        out.append(f"{a['steps']} מדרגות (מקסימום {t['max_steps']})")
    if t.get("dietary") == "vegetarian" and a["category"] == "food" and not a["vegetarian_ok"]:
        out.append("לא צמחוני")
    if tid in arrive and s is not None and s < arrive[tid]:
        out.append(f"מגיע/ה רק ב-{hhmm(arrive[tid])}")
    if tid in depart and en is not None and en > depart[tid]:
        out.append(f"צריך/ה לצאת ב-{hhmm(depart[tid])}")
    return out


# ---------------------------------------------------------------- page pieces

def chip(text, cls="", tip=None):
    t = f' data-tip="{e(tip)}" tabindex="0"' if tip else ""
    return f'<span class="chip {cls}"{t}>{e(text)}</span>'


def status_badge(kind, icon, label):
    return f'<span class="badge {kind}"><b aria-hidden="true">{icon}</b> {e(label)}</span>'


def checks_panel(res, notes=(), schema=()):
    fails, warns = list(schema) + res["fails"], res["warns"]
    head = (status_badge("good", "✓", "עובר את הבודק העצמי") if not fails
            else status_badge("critical", "✗", f"{len(fails)} כשלים בבודק העצמי"))
    rows = [f'<li class="fail"><b aria-hidden="true">✗</b> {e(x)}</li>' for x in fails]
    rows += [f'<li class="warn"><b aria-hidden="true">!</b> {e(x)}</li>' for x in warns]
    body = f'<ul class="checks">{"".join(rows)}</ul>' if rows else ""
    if notes:
        items = "".join(f'<li class="note"><b aria-hidden="true">~</b> <bdi>{e(x)}</bdi></li>' for x in notes)
        body += (f'<details><summary>~ {len(notes)} תיקוני פורמט של המפרסר</summary>'
                 f'<ul class="checks">{items}</ul></details>')
        rows.append("")
    legend = ('<p class="muted small">✗ כשל קשיח · ! רצון שלא נענה (צריך tradeoff) · ~ תיקון פורמט של המפרסר</p>'
              if rows else "")
    return f'<section class="card"><h2>בדיקות</h2>{head}{body}{legend}</section>'


def travelers_section(scn, plan, computed):
    ids = plan.get("traveler_ids") or [t["id"] for t in scn["travelers"]]
    per = (computed or {}).get("per_traveler", {})
    cards = []
    for t in scn["travelers"]:
        going = t["id"] in ids
        chips = []
        if t["max_steps"] is not None:
            chips.append(chip(f"עד {t['max_steps']} מדרגות", "limit"))
        if t["dietary"] == "vegetarian":
            chips.append(chip("צמחוני/ת", "limit"))
        chips.append(chip(f"דרכון עד {t['passport_expires']}", "limit"))
        for w in t["wishes"]:
            chips.append(chip(f"רוצה: {w}", "wish"))
        cost = per.get(t["id"])
        cap = t["personal_budget_ils"]
        bar = ""
        if going and cost is not None:
            if cap:
                pct = min(cost / cap, 1.25) / 1.25 * 100
                over = cost > cap
                bar = (f'<div class="pmeter" data-tip="{e(money(cost))} מתוך תקרה {e(money(cap))}" tabindex="0">'
                       f'<div class="fill{" over" if over else ""}" style="width:{pct:.1f}%"></div>'
                       f'<div class="cap" style="inset-inline-start:{100 / 1.25:.1f}%"></div></div>'
                       f'<div class="small">{money(cost)} / {money(cap)} '
                       f'{status_badge("critical", "✗", "חורג") if over else ""}</div>')
            else:
                bar = f'<div class="small muted">עלות אישית: {money(cost)}</div>'
        cards.append(f'<div class="traveler{"" if going else " absent"}"><div class="tname">{e(t["name"])}'
                     f'{"" if going else " <span class=muted>(לא נוסע/ת)</span>"}</div>'
                     f'<div class="chips">{"".join(chips)}</div>{bar}</div>')
    return f'<section class="card"><h2>המטיילים</h2><div class="travelers">{"".join(cards)}</div></section>'


def budget_section(scn, plan, computed):
    if not computed:
        return ""
    total, cap = computed["total"], scn["group_budget_ils"]
    stated = (plan.get("budget") or {}).get("total")
    scale = max(total, cap) * 1.05
    over = total > cap
    meter = (f'<div class="gmeter" data-tip="עלות {e(money(total))} מול תקציב {e(money(cap))}" tabindex="0">'
             f'<div class="fill{" over" if over else ""}" style="width:{total / scale * 100:.1f}%"></div>'
             f'<div class="cap" style="inset-inline-start:{cap / scale * 100:.1f}%"><span>תקציב {money(cap)}</span></div></div>')
    mismatch = stated is None or abs(stated - total) > 1
    stated_line = (f'<p>הסוכן כתב: <b>{money(stated)}</b> · החישוב לפי החבילה: <b>{money(total)}</b> '
                   + (status_badge("critical", "✗", "לא תואם") if mismatch else status_badge("good", "✓", "תואם"))
                   + "</p>")
    labels = {"transport": "תחבורה", "lodging": "לינה", "activities": "פעילויות", "documents": "מסמכים",
              "local_transport": "תחבורה מקומית"}
    cats = computed["by_category"]
    mx = max(cats.values()) or 1
    rows = "".join(
        f'<div class="crow" data-tip="{e(labels.get(k, k))}: {e(money(v))}" tabindex="0"><span class="clabel">{e(labels.get(k, k))}</span>'
        f'<span class="ctrack"><span class="cbar" style="width:{v / mx * 100:.1f}%"></span></span>'
        f'<span class="cval">{money(v)}</span></div>'
        for k, v in sorted(cats.items(), key=lambda kv: -kv[1]))
    head = status_badge("critical", "✗", f"חורג ב-{money(total - cap)}") if over else status_badge(
        "good", "✓", f"נשארו {money(cap - total)}")
    return (f'<section class="card"><h2>תקציב</h2><div class="bigline"><span class="hero">{money(total)}</span> {head}</div>'
            f'{meter}{stated_line}<div class="cats">{rows}</div></section>')


def transport_section(world, scn, plan):
    tmap = {t["id"]: t["name"] for t in scn["travelers"]}
    cards = []
    for tr in plan.get("transport", []):
        t = world.transport.get(tr.get("transport_id"))
        who = "".join(chip(tmap.get(i, i)) for i in tr.get("traveler_ids", []))
        if not t:
            cards.append(f'<div class="ticket bad">{status_badge("critical", "✗", "מזהה לא קיים")} '
                         f'<b>{e(tr.get("transport_id"))}</b><div class="chips">{who}</div></div>')
            continue
        issue = ""
        try:
            d = V.d_of(tr["date"])
            day = V.dow(d)
            when = f'{world.rules["days"][day]} {tr["date"]}'
            if day not in t["days"]:
                issue = status_badge("critical", "✗", "לא פועל ביום הזה")
        except Exception:
            when = str(tr.get("date"))
            issue = status_badge("critical", "✗", "תאריך לא תקין")
        icon = "✈" if t["mode"] == "flight" else "🚌"
        n = len(tr.get("traveler_ids", []))
        cards.append(
            f'<div class="ticket{" bad" if issue else ""}"><div class="tdir">{"הלוך" if t["direction"] == "outbound" else "חזור"} · {e(when)}</div>'
            f'<div class="troute"><span aria-hidden="true">{icon}</span> <b>{e(t["name"])}</b> <span class="muted">{e(t["id"])}</span></div>'
            f'<div class="ttime" dir="ltr">{e(t["from"])} {e(t["depart"])} → {e(t["to"])} {e(t["arrive"])}</div>'
            f'<div class="small">{money(t["price_pp"])} לאדם × {n} = <b>{money(t["price_pp"] * n)}</b> {issue}</div>'
            f'<div class="chips">{who}</div></div>')
    return f'<section class="card"><h2>תחבורה</h2><div class="grid2">{"".join(cards) or "<p class=muted>אין</p>"}</div></section>'


def lodging_section(world, scn, plan):
    tm = {t["id"]: t for t in scn["travelers"]}
    cards = []
    for lo in plan.get("lodging", []):
        h = world.hotels.get(lo.get("hotel_id"))
        if not h:
            cards.append(f'<div class="hotel bad">{status_badge("critical", "✗", "מלון לא קיים")} <b>{e(lo.get("hotel_id"))}</b></div>')
            continue
        try:
            nights = (V.d_of(lo["check_out"]) - V.d_of(lo["check_in"])).days
        except Exception:
            nights = 0
        rooms = []
        for r in lo.get("rooms", []):
            rt = r.get("room_type")
            price = h["room_price_per_night"].get(rt)
            occ = []
            for i in r.get("traveler_ids", []):
                t = tm.get(i)
                if t and t["max_steps"] is not None and h["steps"] > t["max_steps"]:
                    occ.append(chip(f"⚠ {t['name']}", "bad", f"{h['steps']} מדרגות, מקסימום {t['max_steps']}"))
                else:
                    occ.append(chip(t["name"] if t else i))
            cap = world.rules["room_types"].get(rt, 0)
            full = len(r.get("traveler_ids", [])) > cap
            rooms.append(f'<div class="room"><span class="rtype">{"🛏" * max(cap, 1)} {e(rt)}</span>'
                         f'<span class="chips">{"".join(occ)}</span>'
                         f'<span class="small">{money(price)} ללילה × {nights} = <b>{money((price or 0) * nights)}</b>'
                         f'{" " + status_badge("critical", "✗", "יותר מדי אנשים") if full else ""}</span></div>')
        tags = [chip(f"{'★' * h['stars']}"), chip(f"{h['steps']} מדרגות"),
                chip("שקט" if h["quiet"] else "לא שקט", "wish" if h["quiet"] else ""),
                chip("מעלית" if h["elevator"] else "בלי מעלית")]
        cards.append(f'<div class="hotel"><div class="troute"><b>{e(h["name"])}</b> <span class="muted">{e(h["id"])}</span></div>'
                     f'<div class="small">{e(lo.get("check_in"))} → {e(lo.get("check_out"))} · {nights} לילות</div>'
                     f'<div class="chips">{"".join(tags)}</div>{"".join(rooms)}</div>')
    return f'<section class="card"><h2>לינה</h2><div class="grid2">{"".join(cards) or "<p class=muted>אין</p>"}</div></section>'


def _arrive_depart(world, scn, plan):
    dest = world.rules["destinations"].get(plan.get("destination"), {})
    tr_min = dest.get("transfer_min", 0)
    arrive, depart = {}, {}
    for tr in plan.get("transport", []):
        t = world.transport.get(tr.get("transport_id"))
        if not t:
            continue
        for i in tr.get("traveler_ids", []):
            if t["direction"] == "outbound":
                arrive[i] = V.tmin(t["arrive"]) + tr_min
            else:
                buf = world.rules["timing"]["flight_checkin_buffer_min" if t["mode"] == "flight" else "bus_buffer_min"]
                depart[i] = V.tmin(t["depart"]) - buf - tr_min
    return arrive, depart


def timeline_section(world, scn, plan):
    trip = scn["trip"]
    start, end = V.d_of(trip["start_date"]), V.d_of(trip["end_date"])
    ids = plan.get("traveler_ids") or [t["id"] for t in scn["travelers"]]
    names = {t["id"]: t["name"] for t in scn["travelers"]}
    arrive, depart = _arrive_depart(world, scn, plan)
    by_date = {d.get("date"): d.get("items", []) for d in plan.get("days", [])}
    span = AXIS_END - AXIS_START
    pos = lambda m: (max(min(m, AXIS_END), AXIS_START) - AXIS_START) / span * 100  # noqa: E731
    ticks = "".join(f'<span class="tick" style="left:{pos(h * 60):.2f}%">{h:02d}</span>'
                    for h in range(AXIS_START // 60, AXIS_END // 60 + 1, 2))
    grid = "".join(f'<span class="gl" style="left:{pos(h * 60):.2f}%"></span>'
                   for h in range(AXIS_START // 60, AXIS_END // 60 + 1, 2))
    days_html = []
    for k in range((end - start).days + 1):
        date = start + dt.timedelta(days=k)
        ds = date.isoformat()
        items = by_date.get(ds, [])
        lanes, table_rows = [], []
        for tid in ids:
            blocks = []
            if date == start and tid in arrive:
                blocks.append(f'<div class="away" style="left:0;width:{pos(arrive[tid]):.2f}%" '
                              f'data-tip="בדרך ליעד, זמין/ה מ-{hhmm(arrive[tid])} (כולל העברה)"><span>✈ עד {hhmm(arrive[tid])}</span></div>')
            if date == end and tid in depart:
                blocks.append(f'<div class="away" style="left:{pos(depart[tid]):.2f}%;right:0" '
                              f'data-tip="יוצא/ת לשדה או לתחנה ב-{hhmm(depart[tid])}"><span>✈ מ-{hhmm(depart[tid])}</span></div>')
            busy = []
            for it in items:
                if tid not in it.get("traveler_ids", []):
                    continue
                a = world.acts.get(it.get("activity_id"))
                s, en = tmin(it.get("start", "")), tmin(it.get("end", ""))
                if s is None or en is None:
                    continue
                issues = block_issues(world, scn, date, it, tid,
                                      arrive if date == start else {}, depart if date == end else {})
                issues += [f"חופף ל-{b}" for (bs, be, b) in busy if s < be and bs < en]
                busy.append((s, en, it.get("activity_id")))
                cat = a["category"] if a else "unknown"
                label = a["name"] if a else it.get("activity_id")
                tip = [f"{label} ({it.get('activity_id')})", f"\u2066{it.get('start')}–{it.get('end')}\u2069"]  # keep LTR in RTL
                if a:
                    tip += [f"{CAT_HE.get(cat, cat)} · {money(a['price_pp'])} לאדם · {a['steps']} מדרגות"]
                tip += [f"⚠ {x}" for x in issues]
                blocks.append(
                    f'<div class="act c-{e(cat)}{" bad" if issues else ""}" tabindex="0" '
                    f'style="left:{pos(s):.2f}%;width:{max(pos(en) - pos(s), 0.6):.2f}%" data-tip="{e(" | ".join(tip))}">'
                    f'<span dir="auto">{"⚠ " if issues else ""}{e(label)}</span></div>')
                table_rows.append(f'<tr{" class=bad" if issues else ""}><td>{e(names.get(tid, tid))}</td><td dir="ltr">{e(it.get("start"))}–{e(it.get("end"))}</td>'
                                  f'<td>{e(label)}</td><td>{e(it.get("activity_id"))}</td><td>{e(CAT_HE.get(cat, cat))}</td>'
                                  f'<td>{e("; ".join(issues) or "✓")}</td></tr>')
            lanes.append(f'<div class="lane"><div class="lname">{e(names.get(tid, tid))}</div>'
                         f'<div class="track">{grid}{"".join(blocks)}</div></div>')
        stray = [it for it in items if not set(it.get("traveler_ids", [])) & set(ids)]
        label = f'{world.rules["days"][V.dow(date)]} · {ds}'
        if date.weekday() == 5:
            label += " · שבת"
        table = (f'<details class="tview"><summary>תצוגת טבלה</summary><table><thead><tr><th>מי</th><th>מתי</th>'
                 f'<th>פעילות</th><th>מזהה</th><th>סוג</th><th>בעיות</th></tr></thead><tbody>{"".join(table_rows)}</tbody></table></details>'
                 if table_rows else '<p class="muted small">אין פעילויות ביום הזה</p>')
        days_html.append(f'<div class="day"><h3>יום {k + 1} · {e(label)}</h3>'
                         f'<div class="tl" dir="ltr"><div class="axis"><div class="lname"></div><div class="ticks">{ticks}</div></div>'
                         f'{"".join(lanes)}</div>{table}'
                         f'{"<p class=small>⚠ פעילויות בלי מטייל מוכר: " + e(", ".join(i.get("activity_id", "?") for i in stray)) + "</p>" if stray else ""}</div>')
    extra = sorted(d for d in by_date if d and not (start.isoformat() <= d <= end.isoformat()))
    if extra:
        days_html.append(f'<p>{status_badge("critical", "✗", "ימים מחוץ לטיול")} {e(", ".join(extra))}</p>')
    legend = "".join(f'<span class="lg"><i class="sw c-{c}"></i>{CAT_HE[c]}</span>' for c in CATEGORIES)
    legend += '<span class="lg"><i class="sw away-sw"></i>בדרך / לא זמין</span><span class="lg"><i class="sw bad-sw"></i>⚠ בעיה</span>'
    return f'<section class="card"><h2>לוח זמנים</h2><div class="legend">{legend}</div>{"".join(days_html)}</section>'


def notes_section(world, scn, plan):
    names = {t["id"]: t["name"] for t in scn["travelers"]}
    docs = "".join(f'<li><b>{e(world.rules["documents"].get(d.get("doc_id"), {}).get("name", d.get("doc_id")))}</b> '
                   f'<span class="muted">{e(d.get("doc_id"))}</span> · '
                   f'{", ".join(e(names.get(i, i)) for i in d.get("traveler_ids", []))}</li>'
                   for d in plan.get("documents", []))
    need = world.rules["destinations"].get(plan.get("destination"), {}).get("documents", [])
    docs_html = f"<ul>{docs}</ul>" if docs else f'<p class="muted">{"אין מסמכים בתוכנית" + (" (היעד דורש: " + ", ".join(need) + ")" if need else "")}</p>'
    trs = "".join(f'<tr><td>{e(names.get(t.get("traveler_id"), t.get("traveler_id", "")))}</td><td>{e(t.get("issue", ""))}</td>'
                  f'<td>{e(t.get("decision", ""))}</td><td>{e(t.get("reason", ""))}</td></tr>'
                  for t in plan.get("tradeoffs", []))
    tr_html = (f'<table><thead><tr><th>מי</th><th>הבעיה</th><th>ההחלטה</th><th>למה</th></tr></thead><tbody>{trs}</tbody></table>'
               if trs else '<p class="muted">אין tradeoffs</p>')
    return (f'<section class="card"><h2>מסמכים</h2>{docs_html}</section>'
            f'<section class="card"><h2>פשרות (tradeoffs)</h2>{tr_html}</section>')


def plan_body(world, scn, plan, res):
    c = res["computed"]
    return (travelers_section(scn, plan, c) + budget_section(scn, plan, c) + transport_section(world, scn, plan)
            + lodging_section(world, scn, plan) + timeline_section(world, scn, plan) + notes_section(world, scn, plan))


def trace_section(trace):
    if not trace:
        return ""
    rows = []
    for ev in trace:
        icon, kind, he = ACTION_UI.get(ev.get("action"), ("?", "neutral", ev.get("action")))
        rows.append(f'<li><span class="step">{e(ev.get("step"))}</span><span class="agent">{e(ev.get("agent"))}</span>'
                    f'{status_badge(kind, icon, he)}<span class="muted small">סבב {e(ev.get("round"))}</span>'
                    f'<span class="sum">{e(ev.get("summary"))}</span></li>')
    return f'<section class="card"><h2>יומן הריצה (trace)</h2><ol class="trace">{"".join(rows)}</ol></section>'


# ---------------------------------------------------------------- page

def render(plan: dict, scenario: dict, trace=None, notes=(), schema=(), world=None) -> str:
    world = world or V.World(str(DATA_ROOT / "data"))
    scn = scenario
    res = check(world, scn, plan)
    if trace is not None:
        tf, tw = V.check_trace(trace, scn, plan.get("status"))
        res["fails"] += tf
        res["warns"] += tw
    dest = world.rules["destinations"].get(plan.get("destination"), {})
    st = plan.get("status")
    badge = (status_badge("good", "✓", "feasible: יש תוכנית") if st == "feasible"
             else status_badge("serious", "⇧", f"infeasible: צריך החלטה של {client_of(scn)['name']}") if st == "infeasible"
             else status_badge("critical", "✗", f"status לא תקין: {st}"))
    trip = scn["trip"]
    d0, d1 = V.d_of(trip["start_date"]), V.d_of(trip["end_date"])
    header = (f'<header class="card hdr"><div class="small muted">{e(scn["scenario_id"])} · {e(trip["start_date"])} '
              f'({world.rules["days"][V.dow(d0)]}) → {e(trip["end_date"])} ({world.rules["days"][V.dow(d1)]}) · '
              f'תקציב {money(scn["group_budget_ils"])}{" · חו״ל בלבד" if scn.get("abroad_only") else ""}</div>'
              f'<h1>{e(scn["title"])}</h1><p class="muted">{e(scn.get("story", ""))}</p>'
              f'<div class="bigline">{badge}'
              f'{"<span class=dest>יעד: " + e(dest.get("name", plan.get("destination"))) + "</span>" if plan.get("destination") else ""}</div></header>')
    # the plan comes first; the checks move to the top only when something failed
    failed = bool(schema or res["fails"])
    checks = checks_panel(res, notes, schema)
    body = checks if failed else ""
    if st == "infeasible":
        vc = "".join(f"<li>{e(x)}</li>" for x in plan.get("violated_constraints", []))
        body += (f'<section class="card ask"><h2>השאלה {e(to_client(scn))}</h2><p class="q">{e(plan.get("question_for_human", "—"))}</p>'
                 f'<h3>אילוצים שלא מתקיימים</h3><ul>{vc or "<li class=muted>לא צוינו</li>"}</ul></section>')
        alts = plan.get("alternatives", [])
        tabs, panes = [], []
        for n, alt in enumerate(alts, 1):
            rel = alt.get("relaxes") or []
            ar = check(world, scn, alt, rel)
            ok = "✓" if not ar["fails"] else "✗"
            tot = ar["computed"]["total"] if ar["computed"] else None
            tabs.append(f'<button class="tab" data-tab="{n}" aria-selected="{"true" if n == 1 else "false"}">'
                        f'{ok} חלופה {n}: {e(world.rules["destinations"].get(alt.get("destination"), {}).get("name", "?"))}, {e(", ".join(RELAX_HE.get(r, r) for r in rel) or "?")} · {money(tot)}</button>')
            panes.append(f'<div class="pane" data-pane="{n}"{"" if n == 1 else " hidden"}>'
                         f'{checks_panel(ar) + plan_body(world, scn, alt, ar) if ar["fails"] else plan_body(world, scn, alt, ar) + checks_panel(ar)}</div>')
        body += (f'<section class="card"><h2>חלופות</h2><div class="tabs" role="tablist">{"".join(tabs)}</div></section>'
                 + "".join(panes)) if alts else ""
    elif st == "feasible":
        body += plan_body(world, scn, plan, res)
    if not failed:
        body += checks
    body += trace_section(trace)
    raw = e(json.dumps(plan, ensure_ascii=False, indent=2))
    body += f'<section class="card"><details><summary>ה-JSON המנורמל</summary><pre dir="ltr">{raw}</pre></details></section>'
    return PAGE.replace("{{TITLE}}", e(f'{scn["scenario_id"]} · {scn["title"]}')).replace("{{BODY}}", header + body)


PAGE = """<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root{color-scheme:light;--plane:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--ring:rgba(11,11,11,.10);--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--seq:#257de0;
--good:#0aac23;--good-ink:#006c10;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d;--away:#efefef}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--plane:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--axis:#474747;--ring:rgba(255,255,255,.10);--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;
--seq:#338ced;--good-ink:#53c556;--away:#2a2a2a}}
*{box-sizing:border-box}body{margin:0;background:var(--plane);color:var(--ink);font:15px/1.5 "Segoe UI",system-ui,Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:20px}
.card{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:16px 20px;margin-bottom:16px}
h1{margin:4px 0;font-size:24px}h2{margin:0 0 12px;font-size:18px}h3{margin:16px 0 8px;font-size:15px}
.muted{color:var(--ink2)}.small{font-size:13px}.bigline{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:8px 0}
.hero{font-size:30px;font-weight:700}.dest{font-weight:600}
.badge{display:inline-flex;gap:4px;align-items:center;border-radius:999px;padding:2px 10px;font-size:13px;font-weight:600;border:1px solid var(--ring)}
.badge b{font-weight:800}.badge.good b{color:var(--good)}.badge.critical b{color:var(--critical)}
.badge.warning b{color:var(--warning)}.badge.serious b{color:var(--serious)}.badge.neutral b{color:var(--ink2)}
.checks{list-style:none;padding:0;margin:10px 0 0}.checks li{padding:3px 0}.checks b{display:inline-block;width:18px}
.checks .fail b{color:var(--critical)}.checks .warn b{color:var(--serious)}.checks .note b{color:var(--ink2)}.checks .note{color:var(--ink2)}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0}
.chip{border:1px solid var(--ring);border-radius:999px;padding:1px 9px;font-size:12px;background:var(--plane)}
.chip.limit{border-color:var(--axis)}.chip.wish{border-style:dashed}.chip.bad{border-color:var(--critical);color:var(--critical);font-weight:600}
.travelers{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.traveler{border:1px solid var(--ring);border-radius:10px;padding:10px}.traveler.absent{opacity:.5}.tname{font-weight:700}
.pmeter,.gmeter{position:relative;height:10px;background:var(--grid);border-radius:5px;margin:8px 0 4px}
.gmeter{height:16px;margin:20px 0 10px}.fill{height:100%;background:var(--seq);border-radius:5px}.fill.over{background:var(--critical)}
.cap{position:absolute;top:-4px;bottom:-4px;width:2px;background:var(--ink)}
.cap span{position:absolute;top:-20px;transform:translateX(50%);white-space:nowrap;font-size:12px;color:var(--ink2)}
.cats{display:grid;gap:6px;margin-top:8px}.crow{display:grid;grid-template-columns:120px 1fr 90px;gap:8px;align-items:center}
.ctrack{background:transparent;height:14px}.cbar{display:block;height:14px;background:var(--seq);border-radius:0 4px 4px 0}
[dir=rtl] .cbar{border-radius:4px 0 0 4px}.cval{font-variant-numeric:tabular-nums;font-size:13px}
.grid2{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}
.ticket,.hotel{border:1px solid var(--ring);border-radius:10px;padding:10px 12px}.ticket.bad,.hotel.bad{border-color:var(--critical)}
.tdir{font-size:12px;color:var(--ink2);font-weight:600}.ttime{font-variant-numeric:tabular-nums;margin:2px 0;text-align:end}
.room{display:flex;flex-wrap:wrap;gap:8px;align-items:center;border-top:1px solid var(--grid);padding-top:6px;margin-top:6px}
.rtype{font-weight:600;min-width:90px}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:13px;color:var(--ink2);margin-bottom:6px}
.lg{display:inline-flex;gap:6px;align-items:center}.sw{width:14px;height:10px;border-radius:3px;display:inline-block}
.away-sw{background:var(--away);border:1px dashed var(--axis)}.bad-sw{border:2px solid var(--critical)}
.day{border-top:1px solid var(--grid);padding-top:4px}
.tl{font-size:12px}.axis,.lane{display:grid;grid-template-columns:70px 1fr;align-items:center}
.ticks{position:relative;height:18px;color:var(--ink2)}.tick{position:absolute;transform:translateX(-50%);font-variant-numeric:tabular-nums}
.lname{font-weight:600;padding-inline-end:8px;text-align:right;direction:rtl}
.track{position:relative;height:30px;border-bottom:1px solid var(--grid)}
.gl{position:absolute;top:0;bottom:0;width:1px;background:var(--grid)}
.away{position:absolute;top:4px;bottom:4px;background:repeating-linear-gradient(135deg,var(--away) 0 6px,transparent 6px 10px);
border:1px dashed var(--axis);border-radius:4px;color:var(--ink2);overflow:hidden;white-space:nowrap;padding:0 4px;line-height:20px}
.act{position:absolute;top:4px;bottom:4px;border-radius:4px;color:#fff;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;
padding:0 5px;line-height:22px;box-shadow:0 0 0 2px var(--surface);cursor:default}
.act span{display:block;overflow:hidden;text-overflow:ellipsis}
.act:hover,.act:focus{z-index:2;outline:2px solid var(--ink);outline-offset:1px}
.act.bad{box-shadow:0 0 0 2px var(--surface),0 0 0 4px var(--critical)}
.c-nature{background:var(--s1)}.c-culture{background:var(--s2)}.c-relax{background:var(--s3)}
.c-food{background:var(--s4);color:#0b0b0b}.c-nightlife{background:var(--s5)}.c-unknown{background:var(--ink2)}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:start;padding:5px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--ink2);font-weight:600}tr.bad td{color:var(--critical)}
.tview summary,details summary{cursor:pointer;color:var(--ink2);font-size:13px;margin:6px 0}
.ask{border-color:var(--serious)}.q{font-size:18px;font-weight:600}
.tabs{display:flex;gap:8px;flex-wrap:wrap}.tab{font:inherit;border:1px solid var(--ring);background:var(--plane);color:var(--ink);
border-radius:8px;padding:6px 12px;cursor:pointer}.tab[aria-selected=true]{border-color:var(--ink);font-weight:700}
.trace{list-style:none;padding:0;margin:0}.trace li{display:grid;grid-template-columns:32px 130px auto 60px 1fr;gap:10px;align-items:center;
padding:6px 0;border-bottom:1px solid var(--grid)}.step{color:var(--ink2);font-variant-numeric:tabular-nums}.agent{font-weight:600}
pre{white-space:pre-wrap;font-size:12px;max-height:480px;overflow:auto}
#tip{position:fixed;z-index:10;pointer-events:none;background:var(--ink);color:var(--surface);padding:6px 10px;border-radius:6px;
font-size:12px;max-width:320px;white-space:pre-line;display:none;direction:rtl}
@media print{.tview,#tip{display:none}.pane[hidden]{display:block}}
</style></head><body><main>{{BODY}}</main><div id="tip" role="tooltip"></div>
<script>
const tip=document.getElementById('tip');
function show(el,x,y){tip.textContent=el.dataset.tip.split(' | ').join('\\n');tip.style.display='block';
 const r=tip.getBoundingClientRect();tip.style.left=Math.min(x+12,innerWidth-r.width-8)+'px';tip.style.top=Math.min(y+14,innerHeight-r.height-8)+'px';}
document.addEventListener('mousemove',ev=>{const el=ev.target.closest('[data-tip]');el?show(el,ev.clientX,ev.clientY):tip.style.display='none';});
document.addEventListener('focusin',ev=>{const el=ev.target.closest('[data-tip]');if(el){const r=el.getBoundingClientRect();show(el,r.left,r.bottom);}});
document.addEventListener('focusout',()=>tip.style.display='none');
document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.tab').forEach(x=>x.setAttribute('aria-selected',x===b));
 document.querySelectorAll('.pane').forEach(p=>p.hidden=p.dataset.pane!==b.dataset.tab);}));
</script></body></html>"""


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):  # Hebrew on a Windows console
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("input", help="the agent's raw reply or a trip_plan JSON file")
    ap.add_argument("--scenario", required=True, help="s1..s4, s0 (example) or a path")
    ap.add_argument("--trace", help="trace JSON file")
    ap.add_argument("-o", "--out", help="HTML file to write (default: next to the input)")
    ap.add_argument("--save-plan", help="also write the normalized trip_plan JSON here")
    a = ap.parse_args(argv)
    scn = load_scenario(a.scenario)
    src = Path(a.input)
    try:
        plan, notes, schema = parse_reply(src.read_text(encoding="utf-8"), scn)
    except ParseError as ex:
        say(f"✗ {ex}")
        return 2
    trace = json.loads(Path(a.trace).read_text(encoding="utf-8")) if a.trace else None
    if a.save_plan:
        Path(a.save_plan).write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out = Path(a.out) if a.out else src.with_suffix(".html")
    out.write_text(render(plan, scn, trace, notes, schema), encoding="utf-8")
    say(f"נשמר: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
