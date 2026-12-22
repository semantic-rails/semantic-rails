#!/usr/bin/env python3
"""Check that a live run of tests/query/test_every_statement.py did run on its warehouse.

Each test there runs on DuckDB and on every hosted warehouse that is turned on, so a test that ran
on DuckDB names its twin. A twin that was not collected, was skipped or failed is an error, and so
is a run with too few tests.

    python scripts/verify_live_tests.py results.xml snowflake --select="$SELECT"
"""

from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

# how many tests a whole run has on one warehouse: raise it with every test that is added
EVERY_TEST = 12


def problem(results: Path, warehouse: str, least: int) -> str | None:
    """What is wrong with the run in a JUnit file, or None."""
    cases = ET.parse(results).findall(".//testcase")
    names = {case.attrib["name"] for case in cases}
    ran = {
        case.attrib["name"]
        for case in cases
        if all(case.find(outcome) is None for outcome in ("skipped", "failure", "error"))
    }
    expected = {name.replace("[duckdb", f"[{warehouse}") for name in names if "[duckdb" in name}
    expected |= {name for name in names if f"[{warehouse}" in name}
    if not expected - ran and len(expected) >= least:
        return None
    return (
        f"{len(expected & ran)} {warehouse} tests ran, of {len(expected)} expected and at least "
        f"{least}; not run: {sorted(expected - ran)}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path, help="the file that pytest wrote with --junitxml")
    parser.add_argument("warehouse", help="the name in the tests' ids, such as snowflake")
    parser.add_argument("--select", default="", help="the -k expression of a targeted run, if any")
    args = parser.parse_args()
    # a targeted run holds what its expression selects, and a whole one every test
    if found := problem(args.results, args.warehouse, 1 if args.select else EVERY_TEST):
        raise SystemExit(found)
    print(f"every {args.warehouse} test ran; 0 skipped")


if __name__ == "__main__":
    main()
