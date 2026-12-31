"""`min(<dimension>)` and `max(<dimension>)` composed in a call: the least and the greatest value of
a dimension or an attribute among the rows a `count_distinct` of it counts.

The package: `customers` (Di never ordered; Cy has no region and a blank tier), `regions`,
`orders` (one with no customer), `lines` (several to an order), `customer_levels` (dated: Ann was
silver until February), `stock` (a daily snapshot of the products of a shop). What each answer
should hold is read with plain SQL from the same tables.
"""

import datetime as dt

import pytest

from semantic_rails import CallerView, RowCondition, query, render_text

NOW = "2026-04-01T00:00:00Z"
GRAPH = """\
entities: [customer, region, order, line, product, shop]
links: {order -> customer: orders, customer -> region: customers, line -> order: lines}
"""
MODELS = {
    "customers": """\
table: customers
keys: {customer_id: primary customer, region_id: foreign region}
derived: {birth_decade: "floor(born / 10) * 10"}
dimensions: [name, tier, born, vip, seen_at, birth_decade]
measures: {customers: count()}
""",
    "regions": """\
table: regions
keys: {region_id: primary region}
dimensions: [country, opened_on]
measures: {regions: count()}
""",
    "orders": """\
table: orders
keys: {order_id: primary order, customer_id: foreign customer}
clocks: [ordered_at]
dimensions: [status, channel, promised_on]
measures:
  orders: count()
  paid_orders: count() where status = 'paid'
  revenue: sum(amount)
  hush: {is: sum(amount), internal: true}
""",
    "lines": """\
table: order_lines
keys: {line_id: primary line, order_id: foreign order}
dimensions: [sku]
measures: {lines: count()}
""",
    "customer_levels": """\
table: customer_levels
keys: {customer_id: unique customer}
valid: [valid_from, valid_to]
dimensions: [level]
""",
    "stock": """\
table: stock
keys: {product_id: foreign product, shop_id: foreign shop}
clocks: [counted_on]
snapshot: {of: product, every: counted_on}
dimensions: [shelf]
measures: {units: last(units)}
""",
}
TABLES = {
    "customers": (
        [
            ("customer_id", "int"),
            ("region_id", "int?"),
            ("name", "text"),
            ("tier", "text?"),
            ("born", "int?"),
            ("vip", "bool?"),
            ("seen_at", "instant?"),
        ],
        [
            (1, 1, "Ann", "gold", 1980, True, "2026-11-01 05:30:00+00:00"),
            (2, 1, "Bo", "Silver", 1995, False, "2026-11-01 06:10:00+00:00"),
            (3, None, "Cy", None, 1971, False, None),
            (4, 2, "Di", "bronze", 2001, True, "2026-01-05 00:00:00+00:00"),
        ],
    ),
    "regions": (
        [("region_id", "int"), ("country", "text"), ("opened_on", "date")],
        [(1, "PT", "2019-05-01"), (2, "DK", "2021-02-03")],
    ),
    "orders": (
        [
            ("order_id", "int"),
            ("customer_id", "int?"),
            ("status", "text"),
            ("channel", "text"),
            ("amount", "int"),
            ("ordered_at", "timestamp"),
            ("promised_on", "date?"),
        ],
        [
            (1, 1, "paid", "web", 10, "2026-01-05 10:00:00", "2026-01-09"),
            (2, 1, "open", "web", 20, "2026-02-05 10:00:00", "2026-02-07"),
            (3, 2, "paid", "shop", 40, "2026-02-09 10:00:00", None),
            (4, 3, "void", "shop", 80, "2026-02-11 10:00:00", "2026-03-01"),
            (5, None, "paid", "web", 5, "2026-03-02 10:00:00", None),
        ],
    ),
    "order_lines": (
        [("line_id", "int"), ("order_id", "int"), ("sku", "text")],
        [(1, 1, "b"), (2, 1, "a"), (3, 1, "c"), (4, 3, "a"), (5, 3, "z"), (6, 4, "k")],
    ),
    "customer_levels": (
        [
            ("customer_id", "int"),
            ("level", "text"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
        ],
        [
            (1, "silver", "2025-01-01 00:00:00", "2026-02-01 00:00:00"),
            (1, "gold", "2026-02-01 00:00:00", None),
            (2, "basic", "2025-01-01 00:00:00", None),
        ],
    ),
    "stock": (
        [
            ("product_id", "int"),
            ("shop_id", "int"),
            ("counted_on", "date"),
            ("shelf", "text"),
            ("units", "int"),
        ],
        [
            (1, 1, "2026-01-30", "z9", 5),
            (1, 1, "2026-01-31", "b1", 4),
            (2, 1, "2026-01-31", "c1", 7),
            (1, 1, "2026-02-03", "a1", 3),
        ],
    ),
}


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    package = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)

    def ask(call, **options):
        time = {"now": NOW, **call.get("time", {})}
        return query(
            package, {**call, "time": time}, connection=verifier_warehouse.connection, **options
        )

    ask.run = verifier_warehouse.run
    ask.schema = verifier_warehouse.schema
    return ask


@pytest.fixture
def rows(shop):
    def read(call, **options):
        reply = shop(call, **options)
        assert reply.verdict == "composed", (reply.message, reply.errors, reply.warehouse_error)
        assert "column_summaries" not in [missed.check for missed in reply.not_measured]
        return [[_plain(value) for value in row] for row in reply.rows]

    return read


def _plain(value):
    return value if value is None or isinstance(value, bool | int) else str(value)


def _by_sql(shop, statement):
    return [
        [_plain(value) for value in row]
        for row in shop.run(
            statement.replace("FROM ", f"FROM {shop.schema}.").replace(
                "JOIN ", f"JOIN {shop.schema}."
            )
        )
    ]


# ---------------------------------------------------------------- what it reads
def test_a_dimension_of_the_counted_table(shop, rows):
    found = rows(
        {
            "metrics": ["orders", {"first_status": "min(status)"}, {"last": "max(status)"}],
            "by": ["channel"],
        }
    )
    assert found == [["shop", 2, "paid", "void"], ["web", 3, "open", "paid"]]
    plain = "SELECT channel, COUNT(*), MIN(status), MAX(status) FROM orders GROUP BY 1 ORDER BY 1"
    assert found == _by_sql(shop, plain)


def test_an_attribute_beside_measures_is_read_from_the_counted_rows(rows):
    # Di has no order, so neither Di's birth year nor tier is read here
    asked = [{"oldest": "min(customer.born)"}, {"youngest": "max(customer.born)"}]
    assert rows({"metrics": ["orders", *asked]}) == [[5, 1971, 1995]]
    # an order with no customer, or a customer with no value, adds none: a group of such is blank
    assert rows({"metrics": ["orders", {"top": "max(customer.tier)"}], "by": ["status"]}) == [
        ["open", 1, "gold"],
        ["paid", 3, "gold"],  # by code point, "gold" sorts after "Silver"
        ["void", 1, None],
    ]


def test_an_attribute_asked_alone_is_read_from_its_own_table(rows):
    asked = [{"oldest": "min(customer.born)"}, {"youngest": "max(customer.born)"}]
    assert rows({"metrics": asked}) == [[1971, 2001]]
    assert rows({"metrics": asked, "by": ["customer.region.country"]}) == [
        ["DK", 2001, 2001],
        ["PT", 1980, 1995],
        [None, 1971, 1971],
    ]


def test_a_chain_of_links_and_the_rows_never_multiply(rows):
    asked = ["lines", {"country": "max(order.customer.region.country)"}, {"sku": "min(sku)"}]
    assert rows({"metrics": asked, "by": ["order.channel"]}) == [
        ["shop", 3, "PT", "a"],
        ["web", 3, "PT", "a"],
    ]


def test_dates_booleans_and_derived_columns(shop, rows):
    asked = {
        "metrics": [
            "customers",
            {"opened": "min(region.opened_on)"},
            {"any_vip": "max(vip)"},
            {"all_vip": "min(vip)"},
            {"decade": "max(birth_decade)"},
        ]
    }
    ((count, opened, any_vip, all_vip, decade),) = rows(asked)
    assert (count, opened[:10], bool(any_vip), bool(all_vip)) == (4, "2019-05-01", True, False)
    assert float(decade) == 2000
    # the summaries of the columns are read too, by a statement of their own
    reply = shop({**asked, "limit": 1})
    assert "column_summaries" not in [missed.check for missed in reply.not_measured]
    assert set(reply.column_summaries) == {"customers", "opened", "any_vip", "all_vip", "decade"}


def test_a_boolean_beside_a_statistic_over_periods(rows):
    asked = ["orders", {"daily": "avg(orders per day)"}, {"any_vip": "max(customer.vip)"}]
    assert rows({"metrics": [*asked, {"all_vip": "min(customer.vip)"}]}) == [
        [5, "1.0", True, False]
    ]
    assert rows({"metrics": asked, "by": ["channel"]}) == [
        ["shop", 2, "1.0", False],
        ["web", 3, "1.0", True],
    ]


def test_the_least_and_the_greatest_over_periods(rows):
    # by month: Ann alone; Ann and Bo and Cy; an order with no customer, which has no value
    booleans = [
        {"a": "max(min(customer.vip) per month)"},
        {"b": "min(max(customer.vip) per month)"},
        {"c": "min(min(customer.vip) per month)"},
    ]
    assert rows({"metrics": ["orders", *booleans]}) == [[5, True, True, False]]
    assert rows({"metrics": ["orders", *booleans], "by": ["channel"]}) == [
        ["shop", 2, False, False, False],
        ["web", 3, True, True, True],
    ]
    # "gold", then "Silver" and "gold": by code point "Silver" is the lesser
    texts = [{"a": "max(min(customer.tier) per month)"}, {"b": "min(min(customer.tier) per month)"}]
    assert rows({"metrics": ["orders", *texts]}) == [[5, "gold", "Silver"]]
    days = [{"a": "max(min(promised_on) per month)"}, {"b": "min(max(promised_on) per month)"}]
    ((_, first, last),) = rows({"metrics": ["orders", *days]})
    assert (first[:10], last[:10]) == ("2026-02-07", "2026-01-09")


def test_a_boolean_of_the_period_before_a_window_that_cuts_a_month(rows):
    window = {"from": "2026-02-06", "to": "2026-03-20", "grain": "month"}
    asked = ["orders", {"now": "max(customer.vip)"}, {"before": "previous(max(customer.vip))"}]
    found = rows({"metrics": asked, "by": ["channel"], "time": window})
    # Ann's order of February 5 is before the window, and in the month before March
    assert ["2026-03-01", "web", 1, None, True] in found, found
    assert ["2026-02-01", "shop", 2, False, None] in found, found


def test_times_with_a_zone_order_by_their_moment(shop):
    """05:30 and 06:10 UTC on November 1 are both 01:30-ish in New York as the clocks go back: the
    later moment shows the earlier wall time there."""
    reply = shop(
        {
            "metrics": ["customers", {"first": "min(seen_at)"}, {"last": "max(seen_at)"}],
            "by": ["region.country"],
            "where": ["region.country = 'PT'"],
        }
    )
    ((_, _, first, last),) = reply.rows
    moments = [dt.datetime.fromisoformat(str(v)) for v in (first, last)]
    utc = [(m.astimezone(dt.UTC) if m.tzinfo else m).strftime("%H:%M") for m in moments]
    assert utc == ["05:30", "06:10"]


def test_a_dated_attribute_is_read_at_each_rows_own_time(rows):
    asked = ["orders", {"low": "min(customer.level)"}, {"high": "max(customer.level)"}]
    assert rows(
        {"metrics": asked, "by": ["customer.name"], "where": ["customer.name = 'Ann'"]}
    ) == [["Ann", 2, "gold", "silver"]]
    window = {"from": "2026-01", "to": "2026-01"}
    assert rows({"metrics": asked, "time": window}) == [[1, "silver", "silver"]]


def test_a_snapshot_is_read_on_its_closing_day(rows):
    asked = ["units", {"low": "min(shelf)"}, {"high": "max(shelf)"}]
    grain = {"from": "2026-01", "to": "2026-02", "grain": "month"}
    assert rows({"metrics": asked, "time": grain}) == [
        ["2026-01-01", 11, "b1", "c1"],
        ["2026-02-01", 3, "a1", "a1"],
    ]


# ---------------------------------------------------------------- no rows, and what it means
def test_no_rows_read_blank_and_never_zero(rows):
    filled = {"from": "2026-01", "to": "2026-04", "grain": "month", "fill": "zero"}
    asked = [
        "orders",
        {"youngest": "max(customer.born)"},
        {"tiers": "count_distinct(customer.tier)"},
    ]
    assert rows({"metrics": asked, "time": filled}) == [
        ["2026-01-01", 1, 1980, 1],
        ["2026-02-01", 3, 1995, 2],
        ["2026-03-01", 1, None, 0],
        # past the last row nothing is known, so April is no row
    ]
    assert rows({"metrics": asked, "where": ["status = 'lost'"]}) == [[0, None, 0]]


def test_it_reads_the_rows_the_measure_beside_it_counts(rows):
    asked = {"metrics": ["paid_orders", {"last_channel": "max(channel)"}, {"s": "max(status)"}]}
    assert rows({**asked, "by": ["customer.name"], "where": ["customer.name = 'Ann'"]}) == [
        ["Ann", 1, "web", "paid"]
    ]


def test_the_reply_says_it_is_composed_and_may_not_be_added_up(shop):
    call = {
        "metrics": [
            "orders",
            {"top": "max(customer.tier)"},
            {"n": "count_distinct(customer.tier)"},
        ],
        "by": ["channel"],
        "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
    }
    reply = shop(call)
    assert reply.verdict == "composed"
    top, count = reply.columns[3], reply.columns[4]
    assert (top.basis, top.definition, top.type) == ("composed", None, "string")
    for column in (top, count):
        added = column.may_be_added_up
        assert (added.across_groups, added.across_periods) == (False, False)
    assert reply.composed_columns[0].expr == "max(customer.tier)"
    assert reply.composed_columns[0].base_definitions == ["customer.tier"]
    assert "customers" in str(reply.tables_read)
    assert "max(customer.tier)" in render_text(reply)


def test_it_takes_having_order_arithmetic_and_an_outer_statistic(rows):
    ages = {"spread": "max(customer.born) - min(customer.born)"}
    assert rows({"metrics": ["orders", ages]}) == [[5, 24]]
    top = {"metrics": ["orders", {"top": "max(customer.born)"}], "by": ["channel"]}
    assert rows({**top, "having": ["top > 1990"], "order": ["top desc"]}) == [["shop", 2, 1995]]
    per = {"a": "avg(max(customer.born) per month)"}  # 1980, 1995, and a month with none
    assert rows({"metrics": ["orders", per]}) == [[5, "1987.5"]]
    whole = {"whole": "at(max(customer.born))"}
    assert rows({"metrics": ["orders", whole], "by": ["channel"]}) == [
        ["shop", 2, 1995],
        ["web", 3, 1995],
    ]


# ---------------------------------------------------------------- a caller's view
def _only(**conditions):
    """A view with a row condition on each entity named: `entity=(where, params)`."""
    return CallerView(
        row_conditions={
            entity: RowCondition(where=where, params=params)
            for entity, (where, params) in conditions.items()
        }
    )


def test_a_view_holds_on_the_counted_table_and_on_the_looked_up_one(shop, rows):
    asked = {"metrics": ["orders", {"youngest": "max(customer.born)"}, {"s": "max(status)"}]}
    assert rows(asked) == [[5, 1995, "void"]]
    # on the counted table: the web orders alone
    on_orders = _only(order=("channel = :c", {"c": "web"}))
    statuses = {"metrics": ["orders", {"low": "min(status)"}, {"high": "max(status)"}]}
    assert rows(statuses, caller_view=on_orders) == [[3, "open", "paid"]]
    # on the table looked up: neither Bo's year nor Bo's orders are seen
    on_customers = _only(customer=("name != :n", {"n": "Bo"}))
    assert rows(asked, caller_view=on_customers)[0][1:] == [1980, "void"]
    # two conditions, each on every table that reaches its entity
    both = _only(region=("country = :c", {"c": "PT"}), customer=("name != :n", {"n": "Bo"}))
    assert rows(asked, caller_view=both) == [[2, 1980, "paid"]]
    # a condition on orders does not say which customers show: refused, as a distinct count is
    for formula in ("max(customer.born)", "count_distinct(customer.born)"):
        reply = shop({"metrics": ["orders", {"x": formula}]}, caller_view=on_orders)
        assert (reply.verdict, reply.reason) == ("not_available", "not_permitted"), formula
        assert not reply.statement_sent
    # and on an attribute asked alone, from its own table
    alone = {"metrics": [{"youngest": "max(customer.born)"}]}
    assert rows(alone, caller_view=_only(customer=("name != :n", {"n": "Di"}))) == [[1995]]


def test_a_name_the_view_hides_is_refused(shop):
    view = CallerView(hidden_names={"customer.tier", "tier"})
    for name in ("tier", "customer.tier"):
        reply = shop({"metrics": ["customers", {"x": f"max({name})"}]}, caller_view=view)
        assert (reply.verdict, reply.reason) == ("not_available", "not_permitted"), name
    unseen = CallerView(hidden_names={"customer.tier", "tier"}, hidden_as="not_defined")
    for name in ("tier", "customer.tier"):
        reply = shop({"metrics": ["customers", {"x": f"max({name})"}]}, caller_view=unseen)
        assert (reply.verdict, reply.reason) == ("not_available", "not_defined"), name


# ---------------------------------------------------------------- what stays refused
@pytest.mark.parametrize(
    ("formula", "reason"),
    [
        ("sum(customer.born)", "raw_column"),
        ("avg(customer.born)", "raw_column"),
        ("median(customer.born)", "raw_column"),
        ("sum(status)", "raw_column"),
        ("avg(status)", "raw_column"),
        ("max(amount)", "raw_column"),  # a column no line lists for a call
        ("max(hush)", "not_defined"),  # an internal definition
        ("max(nothing)", "not_defined"),
        ("max(customer.nothing)", "not_defined"),
        ("max(customer)", "not_defined"),
        ("max(order.customer)", "unsupported"),  # a key is no value to compare
        ("max(shelf)", "unsupported"),  # a dimension of a table the measure does not count
        ("avg(max(customer.born))", "forbidden_by_rule"),
        ("running(max(customer.born))", "forbidden_by_rule"),
        ("sum(max(customer.born) per day)", "forbidden_by_rule"),
        ("orders * max(customer.born)", "forbidden_by_rule"),
    ],
)
def test_what_it_does_not_open(shop, formula, reason):
    reply = shop({"metrics": ["orders", {"x": formula}]})
    assert (reply.verdict, reply.reason) == ("not_available", reason), reply.message


@pytest.mark.parametrize(
    "metrics",
    [
        [{"x": "max(customer.born where status = 'paid')"}],
        [{"m": "max(customer.born)"}, {"x": "m where status = 'paid'"}],
        [{"x": "max(status where channel = 'web')"}],
    ],
)
def test_a_condition_belongs_in_where(shop, metrics):
    reply = shop({"metrics": ["orders", *metrics]})
    assert reply.verdict == "invalid_request"
    ((at, fix),) = {(error.at, error.fix) for error in reply.errors}
    assert at == f"metrics[{len(metrics)}]" and "where" in fix


def test_arithmetic_on_a_text_is_refused(shop):
    reply = shop({"metrics": ["orders", {"x": "max(customer.tier) + 1"}]})
    assert (reply.verdict, reply.reason) == ("not_available", "forbidden_by_rule")


def test_a_measure_of_the_same_name_wins(rows):
    # `lines` is a measure; its row-level max is the measure's, as before
    assert rows({"metrics": [{"m": "max(revenue)"}]}) == [[80]]
