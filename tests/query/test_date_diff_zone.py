"""`date_diff` between two columns, in a package whose zone is not UTC, on DuckDB and, where their
host is set, on PostgreSQL and ClickHouse. `test_hosted_clock_types.py` holds the other warehouses.
"""

from __future__ import annotations

import pytest

from semantic_rails import query

MODEL = """\
table: tickets
derived:
  zoned_days: date_diff('day', opened_at, closed_at)
  zoned_hours: date_diff('hour', opened_at, closed_at)
  zoned_months: date_diff('month', opened_at, closed_at)
  plain_days: date_diff('day', plain_opened, plain_closed)
  date_days: date_diff('day', opened_on, closed_on)
  week_on: date_diff('day', opened_at, date_add('day', 7, closed_at))
dimensions: [ticket, zoned_days, zoned_hours, zoned_months, plain_days, date_days, week_on]
"""
BY = [
    "ticket",
    "zoned_days",
    "zoned_hours",
    "zoned_months",
    "plain_days",
    "date_days",
    "week_on",
]
# In UTC. Midnight in Denver is 06:00 in July and 07:00 in December. The plain timestamps hold the
# same times, and the dates the same days, so both count UTC's midnights.
TICKETS = [
    (1, "2026-07-01 05:00:00", "2026-07-01 07:00:00"),
    (2, "2026-07-01 23:00:00", "2026-07-02 01:00:00"),
    (3, "2026-12-01 06:30:00", "2026-12-01 07:30:00"),
    (4, "2026-07-01 23:00:00", None),
]
# One row per ticket, its columns in the order of BY.
ANSWERS = [
    [1, 1, 2, 1, 0, 0, 8],
    [2, 0, 2, 0, 1, 1, 7],
    [3, 1, 1, 1, 0, 0, 8],
    [4, None, None, None, None, None, None],
]


@pytest.fixture(scope="module")
def tickets(verifier_warehouse):
    offset = "" if verifier_warehouse.name == "clickhouse" else "+00:00"

    def row(ticket, opened, closed):
        zoned = [at and at + offset for at in (opened, closed)]
        return (ticket, *zoned, opened, closed, opened[:10], closed and closed[:10])

    columns = [
        ("ticket", "int"),
        ("opened_at", "instant"),
        ("closed_at", "instant?"),
        ("plain_opened", "timestamp"),
        ("plain_closed", "timestamp?"),
        ("opened_on", "date"),
        ("closed_on", "date?"),
    ]
    return verifier_warehouse.build(
        graph="entities: []\n",
        models={"tickets": MODEL},
        tables={"tickets": (columns, [row(*t) for t in TICKETS])},
        timezone="America/Denver",
    )


def test_an_instant_is_on_its_day_in_the_package_zone(verifier_warehouse, tickets):
    result = query(tickets, {"by": BY}, connection=verifier_warehouse.connection)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows is not None, result.message
    assert sorted(result.rows) == ANSWERS
