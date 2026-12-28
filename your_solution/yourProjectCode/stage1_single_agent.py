"""Stage 1: one prompt-only agent (no tools) plans a trip; we record where it breaks.

The model runs through the Claude Code CLI in print mode, so it uses your Claude subscription login
(no API key). Each run is saved under runs/stage1/<scenario>-<n>/:
    input.txt      the exact system prompt and user message
    raw.txt        the agent's reply, exactly as returned (quote failures from here)
    meta.json      model, effort, duration, usage and cost reported by the CLI
    trip_plan.json the reply normalized by trip_parser (format only)
    checks.txt     what the official validator says
    view.html      the visual view (render_plan)

One call per run: no tools, skills or MCP connections, and the validator's result is never fed back.

    python stage1_single_agent.py                    # s2 and s3, simple prompt, Haiku 5.5
    python stage1_single_agent.py --prompt example   # the earlier prompt, with the example plan
    python stage1_single_agent.py --model claude-haiku-4-5 --effort none   # as in the recorded stage 1 failures
    python stage1_single_agent.py s3 --runs 3 --model haiku --effort low
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import render_plan
from trip_parser import DATA_ROOT, ParseError, load_scenario, parse_reply
from terminal import say

HERE = Path(__file__).resolve().parent
PROMPTS = {  # name -> (system prompt file, paste the output-format files and the example plan?)
    "example": (HERE / "prompts" / "stage1_system.md", True),
    "simple": (HERE / "prompts" / "stage1_simple.md", False),  # format explained in the prompt, no example
}
RUNS = HERE / "runs" / "stage1"


def build_user_message(scenario: dict, with_format: bool) -> str:
    """Everything the agent may use, pasted in as text: scenario, data and (optionally) the format files."""
    parts = [("Scenario", json.dumps(scenario, ensure_ascii=False, indent=2))]
    for name in ("rules", "transport", "hotels", "activities"):
        parts.append((f"Travel data: {name}.json", (DATA_ROOT / "data" / f"{name}.json").read_text(encoding="utf-8")))
    parts.append(("Travel data: README", (DATA_ROOT / "data" / "README.md").read_text(encoding="utf-8")))
    if with_format:
        of = DATA_ROOT / "output-format"
        parts.append(("Output format: README", (of / "README.md").read_text(encoding="utf-8")))
        parts.append(("Output format: JSON schema", (of / "trip_plan.schema.json").read_text(encoding="utf-8")))
        parts.append(("Output format: example plan (for the example scenario s0, NOT for this one)",
                      (of / "example_trip_plan.json").read_text(encoding="utf-8")))
    body = "\n\n".join(f"## {title}\n\n{text.strip()}" for title, text in parts)
    return body + f"\n\nPlan the trip for scenario {scenario['scenario_id']}. Answer with the trip plan JSON only."


def full_input(system: Path, user: str) -> str:
    return f"===== SYSTEM PROMPT =====\n{system.read_text(encoding='utf-8').strip()}\n\n===== USER MESSAGE =====\n{user}\n"


def call_claude(system: Path, prompt: str, model: str, effort: str, timeout: int) -> dict:
    exe = shutil.which("claude")
    if not exe:
        raise SystemExit("claude CLI not found on PATH")
    cmd = [exe, "-p", "--model", model, "--tools", "",
           "--system-prompt-file", str(system), "--output-format", "json",
           "--no-session-persistence",
           # text only: no MCP connections, skills, user settings or plugins
           "--strict-mcp-config", "--disable-slash-commands", "--setting-sources", "", "--restricted"]
    if effort != "none":  # Haiku 4.5 has no effort setting
        cmd += ["--effort", effort]
    with tempfile.TemporaryDirectory() as cwd:  # empty folder: no project files or CLAUDE.md
        t0 = time.time()
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                           cwd=cwd, timeout=timeout)
    if p.returncode != 0 and not p.stdout.strip():
        raise RuntimeError(f"claude exited {p.returncode}: {p.stderr.strip()[:500]}")
    out = json.loads(p.stdout)
    out["_wall_seconds"] = round(time.time() - t0, 1)
    return out


def run_one(sid: str, n: int, prompt: str, model: str, effort: str, timeout: int) -> dict:
    scn = load_scenario(sid)
    folder = RUNS / f"{sid}-{n}"
    folder.mkdir(parents=True, exist_ok=True)
    system, with_format = PROMPTS[prompt]
    user = build_user_message(scn, with_format)
    (folder / "input.txt").write_text(full_input(system, user), encoding="utf-8")
    out = call_claude(system, user, model, effort, timeout)
    raw = out.get("result") or ""
    (folder / "raw.txt").write_text(raw, encoding="utf-8")
    meta = {k: out.get(k) for k in ("is_error", "subtype", "duration_ms", "num_turns", "total_cost_usd", "usage", "modelUsage")}
    meta.update(prompt=prompt, model_requested=model, effort=effort, wall_seconds=out["_wall_seconds"])
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {"run": folder.name, "parsed": False, "status": None, "fails": None, "warns": None}
    try:
        plan, notes, schema = parse_reply(raw, scn)
    except ParseError as ex:
        (folder / "checks.txt").write_text(f"✗ parse: {ex}\n", encoding="utf-8")
        summary["fails"] = 1
        return summary
    (folder / "trip_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    res = render_plan.check(render_plan.V.World(str(DATA_ROOT / "data")), scn, plan)
    lines = [f"✗ {x}" for x in schema + res["fails"]] + [f"! {x}" for x in res["warns"]] + [f"~ {x}" for x in notes]
    if res["computed"]:
        lines.insert(0, f"computed total {res['computed']['total']} (agent wrote {(plan.get('budget') or {}).get('total')}), "
                        f"budget {scn['group_budget_ils']}")
    (folder / "checks.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (folder / "view.html").write_text(render_plan.render(plan, scn, None, notes, schema), encoding="utf-8")
    summary.update(parsed=True, status=plan.get("status"), destination=plan.get("destination"),
                   fails=len(schema) + len(res["fails"]), warns=len(res["warns"]))
    return summary


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scenarios", nargs="*", default=["s2", "s3"])
    ap.add_argument("--runs", type=int, default=1, help="runs per scenario (the model is not deterministic)")
    ap.add_argument("--prompt", choices=PROMPTS, default="simple")
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--effort", default="low", help='low..max, or "none" to leave it out (Haiku 4.5 has no effort setting)')
    ap.add_argument("--timeout", type=int, default=900)
    a = ap.parse_args(argv)
    for sid in a.scenarios:
        existing = [int(p.name.split("-")[1]) for p in RUNS.glob(f"{sid}-*") if p.name.split("-")[1].isdigit()]
        start = max(existing, default=0) + 1
        for n in range(start, start + a.runs):
            say(f"running {sid} #{n} ({a.prompt} prompt, {a.model}, effort {a.effort}) ...")
            try:
                s = run_one(sid, n, a.prompt, a.model, a.effort, a.timeout)
            except Exception as ex:
                say(f"  ✗ run failed: {ex}")
                continue
            say(f"  {json.dumps(s, ensure_ascii=False)}  -> {RUNS / s['run']}")


if __name__ == "__main__":
    main()
