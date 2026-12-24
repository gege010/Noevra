"""Run every check CI runs, with independent parts side by side.

.venv/Scripts/python.exe scripts/check.py      (Windows)
.venv/bin/python scripts/check.py              (macOS, Linux)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PATHS = ["src", "tests", "scripts", "run.py"]
GROUPS = 4


def main() -> int:
    # A Windows console may not know every character a failing test prints.
    sys.stdout.reconfigure(errors="replace")
    python = [sys.executable, "-m"]
    tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests/unit").glob("test_*.py"))
    # Each group has its own process, and so its own temporary database and settings.
    jobs = {
        f"pytest {i + 1}": [*python, "pytest", "-q", "--no-cov", "-p", "no:cacheprovider"]
        + tests[i::GROUPS]
        for i in range(GROUPS)
    }
    jobs["lint"] = [*python, "ruff", "check", *PATHS]
    jobs["format"] = [*python, "ruff", "format", "--check", *PATHS]
    jobs["node"] = ["node", "--test", *sorted(str(p) for p in (ROOT / "tests").glob("*.cjs"))]

    def run(item: tuple[str, list[str]]) -> bool:
        name, command = item
        started = time.monotonic()
        result = subprocess.run(
            command,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        output = result.stdout + result.stderr
        counts = re.findall(r"\d+ (?:passed|failed|errors?)\b|(?<=ℹ )(?:pass|fail) \d+", output)
        ok = result.returncode == 0
        print(
            f"{'ok  ' if ok else 'FAIL'} {name:<9} {time.monotonic() - started:5.1f}s  "
            + ", ".join(dict.fromkeys(counts)),
            flush=True,
        )
        if not ok:
            print(output[-6000:])
        return ok

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return 0 if all(list(pool.map(run, jobs.items()))) else 1


if __name__ == "__main__":
    raise SystemExit(main())
