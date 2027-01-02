"""A refusal's `closest` names only what the caller may use: a name that `catalog` lists for them.

Every name of a small package is misspelled in every place of a call, under views that hide each
name in turn. Internal helpers, hidden names, names hidden with them and unlisted `derived:` columns
are never offered.
"""

import pytest

from semantic_rails import CallerView, catalog, query

MODELS = {
    "sales": """table: sales
keys: {sale_id: primary sale, customer_id: foreign customer, seller_id: foreign customer as seller}
clocks: [sold_on, booked_on]
derived:
  channel: channel_cd
  margin_band: if(margin > 5, 'high', 'low')
  secret_band: if(margin > 9, 'top', 'rest')
dimensions: [channel, margin_band, shelf]
measures:
  revenue: sum(amount) by sold_on
  revenue_high: sum(amount) where margin_band = 'high' by sold_on
  orders_n: count() by sold_on
  revenue_helper: {is: sum(margin) by sold_on, internal: true}
""",
    "customers": """table: customers
keys: {customer_id: primary customer}
derived: {region: region_cd}
dimensions: [region, tier]
measures: {customers_n: count()}
""",
}
METRICS = """\
revenue_each: revenue / orders_n
revenue_high_share: revenue_high / revenue
revenue_web: revenue where channel = 'web'
revenue_internal: {is: revenue_helper / orders_n, internal: true}
"""
TABLES = {
    "sales": (
        [
            *(
                (name, "int")
                for name in ("sale_id", "customer_id", "seller_id", "amount", "margin")
            ),
            *((name, "date") for name in ("sold_on", "booked_on")),
            *((name, "text") for name in ("channel_cd", "shelf")),
        ],
        [(1, 1, 2, 10, 6, "2026-01-05", "2026-01-04", "web", "a")],
    ),
    "customers": (
        [("customer_id", "int"), ("region_cd", "text"), ("tier", "text")],
        [(1, "EU", "gold"), (2, "US", "tin")],
    ),
}
INTERNAL = ["revenue_helper", "revenue_internal"]
UNLISTED = ["secret_band", "channel_cd", "region_cd", "margin"]
NAMES = [
    "revenue", "revenue_high", "orders_n", "customers_n", "revenue_each", "revenue_high_share",
    "revenue_web", "channel", "margin_band", "shelf", "sold_on", "booked_on", "sale", "customer",
    "seller", "customer.region", "customer.tier", "seller.region",
]  # fmt: skip
PLACES = {
    "metric": lambda name: {"metrics": [name]},
    "formula": lambda name: {"metrics": [{"x": f"{name} * 2"}]},
    "by": lambda name: {"metrics": ["revenue"], "by": [name]},
    "where": lambda name: {"metrics": ["revenue"], "where": [f"{name} = 'x'"]},
    "for": lambda name: {"metrics": ["customers_n"], "for": [f"customer with {name} > 0"]},
    "for, the entity": lambda name: {"metrics": ["revenue"], "for": [f"{name} with orders_n > 0"]},
    "clock": lambda name: {"metrics": ["revenue"], "time": {"grain": "day", "clock": name}},
    "listing": lambda name: {"by": [name]},
}


@pytest.fixture(scope="module")
def package(duckdb_built, tmp_path_factory):
    return duckdb_built(
        tmp_path_factory.mktemp("closest"),
        graph="entities: [sale, customer]\n",
        models=MODELS,
        metrics=METRICS,
        tables=TABLES,
    ).package


def _misspelled(name):
    head, dot, last = name.rpartition(".")
    return [f"{head}{dot}{last[:-1]}{last[-1]}x", f"{head}{dot}{last[0]}{last[2:]}"]


def _offered(package, view):
    """Every name offered for a misspelling, with the first call that got it."""
    found = {}
    for name in [*NAMES, *INTERNAL, *UNLISTED]:
        for written in [name, *_misspelled(name)]:
            for call in (place(written) for place in PLACES.values()):
                for close in query(package, call, caller_view=view, dry_run=True).closest:
                    found.setdefault(close.name, call)
    return found


def test_with_no_view_every_public_name_is_offered_and_no_other(package):
    offered = _offered(package, None)
    listed = {entry.name for entry in catalog(package).entries}
    assert {name: call for name, call in offered.items() if name not in listed} == {}
    assert {"revenue", "revenue_each", "channel", "customer.region", "customer"} <= set(offered)
    assert not {*INTERNAL, *UNLISTED} & set(offered)


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
@pytest.mark.parametrize("hidden", NAMES)
def test_a_caller_is_offered_only_names_they_may_use(package, hidden, hidden_as):
    view = CallerView(hidden_names=frozenset({hidden}), hidden_as=hidden_as)
    listed = {entry.name for entry in catalog(package, caller_view=view).entries}
    assert hidden not in listed
    offered = _offered(package, view)
    assert offered
    assert {name: call for name, call in offered.items() if name not in listed} == {}


@pytest.mark.parametrize("sees_sql", [True, False])
def test_an_offered_name_answers_without_its_line(package, sees_sql):
    reply = query(
        package, {"metrics": ["revenu"]}, caller_view=CallerView(sees_sql=sees_sql), dry_run=True
    )
    assert "revenue" in [close.name for close in reply.closest]
    assert all((close.expr is not None) == sees_sql for close in reply.closest)
