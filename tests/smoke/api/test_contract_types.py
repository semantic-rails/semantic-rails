"""The public API: the contract door's column types read from a DuckDB file (the smoke tests: it writes
DuckDB files and package folders, and the engine opens them).

Each test builds a small package of its own, the shape the reviewer's probe used: one model `events` on
`analytics.fct_events` (`event_id` its key, `occurred_at` its clock, `tenant_id` and `local_time` dimensions),
whose `connection:` names a DuckDB file beside the package folder.

- "a catalog type's spelling, `timestamp_tz` and lower case": a `BIGINT`, `UUID`, `TIMESTAMPTZ` and
  `TIMESTAMP` column is `bigint`, `uuid`, `timestamp_tz` and `timestamp`, on a table and on a view.
- "the catalog matched without regard to letter case": with the schema, the table and its columns
  written in capitals in the catalog, every column is still found and typed.
- "a table the catalog lacks: columns kept, unchecked and untyped".
- "a column a found table lacks: dropped (rule F)", the others still typed.
- "nothing created at a missing DuckDB path, and an existing file's bytes unchanged" (read-only, no
  rows read): with no file at the path the export returns with no `data_type` and no file appears
  ("never fails for want of a connection"); with a file, its bytes are the same after a typed
  export.
- "a DuckDB file whose macro shadows a builtin the catalog read uses: the export returns with no types, for each
  of `duckdb_columns`, `current_database` and `lower`" ("including a map whose connection cannot
  open: types are left out"): the export returns, no column carries a type, and the file's bytes are unchanged.
"""

from __future__ import annotations

import hashlib
import importlib.util
import pathlib

import pytest

pytestmark = pytest.mark.smoke

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON = DATA / "pigeon"
DDL = (
    "CREATE SCHEMA analytics; CREATE TABLE analytics.source_events "
    "(event_id BIGINT, tenant_id UUID, occurred_at TIMESTAMPTZ, local_time TIMESTAMP)"
)
TYPES = {
    "event_id": "bigint",
    "tenant_id": "uuid",
    "occurred_at": "timestamp_tz",
    "local_time": "timestamp",
}


def _duckdb():
    if importlib.util.find_spec("duckdb") is None:
        pytest.fail("the smoke tests need duckdb")
    import duckdb

    return duckdb


def _package(where: pathlib.Path, *, table: str = "fct_events") -> pathlib.Path:
    """A package folder `where/pkg` whose connection names `where/warehouse.duckdb`."""
    pkg = where / "pkg"
    (pkg / "models").mkdir(parents=True)
    (pkg / "package.yml").write_text(
        f"package: typed_contract\nwarehouse: duckdb\nschema: analytics\nconnection:\n"
        f"  path: {where / 'warehouse.duckdb'}\n",
        encoding="utf-8",
    )
    (pkg / "graph.yml").write_text("entities: [event]\n", encoding="utf-8")
    (pkg / "models" / "events.yml").write_text(
        f"table: {table}\nkeys:\n  event_id: primary event\nclocks: [occurred_at]\n"
        "dimensions: [tenant_id, local_time]\nmeasures:\n  events: count()\n",
        encoding="utf-8",
    )
    return pkg


def _build(duckdb, path: pathlib.Path, *statements: str) -> None:
    con = duckdb.connect(str(path))
    try:
        for statement in statements:
            con.execute(statement)
    finally:
        con.close()


def _columns(doc: dict, model: str = "events") -> dict:
    (row,) = [
        r for r in doc["semantic"]["packages"][0]["resources"] if r["semantic_model_id"] == model
    ]
    return {c["name"]: c.get("data_type") for c in row["columns"]}


def _export(pkg: pathlib.Path) -> dict:
    from semantic_rails.contracts import export_semantic_contract

    return export_semantic_contract(pkg)


def _digest(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("kind", ["TABLE", "VIEW"])
def test_a_columns_type_is_the_catalogs_spelled_in_lower_case(tmp_path, kind):
    duckdb = _duckdb()
    pkg = _package(tmp_path)
    _build(
        duckdb,
        tmp_path / "warehouse.duckdb",
        DDL,
        f"CREATE {kind} analytics.fct_events AS SELECT * FROM analytics.source_events",
    )
    assert _columns(_export(pkg)) == TYPES


def test_the_catalog_is_matched_without_regard_to_letter_case(tmp_path):
    duckdb = _duckdb()
    pkg = _package(tmp_path)
    _build(
        duckdb,
        tmp_path / "warehouse.duckdb",
        'CREATE SCHEMA "ANALYTICS"',
        'CREATE TABLE "ANALYTICS"."FCT_EVENTS" ("EVENT_ID" BIGINT, '
        '"TENANT_ID" UUID, "OCCURRED_AT" TIMESTAMPTZ, "LOCAL_TIME" TIMESTAMP)',
    )
    assert _columns(_export(pkg)) == TYPES


def test_a_table_the_catalog_lacks_keeps_its_columns_unchecked_and_untyped(tmp_path):
    # "When the catalog was read and a table is not in it, that table's columns are kept, unchecked
    # and untyped"
    duckdb = _duckdb()
    pkg = _package(tmp_path, table="missing_events")
    _build(duckdb, tmp_path / "warehouse.duckdb", DDL)
    assert _columns(_export(pkg)) == {name: None for name in TYPES}


def test_a_column_a_found_table_lacks_is_dropped_and_the_others_are_typed(tmp_path):
    # rule F: "A column that does not exist is still dropped"
    duckdb = _duckdb()
    pkg = _package(tmp_path)
    _build(
        duckdb,
        tmp_path / "warehouse.duckdb",
        "CREATE SCHEMA analytics",
        "CREATE TABLE analytics.fct_events (event_id BIGINT, occurred_at TIMESTAMPTZ, local_time TIMESTAMP)",
    )
    assert _columns(_export(pkg)) == {k: v for k, v in TYPES.items() if k != "tenant_id"}


def test_no_file_is_created_at_a_duckdb_path_where_there_is_none(tmp_path):
    # read-only, "it reads no rows"; "never fails for want of a connection"
    _duckdb()
    pkg = _package(tmp_path)
    assert _columns(_export(pkg)) == {name: None for name in TYPES}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pkg"]


def test_a_typed_export_leaves_the_duckdb_files_bytes_unchanged(tmp_path):
    duckdb = _duckdb()
    pkg = _package(tmp_path)
    db = tmp_path / "warehouse.duckdb"
    _build(
        duckdb,
        db,
        DDL,
        "CREATE TABLE analytics.fct_events AS SELECT * FROM analytics.source_events",
    )
    before, files = _digest(db), sorted(p.name for p in tmp_path.iterdir())
    assert _columns(_export(pkg)) == TYPES
    assert _digest(db) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == files


@pytest.mark.parametrize("shadow", ["duckdb_columns", "current_database", "lower"])
def test_a_file_whose_macro_shadows_a_builtin_the_catalog_read_uses_gives_an_export_with_no_types(
    tmp_path, shadow
):
    duckdb = _duckdb()
    pkg = _package(tmp_path)
    db = tmp_path / "warehouse.duckdb"
    arguments = "x" if shadow == "lower" else ""
    body = "TABLE SELECT 'file_macro' AS sentinel" if shadow == "duckdb_columns" else "'file_macro'"
    _build(
        duckdb,
        db,
        DDL,
        "CREATE TABLE analytics.fct_events AS SELECT * FROM analytics.source_events",
        f"CREATE MACRO {shadow}({arguments}) AS {body}",
    )
    before = _digest(db)
    assert _columns(_export(pkg)) == {name: None for name in TYPES}
    assert _digest(db) == before
