"""A sum over periods is blank where it read rows and every value of theirs is blank.

`0` always means that no row matched (docs/QUERY_CALL.md). A period without rows, listed for another
measure or by `fill: zero`, holds a 0 of that kind: it must not turn a sum of unknown amounts into 0.
The expected values are worked out here in plain Python.
"""

import datetime as dt
from pathlib import Path

import pytest

from semantic_rails import CallerView, RowCondition, load_package, query

MODELS = {
    "sales": """table: sales
keys: {id: primary sale, region: foreign region}
clocks: [sold_on]
measures:
  sold: sum(amount)
  sold_or_0: {is: sum(amount), empty: zero}
  web_or_0: {is: sum(amount) where channel = 'web', empty: zero}
  web_sold: sum(amount) where channel = 'web'
  sales_n: count()
""",
    "refunds": """table: refunds
keys: {id: primary refund, region: foreign region}
clocks: [refunded_on]
measures: {refunded: sum(amount)}
""",
    "regions": "table: regions\nkeys: {name: primary region}\n",
}
# Weeks begin on January 5, 12, 19 and 26.
SALES = [
    (1, "north", "2026-01-13", None, "web"),
    (2, "south", "2026-01-06", 7, "web"),
    (3, "south", "2026-01-14", None, "shop"),
    (4, "north", "2026-01-27", 0, "shop"),
]
REFUNDS = [(1, "north", "2026-01-07", 50), (2, "south", "2026-01-20", 3)]
DATED = [("id", "int"), ("region", "text"), ("on_day", "date"), ("amount", "int?")]
TABLES = {
    "sales": ([DATED[0], DATED[1], ("sold_on", "date"), DATED[3], ("channel", "text")], SALES),
    "refunds": ([DATED[0], DATED[1], ("refunded_on", "date"), DATED[3]], REFUNDS),
    "regions": ([("name", "text")], [("north",), ("south",)]),
}
START, WEEK = dt.date(2026, 1, 5), dt.timedelta(days=7)
READ = {
    "sold": [(region, day, amount) for _, region, day, amount, _ in SALES],
    "web_sold": [(region, day, amount) for _, region, day, amount, c in SALES if c == "web"],
    "refunded": [(region, day, amount) for _, region, day, amount in REFUNDS],
}
# The first day each function reads for a week, from the week's Monday.
SHAPES = {
    "running({})": lambda week: START,
    "running({} over all time)": lambda week: dt.date.min,
    "rolling({}, 2 weeks)": lambda week: week - WEEK,
}


def _total(measure, first, week, region):
    held = [
        amount
        for group, day, amount in READ[measure]
        if region in (None, group) and first <= dt.date.fromisoformat(day) < week + WEEK
    ]
    known = [amount for amount in held if amount is not None]
    return sum(known) if known or not held else None


@pytest.fixture(scope="module")
def ask(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("unknown")
    graph = "entities: [sale, refund, region]\n"
    built = duckdb_built(folder, graph=graph, models=MODELS, tables=TABLES)

    def asked(metrics, *, by=(), fill="none", view=None, **time):
        window = {"from": "2026-01-05", "to": "2026-02-01", "grain": "week", "fill": fill, **time}
        call = {"metrics": metrics, "by": list(by), "time": window}
        result = query(built.package, call, caller_view=view, connection=built.connection)
        assert result.rows is not None, result.message
        return result.rows

    return asked


def _week(cell):
    return cell.date() if isinstance(cell, dt.datetime) else dt.date.fromisoformat(str(cell)[:10])


@pytest.mark.parametrize("fill", ["none", "zero"])
@pytest.mark.parametrize("by", [(), ("region",)])
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("measure", ["sold", "web_sold", "refunded"])
def test_beside_other_measures(ask, measure, shape, by, fill):
    """`sales_n` and `refunded` list weeks and regions in which the measure has no row."""
    rows = ask([{"x": shape.format(measure)}, "sales_n", "refunded"], by=by, fill=fill)
    assert rows
    for row in rows:
        week, region = _week(row[0]), row[1] if by else None
        assert row[1 + len(by)] == _total(measure, SHAPES[shape](week), week, region), row


@pytest.mark.parametrize("fill", ["none", "zero"])
@pytest.mark.parametrize("shape", SHAPES)
def test_a_difference_is_blank_where_a_part_is(ask, shape, fill):
    for row in ask([{"x": shape.format("(sold - refunded)")}], by=["region"], fill=fill):
        week, first = _week(row[0]), SHAPES[shape](_week(row[0]))
        parts = [_total(measure, first, week, row[1]) for measure in ("sold", "refunded")]
        assert row[2] == (None if None in parts else parts[0] - parts[1]), row


def test_a_known_0_is_not_a_blank(ask):
    """North: blank in the week of January 12, and 0, a known amount, in that of January 26."""
    rows = ask([{"x": "running(sold)"}], by=["region"], fill="zero")
    assert [row[2] for row in rows if row[1] == "north"] == [0, None, None, 0]


def test_a_window_that_cuts_its_first_week(ask):
    """From January 14 the window holds south's blank sale alone; the sale of the 6th is before it."""
    rows = ask([{"x": "running(sold)"}, "refunded"], by=["region"], **{"from": "2026-01-14"})
    assert [row[2] for row in rows if row[1] == "south"][0] is None
    wide = ask([{"x": "rolling(sold, 2 weeks)"}, "sold"], by=["region"], **{"from": "2026-01-14"})
    assert [row[2:] for row in wide if row[1] == "south"][0] == [7, None]


def test_the_total_before_is_blank_as_it_was(ask):
    rows = ask([{"x": "previous(running(sold over all time), 1 week)"}, "refunded"], fill="zero")
    assert [row[1] for row in rows] == [None, 7, 7, 7]


@pytest.mark.parametrize("fill", ["none", "zero"])
@pytest.mark.parametrize("start", ["2026-01-05", "2026-01-14"])
def test_beside_another_span(ask, start, fill):
    """Two sums over other spans of one measure, the first week whole and cut."""
    metrics = [{"r": "running(sold)"}, {"w": "rolling(sold, 2 weeks)"}]
    window = {"from": start}
    beside = ask(metrics, by=["region"], fill=fill, **window)
    first = dt.date.fromisoformat(start)
    for row in beside:
        week = _week(row[0])
        assert row[2] == _total("sold", first, week, row[1]), row
        assert row[3] == _total("sold", week - WEEK, week, row[1]), row
    for i, metric in enumerate(metrics):
        alone = {
            tuple(row[:2]): row[2] for row in ask([metric], by=["region"], fill=fill, **window)
        }
        shared = {tuple(row[:2]): row[2 + i] for row in beside if tuple(row[:2]) in alone}
        assert alone == shared


def test_a_region_listed_for_its_total(ask):
    """North has no row in the week of January 19, and one of an unknown amount before it."""
    rows = ask([{"x": "running(web_sold)"}, "refunded"], by=["region"])
    listed = {(str(_week(row[0])), row[1]): row[2:] for row in rows}
    assert listed["2026-01-19", "north"] == [None, 0]
    assert listed["2026-01-19", "south"] == [7, 3]


@pytest.mark.parametrize("fill", ["none", "zero"])
def test_the_rows_a_caller_may_see(ask, fill):
    view = CallerView(
        row_conditions={"region": RowCondition(where="name = :r", params={"r": "north"})}
    )
    rows = ask([{"x": "running(sold)"}, "refunded", "sales_n"], fill=fill, view=view)
    assert rows
    for row in rows:
        assert row[1] == _total("sold", START, _week(row[0]), "north"), row


@pytest.mark.parametrize("measure", ["sold", "sold_or_0", "web_sold", "web_or_0"])
def test_a_sum_of_days_beside_filled_days(ask, measure):
    """The 0 of a day that the fill adds is no amount: a week of unknown amounts stays blank."""
    read = {"sold_or_0": "sold", "web_or_0": "web_sold"}.get(measure, measure)
    columns = [{"x": f"sum({measure} per day)"}, {"r": f"running(sum({measure} per day))"}]
    rows = ask(columns, by=["region"], fill="zero")
    assert len(rows) == 8
    for row in rows:
        week = _week(row[0])
        assert row[2:] == [_total(read, first, week, row[1]) for first in (week, START)], row


def test_a_sum_of_days_beside_a_day_of_other_rows(ask):
    """With `empty: zero` a day of shop sales counts as 0 for web sales, without a fill too."""
    rows = ask([{"x": "sum(web_or_0 per day)"}, {"r": "running(sum(web_or_0 per day))"}])
    assert [row[1:] for row in rows] == [[7, 7], [None, 7], [0, 7]]
    late = ask([{"r": "running(sum(web_or_0 per day))"}], **{"from": "2026-01-12"})
    assert [row[1] for row in late] == [None, None]


def test_other_statistics_of_days_are_as_they_were(ask):
    """A mean and a maximum of days read a filled day as 0, as docs/PACKAGE_AUTHORING.md says."""
    columns = [
        {"x": "avg(sold per day)"},
        {"m": "max(sold per day)"},
        {"n": "sum(sales_n per day)"},
    ]
    rows = ask(columns, by=["region"], fill="zero")
    assert [row[2:] for row in rows if row[1] == "north"][:2] == [[0, 0, 0], [0, 0, 1]]


COVERED_SALES = [
    (1, "north", "2026-01-07", 5, "web"),
    (2, "north", "2026-01-15", None, "web"),
    (3, "north", "2026-01-27", 4, "web"),
    (4, "south", "2026-01-07", None, "web"),
    (5, "south", "2026-01-13", None, "web"),
    (6, "east", "2026-01-07", None, "web"),
]
LOADS = "loads: {table: loads, name: of_table, from: loaded_from, through: loaded_through}\n"


@pytest.fixture(scope="module")
def ask_covered(duckdb_built, tmp_path_factory):
    """Sales are covered from Wednesday, January 14, and refunds on every day."""
    built = duckdb_built(
        tmp_path_factory.mktemp("covered"),
        graph="entities: [sale, refund, region]\n",
        models=MODELS,
        tables={
            "sales": (TABLES["sales"][0], COVERED_SALES),
            "refunds": (
                TABLES["refunds"][0],
                [(1, "east", "2026-01-06", None), (2, "north", "2026-02-01", 0)],
            ),
            "regions": ([("name", "text")], [("north",), ("south",), ("east",)]),
            "loads": (
                [("of_table", "text"), ("loaded_from", "date"), ("loaded_through", "date")],
                [("sales", "2026-01-14", "2026-02-01")],
            ),
        },
    )
    folder = Path(built.package.root)
    for name, more in (("package.yml", LOADS), ("models/sales.yml", "as_of: loads\n")):
        path = folder / name
        path.write_text(path.read_text(encoding="utf-8") + more, encoding="utf-8")
    package = load_package(folder)

    def asked(formula, start="2026-01-05", by=("region",)):
        window = {"from": start, "to": "2026-02-01", "grain": "week", "fill": "zero"}
        window["now"] = "2026-02-02T12:00:00Z"
        call = {"metrics": [{"x": formula}], "by": list(by), "time": window}
        result = query(package, call, connection=built.connection)
        assert result.rows is not None, result.message
        if not by:
            return [row[-1] for row in result.rows]
        found = {"north": [], "south": [], "east": []}
        for _, region, value in result.rows:
            found[region].append(value)
        return found

    return asked


@pytest.mark.parametrize(
    ("formula", "north", "south", "east"),
    [
        ("running(sold)", [None, None, None, 4], [None] * 4, [None, 0, 0, 0]),
        ("rolling(sold, 2 weeks)", [None, None, None, 4], [None, None, None, 0], [None, 0, 0, 0]),
        # A day before the 14th is not covered, so the south's unknown sale of the 13th is none.
        ("sum(sold per day)", [None, None, 0, 4], [None, 0, 0, 0], [None, 0, 0, 0]),
        ("running(sum(sold per day))", [None, None, None, 4], [None, 0, 0, 0], [None, 0, 0, 0]),
        # Both parts start with the first week in which both are covered.
        ("running((sold - refunded))", [None, None, None, 4], [None] * 4, [None, 0, 0, 0]),
        (
            "rolling((sold - refunded), 3 weeks)",
            [None, None, None, 4],
            [None] * 4,
            [None, 0, 0, 0],
        ),
    ],
)
def test_only_covered_periods_say_whether_an_amount_is_known(
    ask_covered, formula, north, south, east
):
    """An amount of before the covered days is neither added nor told of as known or unknown."""
    assert ask_covered(formula) == {"north": north, "south": south, "east": east}


def test_a_window_that_cuts_a_week_reads_what_is_known_of_the_covered_days(ask_covered):
    found = ask_covered("rolling(sold, 2 weeks)", "2026-01-14")
    assert found == {"north": [None, None, 4], "south": [None, None, 0], "east": [0, 0, 0]}


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("running((sales_n - refunded))", [None, 2, 2, 3]),
        ("rolling((sales_n - refunded), 2 weeks)", [None, 2, 2, 1]),
    ],
)
def test_an_unknown_amount_of_before_the_covered_days_of_a_formula(ask_covered, formula, expected):
    """The refund of January 6 is unknown, in a week that is not covered for the sales beside it."""
    assert ask_covered(formula, by=()) == expected
