"""A payment reaches its customer through a declared order lookup."""

import pytest

from semantic_rails import query


@pytest.mark.parametrize(
    "link", ["order ->? customer:", "order -> customer: orders.yml", "order -> customer: orders"]
)
def test_group_keeps_unmatched_and_repeated_payments(tmp_path, duckdb_built, link):
    built = duckdb_built(
        tmp_path,
        graph=f"entities: [order, customer]\nlinks:\n  {link}\n",
        models={
            "customers": "table: customers\nkeys:\n  id: primary customer\ndimensions: [tier]\n",
            "orders": "table: orders\nkeys:\n  id: primary order\n  customer_id: foreign customer\n",
            "payments": (
                "table: payments\nunique: [order_id, installment]\nkeys:\n"
                "  order_id: foreign order\nmeasures:\n  paid: sum(amount)\n"
            ),
        },
        tables={
            "customers": ([("id", "int"), ("tier", "text")], [(1, "gold"), (2, "silver")]),
            "orders": ([("id", "int"), ("customer_id", "int?")], [(11, 1), (12, None)]),
            "payments": (
                [("order_id", "int"), ("installment", "int"), ("amount", "int")],
                [(11, 1, 20), (11, 2, 20), (12, 1, 10)],
            ),
        },
    )
    result = query(
        built.package, {"metrics": ["paid"], "by": ["customer.tier"]}, connection=built.connection
    )
    assert result.rows is not None and len(result.rows) == 2
    assert dict(result.rows) == {"gold": 40, None: 10}
