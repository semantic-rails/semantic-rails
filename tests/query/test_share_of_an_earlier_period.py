"""A share of an earlier period is divided by every group of that period, with a row in the period
shown or not, and lists them all, so the shares add up to 1.

West sold 20 of February's 80. North sold the other 60 and nothing in March, and March divided by
the regions that sold in March: west read 1. `previous(previous(x))` lost its value the same way,
where a group has no row in the period between. The answers for `ROWS` are worked out by hand; the
others from the rows, in plain Python.
"""

import datetime as dt

import duckdb
import pytest

from semantic_rails import query

GRAPH = "entities: [sale]\n"
MODELS = {
    "sales": """table: sales
keys: {sale_id: primary sale}
clocks: [sold_on]
dimensions: [region, channel]
measures:
  amount: sum(amount)
  sales: count()
"""
}
METRICS = "last_share: share(previous(amount, 1 month) across region)\n"
ROWS = [
    (1, "2025-01-05", "east", "web", 10),
    (2, "2025-01-06", "west", "web", 30),
    (3, "2025-01-07", "north", "desk", 60),
    (4, "2025-02-05", "west", "web", 20),
    (5, "2025-02-06", "north", "web", 50),
    (6, "2025-02-20", "north", "desk", 10),
    (7, "2025-03-05", "east", "desk", 40),
    (8, "2025-03-06", "west", "web", 25),
    (9, "2025-04-01", "east", "web", 5),
    (10, "2025-04-02", "north", "desk", 15),
]
TABLES = {
    "sales": (
        [
            ("sale_id", "int"),
            ("sold_on", "date"),
            ("region", "text"),
            ("channel", "text"),
            ("amount", "int"),
        ],
        ROWS,
    )
}
LISTED = {(int(day[5:7]), region) for _, day, region, _, _ in ROWS}  # with a row of their own


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("shares")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS)


def _asked(built, written: str, **more) -> dict:
    time = {"grain": "month", "from": "2025-01", "to": "2025-04", **more.pop("time", {})}
    call = {"metrics": [{"x": written}], "by": ["region"], "time": time, **more}
    out = query(built.package, call, connection=built.connection)
    assert out.rows is not None and out.not_measured == [], out.message
    assert out.rows_total == len(out.rows)
    return {(dt.date.fromisoformat(str(m)[:10]).month, region): x for m, region, x in out.rows}


def _shares(rows, months: int = 1, value=lambda row: row[4]) -> dict:
    """Each region's part of the total `months` before, for the months shown."""
    sums: dict = {}
    for row in rows:
        month = int(row[1][5:7]) + months
        sums[(month, row[2])] = sums.get((month, row[2]), 0) + value(row)
    whole = {m: sum(v for (month, _), v in sums.items() if month == m) for m, _ in sums}
    return {key: v / whole[key[0]] for key, v in sums.items() if key[0] <= 4}


def _with_value(found: dict) -> dict:
    return {key: float(value) for key, value in found.items() if value is not None}


def test_the_shares_of_the_month_before_worked_out_by_hand(built):
    found = _asked(built, "share(previous(amount, 1 month) across region)")
    assert _with_value(found) == pytest.approx(
        {
            (2, "east"): 10 / 100,
            (2, "west"): 30 / 100,
            (2, "north"): 60 / 100,
            (3, "west"): 20 / 80,
            (3, "north"): 60 / 80,
            (4, "east"): 40 / 65,
            (4, "west"): 25 / 65,
        }
    )
    assert set(found) == LISTED | set(_with_value(found))


def test_the_shares_of_every_region_of_the_month_before_add_up_to_1(built):
    """The regions come from plain SQL: a share divided by fewer regions adds up to 1 without them."""
    with duckdb.connect(built.connection["path"], read_only=True) as plain:
        sold = plain.execute(
            "SELECT DISTINCT month(sold_on) + 1, region FROM shop.sales "
            "WHERE sold_on < DATE '2025-04-01'"
        ).fetchall()
    found = _with_value(_asked(built, "share(previous(amount, 1 month) across region)"))
    assert set(found) == set(sold)
    sums = {month: sum(found[key] for key in sold if key[0] == month) for month, _ in sold}
    assert sums == pytest.approx({2: 1, 3: 1, 4: 1})  # January has no month before it


def test_the_question_alone_has_the_rows_it_has_beside_a_rolling_total(built):
    """The total of two months reads the same groups: those of the month and of the one before."""
    written = "share(previous(amount, 1 month) across region)"
    call = {
        "metrics": [{"x": written}, {"total": "rolling(amount, 2 months)"}],
        "by": ["region"],
        "time": {"grain": "month", "from": "2025-01", "to": "2025-04"},
    }
    out = query(built.package, call, connection=built.connection)
    beside = {(dt.date.fromisoformat(str(r[0])[:10]).month, r[1]): r[2] for r in out.rows}
    alone = _asked(built, written)
    assert alone == beside
    assert alone[(3, "west")] == pytest.approx(20 / 80)  # of February's 80
    assert alone[(3, "north")] == pytest.approx(60 / 80)  # no row in March


WEB = [row for row in ROWS if row[3] == "web"]


@pytest.mark.parametrize(
    ("written", "expected", "more"),
    [
        ("share(previous(amount, 1 month))", _shares(ROWS), {}),
        ("share(previous(amount, 2 months) across region)", _shares(ROWS, 2), {}),
        (
            "share(previous(sales, 1 month) across region)",
            _shares(ROWS, value=lambda row: 1),
            {},
        ),
        ("last_share", _shares(ROWS), {}),
        ("last_share where channel = 'web'", _shares(WEB), {}),
        (
            "share(previous((amount where channel = 'web'), 1 month) across region)",
            _shares(WEB),
            {},
        ),
        ("last_share", _shares(WEB), {"where": ["channel = 'web'"]}),
        ("last_share", _shares(ROWS), {"time": {"from": "2025-02"}}),
    ],
)
def test_every_way_to_write_it_divides_by_every_region(built, written, expected, more):
    found = _with_value(_asked(built, written, **more))
    first = int(more.get("time", {}).get("from", "2025-01")[5:])
    assert found == pytest.approx({key: v for key, v in expected.items() if key[0] >= first})


def test_the_share_of_the_month_before_agrees_with_the_month_before_of_the_share(built):
    divided = _asked(built, "share(previous(amount, 1 month) across region)")
    moved = _asked(built, "previous(share(amount across region), 1 month)")
    assert {key: divided[key] for key in moved} == pytest.approx(moved)


def test_an_earlier_period_of_an_earlier_period_reads_past_a_month_with_no_row(built):
    """And lists the groups with a row of their own, as `previous` does."""
    twice = _asked(built, "previous(previous(amount, 1 month), 1 month)")
    assert twice == _asked(built, "previous(amount, 2 months)")
    assert _with_value(twice) == {(3, "east"): 10, (3, "west"): 30, (4, "north"): 60}
    assert set(twice) == LISTED
    change = _asked(built, "previous(amount - previous(amount, 1 month), 1 month)")
    assert _with_value(change) == {(3, "east"): -10, (3, "west"): -10, (4, "north"): -60}
    filled = _asked(built, "previous(previous(amount, 1 month), 1 month)", time={"fill": "zero"})
    assert _with_value({key: filled[key] for key in LISTED if filled[key]}) == _with_value(twice)
