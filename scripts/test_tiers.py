#!/usr/bin/env python3
"""CI's second tier of tests, with its independent parts side by side, and the check that every test
of both tiers ran.

    python scripts/test_tiers.py run                      # the second tier
    python scripts/test_tiers.py verify [--every-driver]  # after the unit tests and `run`
    python scripts/test_tiers.py verify-servers           # after the tests of PostgreSQL and ClickHouse

`run` starts one pytest a part and prints each part's log when all have ended, those that failed
last. Each writes a JUnit file to `test-results/`, where CI's unit tests write theirs, and `verify`
reads them: a part that was killed or never ran left none, and that is an error. `verify-servers`
reads `test-results/servers.xml`, which CI's job with the two servers writes.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

RESULTS = Path("test-results")

# The parts that share no file and run at once. The smoke tests stay together: they read
# tests/smoke/_data, which each run writes afresh. The query tests are cut by the first letter of
# their file, so a new file is in one of the two.
TOGETHER = {
    "smoke": ("tests/smoke", "-m", "not alone"),
    "cases": ("tests/cases",),
    "query-a-to-d": ("tests/query", "--ignore-glob=tests/query/test_[!a-d]*", "-m", "not alone"),
    "query-the-rest": ("tests/query", "--ignore-glob=tests/query/test_[a-d]*", "-m", "not alone"),
}
# The tests marked `alone` hold a call to a short time, which a busy machine can take from it.
AFTERWARDS = {"alone": ("tests/smoke", "tests/query", "-m", "alone")}
PARTS = ("unit", *TOGETHER, *AFTERWARDS)

# How many tests of each folder run without a warehouse server, and how many more with the drivers
# that CI's Python 3.12 job installs. A pull request that removes a test lowers its number here.
LEAST = {"unit": 7458, "smoke": 464, "cases": 2308, "query": 2245}
WITH_DRIVERS = {"query": 40}
# How many tests run with the two servers, and how many of them name each one.
LEAST_WITH_SERVERS = 410
LEAST_ON_SERVER = {"postgres": 202, "clickhouse": 180}


# ---------------------------------------------------------------- run
def start(name: str, arguments: Sequence[str]) -> subprocess.Popen[bytes]:
    command = ["pytest", *arguments, "-q", "-rfE", "-p", "no:cacheprovider"]
    command.append(f"--junitxml={RESULTS / name}.xml")
    with (RESULTS / f"{name}.log").open("wb") as log:
        return subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)


def run(*phases: Mapping[str, Sequence[str]]) -> int:
    """Runs the parts of one phase at once, and the phases in turn, each to its end."""
    RESULTS.mkdir(exist_ok=True)
    ended: dict[str, int] = {}
    for phase in phases:
        for name in phase:  # what an earlier run left is not this run's
            (RESULTS / f"{name}.xml").unlink(missing_ok=True)
        print("running", ", ".join(phase), flush=True)
        started = {name: start(name, arguments) for name, arguments in phase.items()}
        ended |= {name: process.wait() for name, process in started.items()}
    failed = {
        name: f"{name} (exit {code})" if code > 0 else f"{name} (killed by signal {-code})"
        for name, code in ended.items()
        if code != 0
    }
    for name in sorted(ended, key=lambda name: name in failed):
        text = (RESULTS / f"{name}.log").read_text(encoding="utf-8", errors="replace").rstrip()
        if name in failed:
            print(f"\n==== {failed[name]}\n{text}")
        else:  # folded in GitHub's log
            print(f"::group::{name}: {text.splitlines()[-1]}\n{text}\n::endgroup::")
    said = f"failed: {', '.join(failed.values())}" if failed else "every part passed"
    print(f"\n{said}", flush=True)
    return 1 if failed else 0


# ---------------------------------------------------------------- verify
def has(test: ET.Element, name: str, value: str) -> bool:
    """Whether tests/conftest.py gave the test this property."""
    return test.find(f"./properties/property[@name='{name}'][@value='{value}']") is not None


def problems(every_driver: bool) -> list[str]:
    """What is wrong with the results of the parts, or nothing."""
    cases: dict[tuple[str, str], ET.Element] = {}
    found = []
    for name in PARTS:
        try:
            tests = ET.parse(RESULTS / f"{name}.xml").findall(".//testcase")
        except (OSError, ET.ParseError):
            found.append(f"{name} left no results: it was stopped, or it never ran")
            continue
        cases |= {(test.attrib["classname"], test.attrib["name"]): test for test in tests}

    ran: Counter[str] = Counter()
    for (module, name), test in cases.items():
        skipped = test.find("skipped")
        # pytest writes a test that is expected to fail as skipped, whether or not it ran.
        if skipped is not None and not has(test, "failed_as_expected", "yes"):
            driver = "could not import" in skipped.get("message", "")
            if skipped.get("type") == "pytest.xfail":
                found.append(
                    f"{module}::{name} is expected to fail, and did not itself raise the error "
                    f"that its mark names in raises=: {skipped.get('message')}"
                )
            elif not has(test, "needs", "server") and (every_driver or not driver):
                found.append(f"{module}::{name} was skipped: {skipped.get('message')}")
        elif test.find("failure") is None and test.find("error") is None:
            ran[module.split(".")[1]] += 1
    for folder, least in LEAST.items():
        least += WITH_DRIVERS.get(folder, 0) if every_driver else 0
        print(f"tests/{folder}: {ran[folder]} tests ran, of at least {least}")
        if ran[folder] < least:
            found.append(f"tests/{folder}: {ran[folder]} tests ran, and {least} are expected")

    if every_driver:  # without a driver, a file of its tests may hold none
        modules = {module for module, _ in cases}
        for file in sorted(Path("tests").glob("*/**/test_*.py")):
            module = ".".join(file.with_suffix("").parts)
            if module not in modules:
                found.append(f"{file} is in no part's results")
    return found


def server_problems() -> list[str]:
    """What is wrong with the results of the tests of PostgreSQL and ClickHouse, or nothing."""
    try:
        tests = ET.parse(RESULTS / "servers.xml").findall(".//testcase")
    except (OSError, ET.ParseError):
        return ["the tests of the servers left no results: they were stopped, or never ran"]
    found, passed = [], []
    for test in tests:
        name = f"{test.attrib['classname']}::{test.attrib['name']}"
        if (skipped := test.find("skipped")) is not None:
            found.append(f"{name} was skipped: {skipped.get('message')}")
        elif test.find("failure") is None and test.find("error") is None:
            passed.append(test.attrib["name"])
    on = {server: sum(f"[{server}" in name for name in passed) for server in LEAST_ON_SERVER}
    for what, ran, least in (
        ("with the servers", len(passed), LEAST_WITH_SERVERS),
        *((f"on {server}", on[server], least) for server, least in LEAST_ON_SERVER.items()),
    ):
        print(f"{ran} tests ran {what}, of at least {least}")
        if ran < least:
            found.append(f"{ran} tests ran {what}, and {least} are expected")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="run the second tier's parts")
    verify = commands.add_parser("verify", help="check that every test of both tiers ran")
    verify.add_argument(
        "--every-driver", action="store_true", help="no test may miss a warehouse's driver"
    )
    commands.add_parser("verify-servers", help="check that every test of a server ran")
    given = parser.parse_args()
    if given.command == "run":
        return run(TOGETHER, AFTERWARDS)
    found = problems(given.every_driver) if given.command == "verify" else server_problems()
    print(*found, sep="\n", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
