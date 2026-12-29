"""The only place that talks to Claude. The user picks one of two ways, and the agents do not notice the difference:

    claude-code   the `claude` CLI in print mode, signed in with a Claude account (no API key)
    api           the Anthropic API through the official SDK (pip install -r requirements.txt), with an API key from
                  ANTHROPIC_API_KEY or from a .env file in this folder (copy .env.example). The key is never printed or saved.
"""
from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from terminal import say

WAYS = ("claude-code", "api")
VIA = "claude-code"  # choose() sets it
ENV_FILE = Path(__file__).resolve().parent / ".env"
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-6": (2, 10), "claude-haiku-4-5": (1, 5)}  # $ per million tokens: in, out
NO_KEY = ("no API key found. Create one at https://platform.claude.com and put it in ANTHROPIC_API_KEY, "
          "or copy .env.example to .env in yourProjectCode and write it there")
_client = None


def find_key() -> str | None:
    if key := os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return key
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.strip().removeprefix("export ").partition("=")
            if name.strip() == "ANTHROPIC_API_KEY" and value.strip(" \"'"):
                return value.strip(" \"'")
    return None


def add_option(ap) -> None:
    ap.add_argument("--via", choices=WAYS, help="how to call Claude: your Claude Code login, or an API key. "
                                                "Default: Claude Code if it is installed, otherwise the API")


def ask_way() -> str:
    """Let the user pick in the terminal. Enter takes the first way that is ready."""
    ready = {"claude-code": bool(shutil.which("claude")), "api": bool(find_key())}
    default = next((w for w in WAYS if ready[w]), "api")
    say("\nאיך להריץ את המודלים?")
    say(f"  1. {'דרך Claude Code, עם החשבון המחובר' if ready['claude-code'] else 'דרך Claude Code (לא מותקן)'}")
    say(f"  2. {'עם מפתח API' if ready['api'] else 'עם מפתח API (לא נמצא מפתח, אפשר להקליד אותו)'}")
    say(f"מספר, או Enter לברירת המחדל ({WAYS.index(default) + 1}):")
    while True:
        try:
            answer = input("> ").strip()
        except EOFError:
            answer = ""
        if answer in ("", "1", "2"):
            return WAYS[int(answer) - 1] if answer else default
        say("צריך להקליד 1 או 2.")


def choose(way: str | None = None) -> str:
    """Set the way and check it before any work starts. Exits with a clear message if it cannot work."""
    global VIA, _client
    VIA = way or ("claude-code" if shutil.which("claude") else "api")
    if VIA == "claude-code":
        if not shutil.which("claude"):
            raise SystemExit("Claude Code is not installed (https://code.claude.com/docs). To use an API key instead: --via api")
        return VIA
    try:
        import anthropic
    except ImportError:
        raise SystemExit("the API needs the Anthropic SDK: python -m pip install -r requirements.txt")
    key = find_key()
    if not key and sys.stdin.isatty() and sys.stdout.isatty():  # on Windows an empty stdin alone also counts as a terminal
        key = getpass.getpass("Anthropic API key (hidden, used for this run only): ").strip()
    if not key:
        raise SystemExit(NO_KEY)
    _client = anthropic.Anthropic(api_key=key, max_retries=5)
    try:
        _client.models.list(limit=1)  # free: finds a wrong key before the team starts
    except anthropic.AuthenticationError:
        raise SystemExit("the API did not accept this key. Check ANTHROPIC_API_KEY")
    except anthropic.APIStatusError as ex:
        raise SystemExit(f"the API refused the request ({ex.status_code}): {ex.message}")
    except anthropic.APIConnectionError:
        raise SystemExit("cannot reach the Anthropic API. Check the internet connection")
    return VIA


def call_claude(system: Path, prompt: str, model: str, effort: str, timeout: int) -> dict:
    """One text-only call. Returns result, is_error, duration_ms, total_cost_usd and usage, whichever way is used."""
    t0 = time.time()
    out = (_api if VIA == "api" else _claude_code)(system, prompt, model, effort, timeout)
    out["_wall_seconds"] = round(time.time() - t0, 1)
    return out


def _claude_code(system: Path, prompt: str, model: str, effort: str, timeout: int) -> dict:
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
    # with a key in the environment the CLI would bill the key, not the account the user picked
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    with tempfile.TemporaryDirectory() as cwd:  # empty folder: no project files or CLAUDE.md
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                           cwd=cwd, timeout=timeout, env=env)
    if p.returncode != 0 and not p.stdout.strip():
        raise RuntimeError(f"claude exited {p.returncode}: {p.stderr.strip()[:500]}")
    return json.loads(p.stdout)


def _api(system: Path, prompt: str, model: str, effort: str, timeout: int) -> dict:
    import anthropic
    if _client is None:
        choose("api")
    t0 = time.time()
    failed = lambda why: {"result": why, "is_error": True, "duration_ms": round((time.time() - t0) * 1000)}
    extra = {} if effort == "none" else {"output_config": {"effort": effort}}
    try:
        with _client.with_options(timeout=timeout).messages.stream(  # streaming, because planning can take a while
                model=model, max_tokens=64000, system=system.read_text(encoding="utf-8"),
                messages=[{"role": "user", "content": prompt}], **extra) as stream:
            m = stream.get_final_message()
    except anthropic.APIStatusError as ex:
        return failed(f"API error {ex.status_code}: {ex.message}")
    except anthropic.APIConnectionError as ex:
        return failed(f"no connection to the API: {ex}")
    price = PRICES.get(model)
    done = m.stop_reason == "end_turn"
    return {"result": "".join(b.text for b in m.content if b.type == "text") if done else f"the reply stopped early: {m.stop_reason}",
            "is_error": not done, "duration_ms": round((time.time() - t0) * 1000), "num_turns": 1,
            "usage": {"input_tokens": m.usage.input_tokens, "output_tokens": m.usage.output_tokens},
            "total_cost_usd": round((m.usage.input_tokens * price[0] + m.usage.output_tokens * price[1]) / 1e6, 6) if price else None}
