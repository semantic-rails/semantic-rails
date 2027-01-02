"""A count that comes back blank. Where the days it counts are not covered, the statement makes it
blank and the reply says so. Anywhere else no statement does, so it is a value that cannot be read:
it fails the call, or costs the check that read it.

Sales are covered to March 10, 2026, by a date in `as_of`, by a loads table, or by one that also gives
the first covered day, February 10. Shop 1 sold in every month from January to April; shop 2 never.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from semantic_rails import load_package, query

NOW = "2026-04-20T00:00:00Z"
SALES = """table: sales
as_of: {as_of}
keys: {{shop_id: foreign shop}}
clocks: [sold_on]
dimensions: [kind]
measures:
  sales: count()
  kinds: count_distinct(kind)
"""
LOADS = "loads: {{table: {table}, name: name, {first}through: last_day}}\n"
COVERED = {
    "a date": ("2026-03-10", ""),
    "loads": ("loads", LOADS.format(table="loads_through", first="")),
    "loads from a day": ("loads", LOADS.format(table="loads_from", first="from: first_day, ")),
}
COUNTS = ["sales", "kinds", {"composed": "count_distinct(kind)"}]
JAN, FEB, MAR, APR, END = "2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01", "2026-04-30"
MEMBERS = {"by": ["shop"], "include_empty": True}


@pytest.fixture(scope="module")
def built(verifier_warehouse):
    """The package and its folder, and each way to say which days are covered."""
    made = verifier_warehouse.build(
        graph="entities: [shop]",
        models={
            "shops": "table: shops\nkeys: {shop_id: primary shop}\n",
            "sales": SALES.format(as_of="2026-03-10"),
        },
        tables={
            "shops": ([("shop_id", "int")], [(1,), (2,)]),
            "sales": (
                [("shop_id", "int"), ("sold_on", "date"), ("kind", "text")],
                [
                    (1, "2026-01-20", "a"),
                    (1, "2026-02-20", "a"),
                    (1, "2026-03-05", "a"),
                    (1, "2026-04-05", "a"),
                ],
            ),
            "loads_through": ([("name", "text"), ("last_day", "date?")], [("sales", "2026-03-10")]),
            "loads_from": (
                [("name", "text"), ("first_day", "date?"), ("last_day", "date?")],
                [("sales", "2026-02-10", "2026-03-10")],
            ),
        },
    )
    folder = Path(made.root)
    settings = (folder / "package.yml").read_text(encoding="utf-8")
    packages = {}
    for name, (as_of, loads) in COVERED.items():
        (folder / "package.yml").write_text(settings + loads, encoding="utf-8")
        (folder / "models" / "sales.yml").write_text(SALES.format(as_of=as_of), encoding="utf-8")
        packages[name] = load_package(folder)
    return packages, verifier_warehouse


class Blanked:
    """A DuckDB connection that gives one count of one statement back blank: in the page's row that
    begins with ``key``, or with no key in the statement of the total."""

    def __init__(self, path: str, column: str, key: object) -> None:
        self.path, self.column, self.key, self.blanked = path, column, key, 0

    def execute(self, sql, params=()):
        with duckdb.connect(self.path, read_only=True) as connection:
            found = connection.execute(sql)
            names = [column[0] for column in found.description]
            rows = [dict(zip(names, row, strict=True)) for row in found.fetchall()]
        total = names[0] in ("sales", "kinds", "composed")
        if self.column in names and (self.key is None) == total:
            for row in rows:
                if total or str(row[names[0]])[:10] == str(self.key):
                    row[self.column], self.blanked = None, self.blanked + 1
        return rows


def _asked(built, covered, connection=None, **call):
    packages, warehouse = built
    asked = {"metrics": COUNTS, **call, "time": {"now": NOW, **call["time"]}}
    return query(packages[covered], asked, connection=connection or warehouse.connection)


def _blanked(built, covered, column, key, **call):
    connection = Blanked(built[1].connection["path"], column, key)
    reply = _asked(built, covered, connection, **call)
    assert connection.blanked == 1
    return reply


@pytest.mark.parametrize("covered", COVERED)
def test_members_listed_after_the_last_covered_day_have_blank_counts(built, covered):
    march = {"from": "2026-03-11", "to": "2026-03-31"}
    reply = _asked(built, covered, by=["shop"], include_empty=True, time=march)
    assert reply.rows == [[1, None, None, None], [2, None, None, None]], reply.warehouse_error
    assert [column.total for column in reply.columns[1:]] == [None, None, None]
    assert reply.not_measured == []
    # a member with rows there has its count, and the window of a covered day says 0
    april = {"from": "2026-04-01", "to": "2026-04-30"}
    reply = _asked(built, covered, by=["shop"], include_empty=True, time=april)
    assert reply.rows == [[1, 1, 1, 1], [2, None, None, None]]
    held = {"from": "2026-03-10", "to": "2026-03-31"}
    reply = _asked(built, covered, by=["shop"], include_empty=True, time=held)
    assert reply.rows == [[1, 0, 0, 0], [2, 0, 0, 0]]


@pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
@pytest.mark.parametrize("column", ["sales", "kinds", "composed"])
@pytest.mark.parametrize(
    ("covered", "call", "key"),
    [
        # the window holds a covered day, so a member with no rows has 0
        ("a date", MEMBERS | {"time": {"from": "2026-03-10", "to": END}}, 2),
        ("loads", MEMBERS | {"time": {"from": "2026-03-10", "to": END}}, 2),
        ("loads from a day", MEMBERS | {"time": {"from": FEB, "to": END}}, 2),
        # with no group that has no row, a window after a date in `as_of` reads its rows
        ("a date", {"by": ["shop"], "time": {"from": APR, "to": END}}, 1),
        # the periods that are covered, in whole or in part
        ("a date", {"time": {"grain": "month"}}, FEB),
        ("loads", {"time": {"grain": "month"}}, JAN),
        ("loads from a day", {"time": {"grain": "month"}}, FEB),
        ("loads from a day", {"time": {"grain": "month", "from": JAN, "to": END}}, MAR),
        ("loads", {"time": {"grain": "month", "from": JAN, "to": END}}, MAR),
        # a date in `as_of` makes no later period blank
        ("a date", {"time": {"grain": "month", "from": JAN, "to": END}}, APR),
    ],
)
def test_a_blank_count_of_any_other_days_fails_the_call(built, covered, call, key, column):
    reply = _blanked(built, covered, column, key, **call)
    assert reply.verdict == "failed" and reply.rows is None
    assert "could not be read" in reply.warehouse_error.message


@pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
@pytest.mark.parametrize("column", ["sales", "kinds", "composed"])
def test_a_period_before_the_first_covered_day_is_blank_as_it_comes(built, column):
    time = {"grain": "month", "from": JAN, "to": "2026-03-31"}
    reply = _blanked(built, "loads from a day", column, JAN, time=time)
    assert [row[1:] for row in reply.rows] == [[None] * 3, [1, 1, 1], [1, 1, 1]]


@pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
@pytest.mark.parametrize("covered", ["loads", "loads from a day"])
@pytest.mark.parametrize("column", ["sales", "kinds", "composed"])
def test_a_period_after_the_last_loaded_day_is_blank_as_it_comes(built, covered, column):
    reply = _blanked(built, covered, column, APR, time={"grain": "month", "from": MAR, "to": END})
    (march, april) = [row[1:] for row in reply.rows]
    assert march == [1, 1, 1] and sorted(april, key=str) == [1, 1, None]


@pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
@pytest.mark.parametrize("covered", COVERED)
def test_a_blank_total_over_covered_days_is_not_measured(built, covered):
    """February is covered for each of them, so its total is a number: a blank one costs the check."""
    time = {"from": FEB, "to": "2026-02-28"}
    reply = _blanked(built, covered, "sales", None, by=["shop"], time=time)
    assert reply.rows == [[1, 1, 1, 1]] and reply.columns[1].total is None
    assert [missed.check for missed in reply.not_measured] == ["total"]
