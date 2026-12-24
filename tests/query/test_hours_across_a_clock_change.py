"""Hours and minutes added to a clock, in a zone whose clocks change in between.

`test_hours_last_as_long_as_they_say` runs on DuckDB and, where its host is set, on PostgreSQL. The
others run PostgreSQL's SQL on DuckDB, in a session of the package's zone as PostgreSQL's is: both
read an instant cast to a TIMESTAMP as its wall time there, and a wall time that comes twice as the
second one.
"""

from __future__ import annotations

import datetime as dt

import duckdb
import pytest

from semantic_rails import query

ZONE = "America/New_York"
GRAPH = """\
entities: [customer, visit, sale]
links:
  visit -> customer: visits
  sale -> customer: sales
"""
MODELS = {
    "customers": "table: customers\nkeys: {customer: primary customer}\n",
    "visits": """\
table: visits
keys:
  visit: primary visit
  customer: foreign customer
clocks: [started_at]
derived:
  due_at: date_add('hour', 48, started_at)
  soon_at: date_add('minute', 10, started_at)
  in_two_days: date_add('day', 2, started_at)
  plain_due: date_add('hour', 48, started_plain)
  date_due: date_add('hour', 48, started_on)
  text_due: date_add('hour', 48, started_text)
  due_on: date_trunc('day', date_add('hour', 48, started_at))
dimensions: [visit, due_at, soon_at, in_two_days, plain_due, date_due, text_due, due_on]
measures:
  visits: count()
  in_time: count() where answered_at < due_at
""",
    "sales": """\
table: sales
keys:
  sale: primary sale
  customer: foreign customer
clocks: [sold_at]
measures:
  sales: count()
""",
}
# A visit in UTC, and how many minutes later it is answered and sold. In New York the clocks go
# forward at 07:00 UTC on 8 March 2026 and back at 06:00 UTC on 1 November.
HOUR = 60
VISITS = [
    (1, "2026-03-07 17:00", 47 * HOUR + 30),  # the clocks go forward within its 48 hours
    (2, "2026-03-07 17:00", 48 * HOUR + 30),
    (3, "2026-10-31 16:00", 47 * HOUR + 30),  # they go back within them
    (4, "2026-10-31 16:00", 48 * HOUR + 30),
    (5, "2026-06-10 16:00", 47 * HOUR + 30),  # no change
    (6, "2026-06-10 16:00", 48 * HOUR + 30),
    (7, "2026-11-01 05:30", 5),  # 01:30, half an hour before the clocks go back to 01:00
    (8, "2026-11-01 05:30", 30),
]
IN_TIME = {"metrics": ["in_time"], "by": ["visit"], "order": ["visit"]}


def within(minutes: int) -> list[list[float]]:
    return [[visit, float(later < minutes)] for visit, _, later in VISITS]


def moment(started: str, minutes: int = 0) -> dt.datetime:
    return dt.datetime.fromisoformat(started) + dt.timedelta(minutes=minutes)


def tables() -> dict:
    """The rows, with the clock as an instant and, holding the same digits, without a zone."""
    visits = [
        (
            visit,
            visit,
            f"{moment(started)}+00:00",
            f"{moment(started)}",
            started[:10],
            started,
            f"{moment(started, later)}+00:00",
        )
        for visit, started, later in VISITS
    ]
    columns = [
        ("visit", "int"),
        ("customer", "int"),
        ("started_at", "instant"),
        ("started_plain", "timestamp"),
        ("started_on", "date"),
        ("started_text", "text"),
        ("answered_at", "instant"),
    ]
    sold = [(visit, visit, f"{moment(started, later)}+00:00") for visit, started, later in VISITS]
    return {
        "customers": ([("customer", "int")], [(visit,) for visit, *_ in VISITS]),
        "visits": (columns, visits),
        "sales": ([("sale", "int"), ("customer", "int"), ("sold_at", "instant")], sold),
    }


def sold_within(window: str) -> dict:
    metric = {"rate": f"conversion(visits, sales per customer, within {window})"}
    return {"metrics": [metric], "by": ["visit"], "order": ["visit"]}


@pytest.mark.parametrize("verifier_warehouse", ["duckdb", "postgres"], indirect=True)
def test_hours_last_as_long_as_they_say(verifier_warehouse):
    package = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=tables(), timezone=ZONE)

    def ask(call):
        result = query(package, call, connection=verifier_warehouse.connection)
        assert result.warehouse_error is None, result.warehouse_error
        assert result.rows is not None, result.message
        return [[row[0], float(row[1])] for row in result.rows]

    assert ask(sold_within("48 hours")) == within(48 * HOUR)
    assert ask(sold_within("10 minutes")) == within(10)
    assert ask(IN_TIME) == [[visit, 1.0] for visit, inside in within(48 * HOUR) if inside]


@pytest.fixture
def on_postgres(package_writer, table_sql, tmp_path):
    """Runs PostgreSQL's SQL for a call on DuckDB."""
    package = package_writer(
        tmp_path, "postgres", "main", graph=GRAPH, models=MODELS, timezone=ZONE
    )
    with duckdb.connect() as db:
        db.execute("CREATE TYPE regtype AS VARCHAR")
        for statement in table_sql("duckdb", "main", tables()):
            db.execute(statement)
        db.execute(f"SET TimeZone = '{ZONE}'")
        yield lambda call: [
            list(row) for row in db.execute(query(package, call, dry_run=True).sql).fetchall()
        ]


def test_postgres_ends_a_window_when_its_hours_are_over(on_postgres):
    assert on_postgres(sold_within("48 hours")) == within(48 * HOUR)
    assert on_postgres(sold_within("10 minutes")) == within(10)
    # a day is a calendar day: 47 hours in March, 49 in November
    days = [[visit, float(visit in (3, 4, 5, 7, 8))] for visit, *_ in VISITS]
    assert on_postgres(sold_within("2 days")) == days


def test_postgres_compares_with_the_hours_a_package_adds(on_postgres):
    assert on_postgres(IN_TIME) == [[visit, 1] for visit, inside in within(48 * HOUR) if inside]


def test_postgres_shows_a_moment_without_a_zone_whatever_it_is_made_of(on_postgres):
    """The value of `date_add` is a wall time in the package's zone, listed or cut into days, and a
    clock that holds no zone moves by its own digits."""
    names = ["due_at", "soon_at", "in_two_days", "plain_due", "date_due", "text_due", "due_on"]
    found = on_postgres({"by": ["visit", *names], "order": ["visit"]})
    spring, _, autumn, _, summer, _, night, _ = found
    at = dt.datetime
    assert spring == [
        1, at(2026, 3, 9, 13), at(2026, 3, 7, 12, 10), at(2026, 3, 9, 12),
        at(2026, 3, 9, 17), at(2026, 3, 9), at(2026, 3, 9, 17), dt.date(2026, 3, 9),
    ]  # fmt: skip
    assert autumn == [
        3, at(2026, 11, 2, 11), at(2026, 10, 31, 12, 10), at(2026, 11, 2, 12),
        at(2026, 11, 2, 16), at(2026, 11, 2), at(2026, 11, 2, 16), dt.date(2026, 11, 2),
    ]  # fmt: skip
    assert summer == [
        5, at(2026, 6, 12, 12), at(2026, 6, 10, 12, 10), at(2026, 6, 12, 12),
        at(2026, 6, 12, 16), at(2026, 6, 12), at(2026, 6, 12, 16), dt.date(2026, 6, 12),
    ]  # fmt: skip
    assert night[:4] == [
        7, at(2026, 11, 3, 0, 30), at(2026, 11, 1, 1, 40), at(2026, 11, 3, 1, 30),
    ]  # fmt: skip


def test_postgres_in_utc_is_sent_the_plain_sum(package_writer, tmp_path):
    package = package_writer(tmp_path, "postgres", "main", graph=GRAPH, models=MODELS)
    hours = (
        "48 * (CAST('2000-01-01 01:00:00' AS TIMESTAMP) - CAST('2000-01-01 00:00:00' AS TIMESTAMP))"
    )
    for call in (sold_within("48 hours"), {"by": ["visit", "due_at"]}):
        out = query(package, call, dry_run=True)
        assert f"CAST(visits_1.started_at AS TIMESTAMP) + {hours}" in out.sql
        assert "PG_TYPEOF" not in out.sql
