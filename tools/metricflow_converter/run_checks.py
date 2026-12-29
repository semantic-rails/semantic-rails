"""Runs the check queries of a converted calls.yml: each names the periods where an assumption does not hold.

    uv run python tools/metricflow_converter/run_checks.py converted/calls.yml warehouse.duckdb

Reads a DuckDB file, and exits 1 when an assumption does not hold.
"""

from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import yaml


def main(calls: str, database: str) -> int:
    broken = 0
    with duckdb.connect(database, read_only=True) as con:
        for name, call in yaml.safe_load(Path(calls).read_text(encoding="utf-8")).items():
            for sql in call.get("check", []):
                rows = con.execute(sql).fetchall()
                broken += bool(rows)
                shown = "; ".join(" ".join(str(value) for value in row) for row in rows[:3])
                print(f"{name}: {'does not hold for ' + shown if rows else 'holds'}")
    return 1 if broken else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
