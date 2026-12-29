"""Converts a dbt project's MetricFlow definitions to a Semantic Rails engine 0.4 package.

    uv run python tools/metricflow_converter/convert.py --manifest target/semantic_manifest.json \\
        --out converted [--dbt-manifest target/manifest.json] [--requests requests.yml] [--name shop] [--check]

Writes <out>/package/, <out>/report.md, <out>/report.json, <out>/saved_queries.yml and, with
--requests, <out>/calls.yml, or nothing at all: a folder that holds files the converter did not write,
or that were edited since, is refused. The same input gives the same bytes. Needs PyYAML and nothing else;
--check loads the package with the engine, when it is installed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mfconv.files import NotOurs  # noqa: E402
from mfconv.reading import ManifestError  # noqa: E402
from mfconv.report import Conversion, dump  # noqa: E402
from mfconv.requests import convert_requests  # noqa: E402


def check(folder: Path) -> list[str]:
    """What the engine finds wrong with the package, by its own loader."""
    from semantic_rails import PackageInvalid, load_package

    try:
        load_package(folder)
    except PackageInvalid as invalid:
        return [f"{f.file}:{f.line} {f.code}: {f.problem}" for f in invalid.report.static.findings]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--dbt-manifest",
        type=Path,
        help="dbt's manifest.json, for what its tests say about keys and dates",
    )
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--requests", type=Path, help="MetricFlow requests to turn into query calls"
    )
    parser.add_argument("--name", default="converted", help="the package's name")
    parser.add_argument("--warehouse", default="duckdb")
    parser.add_argument("--check", action="store_true", help="load the result with the engine")
    args = parser.parse_args(argv)
    raw: dict[str, Any] = json.loads(args.manifest.read_text(encoding="utf-8"))
    dbt = json.loads(args.dbt_manifest.read_text(encoding="utf-8")) if args.dbt_manifest else None
    try:
        conversion = Conversion(raw, dbt, args.name, args.warehouse)
    except ManifestError as error:
        print(f"nothing written: {error}", file=sys.stderr)
        return 2
    calls = {}
    if args.requests:
        requests = yaml.safe_load(args.requests.read_text(encoding="utf-8")) or {}
        calls = convert_requests(conversion.builder, requests)
    try:
        conversion.write(args.out, {"calls.yml": dump(calls)} if args.requests else None)
    except NotOurs as error:
        print(f"nothing written: {error}", file=sys.stderr)
        return 2
    counts = conversion.data()["counts"]
    print(
        f"{counts['total']} constructs: {counts['exact']} exact, {counts['assumed']} assumed, {counts['unsupported']} unsupported"
    )
    if args.requests:
        refused = sum("not_expressible" in c for c in calls.values())
        print(f"{len(calls)} requests: {len(calls) - refused} converted, {refused} not expressible")
    if args.check:
        faults = check(args.out / "package")
        print("\n".join(faults) if faults else "the engine loads the package")
        return 1 if faults else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
