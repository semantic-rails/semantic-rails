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
  returned: sum(units_returned)
  sales_n: count()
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
        [
            ("store_id", "int"),
            ("sold_on", "date"),
            ("units", "int?"),
            ("units_returned", "int?"),
        ],
        [
            (1, "2025-11-10", None, None),
            (2, "2025-11-10", 30, 2),
            (1, "2025-12-10", 40, None),
            (2, "2025-12-11", 50, None),
            (1, "2026-01-10", 7, 1),
            (4, "2026-01-12", 20, 3),
            (1, "2026-02-10", 5, 1),
            (2, "2026-02-11", 8, None),
            (3, "2026-02-12", 9, 2),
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

    def whole(call, **options):
        return query(package, call, connection=warehouse.connection, **options)

    def run(formula, time, by=("store.region",)):
        return whole({"metrics": [{"x": formula}], "by": list(by), "time": time})

    run.call = whole
    return run


@pytest.fixture(scope="module")
def ask_call(ask):
    return ask.call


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


JANUARY = {"from": "2026-01", "to": "2026-01"}
NOVEMBER = {"from": "2025-11", "to": "2025-11"}
DECEMBER = {"from": "2025-12", "to": "2025-12"}


@pytest.mark.parametrize(
    "formula",
    ["sold - returned", "-(returned + sold)", "(sold - 2 * returned) / 2", "sales_n - returned"],
)
def test_a_stored_blank_on_one_side_is_not_added_up(ask, formula):
    """South's returns are blank in February: `sold - returned` has rows of 4 and 7, and 19 in all.
    Nothing is blank in January, and in December every return is, so the total is blank too."""
    for time, added in ((FEBRUARY, False), (JANUARY, True), (DECEMBER, True)):
        result = ask(formula, time)
        column = result.columns[-1]
        assert column.may_be_added_up.across_groups is added
        known = [value for *_, value in result.rows if value is not None]
        assert ((sum(known) if known else None) == column.total) is added


def test_blank_on_both_sides_at_once_is_added_up_where_the_columns_show_it(ask_call):
    """North sold and took back unknown amounts in November: 30 - 2 in the rows and in all."""
    beside = {"by": ["store.region"], "time": NOVEMBER}
    shown = ask_call({"metrics": ["sold", "returned", {"x": "sold - returned"}], **beside})
    assert [row[1:] for row in shown.rows] == [[None, None, None], [30, 2, 28]]
    assert shown.columns[-1].total == 28
    assert shown.columns[-1].may_be_added_up.across_groups is True
    # Without both sides the reply does not say which one is blank.
    alone = ask_call({"metrics": ["sold", {"x": "sold - returned"}], **beside})
    assert alone.columns[-1].may_be_added_up.across_groups is False


@pytest.mark.parametrize("cut", [{"limit": 1}, {"offset": 1}, {"having": ["x > 0"]}])
def test_rows_the_reply_does_not_hold_may_be_blank(ask_call, cut):
    call = {"by": ["store.region"], "time": FEBRUARY, **cut}
    difference = ask_call({**call, "metrics": [{"x": "sold - returned"}]})
    assert all(value is not None for *_, value in difference.rows) or "offset" in cut
    assert difference.columns[-1].may_be_added_up.across_groups is False
    # One measure leaves nothing out, and a count is never blank.
    for formula in ("sold", "sales_n + 2 * sales_n"):
        kept = ask_call({**call, "metrics": [{"x": formula}]})
        assert kept.columns[-1].may_be_added_up.across_groups is True


def test_only_a_column_that_is_shown_is_read(ask_call):
    call = {"metrics": ["sold", {"x": "sold - returned"}], "by": ["store.region"], "time": FEBRUARY}
    for name, added in (("sold", True), ("x", False)):
        result = ask_call({**call, "show": ["store.region", name]})
        assert [c.name for c in result.columns] == ["store.region", name], result.errors
        assert result.columns[-1].may_be_added_up.across_groups is added


def test_a_dry_run_states_what_the_definitions_allow(ask_call):
    call = {"metrics": [{"x": "sold - returned"}], "by": ["store.region"], "time": FEBRUARY}
    for dry_run in (True, False):
        result = ask_call(call, dry_run=dry_run)
        assert result.columns[-1].may_be_added_up.across_groups is dry_run


def test_a_period_with_a_stored_blank_is_not_added_up_across_periods(ask):
    time = {"from": "2025-12", "to": "2026-01", "grain": "month"}
    result = ask("sold - returned", time, ())
    assert [row[-1] for row in result.rows] == [None, 23]  # and 117 - 4 in all
    assert result.columns[-1].total == 113
    assert result.columns[-1].may_be_added_up.across_periods is False


@pytest.mark.parametrize(
    ("formula", "in_all"),
    [("previous(sold, 1 month)", 90 + 27), ("sold - previous(sold, 1 month)", 49 - 117)],
)
def test_periods_after_a_groups_last_rows_are_not_left_out_with_no_mark(ask, formula, in_all):
    """South sold in December and not in January, and east in January only."""
    for fill, by, added in (
        ({}, ("store.region",), False),
        ({"fill": "zero"}, ("store.region",), True),
        ({}, (), True),
    ):
        result = ask(formula, {**BY_MONTH, **fill}, by)
        assert result.columns[-1].may_be_added_up.across_periods is added
        assert (sum(row[-1] for row in result.rows if row[-1] is not None) == in_all) is added


@pytest.mark.parametrize("fill", ["none", "zero"])
def test_the_period_after_the_last_rows_is_not_left_out_with_no_mark(ask, fill):
    """The sales end in February, so March, whose previous month has 22, is not listed."""
    time = {"from": "2026-01", "to": "2026-03", "grain": "month", "fill": fill}
    result = ask("previous(sold, 1 month)", time, ())
    assert [row[-1] for row in result.rows] == [90, 27]
    assert result.columns[-1].may_be_added_up.across_periods is False


@pytest.mark.parametrize(
    "formula", ["sold - previous(sold, 1 month)", "2 * (sales_n - previous(sales_n, 1 month))"]
)
def test_a_first_period_with_nothing_before_it_is_not_added_up(ask, formula):
    """The sales start in November 2025, whose row is blank, while its own sales count."""
    for start, added in (("2025-11", False), ("2025-12", True)):
        result = ask(formula, {"from": start, "to": "2026-02", "grain": "month"}, ())
        assert (result.rows[0][-1] is None) is not added
        assert result.columns[-1].may_be_added_up.across_periods is added


def test_earlier_rows_past_the_declared_coverage_are_not_added_up(verifier_warehouse):
    """Both regions sold before the covered month ended, and the south has no row after it. The
    fill stops with the covered days, so the south's March, whose January has 10, is not listed,
    while a row of the north in March keeps the month and the day read from the table."""
    covered = verifier_warehouse.build(
        graph="entities: [sale]\n",
        models={
            "covered": "table: covered\nkeys: {id: primary sale}\nclocks: [sold_on]\n"
            "as_of: 2025-01-31\ndimensions: [region]\nmeasures:\n  amount: sum(amount)\n"
        },
        tables={
            "covered": (
                [("id", "int"), ("region", "text"), ("sold_on", "date"), ("amount", "int")],
                [
                    (1, "north", "2025-01-15", 10),
                    (2, "south", "2025-01-15", 10),
                    (3, "north", "2025-03-15", 10),
                ],
            )
        },
    )
    for end, added in (("2025-01", True), ("2025-03", False)):
        result = query(
            covered,
            {
                "metrics": [{"x": "previous(amount, 2 months)"}],
                "by": ["region"],
                "time": {"from": "2025-01", "to": end, "grain": "month", "fill": "zero"},
            },
            connection=verifier_warehouse.connection,
        )
        assert result.columns[-1].may_be_added_up.across_groups is added
        assert result.columns[-1].may_be_added_up.across_periods is added
    assert [row[1:] for row in result.rows if row[0] == "2025-03-01"] == [["north", 10]]
