"""The wall time of a clock of each type, by the SQL each hosted warehouse is sent, run on DuckDB.

No hosted warehouse is asked: a macro stands in for each function DuckDB does not have, by its
documented meaning, and `typeof` gives the name the warehouse gives the type. So these hold the
rule each statement writes, and not what a warehouse makes of it.
"""

from __future__ import annotations

import datetime as dt
import re

import duckdb
import pytest

from semantic_rails import query
from semantic_rails.dialects import dialect_for_warehouse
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
    "bigquery": ["datetime(x, zone) AS timezone(zone, CAST(x AS TIMESTAMPTZ))"],
    "databricks": [
        "substring_index(x, mark, n) AS split_part(x, mark, n)",
        "unix_micros(x) AS epoch_us(x)",
        "make_dt_interval(d, h, m, s) AS to_microseconds(CAST(s * 1000000 AS BIGINT))",
        "convert_timezone(source, zone, x) AS timezone(zone, timezone(source, CAST(x AS TIMESTAMP)))",
    ],
    "athena": [
        "with_timezone(x, zone) AS timezone(zone, x)",
        # An instant shown in UTC is its time there. One shown in another zone is read for that
        # zone's offset alone, which stands here as a time that long after 1970: Athena casts such
        # an instant to its time in UTC, so a statement that casts one gives a wrong wall time.
        "at_timezone(x, zone) AS CASE WHEN zone = 'UTC' THEN timezone('UTC', x) "
        "ELSE TIMESTAMP '1970-01-01' + (timezone(zone, x) - timezone('UTC', x)) END",
        "timezone_hour(x) AS epoch(x)::BIGINT // 3600",
        "timezone_minute(x) AS (epoch(x)::BIGINT % 3600) // 60",
        "date_add(unit, n, x) AS x + to_minutes(n)",
    ],
}
# A zone that is neither UTC nor the package's, where a warehouse's session can have one.
SESSION = {"snowflake": "Asia/Tokyo", "databricks": "Asia/Tokyo"}


@pytest.fixture
def stand_in():
    with duckdb.connect() as db:

        def set_up(warehouse, type_name, session=None):
            db.execute(f"SET TimeZone = '{session or SESSION.get(warehouse, 'UTC')}'")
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
def test_a_clock_of_each_type_gives_its_wall_time(
    hosted_sql_on_duckdb, stand_in, warehouse, type_name, column_type
):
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
    found = [row[0] for row in db.execute(hosted_sql_on_duckdb(read, warehouse)).fetchall()]
    assert found == [*(dt.datetime(2026, *at) for at in expected), None]


@pytest.mark.parametrize(
    ("warehouse", "type_name", "column_type", "session"),
    [
        (name, kind, held, session)
        for name, kinds in TYPES.items()
        for kind, held in kinds.items()
        # the package's own zone too, where a warehouse's session can have one
        for session in ([SESSION[name], "America/Denver"] if name in SESSION else ["UTC"])
    ],
)
def test_a_clock_of_each_type_gives_its_moment_in_utc(
    hosted_sql_on_duckdb, stand_in, warehouse, type_name, column_type, session
):
    """A dated lookup compares two moments by this (`SqlDialect.utc_time`): a plain timestamp as
    stored, an instant in UTC whatever the session's zone, and a date as blank. In Denver the
    clocks go back at 08:00 UTC on 1 November 2026: 07:40 and 08:30 UTC show 01:40 and then
    01:30, and their moments keep their order where their wall times do not."""
    dialect = dialect_for_warehouse(warehouse)
    column = SqlIdentifier(["c", "held_at"])
    fields = [
        SqlField(dialect.utc_time(column), "moment"),
        SqlField(dialect.wall_time(column, "America/Denver"), "wall"),
    ]
    read = SqlSelect(select=fields, from_table=SqlTableRef("clocks", "c"))
    db = stand_in(warehouse, type_name, session)
    db.execute(f"CREATE TABLE clocks (n INTEGER, held_at {column_type})")
    if column_type == "DATE":
        stored, moments = "(1, '2026-11-01'), (2, '2026-11-01')", [None, None]
    else:
        end = "+00" if column_type == "TIMESTAMPTZ" else ""
        stored = f"(1, '2026-11-01 07:40:00{end}'), (2, '2026-11-01 08:30:00{end}')"
        moments = [dt.datetime(2026, 11, 1, 7, 40), dt.datetime(2026, 11, 1, 8, 30)]
    db.execute("SET TimeZone = 'UTC'")  # the rows are written in UTC, and read in the session's
    db.execute(f"INSERT INTO clocks VALUES {stored}, (3, NULL)")
    db.execute(f"SET TimeZone = '{session}'")
    found = db.execute(hosted_sql_on_duckdb(read, warehouse) + " ORDER BY c.n").fetchall()
    assert [row[0] for row in found] == [*moments, None]
    if column_type != "DATE":
        # the later moment shows the earlier clock
        assert found[0][1] == dt.datetime(2026, 11, 1, 1, 40)
        assert found[1][1] == dt.datetime(2026, 11, 1, 1, 30)


# What a UTC package counts of bills of 1, 2, 4 and 8 in January and February: a clock of each
# type, and the zone of the session. The engine's own session is in UTC. In another zone, which
# only a host's executor can have, a plain timestamp and a date give the same answer, and an
# instant is counted on its day in that zone.
IN_UTC = [
    ("DATE", "UTC", {1: 4, 2: 3}),
    ("DATE", "America/Los_Angeles", {1: 4, 2: 3}),
    ("TIMESTAMP", "UTC", {1: 4, 2: 3}),
    ("TIMESTAMP", "America/Los_Angeles", {1: 4, 2: 3}),
    ("TIMESTAMPTZ", "UTC", {1: 4, 2: 3}),
    ("TIMESTAMPTZ", "America/Los_Angeles", {1: 1, 2: 10}),
]


@pytest.mark.parametrize(("column_type", "session", "expected"), IN_UTC)
def test_in_utc_snowflake_counts_a_row_in_the_window_that_holds_its_month(
    package_writer, tmp_path, column_type, session, expected
):
    package = package_writer(
        tmp_path / "days",
        "snowflake",
        "main",
        graph="entities: []\n",
        models={"bills": "table: bills\nclocks: [billed_on]\nmeasures: {billed: sum(amount)}\n"},
    )
    time = {"from": "2026-01", "to": "2026-02", "grain": "month", "now": "2026-03-05T12:00:00Z"}
    result = query(package, {"metrics": ["billed"], "time": time}, dry_run=True)
    (latest,) = (s.sql for s in result.sql_also if s.for_ == "data_through")
    with duckdb.connect() as db:
        db.execute("CREATE TYPE TIMESTAMP_NTZ AS TIMESTAMP")
        db.execute("CREATE TYPE TIMESTAMP_LTZ AS TIMESTAMPTZ")
        db.execute("SET TimeZone = 'UTC'")
        db.execute(f"CREATE TABLE bills (billed_on {column_type}, amount INTEGER)")
        db.execute(
            "INSERT INTO bills SELECT CAST(moment AS TIMESTAMPTZ), amount FROM (VALUES "
            "('2026-02-01 03:00:00+00', 1), ('2026-02-28 23:00:00+00', 2), "
            "('2026-01-01 04:00:00+00', 4), ('2026-03-01 01:00:00+00', 8)) AS stored(moment, amount)"
        )
        db.execute(f"SET TimeZone = '{session}'")
        assert {month.month: billed for month, billed in db.execute(result.sql).fetchall()} == (
            expected
        )
        ((last,),) = db.execute(latest).fetchall()
    in_march = column_type != "TIMESTAMPTZ" or session == "UTC"
    assert last.date() == (dt.date(2026, 3, 1) if in_march else dt.date(2026, 2, 28))


# The same bills on the two warehouses whose sessions the engine opens in UTC for a package of any
# zone: the package's zone, the clock's type, and what each month counts.
ON_OWN_DAY, IN_DENVER = {1: 4, 2: 3}, {1: 1, 2: 10}
SESSION_IN_UTC = [
    ("UTC", "DATE", ON_OWN_DAY),
    ("UTC", "TIMESTAMP", ON_OWN_DAY),
    ("UTC", "TIMESTAMPTZ", ON_OWN_DAY),
    ("America/Denver", "DATE", ON_OWN_DAY),
    ("America/Denver", "TIMESTAMP", IN_DENVER),
    ("America/Denver", "TIMESTAMPTZ", IN_DENVER),
]
# How each names the types, and the parts of its SQL that DuckDB writes otherwise. TIMESTAMP is an
# instant on both.
TYPE_NAMES = {
    "bigquery": {"DATE": "DATE", "TIMESTAMP": "DATETIME", "TIMESTAMPTZ": "TIMESTAMP"},
    "databricks": {"DATE": "date", "TIMESTAMP": "timestamp_ntz", "TIMESTAMPTZ": "timestamp"},
}
# DuckDB's names, to the names BigQuery gives the types.
BIGQUERY_NAMES = {
    "DATE": "DATE",
    "TIMESTAMP": "DATETIME",
    "TIMESTAMP WITH TIME ZONE": "TIMESTAMP",
}
AS_DUCKDB = [
    ("`", '"'),
    (" AS TIMESTAMP)", " AS TIMESTAMPTZ)"),
    (" AS DATETIME)", " AS TIMESTAMP)"),
]


def _as_duckdb(sql):
    for theirs, ours in AS_DUCKDB:
        sql = sql.replace(theirs, ours)
    return re.sub(r", (DAY|MONTH)\)", r", '\1')", sql)  # BigQuery's part is a keyword


def _billed(stand_in, package, warehouse, column_type, session, grain="month", stored=None):
    """What the page of `billed` gives, by the month (or the day) of its period."""
    time = {"from": "2026-01", "to": "2026-02", "grain": grain, "now": "2026-03-20T12:00:00Z"}
    if stored is not None:
        time |= {"from": "2026-03", "to": "2026-03"}
    sql = query(package, {"metrics": ["billed"], "time": time}, dry_run=True).sql
    sql = _as_duckdb(sql)
    db = stand_in(warehouse, TYPE_NAMES[warehouse][column_type], "UTC")
    db.execute("CREATE MACRO datetime_trunc(x, part) AS date_trunc(part, x)")
    db.execute(f"CREATE TABLE bills (billed_on {column_type}, amount INTEGER)")
    rows = stored or (
        "('2026-02-01 03:00:00+00', 1), ('2026-02-28 23:00:00+00', 2), "
        "('2026-01-01 04:00:00+00', 4), ('2026-03-01 01:00:00+00', 8)"
    )
    db.execute(
        "INSERT INTO bills SELECT CAST(moment AS TIMESTAMPTZ), amount "
        f"FROM (VALUES {rows}) AS stored(moment, amount)"
    )
    db.execute(f"SET TimeZone = '{session}'")
    return {getattr(at, grain): billed for at, billed in db.execute(sql).fetchall()}


@pytest.fixture
def bills_in(package_writer, tmp_path):
    def write(warehouse, zone):
        model = "table: bills\nclocks: [billed_on]\nmeasures: {billed: sum(amount)}\n"
        return package_writer(
            tmp_path / "days",
            warehouse,
            "main",
            graph="entities: []\n",
            models={"bills": model},
            timezone=zone,
        )

    return write


@pytest.mark.parametrize(("zone", "column_type", "expected"), SESSION_IN_UTC)
@pytest.mark.parametrize("warehouse", TYPE_NAMES)
def test_the_sql_is_right_in_a_session_in_utc(
    stand_in, bills_in, warehouse, zone, column_type, expected
):
    found = _billed(stand_in, bills_in(warehouse, zone), warehouse, column_type, "UTC")
    assert found == expected


@pytest.mark.parametrize("warehouse", TYPE_NAMES)
def test_another_default_would_count_an_instant_in_another_month(stand_in, bills_in, warehouse):
    """Why the engine names the zone: here an administrator made Los Angeles the default."""
    package = bills_in(warehouse, "UTC")
    found = _billed(stand_in, package, warehouse, "TIMESTAMPTZ", "America/Los_Angeles")
    assert found == {1: 1, 2: 10} != ON_OWN_DAY


def test_bigquery_reads_a_plain_timestamp_in_utc_and_not_in_the_package_zone(stand_in, bills_in):
    """Why UTC and not the package's zone: CAST(x AS TIMESTAMP) reads a DATETIME in the default."""
    package = bills_in("bigquery", "America/Denver")
    found = _billed(stand_in, package, "bigquery", "TIMESTAMP", "America/Denver")
    assert found == ON_OWN_DAY != IN_DENVER


# A bill and a payment of 1 to 8, of clocks of two types, and what each month counts of both.
TWO_CLOCKS = [
    ("UTC", "DATE", "TIMESTAMPTZ", ON_OWN_DAY, ON_OWN_DAY),
    ("UTC", "TIMESTAMP", "TIMESTAMPTZ", ON_OWN_DAY, ON_OWN_DAY),
    ("America/Denver", "DATE", "TIMESTAMPTZ", ON_OWN_DAY, IN_DENVER),
    ("America/Denver", "TIMESTAMP", "TIMESTAMPTZ", IN_DENVER, IN_DENVER),
]


@pytest.mark.parametrize(("zone", "billed_on", "paid_at", "billed", "paid"), TWO_CLOCKS)
@pytest.mark.parametrize("fill", [None, "zero"])
def test_bigquery_counts_two_types_of_clock_in_one_type_of_month(
    package_writer, tmp_path, zone, billed_on, paid_at, billed, paid, fill
):
    """BigQuery refuses a DATETIME and a TIMESTAMP in one column of a UNION ALL and in one
    comparison, which DuckDB takes: so every period is asked to be a time with no zone."""
    models = {
        "bills": "table: bills\nclocks: [billed_on]\nmeasures: {billed: sum(amount)}\n",
        "payments": "table: payments\nclocks: [paid_at]\nmeasures: {paid: sum(amount)}\n",
    }
    package = package_writer(
        tmp_path / "days", "bigquery", "main", graph="entities: []\n", models=models, timezone=zone
    )
    time = {"grain": "month", "now": "2026-03-20T12:00:00Z"}
    time |= {"from": "2026-01", "to": "2026-02"} if fill is None else {"fill": fill}
    sql = query(package, {"metrics": ["billed", "paid"], "time": time}, dry_run=True).sql
    names = " ".join(f"WHEN '{d}' THEN '{b}'" for d, b in BIGQUERY_NAMES.items())
    with duckdb.connect() as db:
        db.execute("SET TimeZone = 'UTC'")
        for macro in (
            *MACROS["bigquery"],
            f"typeof(x) AS CASE system.main.typeof(x) {names} END",
            "datetime_trunc(x, part) AS date_trunc(part, x)",
            "datetime_diff(b, a, part) AS date_diff(part, a, b)",
            "datetime_add(x, by_this) AS x + by_this",
        ):
            db.execute(f"CREATE MACRO {macro}")
        for table, clock, kind in (
            ("bills", "billed_on", billed_on),
            ("payments", "paid_at", paid_at),
        ):
            db.execute(f"CREATE TABLE {table} ({clock} {kind}, amount INTEGER)")
            db.execute(
                f"INSERT INTO {table} SELECT CAST(moment AS TIMESTAMPTZ), amount FROM (VALUES "
                "('2026-02-01 03:00:00+00', 1), ('2026-02-28 23:00:00+00', 2), "
                "('2026-01-01 04:00:00+00', 4), ('2026-03-01 01:00:00+00', 8)) AS stored(moment, amount)"
            )
        rows = db.execute(_as_duckdb(sql)).fetchall()
    assert all(month.tzinfo is None for month, *_ in rows)
    inside = {m.month: (b, p) for m, b, p in rows if (m.year, m.month) in {(2026, 1), (2026, 2)}}
    assert inside == {month: (billed[month], paid[month]) for month in (1, 2)}


@pytest.mark.parametrize(("session", "day"), [("UTC", 7), ("America/St_Johns", 8)])
def test_databricks_in_the_package_zone_would_move_an_hour_of_plain_timestamps(
    stand_in, bills_in, session, day
):
    """Why UTC and not the package's zone: 02:45 on 8 March 2026 is a time St John's skips. Stored
    in UTC, it is 23:15 on the 7th there."""
    package = bills_in("databricks", "America/St_Johns")
    stored = "('2026-03-08 02:45:00+00', 1)"
    found = _billed(stand_in, package, "databricks", "TIMESTAMP", session, "day", stored)
    assert found == {day: 1}


# Two columns of a type, and the midnights of the package's zone between them: 06:00 UTC is midnight
# in Denver, and 15:00 UTC in Tokyo. A plain timestamp and a date count as stored.
BETWEEN = [
    ("America/Denver", "TIMESTAMPTZ", "2026-07-01 05:00:00+00", "2026-07-01 07:00:00+00", 1),
    ("Asia/Tokyo", "TIMESTAMPTZ", "2026-07-01 14:00:00+00", "2026-07-01 16:00:00+00", 1),
    ("America/Denver", "TIMESTAMPTZ", "2026-07-01 23:00:00+00", "2026-07-02 01:00:00+00", 0),
    ("America/Denver", "TIMESTAMP", "2026-07-01 23:00", "2026-07-02 01:00", 1),
    ("America/Denver", "DATE", "2026-07-01", "2026-07-02", 1),
]
# Each warehouse's names for the types, and the zone of its session. Snowflake's is one that has
# none of these midnights, as an executor's might be; the others run in UTC.
DATE_DIFF_ON = {
    "snowflake": (
        {"TIMESTAMPTZ": "TIMESTAMP_TZ", "TIMESTAMP": "TIMESTAMP_NTZ", "DATE": "DATE"},
        "Pacific/Auckland",
    ),
    "bigquery": (TYPE_NAMES["bigquery"], "UTC"),
    "databricks": (TYPE_NAMES["databricks"], "UTC"),
    "athena": (
        {
            "TIMESTAMPTZ": "timestamp(6) with time zone",
            "TIMESTAMP": "timestamp(6)",
            "DATE": "date",
        },
        "UTC",
    ),
}


@pytest.mark.parametrize(("zone", "column_type", "start", "end", "days"), BETWEEN)
@pytest.mark.parametrize("warehouse", DATE_DIFF_ON)
def test_date_diff_counts_the_midnights_of_the_package_zone(
    stand_in, package_writer, tmp_path, warehouse, zone, column_type, start, end, days
):
    package = package_writer(
        tmp_path / "days",
        warehouse,
        "main",
        graph="entities: []\n",
        models={
            "bills": (
                "table: bills\nclocks: [opened_at]\ndimensions: [days]\n"
                "derived:\n  days: date_diff('day', opened_at, paid_at)\n"
                "measures: {bills: count()}\n"
            )
        },
        timezone=zone,
    )
    sql = query(package, {"metrics": ["bills"], "by": ["days"]}, dry_run=True).sql
    if warehouse in TYPE_NAMES:
        sql = _as_duckdb(sql)
    names, session = DATE_DIFF_ON[warehouse]
    db = stand_in(warehouse, names[column_type], session)
    db.execute("CREATE MACRO datetime_diff(b, a, part) AS date_diff(part, a, b)")
    db.execute("CREATE MACRO unix_date(x) AS date_diff('day', DATE '1970-01-01', x)")
    db.execute(f"CREATE TABLE bills (opened_at {column_type}, paid_at {column_type})")
    db.execute(f"INSERT INTO bills VALUES ('{start}', '{end}')")
    assert db.execute(sql).fetchall() == [(days, 1)]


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
