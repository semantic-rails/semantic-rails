"""Listings and a chained ratio on PostgreSQL and ClickHouse give the rows DuckDB gives, and a
listing that reads a dated table reads it at the moment DuckDB does.

The shop's tables are written into a schema (PostgreSQL) or a database (ClickHouse) made for this
module under a unique name and dropped after it, also when a test fails. The server is named by
the SR_POSTGRES_* and SR_CLICKHOUSE_* variables (`.env.example`); with no host set, the
warehouse's tests are skipped. The engine reads the host, the user and the password from the same
variables; no secret is printed or written into a test's name or message.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import pytest

from semantic_rails import query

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


@pytest.fixture(scope="module", params=list(PREFIX))
def live(request, tmp_path_factory, shop_for, shop_tables) -> Iterator[tuple[Any, dict[str, Any]]]:
    """The shop package on one live warehouse, and the connection the engine is given."""
    warehouse: str = request.param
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
            for statement in shop_tables(warehouse, name):
                run(statement)
            package = shop_for(tmp_path_factory.mktemp(warehouse) / "shop", warehouse, name)
            prefix = PREFIX[warehouse]
            connection: dict[str, Any] = {
                "host_env": prefix + "HOST",
                "user_env": prefix + "USER",
                "password_env": prefix + "PASSWORD",
                "database": settings["database"] if warehouse == "postgres" else name,
            }
            if settings["port"]:
                connection["port"] = int(settings["port"])
            yield package, connection
        finally:
            run(f"DROP {kind} IF EXISTS {name}" + (" CASCADE" if warehouse == "postgres" else ""))
    finally:
        close()


CALLS = {
    "grouped_count": {"metrics": ["customers"], "by": ["customer.tier"]},
    "one_model_blank_last": {"by": ["customer.tier"]},
    "two_models": {"by": ["customer.tier", "region.name"]},
    "two_hops": {"by": ["status", "region.name"]},
    "bare_entity": {"by": ["customer"]},
    "where": {"by": ["customer.tier"], "where": ["region.name = 'South'"]},
    "order_desc": {"by": ["customer.tier"], "order": ["customer.tier desc"]},
    "limit_offset": {"by": ["customer"], "order": ["customer desc"], "limit": 2, "offset": 1},
    "dated_at_the_row_clock": {"by": ["customer.level", "status"]},
    "dated_count": {"metrics": ["orders"], "by": ["customer.level", "status"]},
    "where_on_a_dated_attribute": {"by": ["status"], "where": ["customer.level = 'bronze'"]},
    "dated_as_of_now": {"by": ["customer.level"]},
    "two_clocks_nothing_dated": {"by": ["customer.tier", "reason"]},
    "dated_anchor_looks_up_another_member": {"by": ["level", "customer.store.manager.level"]},
    "chained_ratio": {
        "metrics": [
            "orders",
            {"paid": "orders where status = 'paid'"},
            {"paid_share": "100 * paid / orders"},
        ],
        "by": ["customer.tier"],
    },
}


def _plain(rows: list[list[Any]] | None) -> list[list[Any]] | None:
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


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_a_live_warehouse_answers_as_duckdb_does(live, shop, call):
    package, connection = live
    expected = query(shop.package, call, connection=shop.connection)
    result = query(package, call, connection=connection)
    assert expected.verdict in {"defined", "composed"}, expected.message
    assert (result.verdict, result.reason) == (expected.verdict, None), result.message
    assert _plain(result.rows) == _plain(expected.rows)
    assert (result.rows_total, result.next_offset) == (expected.rows_total, expected.next_offset)
    assert result.time is not None and expected.time is not None
    assert [(m.measure, m.clock, m.moments) for m in result.time.measures] == [
        (m.measure, m.clock, m.moments) for m in expected.time.measures
    ]


DATED = {
    "at_the_row_clock": ({"by": ["customer.level", "status"]}, "orders"),
    "where": ({"by": ["status"], "where": ["customer.level = 'bronze'"]}, "orders"),
    "as_of_now": ({"by": ["customer.level"]}, "customers"),
}


@pytest.mark.parametrize(("call", "count"), DATED.values(), ids=DATED)
def test_a_dated_listing_reads_the_group_keys_of_the_count_on_a_live_warehouse(live, call, count):
    """The count pins no clock: the listing's rows and moments are the count's."""
    package, connection = live
    listing = query(package, call, connection=connection)
    grouped = query(package, {"metrics": [count], **call}, connection=connection)
    assert listing.verdict == "defined", listing.message
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    assert listing.time is not None and grouped.time is not None
    assert [m.moments for m in listing.time.measures] == [m.moments for m in grouped.time.measures]


def test_a_live_warehouse_refuses_a_dated_listing_of_two_clocks(live):
    """Refused before anything is sent, on every warehouse."""
    package, connection = live
    result = query(package, {"by": ["customer.level", "reason"]}, connection=connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "customer.level",
    )
