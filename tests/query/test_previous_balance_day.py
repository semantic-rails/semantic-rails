"""A balance read through `previous` isn't given this period's closing day.

The expected numbers are worked out here from the rows below. North has no plan and closes in
February, west opens in February and east sells in January only, so each side of a difference is
missing for some group.
"""

import pytest

from semantic_rails import query, render_text

GRAPH = "entities: [store]\n"
MODELS = {
    "stores": "table: stores\nkeys: {id: primary store}\ndimensions: [region]\n",
    "stock": """table: stock
keys: {store_id: foreign store}
clocks: [on_day]
snapshot: {of: store, every: on_day}
measures:
  stock: last(units)
  ordered: last(units_ordered)
  stock_or_zero: {is: last(units), empty: zero}
""",
    "fleet": """table: fleet
keys: {store_id: foreign store}
clocks: [seen_on]
snapshot: {of: store, every: seen_on}
measures:
  vans: last(count_of_vans)
""",
    "sales": """table: sales
keys: {store_id: foreign store}
clocks: [sold_on]
measures:
  sold: sum(units)
""",
    "plans": """table: plans
keys: {store_id: foreign store}
clocks: [planned_on]
measures:
  planned: sum(units)
  planned_or_blank: {is: sum(units), empty: blank}
""",
}
TABLES = {
    "stores": (
        [("id", "int"), ("region", "text")],
        [(1, "north"), (2, "south"), (3, "west"), (4, "east")],
    ),
    "stock": (
        [("store_id", "int"), ("on_day", "date"), ("units", "int"), ("units_ordered", "int")],
        [
            (1, "2026-01-31", 40, 1),
            (2, "2026-01-31", 60, 2),
            (2, "2026-02-27", 90, 3),
            (3, "2026-02-27", 110, 4),
        ],
    ),
    "fleet": (
        [("store_id", "int"), ("seen_on", "date"), ("count_of_vans", "int")],
        [(1, "2026-02-20", 3)],
    ),
    "sales": (
        [("store_id", "int"), ("sold_on", "date"), ("units", "int")],
        [
            (1, "2026-01-10", 7),
            (4, "2026-01-12", 20),
            (1, "2026-02-10", 5),
            (2, "2026-02-11", 8),
            (3, "2026-02-12", 9),
        ],
    ),
    "plans": (
        [("store_id", "int"), ("planned_on", "date"), ("units", "int")],
        [(2, "2026-01-01", 5), (2, "2026-02-01", 6), (3, "2026-02-01", 7)],
    ),
}
BY_MONTH = {"from": "2026-01", "to": "2026-02", "grain": "month"}
FEBRUARY = {"from": "2026-02", "to": "2026-02"}


@pytest.fixture(scope="module")
def ask(verifier_warehouse):
    warehouse = verifier_warehouse
    package = warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)

    def run(formula, time, by=("store.region",)):
        call = {"metrics": [{"x": formula}], "by": list(by), "time": time}
        return query(package, call, connection=warehouse.connection)

    return run


def _said(result):
    return next(line for line in render_text(result).splitlines() if line.startswith("x: the"))


@pytest.mark.parametrize("by", [(), ("store.region",)], ids=["total", "by region"])
def test_an_earlier_balance_is_not_given_this_periods_day(ask, by):
    time = {**FEBRUARY, "grain": "month"}
    result = ask("previous(stock, 1 month)", time, by)
    column = result.columns[-1]
    assert (column.marks, column.computed_over) == (["snapshot"], "earlier_period")
    assert column.read_on is None
    assert _said(result) == "x: the balance on an earlier period's closing day."
    if not by:
        assert result.rows[0][-1] == 100  # 31 January's


def test_a_balance_beside_an_earlier_one_keeps_its_own_day(ask):
    result = ask("stock - previous(stock, 1 month)", {**FEBRUARY, "grain": "month"}, ())
    assert result.rows[0][-1] == 100
    assert [str(entry.day) for entry in result.columns[-1].read_on] == ["2026-02-27"]
    assert _said(result) == (
        "x: the balance on each period's closing day (2026-02-27), and on an earlier period's."
    )


def test_the_day_given_is_of_the_balance_read_in_the_period_itself(ask):
    """Vans are counted on 20 February, stock on the 27th: the day is the vans', wherever they stand."""
    for formula in ("previous(stock, 1 month) + vans", "vans + previous(stock, 1 month)"):
        result = ask(formula, {**FEBRUARY, "grain": "month"}, ())
        assert result.rows[0][-1] == 103
        assert [str(entry.day) for entry in result.columns[-1].read_on] == ["2026-02-20"]
