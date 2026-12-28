"""Run the official validator on ../outputs/ and print its Hebrew in the right order. The validator itself is unchanged."""
import os
import subprocess
import sys

import terminal
from trip_parser import DATA_ROOT

if __name__ == "__main__":
    terminal.utf8()
    p = subprocess.run([sys.executable, "-B", str(DATA_ROOT / "selfValidationTool" / "validate.py"), *sys.argv[1:]],
                       capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    terminal.say((p.stdout + p.stderr).rstrip())
    raise SystemExit(p.returncode)
