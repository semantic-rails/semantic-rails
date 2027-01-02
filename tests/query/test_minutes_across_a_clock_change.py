"""`date_diff` in minutes and hours, in zones that skip an hour in spring and repeat one in autumn.

Between two timestamps the minutes that pass are counted, and the hours that begin on the clock that
showed the first one. The right answers are worked out here from the moments, with no SQL. A day and
a longer unit is the calendar's, and beside a date the clocks are compared. The day that `date_trunc`
takes of a moved clock is held here too.

The first tests run on DuckDB and, where its host is set, on PostgreSQL and ClickHouse. The others
run the SQL of PostgreSQL, Snowflake, BigQuery and Databricks on DuckDB, with a macro in place of
each function that DuckDB doesn't have.
"""

from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query

# Two moments in UTC. New York's clocks go forward at 07:00 on 8 March 2026 and back at 06:00 on
# 1 November, Berlin's at 01:00 on 29 March and on 25 October; Lord Howe's by half an hour, back at
# 15:00 on 4 April. Kolkata is five hours and a half ahead of UTC all year.
PASSED = [
    ("2026-11-01 05:50", "2026-11-01 06:10"),  # New York: 01:50, then 01:10
    ("2026-11-01 05:10", "2026-11-01 06:50"),
    ("2026-11-01 05:30", "2026-11-01 06:30"),  # 01:30 twice
    ("2026-11-01 03:00", "2026-11-01 09:00"),
    ("2026-10-30 12:00", "2026-11-03 12:00"),
    ("2026-03-08 06:50", "2026-03-08 07:10"),  # 01:50, then 03:10
    ("2026-03-07 12:00", "2026-03-09 12:00"),
    ("2026-10-25 00:50", "2026-10-25 01:10"),  # Berlin: 02:50, then 02:10
    ("2026-03-29 00:50", "2026-03-29 01:10"),
    ("2026-04-04 14:50", "2026-04-04 15:10"),  # Lord Howe: 01:50, then 01:40
    ("2026-06-10 05:50", "2026-06-10 06:10"),
    ("2026-06-10 06:20", "2026-06-10 06:40"),  # Kolkata: 11:50, then 12:10
    ("2026-06-10 06:10", "2026-06-10 05:50"),  # the second one first
    ("2026-01-10 00:00", "2026-07-10 00:00"),
    ("2026-06-10 05:50", None),
    ("2026-06-10 18:40", "2026-06-10 19:50"),  # Kolkata: 00:10, then 01:20
]
ZONES = ["America/New_York", "Europe/Berlin", "Asia/Kolkata", "Australia/Lord_Howe", "UTC"]
MODEL = """\
keys: {shift: primary shift}
derived:
  minutes: date_diff('minute', started_at, ended_at)
  hours: date_diff('hour', started_at, ended_at)
  plain_minutes: date_diff('minute', started_utc, ended_utc)
  plain_hours: date_diff('hour', started_utc, ended_utc)
  minutes_to_plain: date_diff('minute', started_at, ended_utc)
  minutes_from_plain: date_diff('minute', started_utc, ended_at)
  hours_to_plain: date_diff('hour', started_at, ended_utc)
  days: date_diff('day', started_at, ended_at)
  two_days_on: date_diff('hour', started_at, date_add('hour', 48, started_at))
  two_days_back: date_diff('hour', date_add('hour', 48, started_at), started_at)
  soon: date_diff('minute', started_at, date_add('minute', 100, started_at))
  plain_on: date_diff('hour', started_utc, date_add('hour', 48, started_utc))
  late: date_diff('hour', started_on, started_at)
"""
NAMES = [line.split(":")[0].strip() for line in MODEL.split("derived:\n")[1].splitlines()]
MODEL += f"dimensions: [{', '.join(NAMES)}]\nmeasures:\n  worked: sum(minutes)\n"
COLUMNS = [
    ("shift", "int"),
    ("started_at", "instant"),
    ("ended_at", "instant?"),
    ("started_utc", "timestamp"),
    ("ended_utc", "timestamp?"),
    ("started_on", "date"),
]


def written(kind: str, zone: str, offset: str = "+00:00") -> dict:
    """A model and its rows, in a table of its own: a module's tests share one schema."""
    table = f"{kind}_{ZONES.index(zone)}"
    model = MODEL if kind == "shifts" else model_of(PICKED if kind == "picked" else CUT)
    rows = [
        (n, f"{start}:00{offset}", end and f"{end}:00{offset}", f"{start}:00", end and f"{end}:00")
        + (start[:10],)
        for n, (start, end) in enumerate(PASSED)
    ]
    return {
        "graph": "entities: [shift]\n",
        "models": {"shifts": f"table: {table}\n{model}"},
        "tables": {table: (COLUMNS, rows)},
        "timezone": zone,
    }


def begun(unit: str, start: dt.datetime, end: dt.datetime) -> int:
    """How many minutes or hours of one clock begin between two of its times."""
    first, last = (at.replace(second=0) for at in (start, end))
    if unit == "hour":
        first, last = first.replace(minute=0), last.replace(minute=0)
    return round((last - first) / dt.timedelta(**{f"{unit}s": 1}))


def right(zone: str) -> list[list[int | None]]:
    rows = []
    for number, (started, ended) in enumerate(PASSED):
        start = dt.datetime.fromisoformat(started)

        def on_the_clock(at: dt.datetime) -> dt.datetime:
            in_utc = at.replace(tzinfo=dt.UTC)
            return in_utc.astimezone(ZoneInfo(zone)).replace(tzinfo=None)

        shown = on_the_clock(start)
        moved = dt.timedelta(hours=48)
        before = begun("hour", on_the_clock(start + moved), on_the_clock(start + moved) - moved)
        midnight = dt.datetime.fromisoformat(started[:10])
        rest = [48, before, 100, 48, begun("hour", midnight, shown)]
        if ended is None:
            rows.append([number, *[None] * 8, *rest])
            continue
        end = dt.datetime.fromisoformat(ended)
        minutes, plain_hours = begun("minute", start, end), begun("hour", start, end)
        hours = begun("hour", shown, shown + (end - start))
        days = (on_the_clock(end).date() - shown.date()).days
        counted = [minutes, hours, minutes, plain_hours, minutes, minutes, hours, days]
        rows.append([number, *counted, *rest])
    return rows


LISTED = {"by": ["shift", *NAMES], "order": ["shift"]}


@pytest.mark.parametrize("zone", ZONES)
def test_minutes_and_hours_are_those_that_pass(verifier_warehouse, zone):
    offset = "" if verifier_warehouse.name == "clickhouse" else "+00:00"
    package = verifier_warehouse.build(**written("shifts", zone, offset))
    result = query(package, LISTED, connection=verifier_warehouse.connection)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows == right(zone), result.message


def test_the_evidence_for_new_york():
    """The answers above, for the first change of the clocks: twenty minutes are twenty."""
    found = {row[0]: row[1:3] for row in right("America/New_York")}
    assert found[0] == [20, 1] and found[2] == [60, 1] and found[4] == [5760, 96]
    assert found[5] == [20, 1] and found[6] == [2880, 48]
    assert all(row[9] == 48 for row in right("America/New_York"))


# What an `if`, a `coalesce` or a `nullif` picks, a chain of moves, and a moved date; and a moved
# timestamp as the first of the two, beside a date, and beside a time in quotes.
PICKED = {
    "or_moved": "date_diff('hour', started_at, coalesce(ended_at, date_add('hour', 48, started_at)))",
    "moved_or": "date_diff('minute', started_at, date_add('minute', 5, coalesce(ended_at, ended_utc)))",
    "by_test": "date_diff('minute', started_at, if(shift < 3, ended_utc, date_add('hour', 48, started_at)))",
    "not_same": "date_diff('minute', nullif(started_at, ended_at), ended_at)",
    "in_steps": "date_diff('hour', started_at, date_add('hour', 1, date_add('day', 2, started_at)))",
    "to_midnight": "date_diff('hour', started_at, date_add('day', 1, date_trunc('day', started_at)))",
    "from_the_first": "date_diff('hour', date_add('day', 1, started_on), started_at)",
    "to_a_text": "date_diff('hour', started_at, '2026-12-01 00:00:00')",
    "from_moved": "date_diff('hour', date_add('minute', 30, started_at), ended_at)",
    "day_to_moved": "date_diff('hour', started_on, date_add('hour', 1, started_at))",
    "moved_to_a_text": "date_diff('minute', date_add('minute', 10, started_at), '2026-06-10 16:00:00')",
}


def picked_right(zone: str) -> list[list[int | None]]:
    there = ZoneInfo(zone)
    rows = []
    for number, (started, ended) in enumerate(PASSED):
        start = dt.datetime.fromisoformat(started).replace(tzinfo=dt.UTC)
        end = ended and dt.datetime.fromisoformat(ended).replace(tzinfo=dt.UTC)
        shown = start.astimezone(there).replace(tzinfo=None)
        on = dt.timedelta(hours=48)

        def hours(passed: dt.timedelta, shown=shown) -> int:
            return begun("hour", shown, shown + passed)

        def later(minutes: int, start=start) -> dt.datetime:
            moved = start + dt.timedelta(minutes=minutes)
            return moved.astimezone(there).replace(tzinfo=None)

        in_two_days = (shown + dt.timedelta(days=2)).replace(tzinfo=there, fold=1)
        stepped = in_two_days.astimezone(dt.UTC) + dt.timedelta(hours=1) - start
        midnight = dt.datetime.combine(shown.date() + dt.timedelta(days=1), dt.time())
        its_day = dt.datetime.fromisoformat(started[:10])
        rows.append(
            [
                number,
                hours(end - start if end else on),
                round((end - start) / dt.timedelta(minutes=1)) + 5 if end else None,
                round((end - start if number < 3 else on) / dt.timedelta(minutes=1)),
                round((end - start) / dt.timedelta(minutes=1)) if end else None,
                hours(stepped),
                begun("hour", shown, midnight),
                begun("hour", its_day + dt.timedelta(days=1), shown),
                begun("hour", shown, dt.datetime(2026, 12, 1)),
                hours(end - start - dt.timedelta(minutes=30), later(30)) if end else None,
                begun("hour", its_day, later(60)),
                begun("minute", later(10), dt.datetime(2026, 6, 10, 16)),
            ]
        )
    return rows


def model_of(formulas: dict[str, str]) -> str:
    lines = [f'  {name}: "{formula}"' for name, formula in formulas.items()]
    head = ["keys: {shift: primary shift}", "derived:"]
    return "\n".join([*head, *lines, f"dimensions: [{', '.join(formulas)}]", ""])


PICKED_CALL = {"by": ["shift", *PICKED], "order": ["shift"]}


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("verifier_warehouse", ["duckdb", "postgres"], indirect=True)
def test_each_value_is_read_by_its_own_type(verifier_warehouse, zone):
    package = verifier_warehouse.build(**written("picked", zone))
    result = query(package, PICKED_CALL, connection=verifier_warehouse.connection)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows == picked_right(zone), result.message


# The day of a moved timestamp, with a zone and without, of a moved date, of what an `if` or a
# `coalesce` picks of them, and of a date in quotes.
CUT = {
    "moved": "date_trunc('day', date_add('hour', 20, started_at))",
    "plain_moved": "date_trunc('day', date_add('hour', 20, started_utc))",
    "next_day": "date_trunc('day', date_add('day', 1, started_on))",
    "picked": "date_trunc('day', coalesce(date_add('hour', 1, ended_at), date_add('day', 1, started_on)))",
    "moved_pick": "date_trunc('day', date_add('day', 1, if(shift < 3, started_on, nullif(started_on, ended_at))))",
    "in_quotes": "date_trunc('day', '2026-03-08')",
    "next_month": "date_trunc('month', date_add('month', 1, date_trunc('month', started_on)))",
}
CUT_CALL = {"by": ["shift", *CUT], "order": ["shift"]}


def cut_right(zone: str) -> list[list[int | str]]:
    def day(at: str, hours: int) -> dt.date:
        moment = dt.datetime.fromisoformat(at).replace(tzinfo=dt.UTC)
        return (moment + dt.timedelta(hours=hours)).astimezone(ZoneInfo(zone)).date()

    rows = []
    for number, (started, ended) in enumerate(PASSED):
        on = dt.date.fromisoformat(started[:10])
        moved, next_day = day(started, 20), on + dt.timedelta(days=1)
        next_month = (on.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        picked = day(ended, 1) if ended else next_day
        days = [moved, moved, next_day, picked, next_day, dt.date(2026, 3, 8), next_month]
        rows.append([number, *map(str, days)])
    return rows


def ran(db: duckdb.DuckDBPyConnection, sql: str) -> list[list[int | str | None]]:
    """The rows of a statement, a day as a reply writes it."""
    rows = db.execute(sql).fetchall()
    return [[str(held) if isinstance(held, dt.date) else held for held in row] for row in rows]


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("verifier_warehouse", ["duckdb", "postgres"], indirect=True)
def test_the_day_of_a_moved_clock(verifier_warehouse, zone):
    package = verifier_warehouse.build(**written("cut", zone))
    result = query(package, CUT_CALL, connection=verifier_warehouse.connection)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows == cut_right(zone), result.message


@pytest.mark.parametrize("zone", ZONES)
def test_the_sql_of_postgres_gives_the_same(zone, package_writer, table_sql, tmp_path):
    """PostgreSQL gives an instant that `date_add` moved as its wall time, which may come twice."""
    for kind, call, answers in (
        ("shifts", LISTED, right(zone)),
        ("picked", PICKED_CALL, picked_right(zone)),
        ("cut", CUT_CALL, cut_right(zone)),
    ):
        files = written(kind, zone)
        tables = files.pop("tables")
        sql = query(
            package_writer(tmp_path / kind, "postgres", "main", **files), call, dry_run=True
        )
        with duckdb.connect() as db:
            db.execute("CREATE TYPE regtype AS VARCHAR")
            for statement in table_sql("duckdb", "main", tables):
                db.execute(statement)
            db.execute(f"SET TimeZone = '{zone}'")
            assert ran(db, sql.sql) == answers


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Kolkata"])
def test_a_sum_under_a_row_condition_adds_the_same_minutes(zone, duckdb_built, tmp_path):
    built = duckdb_built(tmp_path, **written("shifts", zone))
    view = CallerView(row_conditions={"shift": RowCondition(where="shift < :n", params={"n": 9})})
    call = {"metrics": ["worked"]}
    result = query(built.package, call, connection=built.connection, caller_view=view)
    minutes = [row[1] for row in right(zone)[:9]]
    assert result.rows == [[sum(minutes)]], result.message


# How each warehouse names DuckDB's types, its session's zone, and its functions by their documented
# meaning. A keyword that names a unit is written as a text first.
UNIT = r"\((DAY|HOUR|MINUTE|SECOND), |, (DAY|HOUR|MINUTE|SECOND)\)"
SECONDS = "epoch(CAST('1 ' || part AS INTERVAL))"
HOSTED = {
    "snowflake": (
        {"DATE": "DATE", "TIMESTAMP": "TIMESTAMP_NTZ", "TIMESTAMP WITH TIME ZONE": "TIMESTAMP_TZ"},
        "Asia/Tokyo",
        [
            "to_variant(x) AS x",
            "convert_timezone(zone, x) AS timezone(zone, CAST(x AS TIMESTAMPTZ)),"
            " (source, zone, x) AS timezone(zone, timezone(source, x))",
            f"dateadd(part, n, x) AS x + to_seconds(CAST(n * {SECONDS} AS BIGINT))",
        ],
    ),
    "bigquery": (
        {"DATE": "DATE", "TIMESTAMP": "DATETIME", "TIMESTAMP WITH TIME ZONE": "TIMESTAMP"},
        "UTC",
        [
            "datetime(x, zone) AS timezone(zone, CAST(x AS TIMESTAMPTZ))",
            "datetime_diff(b, a, part) AS date_diff(part, a, b)",
            "datetime_add(x, by_this) AS x + by_this",
            "datetime_trunc(x, part) AS date_trunc(part, x)",
            "read_in(x, zone) AS timezone(zone, x)",
        ],
    ),
    "databricks": (
        {"DATE": "date", "TIMESTAMP": "timestamp_ntz", "TIMESTAMP WITH TIME ZONE": "timestamp"},
        "UTC",
        [
            "substring_index(x, mark, n) AS split_part(x, mark, n)",
            "unix_micros(x) AS epoch_us(x)",
            "make_dt_interval(d, h, m, s) AS to_microseconds(CAST(s * 1000000 AS BIGINT))",
            "convert_timezone(source, zone, x) AS"
            " timezone(zone, timezone(source, CAST(x AS TIMESTAMP)))",
            "unix_date(x) AS date_diff('day', DATE '1970-01-01', x)",
            f"timestampadd(part, n, x) AS x + to_seconds(CAST(n * {SECONDS} AS BIGINT))",
        ],
    ),
}


@pytest.mark.parametrize("zone", ZONES[:4])
@pytest.mark.parametrize("warehouse", HOSTED)
@pytest.mark.parametrize("kind", ["shifts", "picked", "cut"])
def test_the_sql_of_a_hosted_warehouse_gives_the_same(
    package_writer, table_sql, tmp_path, warehouse, zone, kind
):
    names, answers = {
        "shifts": (NAMES, right(zone)),
        "picked": ([*PICKED], picked_right(zone)),
        # the stand-in for DATEADD adds no month
        "cut": ([*CUT][:-1], [row[:-1] for row in cut_right(zone)]),
    }[kind]
    if kind == "picked" and warehouse != "bigquery":  # there a day that is added has 24 hours
        at = names.index("in_steps")
        names = names[:at] + names[at + 1 :]
        answers = [row[: at + 1] + row[at + 2 :] for row in answers]
    call = {"by": ["shift", *names], "order": ["shift"]}
    files = written(kind, zone)
    tables = files.pop("tables")
    sql = query(package_writer(tmp_path, warehouse, "main", **files), call, dry_run=True).sql
    types, session, macros = HOSTED[warehouse]
    if warehouse != "snowflake":  # where TIMESTAMP is an instant
        sql = sql.replace("`", '"').replace(" AS TIMESTAMP)", " AS TIMESTAMPTZ)")
        sql = sql.replace(" AS DATETIME)", " AS TIMESTAMP)")
        sql = sql.replace("TIMESTAMP(", "read_in(")  # DuckDB reads a type there
    sql = re.sub(UNIT, lambda m: f"('{m[1]}', " if m[1] else f", '{m[2]}')", sql)
    named = " ".join(f"WHEN '{ours}' THEN '{theirs}'" for ours, theirs in types.items())
    with duckdb.connect() as db:
        db.execute("CREATE TYPE TIMESTAMP_NTZ AS TIMESTAMP")
        db.execute("CREATE TYPE TIMESTAMP_LTZ AS TIMESTAMPTZ")
        for macro in (*macros, f"typeof(x) AS CASE system.main.typeof(x) {named} END"):
            db.execute(f"CREATE MACRO {macro}")
        for statement in table_sql("duckdb", "main", tables):
            db.execute(statement)
        db.execute(f"SET TimeZone = '{session}'")
        assert ran(db, sql) == answers
