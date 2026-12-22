"""The wall time of a clock of each type, by the SQL each hosted warehouse is sent, run on DuckDB.

No hosted warehouse is asked: a macro stands in for each function DuckDB does not have, by its
documented meaning, and `typeof` gives the name the warehouse gives the type. So these hold the
rule each statement writes, and not what a warehouse makes of it.
"""

from __future__ import annotations

import datetime as dt

import duckdb
import pytest

from semantic_rails import query
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlField, SqlIdentifier, SqlSelect, SqlTableRef

# Each type of clock: its name as the warehouse's type test gives it, and DuckDB's type.
TYPES = {
    "snowflake": {
        "DATE": "DATE",
        "TIMESTAMP_NTZ": "TIMESTAMP",
        "TIMESTAMP_LTZ": "TIMESTAMPTZ",
        "TIMESTAMP_TZ": "TIMESTAMPTZ",
    },
    "bigquery": {"DATE": "DATE", "DATETIME": "TIMESTAMP", "TIMESTAMP": "TIMESTAMPTZ"},
    "databricks": {
        "date": "DATE",
        "timestamp_ntz": "TIMESTAMP",
        "TIMESTAMP_NTZ(9)": "TIMESTAMP",
        "timestamp": "TIMESTAMPTZ",
        "TIMESTAMP(9)": "TIMESTAMPTZ",
    },
    "athena": {
        "date": "DATE",
        "timestamp(3)": "TIMESTAMP",
        "timestamp(6)": "TIMESTAMP",
        "timestamp(3) with time zone": "TIMESTAMPTZ",
        "timestamp(6) with time zone": "TIMESTAMPTZ",
    },
}
# DuckDB's `timezone(zone, x)` shows an instant in the zone, as a time with no zone, and reads a
# plain timestamp as a time in the zone.
MACROS = {
    "snowflake": [
        "to_variant(x) AS x",
        "convert_timezone(zone, x) AS timezone(zone, CAST(x AS TIMESTAMPTZ)), "
        "(source, zone, x) AS timezone(zone, timezone(source, x))",
    ],
    "bigquery": ["datetime(x, zone) AS timezone(zone, timezone('UTC', x))"],
    "databricks": [
        "substring_index(x, mark, n) AS split_part(x, mark, n)",
        "unix_micros(x) AS epoch_us(x)",
        "make_dt_interval(d, h, m, s) AS to_microseconds(CAST(s * 1000000 AS BIGINT))",
        "convert_timezone(source, zone, x) AS timezone(zone, timezone(source, x))",
    ],
    "athena": [
        "with_timezone(x, zone) AS timezone(zone, x)",
        "at_timezone(x, zone) AS timezone(zone, x)",
    ],
}
# A zone that is neither UTC nor the package's, where a warehouse's session can have one.
SESSION = {"snowflake": "Asia/Tokyo", "databricks": "Asia/Tokyo"}


@pytest.fixture
def stand_in():
    with duckdb.connect() as db:

        def set_up(warehouse, type_name):
            db.execute(f"SET TimeZone = '{SESSION.get(warehouse, 'UTC')}'")
            db.execute("CREATE TYPE TIMESTAMP_NTZ AS TIMESTAMP")
            db.execute("CREATE TYPE TIMESTAMP_LTZ AS TIMESTAMPTZ")
            for macro in (*MACROS[warehouse], f"typeof(x) AS '{type_name}'"):
                db.execute(f"CREATE MACRO {macro}")
            return db

        yield set_up


@pytest.mark.parametrize(
    ("warehouse", "type_name", "column_type"),
    [(name, kind, held) for name, kinds in TYPES.items() for kind, held in kinds.items()],
)
def test_a_clock_of_each_type_gives_its_wall_time(stand_in, warehouse, type_name, column_type):
    wall = dialect_for_warehouse(warehouse).wall_time(
        SqlIdentifier(["c", "held_at"]), "America/Denver"
    )
    read = SqlSelect(select=[SqlField(wall, "wall")], from_table=SqlTableRef("clocks", "c"))
    db = stand_in(warehouse, type_name)
    db.execute(f"CREATE TABLE clocks (held_at {column_type})")
    # one moment of winter and one of summer time, and a blank
    if column_type == "DATE":
        stored, expected = "('2026-02-01'), ('2026-07-01')", [(2, 1, 0), (7, 1, 0)]
    elif column_type == "TIMESTAMP":
        stored = "('2026-02-01 03:00:00'), ('2026-07-01 03:00:00')"
        expected = [(1, 31, 20), (6, 30, 21)]
    else:
        stored = "('2026-02-01 05:00:00+02'), ('2026-07-01 05:00:00+02')"
        expected = [(1, 31, 20), (6, 30, 21)]
    db.execute(f"INSERT INTO clocks VALUES {stored}, (NULL)")
    found = [row[0] for row in db.execute(render_statement(read, warehouse).sql).fetchall()]
    assert found == [*(dt.datetime(2026, *at) for at in expected), None]


@pytest.mark.parametrize("warehouse", ["snowflake", "athena"])
def test_a_date_on_the_first_of_a_month_is_in_that_month(
    stand_in, package_writer, tmp_path, warehouse
):
    """The whole statement, on the two warehouses whose other SQL DuckDB runs as written."""
    package = package_writer(
        tmp_path / "days",
        warehouse,
        "main",
        graph="entities: []\n",
        models={"bills": "table: bills\nclocks: [billed_on]\nmeasures: {billed: sum(amount)}\n"},
        timezone="America/Denver",
    )
    time = {"from": "2026-01", "to": "2026-02", "grain": "month", "now": "2026-03-05T12:00:00Z"}
    sql = query(package, {"metrics": ["billed"], "time": time}, dry_run=True).sql
    db = stand_in(warehouse, "DATE")
    db.execute("CREATE TABLE bills (billed_on DATE, amount INTEGER)")
    db.execute("INSERT INTO bills VALUES ('2026-01-01', 1), ('2026-02-01', 2), ('2026-03-01', 4)")
    assert [(row[0].month, row[1]) for row in db.execute(sql).fetchall()] == [(1, 1), (2, 2)]
