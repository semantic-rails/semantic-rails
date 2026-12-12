"""Catalog search reads governed source metadata without querying a warehouse."""

import pytest

from semantic_rails import CallerView, catalog, render_text
from semantic_rails.loader import load_package_texts


@pytest.fixture(scope="module")
def shop():
    loaded = load_package_texts(
        {
            "package.yml": "package: shop\nwarehouse: duckdb\nschema: main\n",
            "graph.yml": "entities: [order, store]\nlinks:\n  order -> store: orders\n",
            "models/orders.yml": """table: orders
keys: {id: primary order, store_id: foreign store}
derived:
  amount: cast(PRICE_TEXT, 'decimal(10,2)')
  category: SHELF_CODE
dimensions: [amount, category, units, active]
clocks: [placed_at]
measures:
  revenue: sum(amount) where active = true
  cancellations: count()
  private_count: {is: count(), internal: true}
""",
        },
        root="shop",
    )
    assert loaded.package is not None, loaded.findings
    return loaded.package


def test_sources_are_visible_only_on_source_match_or_exact_detail(shop):
    for options in ({}, {"kind": "measure"}, {"search": "revenue"}):
        assert "PRICE_TEXT" not in render_text(catalog(shop, **options))
    for word in ("amount", "price_text"):
        hit = catalog(shop, search=word, kind="measure")
        assert [e.name for e in hit.entries] == ["revenue"]
        assert word.upper() in render_text(hit).upper()
    assert "category" in render_text(catalog(shop, search="SHELF_CODE"))
    detail = render_text(catalog(shop, name="revenue"))
    assert "PRICE_TEXT" in detail and "sum(amount) where active" in detail
    assert "private_count" not in detail


@pytest.mark.parametrize(
    "view", [CallerView(sees_sql=False), CallerView(hidden_names=frozenset({"amount"}))]
)
def test_hidden_sources_never_change_a_search_result(shop, view):
    unknown = catalog(shop, search="missing_field", caller_view=view)
    assert catalog(shop, search="PRICE_TEXT", caller_view=view) == unknown
    detail = render_text(catalog(shop, name="revenue", caller_view=view))
    assert "PRICE_TEXT" not in detail and "sum(amount)" not in detail


def test_a_search_cannot_mutate_subsequent_results(shop):
    result = catalog(shop, search="price_text", kind="measure")
    result.entries[0].dimensions.clear()
    result.entries[0].details.clear()
    fresh = catalog(shop, search="price_text", kind="measure")
    assert fresh.entries[0].dimensions and fresh.entries[0].details
