"""A small shop package and its rows, shared by the query tests.

The package, `shop`:

- `orders` (the fact): each order has a customer and, sometimes, a promo (a blank `promo_id`);
  measures `orders` (a row count) and `revenue`; dimensions `status` and `channel`; one clock.
- `customers`: the members of `customer`; each customer has a store and a region (customer 13 has
  no region, a broken chain; its `tier` is blank too; customer 14 has no order).
- `regions`: the members of `region`; `orders -> customer -> region` is a to-one chain of two hops.
- `promos`: the members of `promo`; `channel` is a dimension of both `orders` and `promos`.
- `stores`: the members of `store`, with two roles to `customer`: `manager` and `founder`. Orders
  reach a store two governed ways (through the customer and through the promo) and the package
  names no default way.
- `sensors`: the members of `sensor`, linked to nothing.
- `customer_levels`: a dated side table of `customer` (`valid:`), its attribute `level`. A
  customer's level changed over time, so an order read at its own `ordered_at` and the same order
  read as of now give different levels.
- `returns`: rows with two clocks (`requested_at`, `closed_at`) and a `customer`; measure
  `returns`, which pins neither clock.
- `graph.yml` disallows the name `cust_no` for `customer`.
- metrics: `revenue_per_order` (a ratio) and `avg_customer_revenue` (a statistic).

Every model but the dated side table has its own row count, so each listing can be held to a
grouped count of the same rows. The same package is written for PostgreSQL and ClickHouse with a
schema passed in.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import pytest

from semantic_rails import Package, load_package

GRAPH = """\
entities:
  customer: {disallowed_names: [cust_no]}
  region: {}
  store: {}
  promo: {}
  sensor: {}
links:
  customer -> region: customers
  customer -> store: customers
  promo -> store: promos
"""

MODELS = {
    "orders": """\
table: orders
keys:
  customer_id: foreign customer
  promo_id: foreign promo
clocks: [ordered_at]
dimensions: [status, channel]
measures:
  orders: count()
  revenue: sum(amount) as usd
""",
    "customers": """\
table: customers
keys:
  customer_id: primary customer
  store_id: foreign store
  region_id: foreign region
dimensions: [country, tier]
measures:
  customers: count()
""",
    "regions": """\
table: regions
keys:
  region_id: primary region
dimensions: [name]
measures:
  regions: count()
""",
    "promos": """\
table: promos
keys:
  promo_id: primary promo
  store_id: foreign store
dimensions: [code, channel]
measures:
  promos: count()
""",
    "stores": """\
table: stores
keys:
  store_id: primary store
  manager_id: foreign customer as manager
  founder_id: foreign customer as founder
dimensions: [city]
measures:
  stores: count()
""",
    "sensors": """\
table: sensors
keys:
  sensor_id: primary sensor
dimensions: [kind]
measures:
  sensors: count()
""",
    "customer_levels": """\
table: customer_levels
keys:
  customer_id: unique customer
valid: [valid_from, valid_to]
dimensions: [level]
""",
    "returns": """\
table: returns
keys:
  customer_id: foreign customer
clocks: [requested_at, closed_at]
dimensions: [reason]
measures:
  returns: count()
""",
}

METRICS = """\
revenue_per_order: revenue / orders
avg_customer_revenue: avg(revenue per customer)
"""

# table -> (columns with a neutral type, rows)
TABLES: dict[str, tuple[list[tuple[str, str]], list[tuple[Any, ...]]]] = {
    "regions": ([("region_id", "int"), ("name", "text")], [(1, "North"), (2, "South")]),
    "stores": (
        [("store_id", "int"), ("manager_id", "int"), ("founder_id", "int"), ("city", "text")],
        [(1, 10, 11, "Oslo"), (2, 11, 12, "Lima")],
    ),
    "customers": (
        [
            ("customer_id", "int"),
            ("store_id", "int"),
            ("region_id", "int"),
            ("country", "text"),
            ("tier", "text"),
        ],
        [
            (10, 1, 1, "NO", "gold"),
            (11, 2, 2, "PE", "basic"),
            (12, 2, 1, "PE", "gold"),
            (13, 1, None, "NO", None),
            (14, 1, 1, "NO", "basic"),
        ],
    ),
    "promos": (
        [("promo_id", "int"), ("store_id", "int"), ("code", "text"), ("channel", "text")],
        [(100, 1, "A", "web"), (101, 2, "B", "shop")],
    ),
    "orders": (
        [
            ("order_id", "int"),
            ("customer_id", "int"),
            ("promo_id", "int"),
            ("ordered_at", "timestamp"),
            ("status", "text"),
            ("channel", "text"),
            ("amount", "money"),
        ],
        [
            (1, 10, 100, "2026-01-05 10:00:00", "paid", "web", "10.00"),
            (2, 11, 101, "2026-01-06 10:00:00", "paid", "shop", "20.00"),
            (3, 12, 100, "2026-02-01 10:00:00", "void", "web", "5.50"),
            (4, 10, None, "2026-02-02 10:00:00", "paid", "web", "7.25"),
            (5, 13, None, "2026-02-03 10:00:00", "paid", "shop", "3.00"),
        ],
    ),
    "sensors": ([("sensor_id", "int"), ("kind", "text")], [(1, "temp"), (2, "door")]),
    # customer 10 was silver until February, customer 12 bronze until March; 13 has no level
    "customer_levels": (
        [
            ("customer_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp_or_blank"),
            ("level", "text"),
        ],
        [
            (10, "2025-01-01 00:00:00", "2026-02-01 00:00:00", "silver"),
            (10, "2026-02-01 00:00:00", None, "gold"),
            (11, "2025-01-01 00:00:00", None, "silver"),
            (12, "2025-01-01 00:00:00", "2026-03-01 00:00:00", "bronze"),
            (12, "2026-03-01 00:00:00", None, "silver"),
            (14, "2025-01-01 00:00:00", None, "bronze"),
        ],
    ),
    "returns": (
        [
            ("return_id", "int"),
            ("customer_id", "int"),
            ("requested_at", "timestamp"),
            ("closed_at", "timestamp_or_blank"),
            ("reason", "text"),
        ],
        [
            (1, 10, "2026-01-10 10:00:00", "2026-02-10 10:00:00", "damaged"),
            (2, 12, "2026-02-05 10:00:00", None, "late"),
        ],
    ),
}

TYPES = {
    "duckdb": {
        "int": "INTEGER",
        "text": "VARCHAR",
        "timestamp": "TIMESTAMP",
        "timestamp_or_blank": "TIMESTAMP",
        "money": "DECIMAL(10, 2)",
    },
    "postgres": {
        "int": "INTEGER",
        "text": "TEXT",
        "timestamp": "TIMESTAMP",
        "timestamp_or_blank": "TIMESTAMP",
        "money": "NUMERIC(10, 2)",
    },
    "clickhouse": {
        "int": "Nullable(Int32)",
        "text": "Nullable(String)",
        "timestamp": "DateTime",
        "timestamp_or_blank": "Nullable(DateTime)",
        "money": "Decimal(10, 2)",
    },
}


def _literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def create_statements(warehouse: str, schema: str) -> list[str]:
    """The statements that create and fill the shop's tables in `schema` (a database on
    ClickHouse); the schema itself is created by the caller."""
    statements = []
    for table, (columns, rows) in TABLES.items():
        typed = ", ".join(f"{name} {TYPES[warehouse][kind]}" for name, kind in columns)
        engine = " ENGINE = MergeTree ORDER BY tuple()" if warehouse == "clickhouse" else ""
        statements.append(f"CREATE TABLE {schema}.{table} ({typed}){engine}")
        values = ", ".join("(" + ", ".join(_literal(v) for v in row) + ")" for row in rows)
        statements.append(f"INSERT INTO {schema}.{table} VALUES {values}")
    return statements


def write_package(
    folder: pathlib.Path,
    warehouse: str,
    schema: str,
    renamed: Mapping[str, str] | None = None,
) -> Package:
    """Writes the shop package for `warehouse` with its tables in `schema`, and loads it.
    `renamed` gives models another name (`{"promos": "bonuses"}`); a link held by a renamed model
    names it by its new name, and its table keeps its name."""
    names = dict(renamed or {})
    graph = GRAPH
    for old, new in names.items():
        graph = graph.replace(f": {old}\n", f": {new}\n")
    files = {
        "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: {schema}\ntimezone: UTC\n",
        "graph.yml": graph,
        "metrics/shop.yml": METRICS,
        **{f"models/{names.get(name, name)}.yml": text for name, text in MODELS.items()},
    }
    for relative, text in files.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return load_package(folder)


@dataclass(frozen=True)
class Shop:
    package: Package
    connection: dict[str, Any]
    folder: pathlib.Path


@pytest.fixture(scope="session")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Shop:
    """The shop on DuckDB: the package folder and a database file beside it."""
    duckdb = pytest.importorskip("duckdb")
    root = tmp_path_factory.mktemp("shop")
    # a file named like the schema would make the schema's name ambiguous in DuckDB
    database = root / "data.duckdb"
    con = duckdb.connect(str(database))
    try:
        con.execute("CREATE SCHEMA shop")
        for statement in create_statements("duckdb", "shop"):
            con.execute(statement)
    finally:
        con.close()
    package = write_package(root / "shop", "duckdb", "shop")
    return Shop(package, {"path": str(database)}, root / "shop")


class ShopFor(Protocol):
    """The call of `write_package`: (folder, warehouse, schema), and `renamed`."""

    def __call__(
        self,
        folder: pathlib.Path,
        warehouse: str,
        schema: str,
        renamed: Mapping[str, str] | None = None,
    ) -> Package: ...


@pytest.fixture(scope="session")
def shop_for() -> ShopFor:
    """Writes and loads the shop package for another warehouse: (folder, warehouse, schema), and
    `renamed` to give models another name."""
    return write_package


@pytest.fixture(scope="session")
def shop_tables() -> Callable[[str, str], list[str]]:
    """The statements that create and fill the shop's tables: (warehouse, schema)."""
    return create_statements
