"""`columns_exist` matches a name exactly on PostgreSQL, as a call reads it: `Amount` is written in
quotes there, and is another column than `amount`."""

import pytest

from semantic_rails import check_package, query
from semantic_rails.loader import load_package_texts


class Catalog:
    """A table `orders` with the columns `amount` and `Kind`, under any name that is asked for."""

    supports_parameters = True

    def execute(self, sql, params=()):
        orders = {"catalog": "db", "schema": "shop", "name": "orders"}
        rows = {
            "information_schema.tables": [{**orders, "kind": "BASE TABLE"}],
            "information_schema.columns": [
                {**orders, "column": "amount", "type": "integer"},
                {**orders, "column": "Kind", "type": "text"},
            ],
        }
        return next((held for view, held in rows.items() if view in sql), [])


def _package(warehouse, lines):
    loaded = load_package_texts(
        {
            "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop\n",
            "graph.yml": "entities: [order]\n",
            "models/orders.yml": lines + "measures: {orders: count()}\n",
        }
    )
    assert loaded.package, loaded.findings
    return loaded.package


@pytest.mark.parametrize(
    ("written", "on_postgres"),
    [
        ("table: orders\ndimensions: [amount, Kind]\n", "ok"),
        ("table: orders\ndimensions: [Amount]\n", "fail"),
        ("table: orders\ndimensions: [kind]\n", "fail"),
        ("table: Orders\ndimensions: [amount]\n", "fail"),
    ],
)
def test_a_name_in_other_letters_is_missing_on_postgres(written, on_postgres):
    for warehouse, status in (("postgres", on_postgres), ("duckdb", "ok")):
        package = _package(warehouse, written)
        items = check_package(package, only=["columns_exist"], connection=Catalog()).live.items
        assert [(warehouse, item.status) for item in items] == [(warehouse, status)]


def test_a_call_writes_the_name_in_quotes_on_postgres():
    package = _package("postgres", "table: orders\ndimensions: [Amount]\n")
    sql = query(package, {"metrics": ["orders"], "by": ["Amount"]}, dry_run=True).sql
    assert 'orders_1."Amount"' in sql
