"""Calls whose statements are long under a caller's row condition: every warehouse answers them.

ClickHouse writes an operand of a cast several times and reads a CTE anew at each reference, and it
stops a statement with too many parts or too many steps in its plan.

- `city` and a cast column of a dated table looked up through a person, which no line leads from to
  an account: a looked-up version is one of the shown rows by the join's own condition.
- A rolling sum of a cast column by day and by place, with every day of the data, and a ratio of two
  sums over 28 days.

Account 1 is in the EU, and the view shows only accounts there.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = """\
entities: [account, desk, person, visit]
links:
  desk -> person: desks
  visit -> account: visits
"""

MODELS = {
    "accounts": """\
table: accounts
keys: {account_id: primary account}
dimensions: [region]
""",
    "persons": """\
table: persons
keys: {person_id: primary person}
""",
    "titles": """\
table: titles
keys: {person_id: unique person}
valid: [valid_from, valid_to]
derived:
  rank_n: cast(rank, 'integer')
dimensions: [rank, rank_n]
""",
    "desks": """\
table: desks
shared: true
keys: {desk_id: primary desk, person_id: foreign person}
dimensions: [city]
measures:
  desks: count()
""",
    "visits": """\
table: visits
keys: {visit_id: primary visit, account_id: foreign account}
clocks: [seen]
dimensions: [place]
measures:
  weight: sum(cast(w, 'integer'))
  came: count()
""",
}

TABLES: dict[str, Any] = {
    "accounts": ([("account_id", "int"), ("region", "text")], [(1, "EU"), (2, "US")]),
    "persons": ([("person_id", "int")], [(1,), (2,), (3,)]),
    "titles": (
        [
            ("person_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("rank", "text"),
        ],
        [
            (1, "2025-01-01 00:00:00", "2026-01-01 00:00:00", "9"),
            (1, "2026-01-01 00:00:00", None, "3"),
            (2, "2025-01-01 00:00:00", None, "4"),
        ],
    ),
    "desks": (
        [("desk_id", "int"), ("person_id", "int"), ("city", "text")],
        [(1, 1, "Lima"), (2, 2, "Oslo"), (3, 1, "Lima"), (4, 3, "Oslo")],
    ),
    "visits": (
        [
            ("visit_id", "int"),
            ("account_id", "int"),
            ("place", "text"),
            ("w", "text"),
            ("seen", "timestamp"),
        ],
        [
            (1, 1, "a", "5", "2026-02-01 10:00:00"),
            (2, 1, "b", "7", "2026-02-02 10:00:00"),
            (3, 1, "a", "2", "2026-02-03 10:00:00"),
            (4, 2, "a", "n/a", "2026-02-02 10:00:00"),
        ],
    ),
}

EU = CallerView(row_conditions={"account": RowCondition(where="region = :r", params={"r": "EU"})})
LISTING = {"by": ["city", "person.rank_n"]}
ROLLING = {
    "metrics": [{"rolled": "rolling(weight, 7 days)"}],
    "by": ["place"],
    "time": {"grain": "day", "fill": "zero"},
}


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    package = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)
    return package, verifier_warehouse.connection


@pytest.mark.parametrize("view", [None, EU], ids=["no view", "view"])
def test_a_listing_by_a_cast_column_of_a_dated_table(shop, plain, view):
    package, connection = shop
    out = query(package, LISTING, connection=connection, caller_view=view)
    assert out.warehouse_error is None and out.verdict == "defined", out.message
    assert plain(out.rows) == [["Lima", 3], ["Oslo", 4], ["Oslo", None]]


def test_a_rolling_sum_of_a_cast_column_on_every_day(shop, plain):
    package, connection = shop
    out = query(package, ROLLING, connection=connection, caller_view=EU)
    assert out.warehouse_error is None and out.rows is not None, out.message
    names = [column.name for column in out.columns]
    rows = [dict(zip(names, row, strict=True)) for row in plain(out.rows)]
    day = next(name for name in names if name not in ("place", "rolled"))
    read = {(str(row[day])[:10], row["place"]): row["rolled"] for row in rows}
    assert read == {
        ("2026-02-01", "a"): 5,
        ("2026-02-01", "b"): 0,
        ("2026-02-02", "a"): 5,
        ("2026-02-02", "b"): 7,
        ("2026-02-03", "a"): 7,
        ("2026-02-03", "b"): 7,
    }
    assert out.not_measured == []


def test_a_ratio_over_many_days(shop, plain):
    package, connection = shop
    call = {**ROLLING, "metrics": [{"rolled": "rolling(weight / came, 28 days)"}], "by": []}
    out = query(package, call, connection=connection, caller_view=EU)
    assert out.warehouse_error is None and out.not_measured == [], out.message
    assert [row[-1] for row in plain(out.rows)] == [5, 6, pytest.approx(14 / 3)]


def test_a_rolling_total_over_a_unit_longer_than_the_grain(shop, plain):
    """A week by day is the seven days that end on each day."""
    package, connection = shop
    weeks, days = (
        query(
            package,
            {**ROLLING, "metrics": [{"rolled": f"rolling(weight, {span})"}]},
            connection=connection,
            caller_view=EU,
        )
        for span in ("1 week", "7 days")
    )
    assert weeks.rows and plain(weeks.rows) == plain(days.rows)


def test_a_rolling_total_reads_its_rows_once_however_many_days_it_spans(package_writer, tmp_path):
    package = package_writer(tmp_path / "p", "clickhouse", "shop", graph=GRAPH, models=MODELS)

    def reads(days: int) -> int:
        call = {**ROLLING, "metrics": [{"rolled": f"rolling(weight, {days} days)"}]}
        return query(package, call, dry_run=True).sql.count("\nFROM ")

    assert reads(2) == reads(28)


def test_a_looked_up_column_is_tested_once_in_each_place(package_writer, tmp_path):
    """The tests that show a looked-up row stand around its column, and not around the columns
    they read themselves."""
    package = package_writer(tmp_path / "p", "clickhouse", "shop", graph=GRAPH, models=MODELS)
    out = query(package, LISTING, caller_view=EU, dry_run=True, connection=_Binds())
    statements = [out.sql, *(s.sql for s in out.sql_also)]
    assert len(statements) > 1 and "CASE WHEN CASE WHEN" not in out.sql
    assert max(map(len, statements)) < 100_000


class _Binds:
    supports_parameters = True

    def execute(self, sql, params=()):
        raise AssertionError("a dry run sends nothing")
