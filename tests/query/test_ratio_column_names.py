"""A ratio is the same number whatever characters the name of its column holds.

PostgreSQL, Snowflake, Databricks and Athena are sent the divisor of a ratio in a cast, which is
put around it in the statement as written. An apostrophe or a bracket in a quoted name is part of
the name there, and neither opens a text nor closes a bracket.
"""

from __future__ import annotations

import pytest

from semantic_rails import query
from semantic_rails.loader import load_package_texts

PLAIN = "owner id"  # needs its quotes, and holds no character of these
NAMES = ["owner's id", "a) owner", "a( owner", "a / NULLIF(b, 0)"]
FORMULAS = {  # each divides twice by the same column: paid is 80, back 10 and the divisor 20
    "both": ("paid / owners + back / owners", 4.5),
    "less": ("paid / owners - back / owners", 3.5),
    "twice": ("paid / owners * back / owners", 2.0),
}
METRICS = "".join(f"{metric}: {formula} as ratio\n" for metric, (formula, _) in FORMULAS.items())
GRAPH = "entities: [order]\n"


def orders(table: str, name: str) -> str:
    return f"""\
table: {table}
keys: {{order_id: primary order}}
dimensions: [note]
measures:
  paid: sum(paid_items) as count
  back: sum(returned) as count
  owners: sum("{name}") as count
"""


@pytest.mark.parametrize("warehouse", ["athena", "databricks", "postgres", "snowflake"])
@pytest.mark.parametrize("name", NAMES)
def test_the_statement_differs_in_the_name_alone(name, warehouse):
    def written(name: str) -> str:
        loaded = load_package_texts(
            {
                "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop\n",
                "graph.yml": GRAPH,
                "models/orders.yml": orders("orders", name),
                "metrics/shop.yml": METRICS,
            }
        )
        assert loaded.package, loaded.findings
        call = {"metrics": list(FORMULAS), "where": ["note = 'x / NULLIF(y, 0)'"]}
        return query(loaded.package, call, dry_run=True).sql

    plain = written(PLAIN)
    assert plain.count("/ CAST(NULLIF(") == 6  # two divisors in each metric
    assert "'x / NULLIF(y, 0)'" in plain  # a text is sent as it was asked
    assert written(name) == plain.replace(PLAIN, name)


@pytest.mark.parametrize("name", [PLAIN, *NAMES])
def test_the_number_is_the_same(verifier_warehouse, name):
    table = f"orders_{[PLAIN, *NAMES].index(name)}"
    columns = [("order_id", "int"), ("note", "text"), ("paid_items", "int"), ("returned", "int")]
    package = verifier_warehouse.build(
        graph=GRAPH,
        models={"orders": orders(table, name)},
        metrics=METRICS,
        tables={
            table: ([*columns, (f'"{name}"', "int")], [(1, "a", 30, 4, 10), (2, "b", 50, 6, 10)])
        },
    )
    for metric, (_, number) in FORMULAS.items():  # each in a statement of its own
        out = query(package, {"metrics": [metric]}, connection=verifier_warehouse.connection)
        assert out.rows == [[pytest.approx(number)]], metric
