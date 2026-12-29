"""Rows marked as adding up add up to the total beside them, blank sides included.

The expected numbers are worked out here from the rows below. North has no plan and closes in
February, west opens in February and east sells in January only, so each side of a difference is
missing for some group.
"""

import pytest

from semantic_rails import query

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


@pytest.mark.parametrize(
    ("formula", "added"),
    [
        ("sold", True),
        ("stock", True),
        ("planned_or_blank", True),
        ("sold - planned", True),
        ("sold - stock_or_zero", True),
        ("-(sold - planned)", True),
        ("2 * planned_or_blank", True),
        ("sold - planned_or_blank", False),
        ("planned_or_blank + sold", False),
        ("(sold - planned_or_blank) / 2", False),
        ("sold - 2 * planned_or_blank", False),
        ("sold - stock", False),
    ],
)
def test_rows_marked_as_adding_up_add_up_to_the_total(ask, formula, added):
    """A side that reads blank for a group blanks the group's row, and not its part of the total."""
    result = ask(formula, FEBRUARY)
    assert result.verdict in ("defined", "composed"), result.message
    column = result.columns[-1]
    assert column.may_be_added_up.across_groups is added
    rows = sum(value for *_, value in result.rows if value is not None)
    assert (rows == column.total) is added


@pytest.mark.parametrize("formula", ["sold - previous(sold, 1 month)", "previous(sold, 1 month)"])
def test_groups_with_earlier_rows_only_are_not_left_out_with_no_mark(ask, formula):
    """East sold in January only: February doesn't list it, unless the call fills with zero."""
    february = {**FEBRUARY, "grain": "month"}
    for time, added in ((february, False), ({**february, "fill": "zero"}, True)):
        result = ask(formula, time)
        assert result.columns[-1].may_be_added_up.across_groups is added
        rows = sum(value for *_, value in result.rows if value is not None)
        assert (rows == ask(formula, time, ()).rows[0][-1]) is added


def test_a_difference_with_a_blank_period_is_not_added_up_across_periods(ask):
    result = ask("sold - planned_or_blank", BY_MONTH)
    assert result.columns[-1].may_be_added_up.across_periods is False
    assert ask("sold - planned", BY_MONTH).columns[-1].may_be_added_up.across_periods is True


def test_previous_past_data_through_is_not_added_up_across_groups(ask, verifier_warehouse):
    """Past data_through, fill: zero stops and can drop groups with non-zero earlier values."""
    past = {
        "from": "2026-01",
        "to": "2026-02",
        "grain": "month",
        "fill": "zero",
        "now": "2026-01-31T00:00:00Z",
    }
    grouped = ask("previous(sold, 1 month)", past)
    ungrouped = ask("previous(sold, 1 month)", past, ())
    assert grouped.columns[-1].may_be_added_up.across_groups is False
    feb_grouped = sum(row[-1] for row in grouped.rows if str(row[0])[:7] == "2026-02" and row[-1])
    feb_ungrouped = next(row[-1] for row in ungrouped.rows if str(row[0])[:7] == "2026-02")
    assert feb_grouped == 7 and feb_ungrouped == 27 and feb_grouped != feb_ungrouped

    sparse = verifier_warehouse.build(
        graph="entities: [sale]\n",
        models={
            "sparse_sales": (
                "table: sparse_sales\n"
                "keys: {id: primary sale}\n"
                "clocks: [sold_on]\n"
                "dimensions: [region]\n"
                "measures:\n"
                "  amount: sum(amount)\n"
            )
        },
        tables={
            "sparse_sales": (
                [("id", "int"), ("region", "text"), ("sold_on", "date"), ("amount", "int")],
                [(1, "North", "2025-01-05", 10), (2, "East", "2025-03-05", 30)],
            )
        },
    )
    window = {
        "from": "2025-01",
        "to": "2025-03",
        "grain": "month",
        "fill": "zero",
        "now": "2025-01-31T00:00:00Z",
    }
    by_region = query(
        sparse,
        {"metrics": [{"x": "previous(amount, 2 months)"}], "by": ["region"], "time": window},
        connection=verifier_warehouse.connection,
    )
    whole = query(
        sparse,
        {"metrics": [{"x": "previous(amount, 2 months)"}], "by": [], "time": window},
        connection=verifier_warehouse.connection,
    )
    assert by_region.columns[-1].may_be_added_up.across_groups is False
    mar_grouped = sum(row[-1] for row in by_region.rows if str(row[0])[:7] == "2025-03" and row[-1])
    mar_whole = next(row[-1] for row in whole.rows if str(row[0])[:7] == "2025-03")
    assert mar_grouped == 0 and mar_whole == 10

    within = query(
        sparse,
        {
            "metrics": [{"x": "previous(amount, 2 months)"}],
            "by": ["region"],
            "time": {**window, "to": "2025-01"},
        },
        connection=verifier_warehouse.connection,
    )
    assert within.columns[-1].may_be_added_up.across_groups is True
