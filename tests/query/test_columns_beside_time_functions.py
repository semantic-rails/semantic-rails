"""A column beside a time function counts the call's window and nothing else.

`previous`, `rolling`, `ytd`, `qtd`, `mtd` and `running(... over all time)` read rows from before the
window. When the window starts inside a period, those rows can lie in the first period shown. The
expected numbers come from plain SQL over the rows of the window, written here.
"""

import datetime as dt

import duckdb
import pytest

from semantic_rails import load_package, query

GRAPH = "entities: [sale, account]\n"
MODELS = {
    "sales": """table: sales
keys: {id: primary sale}
clocks: [on_day]
dimensions: [region, item]
measures:
  amount: sum(x)
  sold: count()
  items: count_distinct(item)
  average: avg(x)
  largest: max(x)
""",
    "balances": """table: balances
keys: {account_id: foreign account}
clocks: [as_of]
snapshot: {of: account, every: as_of}
measures:
  opening: first(held)
  closing: last(held)
""",
}
ROWS = [
    (1, "2026-01-20", "east", "pen", 1),
    (2, "2026-02-25", "west", "ink", 2),
    (3, "2026-03-01", "east", "cap", 4),  # in March, before the window
    (4, "2026-03-14", "north", "cap", 128),
    (5, "2026-03-15", "north", "pen", 8),
    (6, "2026-03-31", "west", "pen", None),
    (7, "2026-04-01", "east", "pen", 16),
    (8, "2026-04-20", "north", "ink", 32),
    (9, "2026-04-21", "north", "jar", 64),  # in April, after it
]
TABLES = {
    "sales": (
        [("id", "int"), ("on_day", "date"), ("region", "text"), ("item", "text"), ("x", "int?")],
        ROWS,
    ),
    "balances": (
        [("account_id", "int"), ("as_of", "date"), ("held", "int")],
        [(1, "2026-02-27", 3), (1, "2026-03-10", 5), (1, "2026-03-15", 7), (1, "2026-03-31", 9)],
    ),
}
PLAIN = ["amount", "sold", "items", "average", "largest"]
PLAIN_SQL = "sum(x), count(*), count(DISTINCT item), avg(x), max(x)"
READS_BACK = [
    "previous(amount)",
    "previous(amount, 2 {grain}s)",
    "rolling(amount, 2 {grain}s)",
    "ytd(amount)",
    "running(amount over all time)",
    "previous(ytd(sold))",
    "amount / rolling(amount, 2 {grain}s)",
]
WINDOW = ("2026-03-15", "2026-04-20")


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("sales")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, tables=TABLES)


def _asked(built, metrics, grain="month", window=WINDOW, **more):
    low, high = window
    time = {"grain": grain, "from": low, "to": high, **more.pop("time", {})}
    result = query(
        built.package, {"metrics": metrics, "time": time, **more}, connection=built.connection
    )
    assert result.rows is not None, result.message
    return [[str(row[0])[:10], *row[1:]] for row in result.rows]


def _in_window(sql: str) -> list[list]:
    """``sql`` over the rows of the window, which it reads as ``sales``."""
    with duckdb.connect() as con:
        con.execute("CREATE TABLE every_sale (id int, d date, region text, item text, x int)")
        con.executemany("INSERT INTO every_sale VALUES (?, ?, ?, ?, ?)", ROWS)
        con.execute(
            "CREATE VIEW sales AS SELECT * FROM every_sale "
            f"WHERE d BETWEEN DATE '{WINDOW[0]}' AND DATE '{WINDOW[1]}'"
        )
        rows = con.execute(sql).fetchall()
    return [[v.isoformat() if isinstance(v, dt.date) else v for v in row] for row in rows]


@pytest.mark.parametrize(
    "written, grain",
    [
        (written, grain)
        for written in READS_BACK
        for grain in ("week", "month", "quarter", "year")
        # Year to date by week is refused: see test_to_date_grains.py.
        if not ("ytd(" in written and grain == "week")
    ],
)
def test_the_columns_beside_it_count_the_window_only(built, written, grain):
    asked = _asked(built, [*PLAIN, {"beside": written.format(grain=grain)}], grain)
    expected = _in_window(
        f"SELECT CAST(date_trunc('{grain}', d) AS date), {PLAIN_SQL} FROM sales GROUP BY 1 ORDER BY 1"
    )
    assert [row[:-1] for row in asked] == expected


def test_only_the_groups_with_a_row_in_the_window_are_listed(built):
    asked = _asked(built, [*PLAIN, {"beside": "previous(sold)"}], by=["region"])
    expected = _in_window(
        f"SELECT CAST(date_trunc('month', d) AS date), region, {PLAIN_SQL} "
        "FROM sales GROUP BY 1, 2 ORDER BY 1, 2"
    )
    assert [row[:-1] for row in asked] == expected
    assert ["2026-03-01", "east"] not in [row[:2] for row in asked]


def test_a_group_a_total_lists_reads_zero_beside_it(built):
    """`ytd` reads the east's row of 1 March, and of January: the window's March has none."""
    asked = _asked(built, ["amount", "sold", "average", {"beside": "ytd(sold)"}], by=["region"])
    assert asked == [
        ["2026-03-01", "east", 0, 0, None, 2],
        ["2026-03-01", "north", 8, 1, 8, 2],
        ["2026-03-01", "west", None, 1, None, 2],
        ["2026-04-01", "east", 16, 1, 16, 3],
        ["2026-04-01", "north", 32, 1, 32, 3],
        ["2026-04-01", "west", 0, 0, None, 2],
    ]


def test_running_starts_with_the_window_beside_a_function_that_reads_back(built):
    asked = _asked(built, [{"so_far": "running(amount)"}, {"beside": "previous(sold)"}])
    assert [row[:2] for row in asked] == [["2026-03-01", 8], ["2026-04-01", 56]]


def test_shares_having_and_order_read_the_window(built):
    share = {"part": "share(sold)"}
    asked = _asked(built, [share, {"beside": "ytd(sold)"}], by=["region"])
    assert [row[2] for row in asked] == [0, 0.5, 0.5, 0.5, 0.5, 0]
    beside = ["amount", {"beside": "previous(amount)"}]
    assert [row[1] for row in _asked(built, beside, having=["amount < 10"])] == [8]
    assert [row[1] for row in _asked(built, beside, order=["amount desc"])] == [48, 8]


def test_a_filled_answer_counts_the_window_only(built):
    asked = _asked(built, ["amount", "sold", {"beside": "ytd(sold)"}], time={"fill": "zero"})
    assert asked == [["2026-03-01", 8, 2, 6], ["2026-04-01", 48, 2, 8]]


def test_an_opening_balance_is_read_on_the_windows_first_day(built):
    asked = _asked(built, ["opening", "closing", {"beside": "previous(closing)"}])
    assert asked == [["2026-03-01", 7, 9, 3]]


def test_a_period_is_kept_for_a_total_that_reads_it(built):
    """April has no row from the 22nd on. A total reads its earlier days; `previous` does not."""
    window = ("2026-04-22", "2026-04-30")
    total = _asked(built, ["sold", {"beside": "ytd(sold)"}], window=window)
    assert total == [["2026-04-01", 0, 9]]
    assert _asked(built, ["sold", {"beside": "previous(sold)"}], window=window) == []


@pytest.mark.parametrize(
    "beside", [None, "rolling(amount, 3 {grain}s)", "running(sold over all time)"]
)
@pytest.mark.parametrize(
    "written, grain, window, expected",
    [
        ("previous(amount)", "month", ("2026-02-22", "2026-03-31"), [1, 2]),
        ("previous(amount, 2 months)", "month", ("2026-03-28", "2026-04-30"), [1, 2]),
        ("previous(previous(amount))", "month", ("2026-03-28", "2026-04-30"), [1, 2]),
        ("previous(average)", "month", ("2026-04-20", "2026-04-30"), [140 / 3]),
        ("previous(avg(sold per day))", "month", ("2026-04-20", "2026-04-30"), [4 / 31]),
        ("previous(closing)", "month", ("2026-03-28", "2026-03-31"), [3]),
        ("previous(amount)", "quarter", ("2026-04-21", "2026-06-30"), [143]),
        ("previous(amount)", "week", ("2026-04-09", "2026-04-20"), [16, 0, 0]),
    ],
)
def test_previous_reads_the_whole_of_an_earlier_period(
    built, written, grain, window, expected, beside
):
    """Wherever in its first period the window starts, and whatever stands beside it. In the rows,
    what the window leaves out lies in the first days of the earlier period."""
    metrics = [{"before": written}]
    metrics += [{"beside": beside.format(grain=grain)}] if beside else []
    asked = _asked(built, metrics, grain, window, time={"fill": "zero", "now": "2026-04-21"})
    assert [row[1] for row in asked] == pytest.approx(expected)


def test_a_filled_period_with_no_loaded_day_in_the_window_is_shown_beside_previous(built):
    """The last sale is on 21 April. A window from the 25th holds none of April's loaded days."""
    metrics = [{"daily": "avg(sold per day)"}, {"before": "previous(avg(sold per day))"}]
    window = ("2026-04-25", "2026-05-31")
    asked = _asked(built, metrics, window=window, time={"fill": "zero", "now": "2026-05-05"})
    assert asked == [["2026-04-01", None, pytest.approx(4 / 31)]]


@pytest.mark.parametrize("first, expected", [("0001-01-01", [None, 1]), ("0001-01-09", [1])])
def test_previous_reads_a_week_that_begins_before_the_first_day(
    duckdb_built, tmp_path, first, expected
):
    """The first day a date can hold is a Monday, so the Sunday week that holds it is cut."""
    sold = [(1, "0001-01-01", "east", "pen", 1), (2, "0001-01-10", "east", "pen", 2)]
    tables = {**TABLES, "sales": (TABLES["sales"][0], sold)}
    made = duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables=tables)
    file = made.folder / "package.yml"
    file.write_text(file.read_text() + "week_start: sunday\n")
    call = {
        "metrics": [{"before": "previous(amount)"}],
        "time": {"grain": "week", "from": first, "to": "0001-01-13"},
    }
    result = query(load_package(made.folder), call, connection=made.connection)
    assert result.rows is not None, result.message
    assert [row[1] for row in result.rows] == expected
