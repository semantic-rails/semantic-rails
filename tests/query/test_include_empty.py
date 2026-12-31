"""`include_empty: true`: the groups of a member table that no counted row falls in.

The package is a small shop. `products` has five: the mug and the lamp sold, the vase and the sofa
never did, and the box has no brand; brand Oslo makes only the sofa. One sale names a product no
table lists. `returns` counts another table, `prices` is dated, `reviews` says in the loads table
which days it holds, and `couriers` have no table of members. What each answer should hold is
worked out by hand, or read with plain SQL that starts from the member table.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from semantic_rails import CallerView, RowCondition, load_package, query, render_text

NOW = "2026-04-10T00:00:00Z"
GRAPH = """\
entities: [product, brand, sale, store, courier]
links: {product -> brand: products, sale -> product: sales, store -> brand: stores}
"""
MODELS = {
    "products": """\
table: products
keys: {product_id: primary product, brand_id: foreign brand}
dimensions: [name, shelf, launched, on_show]
measures: {products: count()}
""",
    "brands": """\
table: brands
keys: {brand_id: primary brand}
dimensions: [label, country]
""",
    "stores": """\
table: stores
keys: {store_id: primary store, brand_id: foreign brand}
dimensions: [city]
""",
    "sales": """\
table: sales
keys: {sale_id: primary sale, product_id: foreign product, store_id: foreign store, courier_id: foreign courier}
clocks: [sold_on]
dimensions: [channel, gift]
measures:
  sales: count()
  units: sum(quantity)
  unit_price: avg(price)
  web_sales: count() where channel = 'web'
  known_units: {is: sum(quantity), empty: blank}
""",
    "returns": """\
table: returns
keys: {product_id: foreign product}
clocks: [returned_on]
measures: {returns: count()}
""",
    "prices": """\
table: prices
keys: {product_id: unique product}
valid: [valid_from, valid_to]
dimensions: [band]
""",
    "reviews": """\
table: reviews
keys: {product_id: foreign product}
clocks: [reviewed_on]
measures:
  reviews: count()
  stars: sum(stars)
""",
}
TABLES = {
    "products": (
        [
            ("product_id", "int"),
            ("brand_id", "int?"),
            ("name", "text"),
            ("shelf", "text"),
            ("launched", "date"),
            ("on_show", "bool?"),
        ],
        [
            (1, 1, "mug", "a", "2025-01-01", True),
            (2, 1, "vase", "a", "2025-03-01", False),
            (3, 1, "lamp", "b", "2025-02-01", False),
            (4, 2, "sofa", "b", "2025-05-01", True),
            (5, None, "box", "a", "2025-04-01", None),
        ],
    ),
    "brands": (
        [("brand_id", "int"), ("label", "text"), ("country", "text")],
        [(1, "Lund", "SE"), (2, "Oslo", "NO"), (3, "Turku", "FI")],
    ),
    "stores": (
        [("store_id", "int"), ("brand_id", "int"), ("city", "text")],
        [(1, 1, "Porto"), (2, 2, "Faro")],
    ),
    "sales": (
        [
            ("sale_id", "int"),
            ("product_id", "int"),
            ("store_id", "int"),
            ("courier_id", "int"),
            ("sold_on", "date"),
            ("channel", "text"),
            ("quantity", "int?"),
            ("price", "int"),
            ("gift", "bool?"),
        ],
        [
            (1, 1, 1, 7, "2026-01-05", "web", 2, 10, False),
            (2, 1, 1, 7, "2026-02-05", "shop", 3, 20, True),
            (3, 3, 2, 8, "2026-02-09", "shop", None, 40, False),
            (4, 9, 1, 8, "2026-03-02", "web", 1, 5, None),
        ],
    ),
    "returns": (
        [("product_id", "int"), ("returned_on", "date")],
        [(1, "2026-02-20"), (2, "2026-03-20")],
    ),
    "prices": (
        [
            ("product_id", "int"),
            ("band", "text"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
        ],
        [(1, "low", "2025-01-01 00:00:00", None)],
    ),
    "reviews": (
        [("product_id", "int"), ("reviewed_on", "date"), ("stars", "int")],
        [(1, "2026-02-01", 5), (3, "2026-03-01", 4)],
    ),
    "table_loads": (
        [("table_name", "text"), ("loaded_from", "date?"), ("loaded_through", "date?")],
        [("reviews", "2026-02-01", "2026-03-10")],
    ),
}
LOADS = (
    "loads: {table: table_loads, name: table_name, from: loaded_from, through: loaded_through}\n"
)


def _plain(value):
    if value is None or isinstance(value, bool | int):
        return value
    return float(value) if isinstance(value, float) else str(value)


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    built = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)
    folder = Path(built.root)
    reviews = folder / "models" / "reviews.yml"
    reviews.write_text(reviews.read_text(encoding="utf-8") + "as_of: loads\n", encoding="utf-8")
    settings = folder / "package.yml"
    settings.write_text(settings.read_text(encoding="utf-8") + LOADS, encoding="utf-8")
    package = load_package(folder)

    def ask(*metrics, view=None, **call):
        time = {"time": {"now": NOW, **call.pop("time", {})}} if metrics else {}
        cohorts = {"for": call.pop("cohorts")} if "cohorts" in call else {}
        asked = {"metrics": list(metrics), "include_empty": True, **call, **cohorts, **time}
        return query(package, asked, connection=verifier_warehouse.connection, caller_view=view)

    ask.warehouse = verifier_warehouse
    return ask


@pytest.fixture
def rows(shop):
    def read(*metrics, **call):
        reply = shop(*metrics, **call)
        assert reply.rows is not None, (reply.message, reply.errors, reply.warehouse_error)
        assert "column_summaries" not in [missed.check for missed in reply.not_measured]
        return [[_plain(value) for value in row] for row in reply.rows]

    return read


@pytest.fixture
def loads(shop):
    warehouse = shop.warehouse
    table = f"{warehouse.schema}.table_loads"

    def write(*entries):
        warehouse.run(f"TRUNCATE TABLE {table}")
        for name, first, through in entries:
            days = ", ".join("NULL" if day is None else f"'{day}'" for day in (first, through))
            warehouse.run(f"INSERT INTO {table} VALUES ('{name}', {days})")

    yield write
    write(("reviews", "2026-02-01", "2026-03-10"))


# ---------------------------------------------------------------- what is listed, and what it reads
def test_every_member_is_listed_beside_the_groups_that_have_rows(shop, rows):
    asked = ("sales", "units", "unit_price", {"each": "units / sales"})
    assert rows(*asked, by=["product.name"]) == [
        ["box", 0, 0, None, None],
        ["lamp", 1, None, 40.0, None],  # a sale with no quantity: its sum is blank, and no 0
        ["mug", 2, 5, 15.0, 2.5],
        ["sofa", 0, 0, None, None],
        ["vase", 0, 0, None, None],
        [None, 1, 1, 5.0, 1.0],  # the sale of a product no table lists is not dropped
    ]
    schema = shop.warehouse.schema
    plain = (
        "SELECT p.name, COUNT(s.sale_id) "
        f"FROM {schema}.products p LEFT JOIN {schema}.sales s ON s.product_id = p.product_id "
        "GROUP BY p.name ORDER BY p.name"
    )
    if shop.warehouse.name == "clickhouse":  # a row that found none reads 0 there otherwise
        plain += " SETTINGS join_use_nulls = 1"
    listed = [row[:2] for row in rows("sales", by=["product.name"]) if row[0] is not None]
    assert listed == [list(row) for row in shop.warehouse.run(plain)]


def test_without_it_only_the_groups_that_have_rows_are_there(rows):
    assert rows("sales", by=["product.name"], include_empty=False) == [
        ["lamp", 1],
        ["mug", 2],
        [None, 1],
    ]


def test_what_a_measure_says_of_no_rows_holds(rows):
    found = rows("units", "known_units", by=["product.name"], where=["product.shelf = 'a'"])
    assert found == [["box", 0, None], ["mug", 5, 5], ["vase", 0, None]]


def test_measures_of_two_tables_share_the_members(rows):
    assert rows("sales", "returns", by=["product.name"], where=["product.shelf = 'a'"]) == [
        ["box", 0, 0],
        ["mug", 2, 1],
        ["vase", 0, 1],
    ]


def test_a_chain_lists_the_members_it_starts_from(rows):
    # by product.brand.label the products are the members: Turku makes none, the box has no brand
    assert rows("sales", by=["product.brand.label"]) == [["Lund", 3], ["Oslo", 0], [None, 1]]
    assert rows("sales", by=["product.brand.label", "product.shelf"]) == [
        ["Lund", "a", 2],
        ["Lund", "b", 1],
        ["Oslo", "b", 0],
        [None, "a", 0],
        [None, None, 1],
    ]


def test_the_totals_are_those_of_the_rows(shop):
    reply = shop("sales", {"each": "units / sales"}, by=["product"])
    assert reply.rows_total == 6 and reply.columns[1].total == 4
    assert reply.columns[1].may_be_added_up.across_groups is True
    assert reply.columns[2].may_be_added_up.across_groups is False
    assert reply.computed == "sales, each by product, empty groups included"
    assert "empty groups included" in render_text(reply)


# ---------------------------------------------------------------- where, for and having
def test_a_condition_on_the_counted_rows_drops_no_member(rows):
    assert rows("sales", by=["product.name"], where=["channel = 'web'"]) == [
        ["box", 0],
        ["lamp", 0],
        ["mug", 1],
        ["sofa", 0],
        ["vase", 0],
        [None, 1],
    ]
    # the measure's own condition is the same
    assert rows("web_sales", by=["product.name"], where=["product.shelf = 'b'"]) == [
        ["lamp", 0],
        ["sofa", 0],
    ]


def test_a_condition_on_the_members_narrows_the_list(rows):
    both = ["product.brand.country = 'SE' and channel = 'web'", "product.name != 'lamp'"]
    assert rows("sales", by=["product.name"], where=both) == [["mug", 1], ["vase", 0]]


def test_a_condition_that_reads_both_is_one_on_the_counted_rows(rows):
    # the sale of the unlisted product has no shelf to test, so it is left out as ever
    either = ["product.shelf = 'b' or channel = 'web'"]
    assert rows("sales", by=["product.name"], where=either) == [
        ["box", 0],
        ["lamp", 1],
        ["mug", 1],
        ["sofa", 0],
        ["vase", 0],
    ]


def test_a_condition_another_way_to_the_same_entity_is_no_condition_on_the_members(rows):
    # the store's brand, and not the product's: the lamp was sold in a store of Oslo
    assert rows("sales", by=["product.name"], where=["store.brand.label = 'Oslo'"]) == [
        ["box", 0],
        ["lamp", 1],
        ["mug", 0],
        ["sofa", 0],
        ["vase", 0],
    ]


def test_a_cohort_keeps_the_members_that_pass(rows):
    assert rows("sales", by=["product.name"], cohorts=["product with returns >= 1"]) == [
        ["mug", 2],
        ["vase", 0],
    ]
    assert rows("sales", by=["product.name"], cohorts=["product with returns = 0"]) == [
        ["box", 0],
        ["lamp", 1],
        ["sofa", 0],
        [None, 1],
    ]


def test_having_finds_the_members_with_no_rows(rows):
    assert rows("sales", by=["product.name"], having=["sales = 0"]) == [
        ["box", 0],
        ["sofa", 0],
        ["vase", 0],
    ]


# ---------------------------------------------------------------- order, page and show
def test_order_limit_offset_and_show(shop, rows):
    lowest = {"by": ["product.name"], "order": ["sales asc", "product.name desc"]}
    assert rows("sales", **lowest, limit=2) == [["vase", 0], ["sofa", 0]]
    assert rows("sales", **lowest, limit=2, offset=2) == [["box", 0], ["lamp", 1]]
    assert shop("sales", **lowest, limit=2, offset=2).rows_total == 6
    assert rows("sales", **lowest, limit=1, show=["sales"]) == [[0]]


def test_order_by_a_measure_that_is_not_shown(rows):
    ordered = rows("unit_price", by=["product.name"], order=["sales desc", "product.name asc"])
    assert [name for name, _ in ordered] == ["mug", "lamp", None, "box", "sofa", "vase"]


def test_order_by_an_attribute_that_is_not_shown_reads_the_member(rows):
    ordered = rows("sales", by=["product.name"], order=["product.launched desc"])
    assert [name for name, _ in ordered] == ["sofa", "box", "vase", "lamp", "mug", None]
    earliest = rows("sales", by=["product.shelf"], order=["product.launched asc"])
    assert [shelf for shelf, _ in earliest] == ["a", "b", None]


def test_order_by_a_boolean_that_is_not_shown(rows):
    for order, names in {
        "product.on_show desc": ["mug", "sofa", "lamp", "vase", "box", None],
        "product.on_show asc": ["lamp", "vase", "mug", "sofa", "box", None],
    }.items():
        ordered = rows("sales", by=["product.name"], order=[order, "product.name asc"])
        assert [name for name, _ in ordered] == names, order
    # of a shelf's two or more products: the greatest value, then the least
    first = {"by": ["product.shelf"], "where": ["product.name != 'mug'"], "limit": 1}
    assert rows("sales", **first, order=["product.on_show desc"]) == [["b", 1]]


def test_the_least_and_the_greatest_boolean_of_a_group_with_no_rows_are_blank(rows):
    asked = ("sales", {"any_gift": "max(gift)"}, {"all_gifts": "min(gift)"})
    assert rows(*asked, by=["product.name"]) == [
        ["box", 0, None, None],
        ["lamp", 1, False, False],
        ["mug", 2, True, False],
        ["sofa", 0, None, None],
        ["vase", 0, None, None],
        [None, 1, None, None],
    ]


def test_shares_ranks_and_parents_count_the_empty_groups(rows):
    asked = ({"part": "share(sales)"}, {"place": "rank(sales desc)"})
    found = rows(*asked, by=["product.name"], where=["product.shelf = 'a'"])
    assert found == [["box", 0.0, 2], ["mug", 1.0, 1], ["vase", 0.0, 2]]
    parent = rows(
        "sales", {"shelf": "at(sales, product.shelf)"}, by=["product.name", "product.shelf"]
    )
    assert parent[:2] == [["box", "a", 0, 2], ["lamp", "b", 1, 1]]


# ---------------------------------------------------------------- windows, periods and loads
def test_a_window_is_no_condition_on_the_members(rows):
    window = {"from": "2026-02", "to": "2026-02"}
    assert rows("sales", by=["product.name"], time=window) == [
        ["box", 0],
        ["lamp", 1],
        ["mug", 1],
        ["sofa", 0],
        ["vase", 0],
    ]


def test_by_period_each_member_is_there_in_each_filled_period(shop, rows):
    time = {"from": "2026-01", "to": "2026-04", "grain": "month", "fill": "zero"}
    asked = {"by": ["product.name"], "where": ["product.shelf = 'a'"], "time": time}
    found = rows("sales", {"so_far": "running(sales)"}, **asked)
    assert (
        found
        == [
            ["2026-01-01", "box", 0, 0],
            ["2026-01-01", "mug", 1, 1],
            ["2026-01-01", "vase", 0, 0],
            ["2026-02-01", "box", 0, 0],
            ["2026-02-01", "mug", 1, 2],
            ["2026-02-01", "vase", 0, 0],
            # the last sale of a listed product is in February, and of any product in March
        ]
        + found[6:]
    )
    reply = shop("sales", **asked)
    empty = reply.time.empty_periods
    assert empty.filled == len(reply.rows) - 2  # the mug sold in two months
    assert {row[1] for row in reply.rows} == {"box", "mug", "vase"}


def test_a_daily_average_over_filled_days_is_that_of_any_other_group(rows):
    time = {"from": "2026-02-01", "to": "2026-02-28", "grain": "month", "fill": "zero"}
    found = rows(
        {"daily": "avg(sales per day)"},
        by=["product.name"],
        where=["product.shelf = 'a'"],
        time=time,
        having=["daily < 1"],
    )
    # one sale in 28 days, and none in as many
    assert [(name, round(daily * 28, 6)) for _, name, daily in found] == [
        ("box", 0),
        ("mug", 1),
        ("vase", 0),
    ]


def test_no_0_outside_the_days_a_table_holds(rows, loads):
    asked = {"by": ["product.name"], "where": ["product.shelf = 'a'"]}
    held = {"from": "2026-02-01", "to": "2026-02-28"}
    assert rows("reviews", "stars", **asked, time=held) == [
        ["box", 0, 0],
        ["mug", 1, 5],
        ["vase", 0, 0],
    ]
    blank = [["box", None, None], ["mug", None, None], ["vase", None, None]]
    before = {"from": "2026-01-01", "to": "2026-01-31"}
    after = {"from": "2026-03-15", "to": "2026-03-31"}
    assert rows("reviews", "stars", **asked, time=before) == blank
    assert rows("reviews", "stars", **asked, time=after) == blank


def test_no_0_from_a_table_whose_days_cannot_be_used(shop, rows, loads):
    loads(("reviews", "2026-02-01", None))
    asked = {"by": ["product.name"], "where": ["product.shelf = 'a'"]}
    found = [["box", None, None], ["mug", 1, 5], ["vase", None, None]]
    assert rows("reviews", "stars", **asked) == found
    held = {"from": "2026-02-01", "to": "2026-02-28"}
    assert rows("reviews", "stars", **asked, time=held) == found
    reply = shop("reviews", **asked)
    assert [(entry.check, entry.reason) for entry in reply.not_measured] == [
        ("coverage", "unusable_dates")
    ]
    # nor may a cohort such a table picks say that a member has none
    cohort = rows("sales", by=["product.name"], cohorts=["product with reviews >= 1"])
    assert cohort == [["lamp", 1], ["mug", 2]]


# ---------------------------------------------------------------- the caller's view
def test_a_callers_condition_holds_for_the_members_and_for_the_rows(shop):
    view = CallerView(
        row_conditions={"product": RowCondition(where="shelf = :s", params={"s": "a"})}
    )
    reply = shop("sales", by=["product.name"], view=view)
    assert reply.rows == [["box", 0], ["mug", 2], ["vase", 0]]
    assert reply.caller_view.row_conditions_applied == ["product"]


def test_members_a_condition_cannot_reach_are_not_listed(shop):
    view = CallerView(
        row_conditions={"store": RowCondition(where="city = :c", params={"c": "Porto"})}
    )
    reply = shop("sales", by=["product.name"], view=view)
    assert (reply.verdict, reply.reason) == ("not_available", "not_permitted")
    assert reply.not_permitted.entity == "store" and reply.rows is None
    without = shop("sales", by=["product"], view=view, include_empty=False)
    assert without.rows == [[1, 2], [9, 1]]


# ---------------------------------------------------------------- what has no one list of members
@pytest.mark.parametrize(
    ("call", "subject", "said"),
    [
        ({"by": ["courier"]}, "courier", "does not start from an entity with a table"),
        ({"by": ["channel"]}, "channel", "does not start from an entity with a table"),
        ({"by": ["product.name", "channel"]}, "channel", "does not start from an entity"),
        ({"by": ["product.name", "store.city"]}, "include_empty", "no one entity's members list"),
        ({"by": ["product.band"]}, "product.band", "a table dated over time"),
        ({"by": []}, "include_empty", "has no by"),
        ({"metrics": [], "by": ["product.name"]}, "include_empty", "a call with no metric"),
        ({"by": ["product.name"], "time": {"grain": "month"}}, "include_empty", "by month"),
        ({"by": ["product.name"], "order": ["store.city asc"]}, "store.city", "is not read from"),
    ],
)
def test_what_cannot_be_listed_is_refused(shop, call, subject, said):
    asked = {**call}
    reply = shop(*asked.pop("metrics", ["sales"]), **asked)
    assert (reply.verdict, reply.reason, reply.subject) == (
        "not_available",
        "unsupported",
        subject,
    ), reply.message
    assert said in reply.message and reply.rows is None
    assert reply.instead[-1].send == {"include_empty": False}


def test_a_period_with_no_fill_is_told_how_to_ask(shop):
    asked = {"by": ["product.name"], "time": {"grain": "month"}}
    offered = shop("sales", **asked).instead[0].send
    assert offered == {"time": {"fill": "zero"}}
    assert shop("sales", **{**asked, "time": {**asked["time"], **offered["time"]}}).rows
    cohort = shop(
        "sales",
        by=["product.name"],
        time={"grain": "month", "fill": "zero"},
        cohorts=["product with sales >= 1"],
    )
    assert cohort.verdict == "not_available" and "over window" in cohort.instead[0].means
