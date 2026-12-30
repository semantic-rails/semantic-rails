"""A small shop package and its rows, shared by the query tests, and the helpers that let a test
module write its own package and tables on DuckDB, PostgreSQL and ClickHouse.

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

Any test module reaches the helpers through fixtures, with no import:

- `table_sql(warehouse, schema, tables)`: the statements that create and fill `tables`, described
  as `{name: ([(column, kind), ...], [row, ...])}`. A kind is `int`, `text`, `date`, `timestamp`,
  `instant` (a timestamp with an offset), `local_instant` (one Snowflake shows in the session's
  zone) or `money`; a kind ending in `?` marks a column that holds blanks (Nullable on ClickHouse).
- `package_writer(folder, warehouse, schema, graph=..., models=..., metrics=..., name=...,
  timezone=...)`: writes a package and loads it.
- `duckdb_built(root, graph=..., models=..., tables=..., metrics=..., name=..., timezone=...)`:
  the package and its tables in a DuckDB file under `root`, as a `Built` (package, connection,
  folder).
- `live_warehouse`: once per module and per live warehouse (PostgreSQL, ClickHouse), a
  `LiveWarehouse` with `name`, `run(sql)`, the `schema` (a database on ClickHouse) made for the
  module and dropped after it, the `connection` the engine is given, and `build(...)`, which
  writes tables and a package into that schema. The server is named by the SR_POSTGRES_* and
  SR_CLICKHOUSE_* variables (`.env.example`); with no host set, the warehouse's tests are skipped.
  No secret is printed or written into a test's name or message.
- `hosted_or_duckdb`: once per module, a `LiveWarehouse` on DuckDB and one on each hosted warehouse
  whose switch is set (`HOSTED`: Snowflake, Databricks, MotherDuck, BigQuery and Athena). They are
  not among `live_warehouse`'s, so only a module that asks for them runs there, which costs money.
  With its switch unset, a hosted warehouse's tests are not collected, since CI allows a skip of no
  other warehouse than `live_warehouse`'s.
- `print_at_the_end(line)`: a line that the run prints after its last test, also when all passed.
- `plain(rows)`: numbers as floats rounded to six places, so each warehouse's number types compare.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import pathlib
import re
import uuid
import warnings
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol
from urllib.parse import quote

import pytest

from semantic_rails import Package, load_package

# a column (name, kind); a table: (its columns, its rows)
Column = tuple[str, str]
Table = tuple[Sequence[Column], Sequence[Sequence[Any]]]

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

# table -> (columns with a neutral type, rows); on ClickHouse every number and text of the shop
# is Nullable, so each is marked as holding blanks
TABLES: dict[str, Table] = {
    "regions": ([("region_id", "int?"), ("name", "text?")], [(1, "North"), (2, "South")]),
    "stores": (
        [("store_id", "int?"), ("manager_id", "int?"), ("founder_id", "int?"), ("city", "text?")],
        [(1, 10, 11, "Oslo"), (2, 11, 12, "Lima")],
    ),
    "customers": (
        [
            ("customer_id", "int?"),
            ("store_id", "int?"),
            ("region_id", "int?"),
            ("country", "text?"),
            ("tier", "text?"),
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
        [("promo_id", "int?"), ("store_id", "int?"), ("code", "text?"), ("channel", "text?")],
        [(100, 1, "A", "web"), (101, 2, "B", "shop")],
    ),
    "orders": (
        [
            ("order_id", "int?"),
            ("customer_id", "int?"),
            ("promo_id", "int?"),
            ("ordered_at", "timestamp"),
            ("status", "text?"),
            ("channel", "text?"),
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
    "sensors": ([("sensor_id", "int?"), ("kind", "text?")], [(1, "temp"), (2, "door")]),
    # customer 10 was silver until February, customer 12 bronze until March; 13 has no level
    "customer_levels": (
        [
            ("customer_id", "int?"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("level", "text?"),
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
            ("return_id", "int?"),
            ("customer_id", "int?"),
            ("requested_at", "timestamp"),
            ("closed_at", "timestamp?"),
            ("reason", "text?"),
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
        "bigint": "BIGINT",
        "code": "VARCHAR(16)",
        "text": "VARCHAR",
        "bool": "BOOLEAN",
        "priority": "VARCHAR",
        "date": "DATE",
        "timestamp": "TIMESTAMP",
        "instant": "TIMESTAMPTZ",
        "local_instant": "TIMESTAMPTZ",
        "money": "DECIMAL(10, 2)",
    },
    "postgres": {
        "int": "INTEGER",
        "bigint": "BIGINT",
        "code": "VARCHAR(16)",
        "text": "TEXT",
        "bool": "BOOLEAN",
        "priority": "TEXT",
        "date": "DATE",
        "timestamp": "TIMESTAMP",
        "instant": "TIMESTAMPTZ",
        "local_instant": "TIMESTAMPTZ",
        "money": "NUMERIC(10, 2)",
    },
    "clickhouse": {
        "int": "Int32",
        "bigint": "Int64",
        "code": "LowCardinality(String)",
        "text": "String",
        "bool": "BOOLEAN",
        "priority": "Enum8('z' = 1, 'a' = 2)",
        "date": "Date",
        "timestamp": "DateTime",
        "instant": "DateTime64(6, 'UTC')",
        "local_instant": "DateTime64(6, 'UTC')",
        "money": "Decimal(10, 2)",
    },
    "snowflake": {
        "int": "INTEGER",
        "text": "VARCHAR",
        "bool": "BOOLEAN",
        "date": "DATE",
        "timestamp": "TIMESTAMP_NTZ",
        "instant": "TIMESTAMP_TZ",
        "local_instant": "TIMESTAMP_LTZ",
        "money": "DECIMAL(10, 2)",
    },
    # TIMESTAMP_NTZ is the plain timestamp. TIMESTAMP is the only type for an instant: it keeps the
    # moment and no offset, and shows it in the session's zone, so it stands for both kinds.
    "databricks": {
        "int": "INT",
        "text": "STRING",
        "bool": "BOOLEAN",
        "date": "DATE",
        "timestamp": "TIMESTAMP_NTZ",
        "instant": "TIMESTAMP",
        "local_instant": "TIMESTAMP",
        "money": "DECIMAL(10, 2)",
    },
    # The names mislead: DATETIME is the plain timestamp. TIMESTAMP is the only type for an instant,
    # and it keeps the moment and no offset, so it stands for both kinds.
    "bigquery": {
        "int": "INT64",
        "text": "STRING",
        "bool": "BOOL",
        "date": "DATE",
        "timestamp": "DATETIME",
        "instant": "TIMESTAMP",
        "local_instant": "TIMESTAMP",
        "money": "NUMERIC(10, 2)",
    },
    # As a statement names them: an Iceberg table keeps a time to the microsecond, and Athena's
    # plain TIMESTAMP is one of milliseconds. An Iceberg table has one type for an instant, which
    # keeps the moment and no offset, so it stands for both kinds.
    "athena": {
        "int": "INTEGER",
        "text": "VARCHAR",
        "bool": "BOOLEAN",
        "date": "DATE",
        "timestamp": "TIMESTAMP(6)",
        "instant": "TIMESTAMP(6) WITH TIME ZONE",
        "local_instant": "TIMESTAMP(6) WITH TIME ZONE",
        "money": "DECIMAL(10, 2)",
    },
}
TYPES["motherduck"] = TYPES["duckdb"]
# Where a text is not stored in a column of another type unless it is cast: BigQuery refuses it for
# a number, Databricks for some types, and Athena for every type.
CASTS = {"databricks", "bigquery", "athena"}


def _literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _stored(warehouse: str, kind: str, value: Any) -> str:
    """A value as an INSERT writes it into a column of `kind`."""
    kind = kind.removesuffix("?")
    if warehouse in CASTS and isinstance(value, str) and kind != "text":
        base = TYPES[warehouse][kind]
        if warehouse == "bigquery":  # whose CAST takes no precision
            base = base.partition("(")[0]
        return f"CAST({_literal(value)} AS {base})"
    return _literal(value)


def _column_type(warehouse: str, table: str, column: str, kind: str, rows: Sequence[Any]) -> str:
    """The warehouse's type of a column; a kind ending in `?` holds blanks (Nullable on
    ClickHouse). A blank in a column not so marked is a fault of the test's description."""
    blanks = kind.endswith("?")
    base = TYPES[warehouse][kind.removesuffix("?")]
    if not blanks and any(value is None for value in rows):
        raise ValueError(f"{table}.{column} holds a blank: write its kind as {kind}?")
    if blanks and warehouse == "clickhouse":
        return f"Nullable({base})"
    return base


def table_statements(warehouse: str, schema: str, tables: Mapping[str, Table]) -> list[str]:
    """The statements that create and fill `tables` in `schema` (a database on ClickHouse); the
    schema itself is created by the caller. A table with no rows is created and left empty. On
    Athena they only fill them (`LiveWarehouse.make_table`)."""
    statements = []
    for table, (columns, rows) in tables.items():
        typed = ", ".join(
            f"{name} {_column_type(warehouse, table, name, kind, [row[i] for row in rows])}"
            for i, (name, kind) in enumerate(columns)
        )
        engine = " ENGINE = MergeTree ORDER BY tuple()" if warehouse == "clickhouse" else ""
        if warehouse != "athena":
            statements.append(f"CREATE TABLE {schema}.{table} ({typed}){engine}")
        if rows:
            kinds = [kind for _, kind in columns]
            stored = [
                ", ".join(_stored(warehouse, kind, v) for kind, v in zip(kinds, row, strict=True))
                for row in rows
            ]
            values = ", ".join(f"({row})" for row in stored)
            statements.append(f"INSERT INTO {schema}.{table} VALUES {values}")
    return statements


def create_statements(warehouse: str, schema: str) -> list[str]:
    """The statements that create and fill the shop's tables in `schema` (a database on
    ClickHouse); the schema itself is created by the caller."""
    return table_statements(warehouse, schema, TABLES)


def write_files(
    folder: pathlib.Path,
    warehouse: str,
    schema: str,
    *,
    graph: str,
    models: Mapping[str, str],
    metrics: str | None = None,
    name: str = "shop",
    timezone: str = "UTC",
) -> Package:
    """Writes a package named `name` for `warehouse` with its tables in `schema`, and loads it:
    `graph.yml`, one `models/<model>.yml` for each of `models` ({model: text}), and
    `metrics/<name>.yml` when `metrics` is given. `timezone` is the package's zone."""
    files = {
        "package.yml": (
            f"package: {name}\nwarehouse: {warehouse}\nschema: {schema}\ntimezone: {timezone}\n"
        ),
        "graph.yml": graph,
        **({f"metrics/{name}.yml": metrics} if metrics is not None else {}),
        **{f"models/{model}.yml": text for model, text in models.items()},
    }
    for relative, text in files.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return load_package(folder)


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
    models = {names.get(name, name): text for name, text in MODELS.items()}
    return write_files(folder, warehouse, schema, graph=graph, models=models, metrics=METRICS)


@dataclass(frozen=True)
class Built:
    """A package written beside its tables, and the connection the engine is given."""

    package: Package
    connection: dict[str, Any]
    folder: pathlib.Path


Shop = Built


def build_duckdb(
    root: pathlib.Path,
    *,
    graph: str,
    models: Mapping[str, str],
    tables: Mapping[str, Table],
    metrics: str | None = None,
    name: str = "shop",
    timezone: str = "UTC",
) -> Built:
    """`tables` in a DuckDB file `root/data.duckdb`, in a schema named `name`, and the package in
    `root/<name>`, in the zone `timezone`."""
    duckdb = pytest.importorskip("duckdb")
    root.mkdir(parents=True, exist_ok=True)
    # a file named like the schema would make the schema's name ambiguous in DuckDB
    database = root / "data.duckdb"
    con = duckdb.connect(str(database))
    try:
        con.execute(f"CREATE SCHEMA {name}")
        for statement in table_statements("duckdb", name, tables):
            con.execute(statement)
    finally:
        con.close()
    folder = root / name
    package = write_files(
        folder,
        "duckdb",
        name,
        graph=graph,
        models=models,
        metrics=metrics,
        name=name,
        timezone=timezone,
    )
    return Built(package, {"path": str(database)}, folder)


@pytest.fixture(scope="session")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Shop:
    """The shop on DuckDB: the package folder and a database file beside it."""
    root = tmp_path_factory.mktemp("shop")
    return build_duckdb(root, graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS)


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


@pytest.fixture(scope="session")
def table_sql() -> Callable[[str, str, Mapping[str, Table]], list[str]]:
    """The statements that create and fill tables: (warehouse, schema, tables)."""
    return table_statements


@pytest.fixture(scope="session")
def hosted_sql_on_duckdb():
    """Render the hosted dialect for a stand-in. DuckDB 1.x needs double quotes around
    identifiers where BigQuery and Databricks use backticks."""
    import duckdb

    from semantic_rails.renderer import render_statement

    def render(read, warehouse):
        sql = render_statement(read, warehouse).sql
        return sql.replace("`", '"') if duckdb.__version__.startswith("1.") else sql

    return render


@pytest.fixture(scope="session")
def package_writer() -> Callable[..., Package]:
    """Writes and loads a package: (folder, warehouse, schema, graph=, models=, metrics=, name=)."""
    return write_files


@pytest.fixture(scope="session")
def duckdb_built() -> Callable[..., Built]:
    """A package and its tables in a DuckDB file: (root, graph=, models=, tables=, metrics=,
    name=); give it a folder under `tmp_path`."""
    return build_duckdb


def plain_numbers(rows: Sequence[Sequence[Any]] | None) -> list[list[Any]] | None:
    """Numbers as floats rounded to six places, so each warehouse's number types compare."""
    if rows is None:
        return None
    number = (int, float, Decimal)
    return [
        [
            round(float(v), 6) if isinstance(v, number) and not isinstance(v, bool) else v
            for v in row
        ]
        for row in rows
    ]


@pytest.fixture(scope="session")
def plain() -> Callable[[Sequence[Sequence[Any]] | None], list[list[Any]] | None]:
    """Numbers as floats rounded to six places, so each warehouse's number types compare."""
    return plain_numbers


# the live warehouses

PREFIX = {"postgres": "SR_POSTGRES_", "clickhouse": "SR_CLICKHOUSE_"}
VERSION = {"postgres": "PostgreSQL 16.", "clickhouse": "24.8."}

Run = Callable[[str], Any]


def _settings(warehouse: str) -> dict[str, str]:
    prefix = PREFIX[warehouse]
    if not os.environ.get(prefix + "HOST"):
        pytest.skip(f"{prefix}HOST is not set")
    keys = ("HOST", "PORT", "DATABASE", "USER", "PASSWORD")
    return {key.lower(): os.environ.get(prefix + key, "") for key in keys}


def _postgres(settings: dict[str, str]) -> tuple[Run, Callable[[], None]]:
    dbapi = pytest.importorskip("adbc_driver_postgresql.dbapi")
    user, password = quote(settings["user"], safe=""), quote(settings["password"], safe="")
    address = f"{settings['host']}:{settings['port'] or 5432}/{quote(settings['database'])}"
    try:
        connection = dbapi.connect(f"postgresql://{user}:{password}@{address}", autocommit=True)
    except Exception:  # the driver's message may carry the address it was given
        connection = None
    if connection is None:
        pytest.fail("could not connect to PostgreSQL with the SR_POSTGRES_ settings", pytrace=False)

    def run(sql: str) -> Any:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall() if cursor.description else None

    return run, connection.close


def _clickhouse(settings: dict[str, str]) -> tuple[Run, Callable[[], None]]:
    clickhouse_connect = pytest.importorskip("clickhouse_connect")
    try:
        client = clickhouse_connect.get_client(
            host=settings["host"],
            port=int(settings["port"] or 8123),
            username=settings["user"] or None,
            password=settings["password"],
            database=settings["database"] or None,
        )
    except Exception:  # the driver's message may carry the settings it was given
        client = None
    if client is None:
        pytest.fail(
            "could not connect to ClickHouse with the SR_CLICKHOUSE_ settings", pytrace=False
        )

    def run(sql: str) -> Any:
        if sql.startswith("SELECT"):
            return client.query(sql).result_rows
        return client.command(sql)

    return run, client.close


@dataclass(frozen=True)
class LiveWarehouse:
    """One warehouse for one test module: `run(sql)` sends a statement (a SELECT gives its
    rows), `schema` is made for the module (a database on ClickHouse), and `connection` is the
    mapping the engine is given; it names the variables that hold the host, the user and the
    password, never their values."""

    name: str
    run: Run
    schema: str
    connection: dict[str, Any]
    folders: pytest.TempPathFactory = field(repr=False)
    # Makes an empty table of a name and columns, where no statement can make every type.
    make_table: Callable[[str, Sequence[Column]], None] | None = field(default=None, repr=False)

    def build(
        self,
        *,
        graph: str,
        models: Mapping[str, str],
        tables: Mapping[str, Table],
        metrics: str | None = None,
        name: str = "shop",
        timezone: str = "UTC",
    ) -> Package:
        """Creates and fills `tables` in the module's schema, and writes and loads the package
        (named `name`, in the zone `timezone`) that reads them."""
        if self.make_table:
            for table, (columns, _) in tables.items():
                self.make_table(table, columns)
        for statement in table_statements(self.name, self.schema, tables):
            self.run(statement)
        folder = self.folders.mktemp(self.name) / name
        return write_files(
            folder,
            self.name,
            self.schema,
            graph=graph,
            models=models,
            metrics=metrics,
            name=name,
            timezone=timezone,
        )


def _engine_connection(warehouse: str, settings: dict[str, str], schema: str) -> dict[str, Any]:
    prefix = PREFIX[warehouse]
    connection: dict[str, Any] = {
        "host_env": prefix + "HOST",
        "user_env": prefix + "USER",
        "password_env": prefix + "PASSWORD",
        "database": settings["database"] if warehouse == "postgres" else schema,
    }
    if settings["port"]:
        connection["port"] = int(settings["port"])
    return connection


@pytest.fixture(scope="module", params=list(PREFIX))
def live_warehouse(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveWarehouse]:
    """One live warehouse for the module, with a schema (a database on ClickHouse) made under a
    unique name and dropped after the module, also when a test fails."""
    yield from _live_warehouse(request.param, tmp_path_factory)


@pytest.fixture(scope="module", params=["duckdb", *PREFIX])
def verifier_warehouse(request, tmp_path_factory):
    if request.param != "duckdb":
        yield from _live_warehouse(request.param, tmp_path_factory)
    else:
        yield _duckdb_warehouse(tmp_path_factory)


def _duckdb_warehouse(tmp_path_factory: pytest.TempPathFactory) -> LiveWarehouse:
    import duckdb

    path = str(tmp_path_factory.mktemp("verifier") / "data.duckdb")

    def run(statement):
        with duckdb.connect(path) as db:
            return db.execute(statement).fetchall()

    run("CREATE SCHEMA shop")
    return LiveWarehouse("duckdb", run, "shop", {"path": path}, tmp_path_factory)


def _live_warehouse(
    warehouse: str, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveWarehouse]:
    settings = _settings(warehouse)
    run, close = (_postgres if warehouse == "postgres" else _clickhouse)(settings)
    name = f"sr_query_{uuid.uuid4().hex[:12]}"
    kind = "SCHEMA" if warehouse == "postgres" else "DATABASE"
    try:
        version = str(run("SELECT version()")[0][0])
        if not version.startswith(VERSION[warehouse]):
            print(
                f"note: {warehouse} is {version}; these tests were written on {VERSION[warehouse]}x"
            )
        run(f"CREATE {kind} {name}")
        try:
            connection = _engine_connection(warehouse, settings, name)
            yield LiveWarehouse(warehouse, run, name, connection, tmp_path_factory)
        finally:
            run(f"DROP {kind} IF EXISTS {name}" + (" CASCADE" if warehouse == "postgres" else ""))
    finally:
        close()


# the hosted warehouses: an account each, so only a module that asks for them runs there

# What one statement may run for where the warehouse can stop it, and what the comment, label or
# query tag of a run says.
HOSTED_TIMEOUT_S = 60
HOSTED_TAG = "semantic-rails live test"
SAFE_TO_DROP = f"{HOSTED_TAG}, safe to drop"


def _need(warehouse: str, *names: str) -> None:
    """A missing variable is a failure that names it and never a skip, so a run meant for a
    warehouse cannot pass without it."""
    if missing := [name for name in names if not os.environ.get(name)]:
        pytest.fail(f"the {warehouse} tests need {', '.join(missing)}", pytrace=False)


def _connected(warehouse: str, connect: Callable[[], Any]) -> Any:
    """What `connect` returns. A refusal is told by the type of its error alone, since the driver's
    message may carry the settings it was given. A secret is read from its variable only in
    `connect`: pytest prints the arguments of a function that fails."""
    try:
        return connect()
    except Exception as fault:
        told = getattr(fault, "response", None)  # AWS's reply, whose code names no setting
        code = told["Error"]["Code"] if isinstance(told, dict) else getattr(fault, "errno", None)
        failed = f"{type(fault).__name__} {code or ''}".strip()
    # Outside the `except`, or pytest would print the driver's error as what led to this one. No
    # context manager can do this: its own failure always keeps the error it was given.
    settings = f"the SR_{warehouse.upper()}_ settings"
    pytest.fail(f"could not connect to {warehouse} with {settings} ({failed})", pytrace=False)


@contextlib.contextmanager
def _new_schema(run: Run, create: str, drop: str) -> Iterator[None]:
    """The run's own schema (a dataset on BigQuery), dropped at the end also when a test or its
    own making fails."""
    try:
        run(create)
        yield
    finally:
        run(drop)


def _new_name(prefix: str = "sr_query_") -> str:
    """A name no other run has, for a schema that every statement names, so no other is touched."""
    return prefix + uuid.uuid4().hex[:12]


def _told(host: str, path: str, token: str) -> tuple[int | str, dict[str, Any]]:
    """The status and the JSON of a GET with the token that the variable `token` holds, or the type
    of the error. `http.client` follows no redirect, so the token goes to this host alone."""
    connection = http.client.HTTPSConnection(host, timeout=30)
    try:
        header = {"Authorization": f"Bearer {os.environ[token]}"}
        connection.request("GET", path, headers=header)
        reply = connection.getresponse()
        return reply.status, json.loads(reply.read()) if reply.status == 200 else {}
    except Exception as fault:  # its message may carry the header
        return type(fault).__name__, {}
    finally:
        connection.close()


# The ways to log in to Snowflake, of which exactly one is set: a programmatic access token or a
# private key.
SNOWFLAKE_TOKEN = "SR_SNOWFLAKE_TOKEN"
SNOWFLAKE_KEY_FILE = "SR_SNOWFLAKE_PRIVATE_KEY_FILE"
SNOWFLAKE_LOGINS = (SNOWFLAKE_TOKEN, SNOWFLAKE_KEY_FILE)
SNOWFLAKE_PASSPHRASE = "SR_SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"


def _snowflake_settings() -> dict[str, str]:
    """The SR_SNOWFLAKE_ variables, by their names in lower case, and as `login` the name of the
    one that holds the login. The token and the passphrase are never kept here."""
    prefix = "SR_SNOWFLAKE_"
    keys = ("ACCOUNT", "USER", "ROLE", "WAREHOUSE", "DATABASE")
    _need("Snowflake", *(prefix + key for key in keys))
    given = [name for name in SNOWFLAKE_LOGINS if os.environ.get(name)]
    if len(given) != 1:
        pytest.fail(
            f"set exactly one of {' and '.join(SNOWFLAKE_LOGINS)}: "
            f"{'both are' if given else 'neither is'} set",
            pytrace=False,
        )
    return {**{key.lower(): os.environ[prefix + key] for key in keys}, "login": given[0]}


def _snowflake_login(settings: dict[str, str]) -> dict[str, str]:
    """The login as keys of the engine's `connection:` map, which names the variable of a secret
    and never holds its value."""
    if settings["login"] == SNOWFLAKE_TOKEN:
        return {"token_env": SNOWFLAKE_TOKEN, "authenticator": "PROGRAMMATIC_ACCESS_TOKEN"}
    login = {"private_key_file": os.environ[SNOWFLAKE_KEY_FILE]}
    if os.environ.get(SNOWFLAKE_PASSPHRASE):
        login["private_key_passphrase_env"] = SNOWFLAKE_PASSPHRASE
    return login


def _secrets_read(login: dict[str, str]) -> dict[str, str]:
    """The same login as arguments of the connector, each secret read from its variable."""
    arguments = {"token_env": "token", "private_key_passphrase_env": "private_key_file_pwd"}
    return {
        arguments.get(key, key): os.environ[value] if key in arguments else value
        for key, value in login.items()
    }


@contextlib.contextmanager
def _snowflake_warehouse(folders: pytest.TempPathFactory) -> Iterator[LiveWarehouse]:
    """A new transient schema, through a warehouse of the smallest size, X-Small."""
    settings = _snowflake_settings()
    import snowflake.connector

    name = _new_name()
    tag = f"{HOSTED_TAG} {name}"
    options: dict[str, Any] = {
        key: settings[key] for key in ("account", "user", "role", "warehouse", "database")
    }
    options["session_parameters"] = {
        "QUERY_TAG": tag,
        "STATEMENT_TIMEOUT_IN_SECONDS": HOSTED_TIMEOUT_S,
        "STATEMENT_QUEUED_TIMEOUT_IN_SECONDS": HOSTED_TIMEOUT_S,
    }
    connection = _connected(
        "Snowflake",
        lambda: snowflake.connector.connect(
            **options, **_secrets_read(_snowflake_login(settings)), login_timeout=30
        ),
    )

    def run(sql: str) -> Any:
        with connection.cursor() as cursor:
            return cursor.execute(sql).fetchall()

    with contextlib.closing(connection):
        # SHOW needs no running warehouse. Its first columns are name, state, type and size.
        warehouse = settings["warehouse"]
        listed = run(f"SHOW WAREHOUSES LIKE {_literal(warehouse)}")
        sizes = [row[3] for row in listed if row[0].upper() == warehouse.upper()]
        if sizes != ["X-Small"]:
            pytest.fail(
                f"SR_SNOWFLAKE_WAREHOUSE must name one X-Small warehouse the role may use, "
                f"and its size is {sizes or 'not listed'}",
                pytrace=False,
            )
        create = (
            f"CREATE TRANSIENT SCHEMA {name} DATA_RETENTION_TIME_IN_DAYS = 0 "
            f"COMMENT = {_literal(SAFE_TO_DROP)}"
        )
        engines = {
            "account_env": "SR_SNOWFLAKE_ACCOUNT",
            "user_env": "SR_SNOWFLAKE_USER",
            "query_tag": tag,
            **{key: settings[key] for key in ("role", "warehouse", "database")},
            **_snowflake_login(settings),
        }
        with _new_schema(run, create, f"DROP SCHEMA IF EXISTS {name} CASCADE"):
            yield LiveWarehouse("snowflake", run, name, engines, folders)


DATABRICKS_TOKEN = "SR_DATABRICKS_TOKEN"


def _check_databricks_size() -> None:
    """Fails unless the HTTP path is that of a SQL warehouse of the smallest size, 2X-Small. The
    REST API is asked before anything connects, since a connection starts a stopped warehouse."""
    path = os.environ["SR_DATABRICKS_HTTP_PATH"].strip("/")
    warehouse = re.fullmatch(r"sql/1\.0/warehouses/([0-9a-f]+)", path)
    if warehouse is None:
        pytest.fail(
            "SR_DATABRICKS_HTTP_PATH must be that of a SQL warehouse: /sql/1.0/warehouses/<id>",
            pytrace=False,
        )
    host = re.sub(r"^https?://", "", os.environ["SR_DATABRICKS_HOST"]).strip("/")
    status, told = _told(host, f"/api/2.0/sql/warehouses/{warehouse[1]}", DATABRICKS_TOKEN)
    if (size := told.get("cluster_size")) != "2X-Small":
        pytest.fail(
            f"SR_DATABRICKS_HTTP_PATH must be that of a 2X-Small SQL warehouse, and its size is "
            f"{size or f'not told ({status})'}",
            pytrace=False,
        )


@contextlib.contextmanager
def _databricks_warehouse(folders: pytest.TempPathFactory) -> Iterator[LiveWarehouse]:
    """A new schema in the catalog SR_DATABRICKS_CATALOG, through a 2X-Small SQL warehouse."""
    host, path, catalog = (f"SR_DATABRICKS_{key}" for key in ("HOST", "HTTP_PATH", "CATALOG"))
    _need("Databricks", host, path, DATABRICKS_TOKEN, catalog)
    _check_databricks_size()
    from databricks import sql

    connection = _connected(
        "Databricks",
        lambda: sql.connect(
            server_hostname=os.environ[host],
            http_path=os.environ[path],
            access_token=os.environ[DATABRICKS_TOKEN],
            catalog=os.environ[catalog],
            use_cloud_fetch=False,
        ),
    )

    def run(statement: str) -> Any:
        with connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.fetchall() if cursor.description else None

    name = _new_name()
    options = {
        "host_env": host,
        "http_path_env": path,
        "token_env": DATABRICKS_TOKEN,
        "catalog": os.environ[catalog],
    }
    with contextlib.closing(connection):
        run(f"SET STATEMENT_TIMEOUT = {HOSTED_TIMEOUT_S}")
        create = f"CREATE SCHEMA {name} COMMENT {_literal(SAFE_TO_DROP)}"
        with _new_schema(run, create, f"DROP SCHEMA IF EXISTS {name} CASCADE"):
            yield LiveWarehouse("databricks", run, name, options, folders)


MOTHERDUCK_TOKEN = "SR_MOTHERDUCK_TOKEN"


def _check_motherduck_size(run: Run) -> None:
    """Fails where MotherDuck tells that the user's read/write Duckling is not of the smallest size,
    Pulse. Whether a token may read its own user's size depends on the user's role, so a refusal
    is a warning."""
    ((user,),) = run("SELECT md_user()")
    path = f"/v1/users/{quote(str(user), safe='')}/instances"
    status, told = _told("api.motherduck.com", path, MOTHERDUCK_TOKEN)
    size = (told.get("read_write") or {}).get("instance_size")
    if size is None:
        warnings.warn(f"MotherDuck did not tell the Duckling's size ({status})", stacklevel=2)
    elif size != "pulse":
        pytest.fail(
            f"the user of SR_MOTHERDUCK_TOKEN must have a read/write Duckling of size Pulse, and "
            f"it is {size}",
            pytrace=False,
        )


@contextlib.contextmanager
def _motherduck_warehouse(folders: pytest.TempPathFactory) -> Iterator[LiveWarehouse]:
    """A new schema in the database SR_MOTHERDUCK_DATABASE. A schema takes no comment there, so its
    name says that it is safe to drop. MotherDuck has no time limit for a statement."""
    _need("MotherDuck", MOTHERDUCK_TOKEN, "SR_MOTHERDUCK_DATABASE")
    import duckdb

    database = os.environ["SR_MOTHERDUCK_DATABASE"]
    # as the engine opens it: DuckDB refuses a second connection with other options
    connection = _connected(
        "MotherDuck",
        lambda: duckdb.connect("md:", config={"motherduck_token": os.environ[MOTHERDUCK_TOKEN]}),
    )

    def run(statement: str) -> Any:
        return connection.execute(statement).fetchall()

    name = _new_name("sr_query_safe_to_drop_")
    options = {"token_env": MOTHERDUCK_TOKEN, "database": database}
    with contextlib.closing(connection):
        # the engine would make a missing database, so look first
        _connected("MotherDuck", lambda: run(f'USE "{database}"'))
        _check_motherduck_size(run)
        with _new_schema(run, f"CREATE SCHEMA {name}", f"DROP SCHEMA IF EXISTS {name} CASCADE"):
            yield LiveWarehouse("motherduck", run, name, options, folders)


# What BigQuery may bill for one statement. It bills at least 10 MiB for each table that a statement
# reads, and a statement here reads one or two, some of them more than once.
BIGQUERY_BYTES = 100 * 1024**2


@contextlib.contextmanager
def _bigquery_warehouse(folders: pytest.TempPathFactory) -> Iterator[LiveWarehouse]:
    """A new dataset, whose tables expire after a day should it not be dropped. While it is open,
    every client, the engine's too, has a limit on the bytes that a statement may be billed for."""
    project, location, login = (
        f"SR_BIGQUERY_{key}" for key in ("PROJECT", "LOCATION", "CREDENTIALS_FILE")
    )
    _need("BigQuery", project, location, login)
    from google.cloud import bigquery
    from google.oauth2 import service_account

    client_of = bigquery.Client

    def limited(**options: Any) -> Any:
        limit = bigquery.QueryJobConfig(maximum_bytes_billed=BIGQUERY_BYTES)
        return client_of(**{"default_query_job_config": limit, **options})

    key = service_account.Credentials.from_service_account_file
    client = _connected(
        "BigQuery",
        lambda: limited(
            project=os.environ[project],
            location=os.environ[location],
            credentials=key(os.environ[login]),
        ),
    )

    def run(statement: str) -> Any:
        timeout = bigquery.QueryJobConfig(job_timeout_ms=HOSTED_TIMEOUT_S * 1000)
        job = client.query(statement, job_config=timeout)
        return [tuple(row.values()) for row in job.result()]

    name = _new_name()
    options = {
        "project_env": project,
        "location": os.environ[location],
        "credentials_file_env": login,
    }
    create = (
        f"CREATE SCHEMA {name} OPTIONS (default_table_expiration_days = 1, "
        f"description = {_literal(SAFE_TO_DROP)}, labels = [('semantic-rails', 'safe-to-drop')])"
    )
    with contextlib.closing(client), pytest.MonkeyPatch.context() as patch:
        _connected("BigQuery", lambda: run("SELECT 1"))  # a client logs in with its first statement
        patch.setattr(bigquery, "Client", limited)
        with _new_schema(run, create, f"DROP SCHEMA IF EXISTS {name} CASCADE"):
            yield LiveWarehouse("bigquery", run, name, options, folders)


ATHENA_WORKGROUP = "SR_ATHENA_WORKGROUP"
# The types of an Iceberg table's own schema (iceberg.apache.org/spec/#schemas-and-data-types).
ICEBERG = {
    "int": "int",
    "text": "string",
    "bool": "boolean",
    "date": "date",
    "timestamp": "timestamp",
    "instant": "timestamptz",
    "local_instant": "timestamptz",
    "money": "decimal(10,2)",
}


def _check_athena_workgroup(client: Callable[[str], Any], folder: str) -> None:
    """Fails unless the workgroup, whatever a client asks for, limits the data that a query may
    scan and writes to the staging folder. Such a workgroup ignores a client's own folder, so where
    the two differ, the results would go where no one looks for them."""
    name = os.environ[ATHENA_WORKGROUP]
    told = _connected("Athena", lambda: client("athena").get_work_group(WorkGroup=name))
    settings = told["WorkGroup"]["Configuration"]
    results = settings.get("ResultConfiguration", {}).get("OutputLocation", "")
    engine = settings.get("EngineVersion", {}).get("EffectiveEngineVersion", "")
    needs = {
        "override the settings of a client": settings.get("EnforceWorkGroupConfiguration"),
        "limit the data that one query scans": settings.get("BytesScannedCutoffPerQuery"),
        "write its results to SR_ATHENA_S3_STAGING_DIR": results.rstrip("/") + "/" == folder,
        "run Athena engine version 3": engine.endswith("version 3"),
    }
    if missing := [need for need, met in needs.items() if not met]:
        pytest.fail(f"the workgroup must {' and '.join(missing)}", pytrace=False)


@contextlib.contextmanager
def _new_folder(client: Any, address: str) -> Iterator[None]:
    """An S3 folder of the run's own, emptied at the end also when a test or a DROP fails."""
    bucket, _, prefix = address.removeprefix("s3://").partition("/")
    try:
        yield
    finally:
        pages = client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
        for page in pages:  # of at most 1,000 files, as many as one request deletes
            if files := [{"Key": file["Key"]} for file in page.get("Contents", ())]:
                done = client.delete_objects(
                    Bucket=bucket, Delete={"Objects": files, "Quiet": True}
                )
                if left := done.get("Errors"):
                    codes = sorted({fault["Code"] for fault in left})
                    pytest.fail(f"{len(left)} files are left in S3 ({', '.join(codes)})")


@contextlib.contextmanager
def _athena_warehouse(folders: pytest.TempPathFactory) -> Iterator[LiveWarehouse]:
    """A new Glue database of Iceberg tables, whose files are in a new folder of the staging folder.
    A DROP takes an Iceberg table's files with it, and a Hive table's it leaves. Athena's own
    CREATE TABLE has no type for an instant, so Glue's API makes the tables, and Athena fills them
    (docs.aws.amazon.com/athena/latest/ug/querying-iceberg-supported-data-types.html)."""
    staging, region = "SR_ATHENA_S3_STAGING_DIR", "SR_ATHENA_REGION"
    _need("Athena", ATHENA_WORKGROUP, staging, region)
    import boto3
    import pyathena

    def client(service: str) -> Any:
        return boto3.client(service, region_name=os.environ[region])

    folder = os.environ[staging].rstrip("/") + "/"
    _check_athena_workgroup(client, folder)
    glue, s3 = client("glue"), client("s3")
    connection = pyathena.connect(
        work_group=os.environ[ATHENA_WORKGROUP],
        s3_staging_dir=folder,
        region_name=os.environ[region],
    )

    def run(statement: str) -> Any:
        with connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.fetchall() if cursor.description else None

    name = _new_name()

    def make_table(table: str, columns: Sequence[Column]) -> None:
        fields = [
            {"Id": i, "Name": column, "Type": ICEBERG[kind.removesuffix("?")], "Required": False}
            for i, (column, kind) in enumerate(columns, 1)
        ]
        made = {
            "Location": f"{folder}{name}/{table}",
            "Schema": {"Type": "struct", "Fields": fields},
        }
        iceberg = {"MetadataOperation": "CREATE", "Version": "2", "CreateIcebergTableInput": made}
        glue.create_table(
            DatabaseName=name, Name=table, OpenTableFormatInput={"IcebergInput": iceberg}
        )

    options = {
        "region_env": region,
        "s3_staging_dir_env": staging,
        "workgroup": os.environ[ATHENA_WORKGROUP],
        "database": name,
    }
    create = f"CREATE SCHEMA {name} COMMENT {_literal(SAFE_TO_DROP)}"
    drop = f"DROP SCHEMA IF EXISTS {name} CASCADE"
    with (
        contextlib.closing(connection),
        _new_folder(s3, f"{folder}{name}/"),
        _new_schema(run, create, drop),
    ):
        yield LiveWarehouse("athena", run, name, options, folders, make_table)


Opened = contextlib.AbstractContextManager[LiveWarehouse]
# Each hosted warehouse: the variable that alone turns its tests on, when they are collected, and
# what opens it.
HOSTED: dict[str, tuple[str, Callable[[pytest.TempPathFactory], Opened]]] = {
    "snowflake": ("SR_SNOWFLAKE_ACCOUNT", _snowflake_warehouse),
    "databricks": ("SR_DATABRICKS_HOST", _databricks_warehouse),
    "motherduck": (MOTHERDUCK_TOKEN, _motherduck_warehouse),
    "bigquery": ("SR_BIGQUERY_PROJECT", _bigquery_warehouse),
    "athena": (ATHENA_WORKGROUP, _athena_warehouse),
}
TURNED_ON = [name for name, (switch, _) in HOSTED.items() if os.environ.get(switch)]


@pytest.fixture(scope="module", params=["duckdb", *TURNED_ON])
def hosted_or_duckdb(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveWarehouse]:
    """DuckDB, which holds the module's expected answers to its data on every run, and each hosted
    warehouse whose switch is set."""
    if request.param == "duckdb":
        yield _duckdb_warehouse(tmp_path_factory)
        return
    with HOSTED[request.param][1](tmp_path_factory) as warehouse:
        yield warehouse


_AT_THE_END = pytest.StashKey[list[str]]()


@pytest.fixture(scope="session")
def print_at_the_end(request) -> Callable[[str], None]:
    return request.config.stash.setdefault(_AT_THE_END, []).append


def pytest_terminal_summary(terminalreporter, config: pytest.Config) -> None:
    for line in config.stash.get(_AT_THE_END, []):
        terminalreporter.write_line(line)


@pytest.fixture(scope="session")
def open_hosted(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Opened]:
    """What `hosted_or_duckdb` opens, by the warehouse's name, for the tests that open it on a
    stand-in driver."""
    return lambda name: HOSTED[name][1](tmp_path_factory)
