#!/usr/bin/env python3
"""Whether the calls of `tests/query/test_two_calls_agree.py` get the same answers in every zone.

    python scripts/two_calls_in_zones.py

It runs the file once in each time zone of ZONES, all at the same time, and compares a digest of
every answer: that the tests pass in each zone doesn't say that the answers are the same. It exits 1
when a test fails, a zone gives other answers, or there are none.

Each run has a temporary folder of its own. In pytest's shared one, runs that end at the same time
remove the same link, and the one that comes second ends with an error.

Each run loads this file as a pytest plugin, which wraps `semantic_rails.query` before a test module
imports it.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ZONES = ("UTC", "America/Los_Angeles", "Pacific/Kiritimati")
TESTS = "tests/query/test_two_calls_agree.py"
SAID = "answers in this zone: "
_answers: list[str] = []


def pytest_configure() -> None:
    import semantic_rails

    ask = semantic_rails.query

    def query(*args, **kwargs):
        reply = ask(*args, **kwargs)
        told = [reply.verdict, [column.name for column in reply.columns or []], reply.rows]
        _answers.append(json.dumps(told, default=repr))
        return reply

    semantic_rails.query = query


def pytest_terminal_summary(terminalreporter) -> None:
    digest = hashlib.sha256("\n".join(_answers).encode()).hexdigest()
    terminalreporter.write_line(f"{SAID}{len(_answers)} {digest}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="two-calls-") as folder:
        return compare(Path(folder))


def compare(folder: Path) -> int:
    root = Path(__file__).resolve().parents[1]
    path = os.pathsep.join(filter(None, [str(root / "scripts"), os.environ.get("PYTHONPATH")]))
    command = [sys.executable, "-m", "pytest", TESTS, "-q", "-p", "no:cacheprovider"]
    command += ["-p", Path(__file__).stem]
    runs = {
        zone: subprocess.Popen(
            [*command, "--basetemp", str(folder / zone.replace("/", "-"))],
            cwd=root,
            env={**os.environ, "TZ": zone, "PYTHONPATH": path},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for zone in ZONES
    }
    found = set()
    failed = False
    for zone, run in runs.items():
        text = run.communicate()[0]
        said = [line for line in text.splitlines() if line.startswith(SAID)]
        if run.returncode or not said or said[0].startswith(f"{SAID}0 "):
            failed = True
            print(f"{zone}: failed\n{text}")
            continue
        found.add(said[0])
        print(f"{zone}: {said[0]}")
    if len(found) > 1:
        print("the answers are not the same in every zone")
    return 1 if failed or len(found) != 1 else 0


if __name__ == "__main__":
    raise SystemExit(main())
