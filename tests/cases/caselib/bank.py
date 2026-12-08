"""Case files are read as plain maps."""

from __future__ import annotations

import copy
import os
import pathlib
from typing import Any

import yaml

from . import common

HOME = pathlib.Path(__file__).resolve().parent.parent
CASES = HOME / "bank"
PACKAGES = HOME / "packages"

ANSWERED = ("defined", "composed")
NEEDS_CONNECTION = ("query", "values", "check", "profile", "contract")
OTHER_WAREHOUSES = ("postgres", "clickhouse")
# Groups whose query cases are also run as a dry run and on the renamed copy of Pigeon.
TWIN_GROUPS = ("pigeon", "routing", "orphans")
RENAMED_GROUPS = TWIN_GROUPS + ("table_names",)
RENAMED = {
    "pigeon": ("pigeon_renamed", "pigeon_renamed"),  # dataset -> (package, dataset)
    "pigeon_orphans": ("pigeon_renamed", "pigeon_orphans_renamed"),
}

_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_yaml(path: pathlib.Path) -> Any:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 (a safe loader)


def load_cases(folder: pathlib.Path = CASES) -> dict[str, dict]:
    """Every case by id, in file order then the order written. Each gains "_file"."""
    cases: dict[str, dict] = {}
    for path in sorted(folder.glob("*.yml")):
        if path.name.endswith(".questions.yml"):
            continue
        doc = read_yaml(path)
        for case in (doc or {}).get("cases") or []:
            if case["id"] in cases:
                raise SystemExit(
                    f"case id {case['id']} is in {cases[case['id']]['_file']} and {path.name}"
                )
            case["_file"] = path.name
            cases[case["id"]] = case
    return cases


def load_datasets() -> dict[str, dict]:
    """Every dataset by name."""
    datasets = common.load_datasets()
    root = os.environ.get("CASES_DATA_ROOT")
    if root:
        for entry in datasets.values():
            rel = entry.get("file")
            if entry.get("frozen") and rel and str(rel).startswith("../"):
                entry["path"] = (pathlib.Path(root) / str(rel)[3:]).resolve()
    return datasets


def call_map(case: dict) -> dict:
    """The case's call as a map: {} for none, or for a call written as JSON text."""
    call = case.get("call")
    return call if isinstance(call, dict) else {}


def is_dry(case: dict) -> bool:
    return bool((case.get("args") or {}).get("dry_run")) or bool(call_map(case).get("dry_run"))


def expect_on(case: dict, warehouse: str) -> dict:
    """The case's expect on one warehouse: expect_by_warehouse replaces the whole of it;
    rows_by_warehouse replaces only the rows."""
    replaced = (case.get("expect_by_warehouse") or {}).get(warehouse)
    if replaced is not None:
        return copy.deepcopy(replaced)
    expect = copy.deepcopy(case.get("expect") or {})
    rows = (case.get("rows_by_warehouse") or {}).get(warehouse)
    if rows is not None:
        expect["rows"] = rows
    return expect


def plain_sql_on(case: dict, warehouse: str) -> str | None:
    """The plain SQL to print in a report: the dialect's own text where the case carries one."""
    by = (case.get("sql_by_warehouse") or {}).get(warehouse)
    return by or (case.get("expect") or {}).get("sql")


def package_warehouse(name: str) -> str:
    """The warehouse a package folder names in package.yml; "duckdb" when the file cannot say."""
    path = PACKAGES / name / "package.yml"
    try:
        doc = read_yaml(path)
    except (OSError, yaml.YAMLError):
        return "duckdb"
    value = doc.get("warehouse") if isinstance(doc, dict) else None
    return value if isinstance(value, str) else "duckdb"


def package_connection(name: str) -> dict | None:
    """The connection: map of a package's package.yml, or None."""
    try:
        doc = read_yaml(PACKAGES / name / "package.yml")
    except (OSError, yaml.YAMLError):
        return None
    value = doc.get("connection") if isinstance(doc, dict) else None
    return value if isinstance(value, dict) else None


def _texts(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for inner in value.values():
            yield from _texts(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _texts(inner)


def placeholders_of(case: dict) -> set[str]:
    """The {words} the runner must fill in for this case."""
    import re

    found: set[str] = set()
    sources = [
        (case.get("args") or {}).get("connection"),
        call_map(case).get("connection") if case.get("kind") != "query" else None,
        (case.get("setup") or {}).get("env"),
        (case.get("expect") or {}).get("nowhere_in_reply"),
    ]
    for source in sources:
        for text in _texts(source):
            found.update(re.findall(r"\{([a-z_]+)\}", text))
    return found


def uses_executor(case: dict) -> bool:
    """Whether the case passes an executor as connection= ({$executor: {...}})."""
    spec = (
        (case.get("args") or {}).get("connection")
        if case.get("kind") == "query"
        else call_map(case).get("connection")
    )
    return isinstance(spec, dict) and set(spec) == {"$executor"}


def runs_here(
    case: dict, warehouse: str, datasets: dict[str, dict], loaded: set[str] | None
) -> tuple[bool, str]:
    """Whether a case is asked on this warehouse, and if not, why not, in one plain line.

    loaded: the datasets the warehouse configuration lists for postgres or clickhouse; None on DuckDB.
    A dataset's second database there is listed as "<dataset>#<name>" (warehouses.py, loaded).
    """
    dataset = case.get("dataset")
    datasets.get(dataset) if dataset else None
    why_not = (case.get("not_asked_on") or {}).get(warehouse)
    if why_not:  # The case's own word: not asked of this warehouse
        return False, f"not asked on {warehouse}: " + " ".join(str(why_not).split())
    needs = case["kind"] in NEEDS_CONNECTION and dataset is not None
    setup = case.get("setup") or {}
    if setup.get("once_per_warehouse") and warehouse not in OTHER_WAREHOUSES:
        return (
            False,
            "read from a warehouse's own log, once per warehouse: run with SR_CASES_WAREHOUSE set to postgres or clickhouse",
        )
    if setup.get("other_process") == "holds_read_only" and warehouse != "duckdb":
        return False, "a DuckDB case: a second process holds the file read-only"
    own = package_warehouse(case["package"])
    if needs and own != "duckdb" and own != warehouse:
        return False, f"its package is written for {own}: run with SR_CASES_WAREHOUSE={own}"
    words = placeholders_of(case)
    if (
        any(word.startswith("pg_") or word == "closed_port" for word in words)
        and warehouse != "postgres"
    ):
        return False, "its connection is a PostgreSQL one: run with SR_CASES_WAREHOUSE=postgres"
    if uses_executor(case) and warehouse != "duckdb":
        return False, "its connection is an executor over the dataset's DuckDB file: a DuckDB case"
    variant = setup.get("pg_database")
    if (
        variant
        and warehouse == "postgres"
        and needs
        and loaded is not None
        and f"{dataset}#{variant}" not in loaded
    ):
        return False, (
            f"dataset {dataset} has no {variant} database in the warehouse configuration. "
            "The case is never asked on the ordinary one there"
        )
    if (
        case["kind"] == "load"
        and warehouse in OTHER_WAREHOUSES
        and own == "duckdb"
        and "path" in (package_connection(case["package"]) or {})
    ):
        # Off DuckDB the engine is given a copy whose warehouse: line names that warehouse; a connection:
        # map that names a DuckDB file would then be read against another warehouse's options.
        return False, "its package.yml names a DuckDB file: a DuckDB case"
    if needs and warehouse in OTHER_WAREHOUSES:
        if words & {"dataset_path", "missing_dir", "existing_dir", "missing_file"}:
            return False, "its connection names a DuckDB file: a DuckDB case"
        if own == "duckdb" and "path" in (package_connection(case["package"]) or {}):
            return False, "its package.yml names a DuckDB file: a DuckDB case"
        if loaded is not None and dataset not in loaded:
            return (
                False,
                f"dataset {dataset} is not loaded on {warehouse} (the warehouse configuration does not list it)",
            )
    return True, ""


def fingerprint_problems(name: str, entry: dict) -> tuple[list[str], pathlib.Path | None]:
    """What does not hold of one dataset's fingerprint, and its file.

    Frozen data: the sha256 of the file, as datasets.yml froze it. A dataset the suite builds: the
    checksum of each of its sources and the digest of each table's rows, as its dataset.yml holds them.
    """
    from . import datasets as dataset_tool

    problems: list[str] = []
    path = entry.get("path")
    if path is None or not pathlib.Path(path).exists():
        return [f"{name}: its file is not there ({path})"], None
    path = pathlib.Path(path)
    if entry.get("frozen") and entry.get("sha256"):
        if common.sha256_file(path) != entry["sha256"]:
            problems.append(
                f"{name}: the file's sha256 is not the one frozen in datasets.yml ({path})"
            )
        return problems, path
    if entry.get("tables") is None:
        problems.append(f"{name}: tables was never written")
    elif dataset_tool.table_fingerprints(entry) != entry["tables"]:
        problems.append(f"{name}: its rows differ from the fingerprint in its dataset.yml")
    return problems, path
