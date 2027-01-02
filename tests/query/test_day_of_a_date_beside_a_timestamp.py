"""The day and the month of a value picked from columns of several types, in a package whose zone is
not UTC. A date is its own day, a timestamp without a zone is stored in UTC, and an instant is shown
in the zone. The right days are worked out here by the calendar, with no SQL.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from itertools import product
from zoneinfo import ZoneInfo

import duckdb
import pytest

from semantic_rails import query

DUE = [None, dt.date(2026, 7, 1), dt.date(2026, 7, 31)]
MOMENTS = [
    None,
    dt.datetime(2026, 7, 1, 1, 0),  # 30 June in New York
    dt.datetime(2026, 7, 9, 12, 0),
    dt.datetime(2026, 7, 31, 20, 0),  # 1 August in Tokyo
]
ROWS = [(*row, n % 2) for n, row in enumerate(product(DUE, MOMENTS, MOMENTS))]
FIRST = dt.date(2026, 1, 1)
VALUES = {  # what is written, and the first part that is not blank: due, paid, seen, open
    "date_first": ("coalesce(due_on, paid_at)", lambda d, p, s, o: d or p),
    "date_last": ("coalesce(paid_at, due_on)", lambda d, p, s, o: p or d),
    "instant_last": ("coalesce(due_on, seen_at)", lambda d, p, s, o: d or s),
    "instant_first": ("coalesce(seen_at, due_on)", lambda d, p, s, o: s or d),
    "all_three": ("coalesce(seen_at, due_on, paid_at)", lambda d, p, s, o: s or d or p),
    "two_moments": ("coalesce(paid_at, seen_at)", lambda d, p, s, o: p or s),
    "picked": ("if(open = 1, due_on, paid_at)", lambda d, p, s, o: d if o else p),
    "picked_other": ("if(open = 1, paid_at, due_on)", lambda d, p, s, o: p if o else d),
    "nested": (
        "coalesce(if(open = 1, due_on, null), paid_at, due_on)",
        lambda d, p, s, o: (d if o else None) or p or d,
    ),
    "or_a_day": ("coalesce(paid_at, '2026-01-01')", lambda d, p, s, o: p or FIRST),
    "or_a_moment": (
        "coalesce(due_on, paid_at, '2026-01-01 03:00:00')",
        lambda d, p, s, o: d or p or dt.datetime(2026, 1, 1, 3),
    ),
    "moment_or_moment": (
        "coalesce(paid_at, '2026-01-01 03:00:00')",
        lambda d, p, s, o: p or dt.datetime(2026, 1, 1, 3),
    ),
    "one_date": ("coalesce(due_on, '2026-01-01')", lambda d, p, s, o: d or FIRST),
    "date_alone": ("due_on", lambda d, p, s, o: d),
    "moment_alone": ("paid_at", lambda d, p, s, o: p),
}
GRAINS = ("day", "month")
MODEL = (
    "table: invoices\nkeys: {invoice: primary invoice}\nderived:\n"
    "  settled: coalesce(due_on, paid_at)\n"
    + "".join(
        f"  {name}_{grain}: \"date_trunc('{grain}', {text})\"\n"
        for name, (text, _) in VALUES.items()
        for grain in GRAINS
    )
    + f"dimensions: [invoice, {', '.join(f'{n}_{g}' for n in VALUES for g in GRAINS)}]\n"
    + "measures:\n  invoices: count()\n"
    + "  last_day: max(date_trunc('day', settled))\n"
)
GRAPH = "entities: [invoice]\n"
ZONES = ["America/New_York", "Asia/Tokyo", "UTC"]
TABLES = {
    "invoices": (
        [
            ("invoice", "int"),
            ("due_on", "date?"),
            ("paid_at", "timestamp?"),
            ("seen_at", "instant?"),
            ("open", "int"),
        ],
        [
            (n, due and f"{due}", paid and f"{paid}", seen and f"{seen}+00:00", is_open)
            for n, (due, paid, seen, is_open) in enumerate(ROWS)
        ],
    )
}
CALL = {"by": ["invoice", *(f"{n}_{g}" for n in VALUES for g in GRAINS)], "order": ["invoice"]}


def day_of(value: dt.date | dt.datetime | None, zone: str) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=dt.UTC).astimezone(ZoneInfo(zone)).date()
    return value


def right(zone: str) -> list[list]:
    rows = []
    for number, parts in enumerate(ROWS):
        row: list = [number]
        for _, pick in VALUES.values():
            day = day_of(pick(*parts), zone)
            row += [day, day and day.replace(day=1)]
        rows.append(row)
    return rows


def as_days(rows) -> list[list]:
    return [
        [v if v is None or isinstance(v, int) else dt.date.fromisoformat(f"{v}"[:10]) for v in row]
        for row in rows
    ]


@pytest.mark.parametrize("zone", ZONES)
def test_a_date_beside_a_timestamp_keeps_its_day(duckdb_built, tmp_path, zone):
    built = duckdb_built(
        tmp_path, graph=GRAPH, models={"invoices": MODEL}, tables=TABLES, timezone=zone
    )

    def rows(call: dict) -> list[list]:
        result = query(built.package, call, connection=built.connection)
        assert result.rows is not None, result.message
        return as_days(result.rows)

    assert rows(CALL) == right(zone)
    settled = [day_of(due or paid, zone) for due, paid, _, _ in ROWS]
    known = [day for day in settled if day is not None]
    assert rows({"metrics": ["last_day"]}) == [[max(known)]]
    by_month = {"metrics": ["invoices"], "by": ["date_first_month"]}
    counted = Counter(day and day.replace(day=1) for day in settled)
    assert {month: count for month, count in rows(by_month)} == counted
    july = {
        "metrics": ["invoices"],
        "where": ["date_first_day >= '2026-07-01'", "date_first_day < '2026-08-01'"],
    }
    assert rows(july) == [[sum(day.month == 7 for day in known)]]


@pytest.mark.parametrize("zone", ZONES)
def test_a_date_beside_a_timestamp_in_the_sql_of_postgres(
    package_writer, table_sql, tmp_path, zone
):
    package = package_writer(
        tmp_path, "postgres", "main", graph=GRAPH, models={"invoices": MODEL}, timezone=zone
    )
    with duckdb.connect() as db:
        db.execute("CREATE TYPE regtype AS VARCHAR")
        for statement in table_sql("duckdb", "main", TABLES):
            db.execute(statement)
        db.execute(f"SET TimeZone = '{zone}'")
        rows = db.execute(query(package, CALL, dry_run=True).sql).fetchall()
    assert as_days(rows) == right(zone)


@pytest.mark.parametrize(
    "warehouse", ["athena", "bigquery", "clickhouse", "databricks", "snowflake"]
)
def test_a_hosted_warehouse_reads_each_column_by_its_own_type(package_writer, tmp_path, warehouse):
    models = {"invoices": MODEL}
    package = package_writer(
        tmp_path / "zone", warehouse, "main", graph=GRAPH, models=models, timezone=ZONES[0]
    )

    def sql(name: str) -> str:
        call = {"metrics": ["invoices"], "by": [f"{name}_day"]}
        return query(package, call, dry_run=True).sql

    both = re.compile(r"coalesce\(\w+\.due_on, \w+\.paid_at\)", re.IGNORECASE)
    assert not both.search(sql("date_first"))  # each is read as a wall time before one is picked
    for column, alone in (("due_on", "date_alone"), ("paid_at", "moment_alone")):
        assert sql("date_first").count(column) == sql(alone).count(column)
