"""Shadowed indirect paths appear alongside own-key routing in query replies and text output,
while own-key precedence stays the default and hidden entities are redacted."""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, query, render_text

GRAPH = """\
entities: [sale, store, date_dim]
links:
  sale -> store: sales
  sale -> date_dim: sales
  store -> date_dim: stores
"""
MODELS = {
    "date_dim": """\
table: date_dim
keys: {date_id: primary date_dim}
dimensions: [cal_year]
""",
    "stores": """\
table: stores
keys: {store_id: primary store, open_date_id: foreign date_dim}
dimensions: [store_name]
""",
    "sales": """\
table: sales
keys: {sale_id: primary sale, store_id: foreign store, sale_date_id: foreign date_dim}
measures:
  revenue: sum(amount)
""",
}
TABLES = {
    "date_dim": (
        [("date_id", "int"), ("cal_year", "int")],
        [(1, 2024), (2, 2025), (3, 2026)],
    ),
    "stores": (
        [("store_id", "int"), ("open_date_id", "int"), ("store_name", "text")],
        [(10, 1, "North"), (20, 2, "South")],
    ),
    "sales": (
        [("sale_id", "int"), ("store_id", "int"), ("sale_date_id", "int"), ("amount", "int")],
        [(1, 10, 3, 100), (2, 20, 3, 250)],
    ),
}


@pytest.fixture(scope="module")
def retail(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


def test_own_key_stays_default_while_shadowed_way_is_surfaced(verifier_warehouse, retail):
    reply = query(
        retail,
        {"metrics": ["revenue"], "by": ["date_dim.cal_year"]},
        connection=verifier_warehouse.connection,
    )
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
    # Default routing uses sales.sale_date_id -> date_dim (cal_year 2026 -> 350).
    assert reply.rows == [[2026, 350]]
    assert len(reply.routing) == 1
    entry = reply.routing[0]
    assert entry.used == "date_dim"
    assert entry.chosen_by == "own_key"
    assert [(w.chain, w.send) for w in entry.ways] == [
        (["date_dim"], "date_dim.cal_year"),
        (["store", "date_dim"], "store.date_dim.cal_year"),
    ]
    text = render_text(reply, verbose=True)
    assert "Another way: store.date_dim.cal_year." in text

    # Explicit chain routes through store.open_date_id -> date_dim (2024 -> 100, 2025 -> 250).
    via_store = query(
        retail,
        {"metrics": ["revenue"], "by": ["store.date_dim.cal_year"]},
        connection=verifier_warehouse.connection,
    )
    assert via_store.verdict == "defined", (via_store.message, via_store.warehouse_error)
    assert via_store.rows == [[2024, 100], [2025, 250]]
    assert via_store.routing[0].used == "store.date_dim"
    assert via_store.routing[0].chosen_by == "caller_chain"

    # Hiding `store` redacts the shadowed way from routing and rendered text.
    hidden = query(
        retail,
        {"metrics": ["revenue"], "by": ["date_dim.cal_year"]},
        caller_view=CallerView(hidden_names=frozenset({"store"})),
        connection=verifier_warehouse.connection,
    )
    assert hidden.verdict == "defined", (hidden.message, hidden.warehouse_error)
    assert hidden.rows == [[2026, 350]]
    assert [(w.chain, w.send) for w in hidden.routing[0].ways] == [
        (["date_dim"], "date_dim.cal_year")
    ]
    assert "store" not in render_text(hidden, verbose=True)
