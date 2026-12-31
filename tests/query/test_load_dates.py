"""Covered days read from a warehouse table (`as_of: loads`), on a run.

Orders are covered from January 10, spend from February 15, visits from a day that is not known; all
three through March 10. The orders table holds one row from before its coverage, which `check` warns
of and no period may show.
"""

from __future__ import annotations

import datetime as dt
import shutil
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import duckdb
import pytest

from semantic_rails import (
    CallerView,
    PackageInvalid,
    RowCondition,
    _connection,
    check_package,
    export,
    load_package,
    query,
    render_text,
)
from semantic_rails._connection import WarehouseConnection
from semantic_rails.package_model import LoadsDef

NOW = "2026-03-20T12:00:00Z"
MONTHS = {"from": "2025-12-01", "to": "2026-03-31", "grain": "month", "now": NOW}
FILLED = {**MONTHS, "fill": "zero"}
LOADS = (
    "loads: {table: pipeline_loads, name: table_name, from: loaded_from, through: loaded_through}\n"
)
COVERED = [
    ("orders", "2026-01-10", "2026-03-10"),
    ("visits", None, "2026-03-10"),
    ("spend", "2026-02-15", "2026-03-10"),
]
# A test that writes DuckDB's own SQL, or opens its file, is no test of the other two.
ON_DUCKDB = pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
DEC, JAN, FEB, MAR = "2025-12-01", "2026-01-01", "2026-02-01", "2026-03-01"


class Shop:
    def __init__(self, warehouse) -> None:
        self.warehouse = warehouse
        built = warehouse.build(
            graph="entities: [account, order]",
            metrics="visitor_orders: {is: orders, for: ['account with visits >= 1']}\n",
            models={
                "accounts": "table: accounts\nkeys: {account_id: primary account}\n",
                "orders": """table: orders
keys: {order_id: primary order, account_id: foreign account}
clocks: [ordered_on]
dimensions: [kind]
measures:
  orders: count()
  revenue: sum(amount)
  buyers: count_distinct(account)
  paid: count() where kind = 'paid'
""",
                "visits": """table: visits
keys: {account_id: foreign account}
clocks: [visited_on]
measures: {visits: count()}
""",
                "spend": """table: spend
keys: {account_id: foreign account}
clocks: [spent_on]
measures: {spend: sum(cost)}
""",
                "calls": """table: calls
keys: {account_id: foreign account}
clocks: [called_on]
measures: {calls: count()}
""",
            },
            tables={
                "accounts": ([("account_id", "int")], [(1,), (2,)]),
                "orders": (
                    [
                        ("order_id", "int"),
                        ("account_id", "int"),
                        ("ordered_on", "date"),
                        ("kind", "text"),
                        ("amount", "int"),
                    ],
                    [
                        (1, 1, "2025-12-20", "paid", 100),
                        (2, 1, "2026-01-12", "paid", 10),
                        (3, 2, "2026-01-20", "free", 20),
                        (4, 1, "2026-03-05", "paid", 5),
                    ],
                ),
                "visits": (
                    [("account_id", "int"), ("visited_on", "date")],
                    [(1, "2026-01-05"), (2, "2026-02-03")],
                ),
                "spend": (
                    [("account_id", "int"), ("spent_on", "date"), ("cost", "int")],
                    [(1, "2026-02-20", 7), (2, "2026-03-01", 8)],
                ),
                "calls": (
                    [("account_id", "int"), ("called_on", "date")],
                    [(1, "2025-12-31"), (1, "2026-03-09")],
                ),
                "blank_kinds": (
                    [("mark_id", "int"), ("marked_on", "date"), ("sort", "text?")],
                    [(1, "2026-03-05", None)],
                ),
                "pipeline_loads": (
                    [("table_name", "text"), ("loaded_from", "date?"), ("loaded_through", "date?")],
                    COVERED,
                ),
                "word_loads": (
                    [('"user"', "text"), ('"desc"', "date?"), ('"end"', "date?")],
                    COVERED,
                ),
            },
        )
        self.folder = Path(built.root)
        path = self.folder / "package.yml"
        self.plain = path.read_text(encoding="utf-8")
        for name in ("orders", "visits", "spend"):  # calls declares no covered days
            model = self.folder / "models" / f"{name}.yml"
            model.write_text(model.read_text(encoding="utf-8") + "as_of: loads\n", encoding="utf-8")
        self.package = self.declared(LOADS)

    def declared(self, loads: str):
        (self.folder / "package.yml").write_text(self.plain + loads, encoding="utf-8")
        return load_package(self.folder)

    def blank_kinds(self):
        """The package with one more table, whose one row has no value for `sort`."""
        folder = self.folder.with_name("shop_with_marks")
        shutil.copytree(self.folder, folder)
        (folder / "graph.yml").write_text("entities: [account, order, mark]", encoding="utf-8")
        (folder / "models" / "marks.yml").write_text(
            """table: blank_kinds
as_of: loads
keys: {mark_id: primary mark}
clocks: [marked_on]
dimensions: [sort]
measures:
  marks: count()
  sorts: count_distinct(sort)
  big_sorts: count_distinct(sort) where mark_id > 1
""",
            encoding="utf-8",
        )
        return load_package(folder)

    def loads(self, *rows) -> None:
        table = f"{self.warehouse.schema}.pipeline_loads"
        self.warehouse.run(f"TRUNCATE TABLE {table}")
        for row in rows:
            values = ", ".join("NULL" if value is None else f"'{value}'" for value in row)
            self.warehouse.run(f"INSERT INTO {table} VALUES ({values})")

    def ask(self, *metrics, package=None, caller_view=None, dry_run=False, **call):
        return query(
            package or self.package,
            {"metrics": list(metrics), **call},
            connection=self.warehouse.connection,
            caller_view=caller_view,
            dry_run=dry_run,
        )

    def rows(self, *metrics, **call):
        reply = self.ask(*metrics, **call)
        assert reply.verdict in ("defined", "composed"), (reply.message, reply.warehouse_error)
        return [[_plain(value) for value in row] for row in reply.rows]


def _plain(value):
    if isinstance(value, float | int) or value is None:
        return None if value is None else round(float(value), 6)
    try:
        return round(float(value), 6)
    except ValueError:
        return value


@pytest.fixture(scope="module")
def built(verifier_warehouse):
    return Shop(verifier_warehouse)


@pytest.fixture
def shop(built):
    built.loads(*COVERED)
    return built


def partial(reply):
    found = reply.time.partial_periods
    return None if found is None else [(str(p.period), p.why, p.measures) for p in found]


def test_a_period_before_the_first_covered_day_is_blank_for_that_measure_alone(shop):
    reply = shop.ask("orders", "revenue", "buyers", "visits", "spend", time=FILLED)
    assert [[_plain(v) for v in row] for row in reply.rows] == [
        [DEC, None, None, None, 0, None],
        [JAN, 2, 30, 2, 1, None],
        [FEB, 0, 0, 0, 1, 7],
        [MAR, 1, 5, 1, 0, 8],
    ]
    time = reply.time
    assert (str(time.coverage_from), str(time.coverage_through)) == ("2026-02-15", "2026-03-10")
    assert {m.measure: (m.declared_from, str(m.declared_through)) for m in time.measures} == {
        "orders": (dt.date(2026, 1, 10), "2026-03-10"),
        "revenue": (dt.date(2026, 1, 10), "2026-03-10"),
        "buyers": (dt.date(2026, 1, 10), "2026-03-10"),
        "visits": (None, "2026-03-10"),
        "spend": (dt.date(2026, 2, 15), "2026-03-10"),
    }
    assert "declared_from" not in time.measures[3].model_dump()  # a blank first day is not known
    assert partial(reply) == [
        (JAN, "before_coverage", ["orders", "revenue", "buyers"]),
        (FEB, "before_coverage", ["spend"]),
        (MAR, "data_not_through", []),
    ]
    assert reply.not_measured == [] and reply.null_reasons == {}
    # the blank period is no part of what adds up to a total that counts every row
    added = {c.name: c.may_be_added_up.across_periods for c in reply.columns[1:]}
    assert added == {
        "orders": False, "revenue": False, "buyers": False, "visits": True, "spend": False,
    }  # fmt: skip
    text = render_text(reply)
    assert "orders: declared coverage from 2026-01-10 through 2026-03-10" in text
    assert "The month of 2026-01-01 has days before the first covered day of orders" in text


def test_with_no_fill_a_measure_beside_another_is_blank_before_its_coverage(shop):
    assert shop.rows("orders", "visits", "spend", time=MONTHS) == [
        [DEC, None, 0, None],
        [JAN, 2, 1, None],
        [FEB, 0, 1, 7],
        [MAR, 1, 0, 8],
    ]


def test_periods_from_the_first_covered_day_on_fill_as_before(shop):
    window = {**FILLED, "from": "2026-01-10", "grain": "day", "to": "2026-01-13"}
    reply = shop.ask("orders", time=window)
    assert [row[1] for row in reply.rows] == [0, 0, 1, 0]
    assert partial(reply) == []
    assert reply.columns[1].may_be_added_up.across_periods is True
    early = {**window, "from": "2026-01-08"}
    assert [row[1] for row in shop.rows("orders", time=early)] == [None, None, 0, 0, 1, 0]


def test_a_period_the_window_ends_before_coverage_is_blank(shop):
    cut = {**FILLED, "from": "2026-01-01", "to": "2026-01-05"}
    assert shop.rows("orders", {"y": "ytd(orders)"}, "visits", time=cut) == [[JAN, None, None, 1]]


def test_time_functions_read_the_covered_periods(shop):
    metrics = [
        {"run": "running(orders)"},
        {"ytd": "ytd(orders)"},
        {"two": "rolling(orders, 2 months)"},
        {"before": "previous(orders)"},
        {"part": "share(orders)"},
    ]
    expected = [
        [DEC, None, None, None, None],
        [JAN, 2, 2, 2, None],
        [FEB, 2, 2, 2, 2],
        [MAR, 3, 3, 1, 0],
    ]
    filled = shop.rows(*metrics, time=FILLED)
    assert [row[:5] for row in filled] == expected
    assert [row[5] for row in filled] == [None, 1, None, 1]
    # without a fill, the periods of visits list the same values beside it
    assert [r[:5] for r in shop.rows(*metrics[:4], "visits", time=MONTHS)] == expected
    # a sum no row of which is read is 0 where it is covered and blank where it is not
    spent = [{"run": "running(spend)"}, {"two": "rolling(spend, 2 months)"}, "calls"]
    assert shop.rows(*spent, time={**FILLED, "to": "2026-02-28"}) == [
        [DEC, None, None, 1],
        [JAN, None, None, 0],
        [FEB, 7, 7, 0],
    ]


def test_each_group_is_blank_before_coverage(shop):
    assert shop.rows("orders", {"run": "running(orders)"}, by=["account"], time=FILLED) == [
        [DEC, 1, None, None],
        [DEC, 2, None, None],
        [JAN, 1, 1, 1],
        [JAN, 2, 1, 1],
        [FEB, 1, 0, 1],
        [FEB, 2, 0, 1],
        [MAR, 1, 1, 2],
        [MAR, 2, 0, 1],
    ]


def test_arithmetic_is_covered_from_the_latest_first_day_and_does_not_add_up(shop):
    reply = shop.ask({"net": "revenue - spend"}, {"both": "calls + calls"}, time=FILLED)
    assert [[_plain(v) for v in row] for row in reply.rows] == [
        [DEC, None, 2],
        [JAN, None, 0],
        [FEB, -7, 0],
        [MAR, -3, 2],
    ]
    net, both = reply.columns[1:]
    assert (net.may_be_added_up.across_periods, both.may_be_added_up.across_periods) == (
        False,
        True,
    )


def test_a_daily_average_leaves_out_the_days_before_coverage(shop):
    reply = shop.ask({"daily": "avg(orders per day)"}, time=FILLED)
    # 22 covered days of January, all of February, ten days of March
    assert [_plain(row[1]) for row in reply.rows] == [
        None,
        round(2 / 22, 6),
        0,
        0.1,
    ]
    column = reply.columns[1]
    assert column.per.members == 22 + 28 + 10
    assert _plain(column.total) == round(3 / 60, 6)


def test_a_total_is_blank_when_its_window_ends_before_coverage(shop):
    window = {"from": "2025-12-01", "to": "2026-01-05", "now": NOW}
    reply = shop.ask("orders", "revenue", "visits", {"d": "avg(orders per day)"}, time=window)
    assert [[_plain(v) for v in row] for row in reply.rows] == [[None, None, 1, None]]
    assert [c.total for c in reply.columns] == [None, None, 1, None]
    assert ("2025-12-01", "before_coverage", ["orders", "revenue"]) in partial(reply)
    straddling = shop.ask("orders", time={**window, "to": "2026-01-31"})
    assert partial(straddling) == [("2025-12-01", "before_coverage", ["orders"])]
    covered = shop.ask("orders", time={**window, "from": "2026-02-01", "to": "2026-02-28"})
    assert covered.rows == [[0]] and partial(covered) == []


def test_a_parent_level_value_is_blank_when_the_window_ends_before_coverage(shop):
    window = {"from": "2025-12-01", "to": "2026-01-05", "now": NOW}
    reply = shop.ask("visits", {"all": "at(orders)"}, by=["account"], time=window)
    assert reply.verdict == "composed", (reply.message, reply.errors)
    assert reply.rows
    assert [row[2] for row in reply.rows] == [None] * len(reply.rows)


def test_an_undated_call_states_the_last_covered_day_and_counts_every_row(shop):
    reply = shop.ask("orders")
    assert reply.rows == [[4]]
    assert str(reply.time.as_of) == "2026-03-10"
    assert reply.time.coverage_from is None and reply.time.partial_periods is None
    assert str(reply.time.measures[0].declared_from) == "2026-01-10"
    listing = shop.ask(by=["kind"])
    assert str(listing.time.as_of) == "2026-03-10"


UNUSABLE = {
    "no row": [("visits", None, "2026-03-10")],
    "blank last day": [("orders", "2026-01-10", None), ("visits", None, "2026-03-10")],
    "two rows": [
        ("orders", "2026-01-10", "2026-03-10"),
        ("orders", "2026-01-10", "2026-03-10"),
        ("visits", None, "2026-03-10"),
    ],
    "first after last": [("orders", "2026-03-11", "2026-03-10"), ("visits", None, "2026-03-10")],
    "another spelling": [("ORDERS", "2026-01-10", "2026-03-10"), ("visits", None, "2026-03-10")],
}


@pytest.mark.parametrize("rows", UNUSABLE.values(), ids=UNUSABLE)
def test_days_that_cannot_be_used_fill_nothing_and_give_no_zero(shop, rows):
    shop.loads(*rows)
    reply = shop.ask("orders", "visits", time=FILLED)
    assert [(entry.check, entry.reason) for entry in reply.not_measured] == [
        ("coverage", "unusable_dates")
    ]
    # each period holds the rows there are: no period is added, and no missing row reads 0
    assert [row[:2] for row in reply.rows] == [[DEC, 1], [JAN, 2], [FEB, None], [MAR, 1]]
    assert reply.time.empty_periods.filled == 0
    assert reply.time.coverage_through is None and reply.time.partial_periods is None
    for path in (
        "time.coverage_through",
        "time.measures[].declared_through",
        "time.partial_periods",
    ):
        assert reply.null_reasons[path] == "failed"
    orders, visits = reply.time.measures
    assert orders.declared_through is None and str(visits.declared_through) == "2026-03-10"
    assert "Not measured: the covered days" in render_text(reply)
    empty = {"from": "2025-11-01", "to": "2025-11-30", "now": NOW}
    assert shop.rows("orders", "revenue", "visits", time=empty) == [[None, None, 0]]
    # a call with no window still counts its rows, and says that the day is not known
    undated = shop.ask("orders")
    assert undated.rows == [[4]] and undated.time.as_of is None
    assert undated.not_measured[0].check == "coverage"


def test_a_cohort_whose_days_are_not_known_fills_nothing(shop):
    shop.loads(COVERED[0])  # none for visits, which only the for entry reads
    cohort = {"for": ["account with visits >= 1"]}
    reply = shop.ask("orders", "revenue", {"sum": "running(orders)"}, time=FILLED, **cohort)
    assert [[_plain(v) for v in row] for row in reply.rows] == [[JAN, 1, 10, 1]]
    assert [(n.check, n.reason) for n in reply.not_measured] == [("coverage", "unusable_dates")]
    assert reply.time.empty_periods.filled == 0
    assert reply.time.coverage_through is None and reply.time.partial_periods is None
    # nor is it known that nobody passes in the months with no visit
    assert reply.for_[0].passing is None and reply.null_reasons["for[].passing"] == "failed"
    assert "No period is filled" in render_text(reply)
    # with no grain, and beside a measure that has rows, no row of the cohort is no 0 either
    march = {"from": "2026-03-01", "to": "2026-03-31", "now": NOW}
    asked = ["orders", "revenue", "buyers", {"both": "orders + calls"}]
    assert shop.rows(*asked, time=march, **cohort) == [[None, None, None, None]]
    # an entry of a metric's own, or one over all time, says no more
    own = shop.ask("visitor_orders", {"daily": "avg(visitor_orders per day)"}, time=FILLED)
    assert own.rows == [[JAN, 1, 1.0]] and own.time.empty_periods.filled == 0
    assert shop.rows("visitor_orders", time=march) == [[None]]
    ever = {"for": ["account with visits >= 1 over all time"]}
    assert [row[1] for row in shop.rows("orders", time=FILLED, **ever)] == [None, 2, 1]
    # with its days known, the same call fills
    shop.loads(*COVERED)
    assert shop.rows("orders", time=FILLED, **cohort) == [
        [DEC, None],
        [JAN, 1],
        [FEB, 0],
        [MAR, 0],
    ]


def test_a_distinct_count_of_blank_values_is_0_with_or_without_known_days(shop):
    """A row whose value is blank is a row: only no row at all leaves a count not known."""
    metrics = [
        "marks",
        {"kinds": "count_distinct(sort)"},
        {"both": "marks + count_distinct(sort)"},
        "sorts",
        "big_sorts",
    ]
    month = {"from": "2026-03-01", "to": "2026-03-31", "now": NOW}
    package = shop.blank_kinds()
    ask = {"package": package, "time": month}
    shop.loads(*COVERED, ("blank_kinds", None, "2026-03-10"))
    assert shop.rows(*metrics, **ask) == [[1, 0, 1, 0, 0]]
    shop.loads()
    assert shop.rows(*metrics, **ask) == [[1, 0, 1, 0, None]]
    by_month = {"package": package, "time": {**month, "grain": "month"}}
    assert shop.rows(*metrics, **by_month) == [[MAR, 1, 0, 1, 0, None]]
    before = {**month, "from": "2026-02-01", "to": "2026-02-28"}
    assert shop.rows(*metrics, package=package, time=before) == [[None] * 5]


def test_a_least_or_greatest_value_is_blank_outside_the_covered_days(shop):
    """`max(kind)` reads the rows of its period only: blank before the first covered day, though
    the table holds a row there, and blank, never a made-up value, where no row is known."""
    asked = ["orders", {"last_kind": "max(kind)"}, {"first_kind": "min(kind)"}]
    assert shop.rows(*asked, time=FILLED) == [
        [DEC, None, None, None],
        [JAN, 2, "paid", "free"],
        [FEB, 0, None, None],
        [MAR, 1, "paid", "paid"],
    ]
    shop.loads()  # no covered day is known: nothing is filled
    assert shop.rows(*asked, time={**FILLED, "from": "2026-01-01"}) == [
        [JAN, 2, "paid", "free"],
        [MAR, 1, "paid", "paid"],
    ]


def test_a_table_that_cannot_be_read_fills_nothing(shop):
    for wrong in (
        LOADS.replace("pipeline_loads", "no_such_table"),
        LOADS.replace("loaded_through", "x"),
    ):
        package = shop.declared(wrong)
        reply = shop.ask("orders", {"run": "running(orders)"}, package=package, time=FILLED)
        assert reply.verdict == "composed" and reply.statement_sent
        assert [(entry.check, entry.reason) for entry in reply.not_measured] == [
            ("coverage", "warehouse_error")
        ]
        assert reply.rows == [[DEC, 1, 1], [JAN, 2, 3], [MAR, 1, 4]]
    shop.declared(LOADS)


def test_a_failed_read_that_closes_its_connection_does_not_fail_the_answer(shop, monkeypatch):
    opened, enter = [], _connection.opened
    monkeypatch.setattr(WarehouseConnection, "usable", property(lambda self: self is not opened[0]))

    @contextmanager
    def recorded(*args, **kwargs):
        with enter(*args, **kwargs) as connection:
            opened.append(connection)
            yield connection

    monkeypatch.setattr(_connection, "opened", recorded)
    package = shop.declared(LOADS.replace("pipeline_loads", "no_such_table"))
    reply = shop.ask("orders", package=package, time=FILLED)
    assert len(opened) == 2
    assert reply.rows == [[DEC, 1], [JAN, 2], [MAR, 1]]
    assert [entry.check for entry in reply.not_measured] == ["coverage"]
    shop.declared(LOADS)


@ON_DUCKDB
def test_an_executor_may_give_the_days_as_text(shop):
    sent = []

    class Executor:
        def execute(self, sql, params=()):
            sent.append(sql)
            with duckdb.connect(shop.warehouse.connection["path"], read_only=True) as connection:
                found = connection.execute(sql)
                names = [column[0] for column in found.description]
                rows = [
                    [str(v) if type(v) is dt.date else v for v in row] for row in found.fetchall()
                ]
            return [dict(zip(names, row, strict=True)) for row in rows]

    call = {"metrics": ["orders"], "time": FILLED}
    reply = query(shop.package, call, connection=Executor())
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
    assert [row[1] for row in reply.rows] == [None, 2, 0, 1] and reply.not_measured == []
    assert "pipeline_loads" in sent[0] and not any("pipeline_loads" in sql for sql in sent[1:])


def test_a_first_day_that_is_not_configured_is_not_known(shop):
    package = shop.declared(LOADS.replace("from: loaded_from, ", ""))
    reply = shop.ask("orders", package=package, time=FILLED)
    assert [row[1] for row in reply.rows] == [1, 2, 0, 1]
    assert reply.time.coverage_from is None and reply.time.measures[0].declared_from is None
    shop.declared(LOADS)


def test_a_last_day_after_today_covers_through_today(shop):
    shop.loads(("orders", "2026-01-10", "2026-12-31"))
    reply = shop.ask("orders", time={**FILLED, "to": "2026-04-30"})
    assert str(reply.time.coverage_through) == "2026-03-20"
    assert [row[1] for row in reply.rows] == [None, 2, 0, 1]


def test_the_package_and_its_revision_do_not_change_with_a_load(shop):
    before = shop.package.model_dump()
    first = shop.ask("orders", time=FILLED)
    shop.loads(("orders", "2026-01-10", "2026-02-10"))
    second = shop.ask("orders", time=FILLED)
    assert (str(first.time.coverage_through), str(second.time.coverage_through)) == (
        "2026-03-10",
        "2026-02-10",
    )
    assert first.revision == second.revision == shop.package.revision
    assert shop.package.model_dump() == before
    assert all(m.as_of is None for m in shop.package._loaded.models.values())


def test_the_read_is_one_statement_listed_with_the_others(shop):
    reply = shop.ask("orders", "visits", time=FILLED)
    (read,) = [other for other in reply.sql_also if other.for_ == "coverage"]
    assert read.sql.count("'orders'") == read.sql.count("'visits'") == 1 and "spend" not in read.sql
    table = f"{shop.warehouse.schema}.pipeline_loads"
    assert reply.tables_read[table] == ["loaded_from", "loaded_through", "table_name"]
    plain = shop.ask("calls", time=FILLED)
    assert table not in plain.tables_read
    assert not any(other.for_ == "coverage" for other in plain.sql_also)


def test_a_callers_condition_never_filters_the_loads_table(shop, tmp_path):
    condition = RowCondition(where="account_id = :id", params={"id": 1})
    view = CallerView(row_conditions={"account": condition})
    reply = shop.ask("orders", "visits", caller_view=view, time=FILLED)
    assert reply.verdict == "defined", (reply.message, reply.errors)
    assert [row[1:] for row in reply.rows] == [[None, 0], [1, 1], [0, 0], [1, 0]]
    (read,) = [other for other in reply.sql_also if other.for_ == "coverage"]
    assert "account" not in read.sql
    # an export is written under the same condition, whatever dates it was given
    path = tmp_path / "one.csv"
    call = {"metrics": ["orders"], "time": FILLED}
    connection = shop.warehouse.connection
    done = export(shop.package, call, path, connection=connection, caller_view=view)
    assert done.verdict == "defined", done.message
    lines = path.read_text().splitlines()[1:]
    assert [line.split(",")[1] for line in lines] == ["", "1", "0", "1"]
    hidden = shop.ask("orders", caller_view=CallerView(sees_sql=False), time=FILLED)
    assert hidden.sql_also is None and hidden.tables_read is None
    assert "pipeline_loads" not in hidden.model_dump_json()
    assert str(hidden.time.coverage_from) == "2026-01-10"


def test_an_export_is_written_with_the_covered_days(shop, tmp_path):
    call = {"metrics": ["orders"], "time": FILLED}
    path = tmp_path / "orders.csv"
    done = export(shop.package, call, path, connection=shop.warehouse.connection)
    assert done.verdict == "defined", done.message
    values = [line.split(",")[1] for line in path.read_text().splitlines()[1:]]
    assert values == ["", "2", "0", "1"] and done.not_measured == []
    shop.loads()
    done = export(shop.package, call, path, connection=shop.warehouse.connection)
    values = [line.split(",")[1] for line in path.read_text().splitlines()[1:]]
    assert values == ["1", "2", "1"]
    assert [(n.check, n.reason) for n in done.not_measured] == [("coverage", "unusable_dates")]
    assert "not read" not in done.message


def check(shop, **options):
    report = check_package(
        shop.folder, only=["load_dates"], connection=shop.warehouse.connection, **options
    )
    return {item.subject.file: item for item in report.live.items}


def test_check_reads_the_loads_table_and_the_rows_outside_the_days(shop):
    found = check(shop)
    assert {file: item.status for file, item in found.items()} == {
        "package.yml": "ok",
        "models/orders.yml": "warn",
        "models/spend.yml": "ok",
        "models/visits.yml": "ok",
    }
    orders = found["models/orders.yml"]
    assert orders.counts["rows_before"] == {"ordered_on": 1}
    assert orders.counts["rows_after"] == {"ordered_on": 0}
    assert orders.subject.text == "as_of: loads"
    shop.loads(
        ("orders", "2026-01-10", "2026-03-10"),
        ("orders", "2026-01-10", "2026-03-10"),
        ("visits", "2026-01-01", None),
        ("spend", "2026-03-11", "2026-03-10"),
    )
    found = check(shop)
    assert {item.status for item in found.values()} == {"fail"}
    assert found["package.yml"].counts["repeated_tables"] == 1
    assert "has 2 rows for orders" in found["models/orders.yml"].message
    assert "is after its last" in found["models/spend.yml"].message
    assert "is blank" in found["models/visits.yml"].message
    shop.loads(("orders", None, "2999-01-01"), ("visits", None, "2026-01-31"))
    found = check(shop, models=["orders", "visits", "spend"])
    assert "is after today" in found["models/orders.yml"].message
    assert "no row for spend" in found["models/spend.yml"].message
    assert found["models/visits.yml"].counts["rows_after"] == {"visited_on": 1}


@ON_DUCKDB
def test_check_takes_a_table_name_only_as_a_query_does(shop):
    """A column that compares names in any letter case finds a row under another spelling. The
    collation is DuckDB's."""
    table = f"{shop.warehouse.schema}.pipeline_names"
    shop.warehouse.run(
        f"CREATE OR REPLACE TABLE {table} "
        "(table_name VARCHAR COLLATE NOCASE, loaded_from DATE, loaded_through DATE)"
    )
    package = shop.declared(LOADS.replace("pipeline_loads", "pipeline_names"))
    try:
        for spelled, usable in (("ORDERS", False), ("orders", True)):
            shop.warehouse.run(f"DELETE FROM {table}")
            shop.warehouse.run(
                f"INSERT INTO {table} VALUES ('{spelled}', DATE '2025-12-01', DATE '2026-03-10')"
            )
            reply = shop.ask("orders", package=package, time=FILLED)
            assert (reply.not_measured == []) is usable
            assert [row[1] for row in reply.rows] == ([1, 2, 0, 1] if usable else [1, 2, 1])
            found = check(shop, models=["orders"])["models/orders.yml"]
            assert found.status == ("ok" if usable else "fail"), found.message
            assert found.counts["entries"] == (1 if usable else 0)
            assert usable or "no row for orders, as table: writes it" in found.message
        # two spellings are one name to the warehouse, so neither the check nor a query picks one
        shop.warehouse.run(f"INSERT INTO {table} VALUES ('ORDERS', NULL, DATE '2026-03-10')")
        reply = shop.ask("orders", package=package, time=FILLED)
        assert [n.reason for n in reply.not_measured] == ["unusable_dates"]
        assert check(shop, models=["orders"])["models/orders.yml"].status == "fail"
    finally:
        shop.declared(LOADS)


def test_a_loads_table_that_is_a_models_table_is_never_read(shop):
    """The files are refused when they load; a package put together otherwise is refused too."""
    with pytest.raises(PackageInvalid) as invalid:
        shop.declared("loads: {table: orders, name: kind, through: ordered_on}\n")
    (finding,) = invalid.value.report.static.findings
    assert (finding.code, finding.file) == ("loads_table_is_a_model", "package.yml")
    package = shop.declared(LOADS)
    package._loaded = replace(package._loaded, loads=LoadsDef("ORDERS", "kind", None, "ordered_on"))
    condition = RowCondition(where="account_id = :id", params={"id": 1})
    views = [
        None,
        CallerView(row_conditions={"account": condition}, sees_sql=False),
        CallerView(sees_sql=False),
    ]
    for view in views:
        for dry_run in (False, True):
            # visits is asked for alone, so orders is no table of the call
            for metric in ("orders", "visits"):
                reply = shop.ask(
                    metric, package=package, caller_view=view, time=FILLED, dry_run=dry_run
                )
                assert reply.verdict == "not_available", reply.message
                assert reply.rows is None and reply.statement_sent is False
                assert reply.time.coverage_through is None
                assert "2026-03" not in str(reply.message)
        assert shop.ask("calls", package=package, caller_view=view, time=FILLED).rows


def test_check_reads_a_loads_table_whose_columns_are_words_of_sql(shop):
    """Alone, `user` is the login on PostgreSQL, and `end` stops the statement on DuckDB."""
    plain = {file: (item.status, item.counts) for file, item in check(shop).items()}
    shop.declared("loads: {table: word_loads, name: user, from: desc, through: end}\n")
    try:
        found = check(shop)
    finally:
        shop.declared(LOADS)
    assert {file: (item.status, item.counts) for file, item in found.items()} == plain


def test_check_finds_a_loads_table_that_cannot_be_used(shop):
    for wrong, said in (
        (LOADS.replace("pipeline_loads", "no_such_table"), "does not exist"),
        (LOADS.replace("loaded_from", "since"), "do not exist: since"),
        (LOADS.replace("from: loaded_from", "from: table_name"), "name DATE columns: table_name"),
    ):
        shop.declared(wrong)
        found = check(shop)
        assert found["package.yml"].status == "fail" and said in found["package.yml"].message
        orders = found["models/orders.yml"]
        assert (orders.status, orders.reason) == ("not_measured", "missing_column")
    shop.declared(LOADS)


FUNNEL_COVERED = [
    ("balances", "2026-01-10", "2026-03-10"),
    ("signups", "2026-01-05", "2026-03-10"),
    ("purchases", "2026-02-10", "2026-03-10"),
]


@pytest.fixture
def funnel_loads(verifier_warehouse):
    """The funnel's loads table without one table's row, for as long as the block runs."""
    table = f"{verifier_warehouse.schema}.funnel_loads"

    def put(rows):
        verifier_warehouse.run(f"TRUNCATE TABLE {table}")
        for row in rows:
            values = ", ".join(f"'{value}'" for value in row)
            verifier_warehouse.run(f"INSERT INTO {table} VALUES ({values})")

    @contextmanager
    def given(*, without):
        put(row for row in FUNNEL_COVERED if row[0] != without)
        try:
            yield
        finally:
            put(FUNNEL_COVERED)

    return given


@pytest.fixture(scope="module")
def funnel(verifier_warehouse):
    """Balances covered from January 10, sign-ups from January 5 and purchases from February 10."""
    built = verifier_warehouse.build(
        name="funnel",
        graph="entities: [customer, signup, purchase]",
        models={
            "balances": """table: balances
keys: {customer_id: foreign customer}
clocks: [held_on]
snapshot: {of: customer, every: held_on}
dimensions: [note]
measures:
  balance: {is: last(amount), empty: zero}
  holders: count_distinct(customer)
  notes: count_distinct(note)
""",
            "signups": """table: signups
keys: {signup_id: primary signup, customer_id: foreign customer}
clocks: [signed_on]
measures: {signups: count()}
""",
            "purchases": """table: purchases
keys: {purchase_id: primary purchase, customer_id: foreign customer}
clocks: [bought_on]
measures: {purchases: count()}
""",
        },
        tables={
            "balances": (
                [
                    ("customer_id", "int"),
                    ("held_on", "date"),
                    ("amount", "int"),
                    ("note", "text?"),
                ],
                [
                    (1, "2025-12-31", 9, None),
                    (1, "2026-01-31", 5, None),
                    (2, "2026-01-31", 6, None),
                ],
            ),
            "signups": (
                [("signup_id", "int"), ("customer_id", "int"), ("signed_on", "date")],
                [(1, 1, "2026-01-10"), (2, 2, "2026-02-12"), (3, 3, "2026-02-13")],
            ),
            "purchases": (
                [("purchase_id", "int"), ("customer_id", "int"), ("bought_on", "date")],
                [(1, 2, "2026-02-14")],
            ),
            "funnel_loads": (
                [("tbl", "text"), ("first_day", "date?"), ("last_day", "date?")],
                FUNNEL_COVERED,
            ),
        },
    )
    folder = Path(built.root)
    for path in [*(folder / "models").glob("*.yml"), folder / "package.yml"]:
        line = (
            "loads: {table: funnel_loads, name: tbl, from: first_day, through: last_day}\n"
            if path.name == "package.yml"
            else "as_of: loads\n"
        )
        path.write_text(path.read_text(encoding="utf-8") + line, encoding="utf-8")
    package = load_package(folder)

    def ask(*metrics, **call):
        connection = verifier_warehouse.connection
        reply = query(package, {"metrics": list(metrics), **call}, connection=connection)
        assert reply.verdict in ("defined", "composed"), (reply.message, reply.warehouse_error)
        return reply, [[_plain(value) for value in row] for row in reply.rows]

    return ask


def test_a_balance_is_blank_before_its_coverage_and_empty_after_it(funnel):
    window = {**FILLED, "to": "2026-02-28"}
    reply, rows = funnel("balance", "holders", {"was": "previous(balance)"}, time=window)
    assert rows == [[DEC, None, None, None], [JAN, 11, 2, None], [FEB, 0, 0, 11]]
    assert partial(reply) == [(JAN, "before_coverage", ["balance", "holders"])]


def test_a_conversion_is_covered_from_the_later_of_its_two_first_days(funnel):
    rate = {"rate": "conversion(signups, purchases per customer, within 7 days)"}
    window = {**FILLED, "to": "2026-02-28"}
    reply, rows = funnel("signups", rate, time=window)
    assert rows == [[DEC, None, None], [JAN, 1, None], [FEB, 2, 0.5]]
    assert (JAN, "before_coverage", ["signups"]) in partial(reply)
    before = {"from": "2026-01-01", "to": "2026-01-31", "now": NOW}
    assert funnel("signups", rate, time=before)[1] == [[1, None]]


def test_a_conversion_to_a_table_whose_days_are_not_known_fills_nothing(funnel, funnel_loads):
    rate = {"rate": "conversion(signups, purchases per customer, within 7 days)"}
    with funnel_loads(without="purchases"):
        reply, rows = funnel("signups", rate, time=FILLED)
        assert rows == [[JAN, 1, None], [FEB, 2, 0.5]]  # January's 0 of 1 is not known
        assert reply.time.empty_periods.filled == 0 and reply.time.coverage_through is None
        assert [entry.reason for entry in reply.not_measured] == ["unusable_dates"]
        january = {"from": "2026-01-01", "to": "2026-01-31", "now": NOW}
        assert funnel("signups", rate, time=january)[1] == [[1, None]]
        assert funnel(rate)[1] == [[_plain(1 / 3)]]  # with no window it counts the rows there are


def test_a_balance_whose_days_are_not_known_counts_the_rows_of_the_day_read(funnel, funnel_loads):
    january = {"from": "2026-01-01", "to": "2026-01-31", "now": NOW}
    march = {"from": "2026-03-01", "to": "2026-03-10", "now": NOW}
    for without in (None, "balances"):
        with funnel_loads(without=without):
            assert funnel("balance", "notes", time=january)[1] == [[11, 0]]
            held = funnel("balance", "notes", time=march)[1]
            assert held == ([[None, None]] if without else [[0, 0]])
