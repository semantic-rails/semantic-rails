"""A column's `unit`, for a defined metric and for the same formula composed in a call, through
`query` with no connection (a dry run).

Rules held:
- "A column's `unit` is the definition's label". A metric or a composed column with no label of its
  own has the unit its formula keeps: that of the measure under a `where`, a statistic, a time
  function or `at`, and that of both sides of a `+` or a `-` when they have the same one.
- A product, a ratio, a share, a rank and a conversion have none: a wrong unit is worse than none.

Every expected unit is written by hand, by what the unit of such a number is."""

from __future__ import annotations

import pytest

from semantic_rails import query
from semantic_rails.loader import load_package_texts

FILES = {
    "package.yml": "package: shop\nwarehouse: duckdb\nschema: main\n",
    "graph.yml": "entities: [customer, order]\n",
    "models/customers.yml": "table: customers\nkeys: {customer_id: primary customer}\n"
    "dimensions: [plan]\n",
    "models/orders.yml": """table: orders
keys: {order_id: primary order, customer_id: foreign customer}
clocks: [ordered_on]
dimensions: [channel]
measures:
  revenue: sum(amount) as usd
  refunds: sum(refunded) as usd
  freight: sum(freight_eur) as eur
  paid_share: avg(paid) as percent
  owed_share: avg(owed) as percent
  orders: count()
  web_orders: count() where channel = 'web'
  items: sum(items) as count
""",
    "models/balances.yml": """table: balances
keys: {customer_id: foreign customer}
clocks: [held_on]
dimensions: [kind]
snapshot: {of: customer, every: held_on}
measures:
  mrr: last(amount) as usd
  opening_mrr: first(amount) as usd
  seats: last(seats)
""",
}
# A formula a metric file takes, and the unit of its number.
FORMULAS = [
    # a filter of a measure
    ("revenue where channel = 'web'", "usd"),
    ("revenue where customer.plan = 'pro'", "usd"),
    ("orders where channel = 'web'", None),
    ("mrr where kind = 'base'", "usd"),
    ("opening_mrr where kind = 'base'", "usd"),
    ("seats where kind = 'base'", None),
    ("-revenue", "usd"),
    # a sum and a difference of one unit
    ("revenue + refunds", "usd"),
    ("revenue - refunds", "usd"),
    ("revenue - refunds - (refunds where channel = 'web')", "usd"),
    ("(revenue where channel = 'web') - (revenue where channel = 'shop')", "usd"),
    ("paid_share - owed_share", "percent"),
    ("mrr - opening_mrr", "usd"),
    # of two units, or of a unit and none
    ("revenue + freight", None),
    ("revenue - freight", None),
    ("revenue - paid_share", None),
    ("revenue - orders", None),
    ("orders - revenue", None),
    ("items - orders", None),
    ("revenue - 100", None),
    ("100 - revenue", None),
    ("1 - paid_share", None),
    # a product and a ratio, of one unit too
    ("revenue * 2", None),
    ("2 * revenue", None),
    ("revenue / 100", None),
    ("paid_share * owed_share", None),
    ("revenue * refunds", None),
    ("revenue / orders", None),
    ("refunds / revenue", None),
    ("revenue / freight", None),
    ("(revenue - refunds) / revenue", None),
    ("revenue + refunds / orders", None),
    ("revenue - revenue * 2", None),
    # an earlier period, a total to date, a trailing window
    ("previous(revenue)", "usd"),
    ("previous(revenue, 1 year)", "usd"),
    ("previous(mrr)", "usd"),
    ("previous(mrr where kind = 'base', 1 year)", "usd"),
    ("rolling(revenue, 3 months)", "usd"),
    ("running(revenue)", "usd"),
    ("running(revenue over all time)", "usd"),
    ("ytd(revenue)", "usd"),
    ("qtd(revenue)", "usd"),
    ("mtd(revenue)", "usd"),
    ("previous(orders)", None),
    ("revenue - previous(revenue)", "usd"),
    ("mrr - previous(mrr)", "usd"),
    ("previous(rolling(revenue - refunds, 3 months))", "usd"),
    ("previous(revenue / orders)", None),
    ("revenue / previous(revenue)", None),
    ("revenue / previous(revenue) - 1", None),
    ("(revenue - previous(revenue)) / previous(revenue)", None),
    # a statistic
    ("avg(revenue per customer)", "usd"),
    ("sum(revenue per customer)", "usd"),
    ("min(revenue per customer)", "usd"),
    ("max(revenue per customer)", "usd"),
    ("median(revenue per customer)", "usd"),
    ("percentile(revenue per customer, 0.9)", "usd"),
    ("avg(mrr per month)", "usd"),
    ("avg(orders per customer)", None),
    ("avg(revenue / orders per customer)", None),
    ("avg(revenue per customer) - (revenue where channel = 'web')", "usd"),
    # a share and a conversion are fractions
    ("share(revenue)", None),
    ("share(revenue across channel)", None),
    ("conversion(orders, web_orders per customer, within 7 days)", None),
]
# Forms that only a call takes.
CALL_FORMULAS = [
    ("at(revenue)", "usd"),
    ("at(revenue, channel)", "usd"),
    ("revenue - at(revenue, channel)", "usd"),
    ("revenue / at(revenue)", None),
    ("rank(revenue desc)", None),
    ("dense_rank(revenue desc)", None),
    ("count_distinct(channel)", None),
    ("max(channel)", None),
]


# Metrics that read metrics, with and without a label of their own.
OF_METRICS = """net: revenue - refunds
net_to_date: ytd(net)
net_per_customer: avg(net per customer)
net_rate: net / revenue
net_rate_before: previous(net_rate)
labelled_rate: net / revenue as percent
change_of_rate: labelled_rate - previous(labelled_rate)
per_order: revenue / orders as usd
per_order_before: previous(per_order)
per_order_change: per_order - per_order_before
in_euros: revenue * 0.9 as eur
both: in_euros + revenue
euros: in_euros + freight
relabelled: net as number
of_relabelled: previous(relabelled)
of_active:
  is: net where channel = 'web'
  for: [customer with orders > 1 over all time]
"""
UNITS_OF_METRICS = {
    "net": "usd",
    "net_to_date": "usd",
    "net_per_customer": "usd",
    "net_rate": None,
    "net_rate_before": None,
    "labelled_rate": "percent",
    "change_of_rate": "percent",
    "per_order": "usd",
    "per_order_before": "usd",
    "per_order_change": "usd",
    "in_euros": "eur",
    "both": None,
    "euros": "eur",
    "relabelled": "number",
    "of_relabelled": "number",
    "of_active": "usd",
}


@pytest.fixture(scope="module")
def shop():
    defined = "".join(f"x{i}: {formula}\n" for i, (formula, _) in enumerate(FORMULAS))
    files = {**FILES, "metrics/formulas.yml": defined, "metrics/of_metrics.yml": OF_METRICS}
    loaded = load_package_texts(files, root="shop")
    assert loaded.package is not None, [f"{f.code} at {f.line}" for f in loaded.findings]
    return loaded.package


def _column(package, metric: str | dict[str, str], *beside: str, by: tuple[str, ...] = ()):
    call = {"metrics": [*beside, metric], "by": [*by], "time": {"grain": "month"}}
    result = query(package, call, dry_run=True)
    assert result.columns is not None, (result.reason, result.message)
    return result.columns[-1]


@pytest.mark.parametrize(
    ("name", "unit"),
    [("revenue", "usd"), ("freight", "eur"), ("paid_share", "percent"), ("items", "count")]
    + [("orders", None), ("mrr", "usd"), ("seats", None)],
)
def test_a_measure_has_the_unit_of_its_own_line(shop, name, unit):
    assert _column(shop, name).unit == unit
    assert _column(shop, {"x": name}).unit == unit


@pytest.mark.parametrize(
    ("number", "formula", "unit"), [(i, *each) for i, each in enumerate(FORMULAS)]
)
def test_a_defined_metric_and_its_formula_in_a_call_have_one_unit(shop, number, formula, unit):
    by = ("channel",) if "across channel" in formula else ()
    defined = _column(shop, f"x{number}", by=by)
    composed = _column(shop, {"x": formula}, by=by)
    assert (defined.basis, composed.basis) == ("defined", "composed")
    assert (defined.unit, composed.unit) == (unit, unit)


@pytest.mark.parametrize(("formula", "unit"), CALL_FORMULAS)
def test_a_form_that_only_a_call_takes_has_the_unit_of_its_number(shop, formula, unit):
    assert _column(shop, {"x": formula}, "orders", by=("channel",)).unit == unit


@pytest.mark.parametrize(("name", "unit"), UNITS_OF_METRICS.items())
def test_a_metric_of_metrics_has_its_own_label_or_the_unit_its_formula_keeps(shop, name, unit):
    assert _column(shop, name).unit == unit
    assert _column(shop, {"x": name}).unit == unit


def test_a_unit_the_formula_keeps_is_no_part_of_the_definition_shown(shop):
    result = query(shop, {"metrics": ["net", "per_order"]}, dry_run=True)
    assert [(d.name, d.expr) for d in result.definitions_used if d.kind == "metric"] == [
        ("net", "revenue - refunds"),
        ("per_order", "revenue / orders as usd"),
    ]
