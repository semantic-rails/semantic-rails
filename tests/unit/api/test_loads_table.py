"""`loads:` in package.yml and `as_of: loads` in a model file, with no warehouse."""

import datetime as dt
from typing import get_args

import pytest

from semantic_rails import query, render_text
from semantic_rails._load_dates import loads_statement, read_load_dates
from semantic_rails.loader import load_package_texts
from semantic_rails.shapes import Warehouse

LOADS = "loads: {table: pipeline_loads, name: table_name, from: loaded_from, through: loaded_to}"
CALL = {
    "metrics": ["parcels"],
    "time": {"from": "2026-09", "to": "2026-11", "grain": "month", "fill": "zero"},
}


def load(loads=LOADS, as_of="as_of: loads", warehouse="duckdb"):
    return load_package_texts(
        {
            "package.yml": f"package: post\nwarehouse: {warehouse}\nschema: post\n{loads}\n",
            "graph.yml": "entities: []",
            "models/events.yml": f"""table: events
{as_of}
clocks: [sent]
measures: {{parcels: count()}}
""",
        }
    )


def test_only_a_package_that_declares_a_loads_table_has_another_revision():
    plain = load("", "").package
    declared, used = load(as_of="").package, load().package
    assert len({plain.revision, declared.revision, used.revision}) == 3
    other = load(LOADS.replace("loaded_to", "loaded_until")).package
    assert other.revision != used.revision == load().package.revision


@pytest.mark.parametrize(
    "loads, as_of, code, said",
    [
        ("", "as_of: loads", "loads_not_declared", "add loads:"),
        ("loads: {table: t, name: n}", "", "missing_key", "through"),
        ("loads: {table: t, through: d}", "", "missing_key", "name"),
        ("loads: {name: n, through: d}", "", "missing_key", "table"),
        ("loads: {table: t, name: n, through: d, until: e}", "", "unknown_key", "until"),
        ("loads: {table: t, name: max(n), through: d}", "", "bad_value", "loads.name"),
        ("loads: pipeline_loads", "", None, "loads"),
        (LOADS, "as_of: load", "bad_value", "YYYY-MM-DD"),
        (LOADS, "as_of: pipeline_loads", "bad_value", "YYYY-MM-DD"),
    ],
)
def test_a_wrong_declaration_is_refused_with_its_fix(loads, as_of, code, said):
    result = load(loads, as_of)
    assert result.package is None
    found = [f for f in result.findings if f.severity == "error"]
    assert code is None or [f.code for f in found] == [code]
    assert said in " ".join(f"{f.problem} {f.fix}" for f in found)


@pytest.mark.parametrize("warehouse", get_args(Warehouse))
def test_a_dry_run_lists_the_read_and_opens_nothing(warehouse, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a dry run opened a connection")

    monkeypatch.setattr("semantic_rails._connection.opened", refuse)
    package = load(warehouse=warehouse).package
    reply = query(package, CALL, dry_run=True)
    assert (reply.verdict, reply.statement_sent) == ("defined", False), reply.message
    assert [other.for_ for other in reply.sql_also].count("coverage") == 1
    (read,) = [other.sql for other in reply.sql_also if other.for_ == "coverage"]
    assert "pipeline_loads" in read and "'events'" in read
    assert reply.tables_read["post.pipeline_loads"] == ["loaded_from", "loaded_to", "table_name"]
    # no day is made up, and the reason each is null is that nothing ran
    assert reply.time.coverage_through is None and reply.time.as_of is None
    assert reply.time.measures[0].declared_through is None
    assert reply.null_reasons["time.measures[].declared_through"] == "dry_run"
    assert "loads table" in reply.message
    assert "The loads table was not read" in render_text(reply)


def test_a_dated_model_beside_a_loads_table_reads_nothing_from_it():
    reply = query(load(as_of="as_of: 2026-10-17").package, CALL, dry_run=True)
    assert str(reply.time.measures[0].declared_through) == "2026-10-17"
    assert not any(other.for_ == "coverage" for other in reply.sql_also)
    assert list(reply.tables_read) == ["post.events"]


@pytest.mark.parametrize(
    "warehouse, schema, table, same",
    [
        ("duckdb", "post", "events", True),
        ("duckdb", "post", "post.events", True),
        ("duckdb", "post", "EVENTS", True),
        ("duckdb", "post", "Post.Events", True),
        ("duckdb", "post", "file.post.events", True),
        ("duckdb", "file.post", "post.events", True),
        ("duckdb", "post", "events_daily", True),  # a rollup table of the model
        ("duckdb", "post", "other.events", False),
        ("duckdb", "post", "file.other.events", False),
        ("duckdb", "post", "loads", False),
        # DuckDB reads file.events as file.main.events
        ("duckdb", "main", "file.events", True),
        ("duckdb", "file", "file.main.events", True),
        ("postgres", "main", "file.events", False),
        ("postgres", "post", "`events`", True),
        ("bigquery", "project.post", "post.events", True),
        ("bigquery", "post", "`project.post.events`", True),
        ("snowflake", "POST", "db.post.events", True),
        ("snowflake", "db.post", "other.post.events", False),
    ],
)
def test_the_loads_table_is_a_table_of_its_own(warehouse, schema, table, same):
    result = load_package_texts(
        {
            "package.yml": f"package: post\nwarehouse: {warehouse}\nschema: {schema}\n"
            f"loads: {{table: '{table}', name: n, through: d}}\n",
            "graph.yml": "entities: []",
            "models/events.yml": """table: events
clocks: [sent]
measures: {parcels: count()}
rollups:
  events_daily: {grain: day, clock: sent, date: day, measures: {parcels: n}}
""",
        }
    )
    errors = [f for f in result.findings if f.severity == "error"]
    if not same:
        assert errors == [] and result.package is not None
        return
    (found,) = errors
    assert (found.code, found.file, found.line) == ("loads_table_is_a_model", "package.yml", 4)
    assert "must be a separate table from model tables" in found.problem
    assert "events" in found.problem and "models/events.yml" in found.problem


D1, D2 = dt.date(2026, 1, 1), dt.date(2026, 2, 1)


@pytest.mark.parametrize(
    "row, text_days, warehouse, expected",
    [
        (("events", 1, D1, D2), False, "duckdb", (D1, D2)),
        (("events", 1, None, D2), False, "duckdb", (None, D2)),
        (("events", 1, D2, D2), False, "duckdb", (D2, D2)),
        (("events", 1, "2026-01-01", "2026-02-01"), True, "duckdb", (D1, D2)),
        (("events", 1, "2026-01-01", "2026-02-01"), False, "duckdb", None),
        (("events", 1, None, "2026-02-30"), True, "duckdb", None),
        (("events", 1, D1, None), False, "duckdb", None),
        (("events", 2, D1, D2), False, "duckdb", None),
        (("events", 1, D2, D1), False, "duckdb", None),
        (("events", 1, "soon", D2), True, "duckdb", None),
        (("events", 1, None, dt.datetime(2026, 2, 1)), False, "duckdb", None),
        (("events", 1, None, 20260201), True, "duckdb", None),
        (("event", 1, D1, D2), False, "duckdb", None),
        ((None, 1, D1, D2), False, "duckdb", None),
        (("events", 1, None, dt.date(1899, 12, 31)), False, "clickhouse", None),
        (
            ("events", 1, None, dt.date(1899, 12, 31)),
            False,
            "duckdb",
            (None, dt.date(1899, 12, 31)),
        ),
    ],
)
def test_only_one_clear_row_gives_a_model_its_days(row, text_days, warehouse, expected):
    loaded = load(warehouse=warehouse).package._loaded
    names = ["loads_table", "loads_rows", "loads_from", "loads_through"]
    dates = read_load_dates(loaded, ["events"], names, [row], text_days=text_days)
    assert dates.covered.get("events") == expected
    assert dates.unknown == (frozenset({"events"}) if expected is None else frozenset())
    assert loads_statement(loaded, ["events"]).purposes == {"coverage"}
