"""A running total lists, in each period shown, every group it has a value for.

`running`, `rolling`, `ytd`, `qtd` and `mtd` read a group's earlier rows, so a group with no row in
a period can still have a total there. With no fill a period is shown when it has a row; each of
its groups is then listed when the total reads a row of it, and the groups add up to the total of
the period. The expected rows are worked out here from the table's rows, in plain Python.
"""

import datetime as dt
import random

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = "entities: [account]\n"
MODELS = {
    "moves": """table: moves
keys: {account_id: foreign account}
clocks: [on_day]
dimensions: [region, kind]
measures:
  change: sum(amount)
  moved: count()
""",
    "visits": """table: visits
keys: {account_id: foreign account}
clocks: [seen_on]
dimensions: [region]
measures:
  seen: count()
""",
    "accounts": "table: accounts\nkeys: {id: primary account}\ndimensions: [tier]\n",
}
METRICS = "balance: running(change over all time)\n"
DAY = dt.date(2025, 1, 1)


def _rows(seed: int, many: int) -> list[tuple]:
    pick = random.Random(seed)
    return [
        (
            pick.randint(1, 6),
            (DAY + dt.timedelta(days=pick.randint(0, 500))).isoformat(),
            pick.choice(["east", "west", "north", None]),
            pick.choice(["new", "lost"]),
            pick.randint(-9, 30),
        )
        for _ in range(many)
    ]


MOVES = _rows(7, 45)
TABLES = {
    "moves": (
        [
            ("account_id", "int"),
            ("on_day", "date"),
            ("region", "text?"),
            ("kind", "text"),
            ("amount", "int"),
        ],
        MOVES,
    ),
    "visits": (
        [("account_id", "int"), ("seen_on", "date"), ("region", "text?")],
        [(1, "2025-02-03", "south"), (2, "2026-01-20", "east"), (3, "2026-02-11", "west")],
    ),
    "accounts": (
        [("id", "int"), ("tier", "text")],
        [(n, "a" if n < 4 else "b") for n in range(1, 7)],
    ),
}


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("moves")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS)


@pytest.fixture(scope="module")
def live(live_warehouse):
    package = live_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS)
    return package, live_warehouse.connection


def _start(grain: str, day: dt.date) -> dt.date:
    if grain == "week":
        return day - dt.timedelta(days=day.weekday())
    month = {"month": day.month, "quarter": day.month - (day.month - 1) % 3, "year": 1}
    return day if grain == "day" else day.replace(month=month[grain], day=1)


def _back(day: dt.date, months: int) -> dt.date:
    whole = day.year * 12 + day.month - 1 - months
    return day.replace(year=whole // 12, month=whole % 12 + 1)


# Each function, its grain, and the first day it reads for a period and the window's first day.
SPANS = {
    "running(change over all time)": ("month", lambda period, first: dt.date.min),
    "running(change)": ("month", lambda period, first: first),
    "rolling(change, 3 months)": ("month", lambda period, first: _back(period, 2)),
    "rolling(change, 10 days)": ("day", lambda period, first: period - dt.timedelta(days=9)),
    "rolling(change, 6 weeks)": ("week", lambda period, first: period - dt.timedelta(weeks=5)),
    "ytd(change)": ("month", lambda period, first: _start("year", period)),
    "qtd(change)": ("month", lambda period, first: _start("quarter", period)),
    "mtd(change)": ("day", lambda period, first: _start("month", period)),
}
BY = {"region": lambda row: (row[2],), "region, kind": lambda row: (row[2], row[3])}
WINDOWS = [("2025-10", "2026-03"), ("2026-02", "2026-02"), (None, None)]


def _expected(rows, grain, reads_from, group, window):
    dated = [(dt.date.fromisoformat(row[1]), group(row), row[4]) for row in rows]
    low, high = window
    first = dt.date.fromisoformat(f"{low}-01") if low else dt.date.min
    end = _back(dt.date.fromisoformat(f"{high}-01"), -1) if high else dt.date.max
    opening = first if first == dt.date.min else _start(grain, first)  # a week is read whole
    periods = {_start(grain, day) for day, _, _ in dated if opening <= day < end}
    found = {}
    for period in periods:
        for day, key, amount in dated:
            if (
                _start(grain, reads_from(period, first)) <= _start(grain, day) <= period
                and day < end
            ):
                found[(period, *key)] = found.get((period, *key), 0) + amount
    return found


def _asked(built, metrics, by, grain, window, **more):
    package, connection = built
    low, high = window
    view = more.pop("view", None)
    time = {"grain": grain, **({"from": low, "to": high} if low else {})}
    call = {"metrics": metrics, "by": by, "limit": 1000, "time": time, **more}
    result = query(package, call, connection=connection, caller_view=view)
    assert result.rows is not None, result.message
    return result


def _table(result, keys: int, value: int = 0) -> dict:
    rows = [(dt.date.fromisoformat(str(row[0])[:10]), *row[1:]) for row in result.rows]
    assert len({row[:keys] for row in rows}) == len(rows)
    # A sum may come back as a decimal, which a reply holds as text.
    found = {row[:keys]: row[keys + value] for row in rows}
    return {key: float(v) if isinstance(v, str) else v for key, v in found.items()}


@pytest.mark.parametrize("window", WINDOWS, ids=lambda window: window[0] or "all")
@pytest.mark.parametrize("by", BY)
@pytest.mark.parametrize("written", SPANS)
def test_each_period_lists_every_group_the_total_reads(built, written, by, window):
    grain, reads_from = SPANS[written]
    names = by.split(", ")
    asked = _asked(_pair(built), [{"total": written}], names, grain, window)
    assert _table(asked, 1 + len(names)) == _expected(MOVES, grain, reads_from, BY[by], window)
    whole = _asked(_pair(built), [{"total": written}], [], grain, window)
    added: dict = {}
    for (period, *_), value in _table(asked, 1 + len(names)).items():
        added[(period,)] = added.get((period,), 0) + value
    assert added == _table(whole, 1)


@pytest.mark.server
@pytest.mark.parametrize("written", SPANS)
def test_each_period_lists_every_group_the_total_reads_on_live_warehouses(live, written):
    grain, reads_from = SPANS[written]
    asked = _asked(live, [{"total": written}], ["region"], grain, WINDOWS[0])
    assert _table(asked, 2) == _expected(MOVES, grain, reads_from, BY["region"], WINDOWS[0])


def test_a_group_listed_for_its_total_alone_has_no_rows_of_its_own(built):
    asked = _asked(_pair(built), ["change", "moved", "balance"], ["region"], "month", WINDOWS[1])
    total = _expected(MOVES, "month", lambda period, first: dt.date.min, BY["region"], WINDOWS[1])
    own = _expected(MOVES, "month", lambda period, first: period, BY["region"], WINDOWS[1])
    assert _table(asked, 2, 2) == total
    assert _table(asked, 2, 0) == {key: own.get(key, 0) for key in total}
    assert set(total) - set(own)  # the case is there
    assert {key for key, rows in _table(asked, 2, 1).items() if rows} == set(own)


def _pair(built):
    return built.package, built.connection


def test_a_total_before_the_window_is_read_for_every_group(built):
    """`previous(ytd(...))` reads the year to date of the period before, for the groups that had
    no row in that period either."""
    whole = [{"before": "previous(ytd(change), 1 month)"}]
    asked = _asked(_pair(built), whole, ["region"], "month", WINDOWS[1])
    january = _expected(
        MOVES,
        "month",
        lambda period, first: _start("year", period),
        BY["region"],
        ("2026-01", "2026-01"),
    )
    read = {key[1:]: value for key, value in _table(asked, 2).items() if value is not None}
    assert read == {key[1:]: value for key, value in january.items()}


def test_a_measure_with_no_running_total_lists_the_groups_that_have_rows(built):
    for metric in ("change", {"before": "previous(change)"}):
        asked = _asked(_pair(built), [metric], ["region"], "month", WINDOWS[0])
        own = _expected(MOVES, "month", lambda period, first: period, BY["region"], WINDOWS[0])
        assert set(_table(asked, 2)) == set(own)


def test_conditions_and_shares_read_the_groups_listed(built):
    pair, spans = _pair(built), lambda period, first: dt.date.min
    kept = [row for row in MOVES if row[3] == "new"]
    asked = _asked(pair, ["balance"], ["region"], "month", WINDOWS[0], where=["kind = 'new'"])
    assert _table(asked, 2) == _expected(kept, "month", spans, BY["region"], WINDOWS[0])
    total = _expected(MOVES, "month", spans, BY["region"], WINDOWS[0])
    asked = _asked(pair, ["balance"], ["region"], "month", WINDOWS[0], having=["balance > 60"])
    assert _table(asked, 2) == {key: value for key, value in total.items() if value > 60}
    share = [{"part": "share(balance across region)"}]
    parts = _table(_asked(pair, share, ["region"], "month", WINDOWS[0]), 2)
    assert set(parts) == set(total)
    for period in {key[0] for key in total}:
        assert sum(v for key, v in parts.items() if key[0] == period) == pytest.approx(1)


def test_under_row_conditions_only_the_groups_of_the_shown_rows_are_listed(built):
    view = CallerView(
        row_conditions={"account": RowCondition(where="tier = :t", params={"t": "a"})}
    )
    shown = [row for row in MOVES if row[0] < 4]
    asked = _asked(_pair(built), ["balance"], ["region", "kind"], "month", WINDOWS[0], view=view)
    expected = _expected(
        shown, "month", lambda period, first: dt.date.min, BY["region, kind"], WINDOWS[0]
    )
    assert _table(asked, 3) == expected


def test_the_reply_counts_the_listed_groups_as_shown(built):
    asked = _asked(_pair(built), ["balance"], ["region"], "month", WINDOWS[1])
    periods = asked.time.empty_periods
    assert (periods.fill, periods.omitted, periods.filled) == ("none", 0, 0)
    assert asked.rows_total == len(asked.rows)


# What a total reads in a row added for it: nothing, never a 0 of its own.
SALES = {
    "sales": """table: sales
clocks: [on_day]
dimensions: [region]
measures:
  amount: sum(amount)
  orders: count()
""",
}
SALES_ROWS = [
    ("2026-01-05", "east", None),
    ("2026-03-05", "east", None),
    ("2026-01-06", "west", 10),
    ("2026-02-06", "west", 20),
    ("2026-03-06", "west", 30),
    ("2025-02-01", "closed", 99),
    ("2025-12-05", "north", 5),
    ("2026-03-05", "north", 7),
    ("2026-05-06", "west", 40),
    (None, "west", 1),
]
SALES_METRICS = """two: rolling(orders, 2 months)
far: two where region != 'south'
"""
SALES_COLUMNS = [("on_day", "date?"), ("region", "text"), ("amount", "int?")]


@pytest.fixture(scope="module")
def sales(verifier_warehouse):
    package = verifier_warehouse.build(
        graph="entities: [account]\n",
        models=SALES,
        tables={"sales": (SALES_COLUMNS, SALES_ROWS)},
        metrics=SALES_METRICS,
        name="sales",
    )
    return package, verifier_warehouse.connection


def _months(result, value: int = 0) -> dict:
    return {(key[0].month, key[1]): value for key, value in _table(result, 2, value).items()}


@pytest.mark.parametrize("written", ["running(amount)", "rolling(amount / orders, 3 months)"])
def test_a_total_of_blank_values_stays_blank(sales, written):
    asked = _asked(sales, [{"total": written}], ["region"], "month", ("2026-01", "2026-03"))
    read = _months(asked)
    assert {month: read[(month, "east")] for month in (1, 2, 3)} == {1: None, 2: None, 3: None}


def test_a_running_total_lists_no_group_for_rows_before_the_window(sales):
    """Another column reads further back; what it reads is no row of the running total."""
    beside = [{"total": "running(amount)"}, {"before": "previous(amount, 1 year)"}]
    asked = _asked(sales, beside, ["region"], "month", ("2026-01", "2026-03"))
    assert _months(asked) == {
        (1, "east"): None,
        (1, "west"): 10,
        (2, "east"): None,
        (2, "west"): 30,
        (3, "east"): None,
        (3, "west"): 60,
        (3, "north"): 7,
    }
    earlier = [{"before": "previous(running(orders))"}]
    asked = _asked(sales, earlier, ["region"], "month", ("2026-01", "2026-03"))
    assert _months(asked)[(3, "north")] is None


def test_a_total_that_reads_no_row_of_a_listed_group_is_zero(built):
    """South has visits and no moves: its total of moves reads as the column beside it does."""
    metrics = [
        {"total": "ytd(change)"},
        {"rate": "ytd(change / moved)"},
        {"visits": "running(seen)"},
    ]
    asked = _asked(_pair(built), metrics, ["region"], "month", ("2025-02", "2025-04"))
    rows = {key[0].month: row for key, row in _rows_of(asked).items() if key[1] == "south"}
    assert rows == {month: [0, None, 1] for month in rows} and 3 in rows


@pytest.mark.parametrize("column", ["two where region != 'south'", "far"])
def test_a_filter_round_a_total_leaves_its_zero(sales, column):
    """East has no row in the two months to April or May: 0, wherever the filter is written."""
    metrics = [{"all": "running(amount over all time)"}, {"total": column}]
    asked = _asked(sales, metrics, ["region"], "month", ("2026-01", "2026-05"))
    assert _months(asked, 1)[(5, "east")] == 0
    inside = [metrics[0], {"total": "rolling((orders where region != 'south'), 2 months)"}]
    assert asked.rows == _asked(sales, inside, ["region"], "month", ("2026-01", "2026-05")).rows


def _rows_of(result) -> dict:
    return {(dt.date.fromisoformat(str(r[0])[:10]), r[1]): r[2:] for r in result.rows}


WRAPPED = [
    "previous(running(change over all time))",
    "previous(rolling(change, 3 months), 2 months)",
    "previous(ytd(change), 1 year)",
    "previous(change - ytd(change))",
    "previous(share(running(change over all time)))",
]


@pytest.mark.parametrize("window", WINDOWS[:2], ids=lambda window: window[0])
@pytest.mark.parametrize("written", WRAPPED)
def test_previous_of_a_total_reads_what_the_period_before_reads(built, written, window):
    """The value of the inner total `n` periods before, for each group it read a row of there."""
    asked = _asked(_pair(built), [{"total": written}], ["region"], "month", window)
    inner, _, moved = written.removeprefix("previous(").removesuffix(")").partition("), ")
    inner += ")" if moved else ""
    count = {"": 1, "2 months": 2, "1 year": 12}[moved]
    before = tuple(
        _back(dt.date.fromisoformat(f"{end}-01"), count).isoformat()[:7] for end in window
    )
    wanted = _table(_asked(_pair(built), [{"total": inner}], ["region"], "month", before), 2)
    read = _table(asked, 2)
    shown = {key[0] for key in read}
    assert {
        (_back(period, count), group): value
        for (period, group), value in read.items()
        if value is not None
    } == {key: value for key, value in wanted.items() if _back(key[0], -count) in shown}
