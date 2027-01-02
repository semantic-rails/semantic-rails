"""With `fill: zero` a running total lists every group it reads, also after the last filled period.

The fill ends at the period of `data_through`: the latest row at or before now, and with several
tables the earliest of those. A later period with a row is still shown, and a running total there
reads the earlier rows of every group. The expected rows are worked out here in plain Python.
"""

import datetime as dt

import duckdb
import pytest

from semantic_rails import query

GRAPH = "entities: [sale, refund, region]\n"
MODELS = {
    "sales": """table: sales
keys: {id: primary sale, region: foreign region}
clocks: [sold_on]
measures:
  sold: sum(amount)
  sales_n: count()
""",
    "refunds": """table: refunds
keys: {id: primary refund, region: foreign region}
clocks: [refunded_on]
measures:
  refunded: sum(amount)
""",
    "regions": "table: regions\nkeys: {name: primary region}\ndimensions: [name]\n",
}
SALES = [
    (1, "north", "2025-11-03", 1),
    (2, "north", "2026-02-10", 2),
    (3, "east", "2026-02-20", 4),
    (4, "east", "2026-06-10", 8),
    (5, "south", "2026-08-10", 16),
]
REFUNDS = [
    (1, "west", "2026-01-15", 32),
    (2, "west", "2026-04-12", 64),
    (3, "east", "2026-03-01", 128),
]
DATED = [("id", "int"), ("region", "text"), ("on_day", "date"), ("amount", "int")]
TABLES = {
    "sales": ([DATED[0], DATED[1], ("sold_on", "date"), DATED[3]], SALES),
    "refunds": ([DATED[0], DATED[1], ("refunded_on", "date"), DATED[3]], REFUNDS),
    "regions": ([("name", "text")], [("north",), ("east",), ("south",), ("west",)]),
}
NET = [(row[1], dt.date.fromisoformat(row[2]), row[3]) for row in SALES] + [
    (row[1], dt.date.fromisoformat(row[2]), -row[3]) for row in REFUNDS
]
SOLD = NET[: len(SALES)]
NOW = "2026-07-15T00:00:00Z"
WINDOW = {"from": "2026-01", "to": "2026-08", "grain": "month", "now": NOW}
SHOWN = [dt.date(2026, month, 1) for month in (1, 2, 3, 4, 5, 6, 7, 8)]


def _month(day: dt.date, back: int = 0) -> dt.date:
    whole = day.year * 12 + day.month - 1 - back
    return dt.date(whole // 12, whole % 12 + 1, 1)


# Each total and the first month it reads for a period.
TOTALS = {
    "rolling({}, 3 months)": lambda period: _month(period, 2),
    "ytd({})": lambda period: period.replace(month=1),
    "running({})": lambda period: SHOWN[0],
    "running({} over all time)": lambda period: dt.date.min,
}
# What is added up, its rows, and the last month the fill reaches: refunds end in April, and the
# last sale before now is in June.
READ = {"sold - refunded": (NET, 4), "sold": (SOLD, 6)}


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("filled")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, tables=TABLES)


def _asked(built, metrics, by, **time):
    call = {"metrics": metrics, "by": by, "limit": 1000, "time": {**WINDOW, **time}}
    result = query(built.package, call, connection=built.connection)
    assert result.rows is not None, result.message
    return result


def _table(result, keys: int) -> dict:
    return {
        (dt.date.fromisoformat(str(row[0])[:10]), *row[1:keys]): row[keys] for row in result.rows
    }


@pytest.mark.parametrize("read", READ)
@pytest.mark.parametrize("written", TOTALS)
def test_each_period_shown_lists_every_group_the_total_reads(built, written, read):
    rows, last_filled = READ[read]
    first = TOTALS[written]
    totals = {}
    for period in SHOWN:
        for region, day, amount in rows:
            if first(period) <= _month(day) <= period:
                totals[(period, region)] = totals.get((period, region), 0) + amount
    with_rows = {_month(day) for _, day, _ in rows}
    listed = {
        key: n for key, n in totals.items() if key[0] in with_rows or key[0].month <= last_filled
    }
    metric = [{"total": written.format(read)}]
    answer = _table(_asked(built, metric, ["region.name"], fill="zero"), 2)
    assert {key: n for key, n in answer.items() if key in listed} == listed
    # What else is listed is a filled pair: 0, and never in a period after the fill.
    others = {key: n for key, n in answer.items() if key not in listed}
    assert set(others.values()) <= {0}
    assert all(period.month <= last_filled for period, _ in others)
    whole = _table(_asked(built, metric, [], fill="zero"), 1)
    for period in {key[0] for key in answer}:
        assert sum(n for key, n in answer.items() if key[0] == period) == whole[(period,)]


def test_a_plain_column_beside_it_reads_zero_there(built):
    metrics = [{"total": "rolling(refunded, 3 months)"}, "sold", "sales_n"]
    result = _asked(
        built, metrics, ["region.name"], fill="zero", **{"from": "2026-06", "to": "2026-06"}
    )
    assert [row[1:] for row in result.rows] == [["east", 0, 8, 1], ["west", 64, 0, 0]]


def test_a_total_beside_it_leaves_the_count_of_filled_pairs_alone(built):
    """A pair with no rows that the fill added is a filled pair, also where a total reads earlier
    rows of its group."""
    window = {"from": "2026-01", "to": "2026-06"}
    rows = {(_month(day), region) for region, day, _ in SOLD if day.year == 2026 and day.month <= 6}
    metrics = ["sold", {"total": "ytd(sold)"}]
    periods = _asked(built, metrics, ["region.name"], fill="zero", **window).time.empty_periods
    groups = {region for _, region in rows}
    assert (periods.omitted, periods.filled) == (0, 6 * len(groups) - len(rows))


def test_the_reply_counts_the_groups_listed_as_shown(built):
    metric = [{"total": "rolling(sold - refunded, 3 months)"}]
    june = {"from": "2026-06", "to": "2026-06"}
    periods = _asked(built, metric, ["region.name"], fill="zero", **june).time.empty_periods
    assert (periods.omitted, periods.filled) == (0, 0)


def test_a_column_of_a_table_that_ends_earlier_leaves_no_group_out(built):
    """`ytd(sold)` reads sales alone; refunds, which end in April, only stand beside it. The west
    has refunds and no sale: it is listed with 0, as `fill: none` lists it."""
    june = {"from": "2026-06", "to": "2026-06"}
    total = [{"total": "ytd(sold)"}]
    alone = _asked(built, total, ["region.name"], fill="zero", **june).rows
    beside = _asked(built, [*total, "refunded"], ["region.name"], fill="zero", **june).rows
    assert [row[1:] for row in alone if row[2]] == [["east", 12], ["north", 2]]
    assert [row[1:] for row in beside] == [["east", 12, 0], ["north", 2, 0], ["west", 0, 0]]
    unfilled = _asked(built, [*total, "refunded"], ["region.name"], fill="none", **june).rows
    assert beside == unfilled


@pytest.mark.parametrize("by", [[], ["region.name"]])
def test_a_total_over_all_time_leaves_no_period_of_the_window_out(built, by):
    """The first sale of all is on November 3, 2025, two months into the window. The periods before
    it are listed, and the columns beside the total read what they read without it."""
    time = {"from": "2025-09", "to": "2025-12", "fill": "zero"}
    beside = ["sold", {"before": "previous(sold, 2 months)"}, {"daily": "avg(sales_n per day)"}]
    expected = [
        ["2025-09-01", 0, 0, 0],
        ["2025-10-01", 0, 0, 0],
        ["2025-11-01", 1, 0, pytest.approx(1 / 30)],
        ["2025-12-01", 0, 0, 0],
    ]
    alone = _asked(built, beside, by, **time).rows
    total = _asked(built, [*beside, {"ever": "running(sold over all time)"}], by, **time).rows
    for rows in (alone, [row[:-1] for row in total]):
        assert [[str(row[0])[:10], *row[-3:]] for row in rows] == expected
    assert [row[-1] for row in total] == [0, 0, 1, 1]


def test_a_window_before_the_first_row_is_filled_beside_a_total_over_all_time(built):
    metrics = ["sold", {"ever": "running(sold over all time)"}]
    rows = _asked(built, metrics, [], **{"from": "2025-07", "to": "2025-09"}, fill="zero").rows
    assert [(str(row[0])[:10], *row[1:]) for row in rows] == [
        ("2025-07-01", 0, 0),
        ("2025-08-01", 0, 0),
        ("2025-09-01", 0, 0),
    ]


def test_a_share_beside_rolling_past_data_through_excludes_hidden_groups(duckdb_built, tmp_path):
    """Groups absent in a period past data_through are not counted in a share's denominator."""
    sparse = duckdb_built(
        tmp_path / "sparse",
        graph="entities: [sale]\n",
        models={
            "sales": (
                "table: sales\n"
                "keys: {id: primary sale}\n"
                "clocks: [sold_on]\n"
                "dimensions: [region]\n"
                "measures:\n"
                "  amount: sum(amount)\n"
            )
        },
        tables={
            "sales": (
                [("id", "int"), ("region", "text"), ("sold_on", "date"), ("amount", "int")],
                [(1, "North", "2025-01-05", 10), (2, "East", "2025-03-05", 30)],
            )
        },
    )
    time = {
        "from": "2025-01",
        "to": "2025-03",
        "grain": "month",
        "fill": "zero",
        "now": "2025-01-31T00:00:00Z",
    }
    share = {"s": "share(amount + 1 across region)"}
    with duckdb.connect(sparse.connection["path"], read_only=True) as plain:
        march_sql = plain.execute(
            "WITH m AS ("
            "  SELECT region, SUM(amount) + 1 AS v"
            "  FROM shop.sales"
            "  WHERE sold_on >= DATE '2025-03-01' AND sold_on < DATE '2025-04-01'"
            "  GROUP BY region"
            ") SELECT region, v * 1.0 / SUM(v) OVER () FROM m ORDER BY region"
        ).fetchall()
    expected_march = {region: float(val) for region, val in march_sql}
    assert expected_march == {"East": 1.0}

    alone = query(
        sparse.package,
        {"metrics": [share], "by": ["region"], "time": time},
        connection=sparse.connection,
    )
    beside_rolling = query(
        sparse.package,
        {"metrics": [{"r": "rolling(amount, 1 month)"}, share], "by": ["region"], "time": time},
        connection=sparse.connection,
    )
    beside_nested_prev = query(
        sparse.package,
        {
            "metrics": [{"p": "previous(previous(amount, 1 month), 1 month)"}, share],
            "by": ["region"],
            "time": time,
        },
        connection=sparse.connection,
    )
    for result in (alone, beside_rolling, beside_nested_prev):
        assert result.rows is not None and result.not_measured == [], result.message
        march = {row[1]: float(row[-1]) for row in result.rows if str(row[0])[:7] == "2025-03"}
        assert march == pytest.approx(expected_march)
        jan = {row[1]: float(row[-1]) for row in result.rows if str(row[0])[:7] == "2025-01"}
        assert jan == pytest.approx({"East": 1 / 12, "North": 11 / 12})
