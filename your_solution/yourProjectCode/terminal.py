"""Printing: Hebrew in the right order, and live progress.

Many terminals on Windows (also the one inside IDEs and the Claude app) draw every letter from left to right, so Hebrew
comes out reversed. say() reorders the text for such a terminal. Files and pipes always get the normal text.
Set HEBREW_TERMINAL=plain if your terminal already shows Hebrew correctly, or =reorder to force it.
"""
from __future__ import annotations

import contextlib
import contextvars
import os
import shutil
import sys
import textwrap
import threading
import time
import unicodedata

MIRROR = str.maketrans("()[]{}<>", ")(][}{><")
HEBREW = lambda s: any(unicodedata.bidirectional(c) == "R" for c in s)


def visual(line: str) -> str:
    """One logical line, right-to-left, as the letters must be drawn from left to right (simplified Unicode bidi)."""
    kinds = []
    for c in line:
        k = unicodedata.bidirectional(c)
        kinds.append("R" if k in ("R", "AL") else "N" if k == "EN" else "L" if k == "L" else "")
    for i in range(1, len(line) - 1):  # 2027-06-11, 16,550 and 11.6.2027 are one number each
        if line[i] in ".,:-/" and kinds[i - 1] == kinds[i + 1] == "N":
            kinds[i] = "N"
    strong = "R"
    for i, k in enumerate(kinds):  # digits inside an English run belong to it: s4, A-ETH-06
        if k == "N" and strong == "L":
            kinds[i] = "L"
        elif k in ("L", "R"):
            strong = k
    i = 0
    while i < len(line):  # signs and spaces join the run around them, otherwise the direction of the line
        if kinds[i]:
            i += 1
            continue
        j = i
        while j < len(line) and not kinds[j]:
            j += 1
        both = i > 0 and j < len(line) and kinds[i - 1] == "L" and kinds[j] == "L"
        kinds[i:j] = ["L" if both else "R"] * (j - i)
        i = j
    runs, start = [], 0
    for i in range(1, len(line) + 1):
        if i == len(line) or kinds[i] != kinds[start]:
            part = line[start:i]
            runs.append(part[::-1].translate(MIRROR) if kinds[start] == "R" else part)
            start = i
    return "".join(reversed(runs))


def needs_reorder(stream) -> bool:
    choice = os.environ.get("HEBREW_TERMINAL", "")
    if choice in ("plain", "reorder"):
        return choice == "reorder"
    return sys.platform == "win32" and stream.isatty()


def for_terminal(text: str, width: int) -> str:
    out = []
    for line in text.split("\n"):
        if not HEBREW(line):
            out.append(line)
            continue
        # wrap before reordering, otherwise the terminal would put the end of the sentence on the first row
        for row in textwrap.wrap(line, width, break_long_words=False, break_on_hyphens=False) or [""]:
            out.append(visual(row).rjust(width))
    return "\n".join(out)


def say(*parts, file=None) -> None:
    stream = file or sys.stdout
    text = " ".join(str(p) for p in parts)
    if needs_reorder(stream):
        text = for_terminal(text, min(shutil.get_terminal_size().columns - 1, 110))
    print(text, file=stream, flush=True)


def utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------- progress

where = contextvars.ContextVar("where", default="")  # "s4, Athens (renewed passport)": set once per thread


class Progress:
    """Prints a line for every step, and a reminder when nothing was printed for a while."""

    def __init__(self, on: bool = False, quiet_seconds: float = 12):
        self.on, self.quiet_seconds, self.t0 = on, quiet_seconds, time.time()
        self.lock, self.last, self.active, self.n = threading.Lock(), time.time(), {}, 0

    def line(self, text: str) -> None:
        if not self.on:
            return
        with self.lock:
            self.last = time.time()
            s = int(self.last - self.t0)
            say(f"[{s // 60}:{s % 60:02d}] {where.get() + ': ' if where.get() else ''}{text}")

    @contextlib.contextmanager
    def step(self, text: str):
        self.line(f"{text} ...")
        with self.lock:
            self.n += 1
            key, self.active[self.n] = self.n, (where.get(), text, time.time())
        try:
            yield
        finally:
            with self.lock:
                self.active.pop(key, None)

    @contextlib.contextmanager
    def running(self):
        """Turn progress on for a whole run."""
        self.on, self.t0, stop = True, time.time(), threading.Event()

        def remind():
            while not stop.wait(1):
                with self.lock:
                    busy = sorted(self.active.values(), key=lambda a: a[2])
                    quiet = time.time() - self.last > self.quiet_seconds
                if busy and quiet:
                    place, text, since = busy[0]
                    more = f", and {len(busy) - 1} more" if len(busy) > 1 else ""
                    self.line(f"still working: {place + ': ' if place else ''}{text} ({time.time() - since:.0f}s{more})")
        thread = threading.Thread(target=remind, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            stop.set()
            thread.join()
            self.on = False


progress = Progress()
