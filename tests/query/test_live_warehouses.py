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
from typing import Any

import pytest

from semantic_rails import query


@pytest.fixture(scope="module")
def live(live_warehouse, tmp_path_factory, shop_for, shop_tables) -> tuple[Any, dict[str, Any]]:
    """The shop package on one live warehouse, and the connection the engine is given."""
    warehouse, schema = live_warehouse.name, live_warehouse.schema
    for statement in shop_tables(warehouse, schema):
        live_warehouse.run(statement)
    package = shop_for(tmp_path_factory.mktemp(warehouse) / "shop", warehouse, schema)
    return package, live_warehouse.connection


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


def test_connection_locator_defaults(live, monkeypatch):
    package, connection = live
    call = {"metrics": ["orders"]}
    expected = query(package, call, connection=connection)
    assert expected.verdict == "defined"
    # A nonblank variable wins even when the literal would point at a different server.
    overridden = dict(connection, host="127.0.0.99", user="unused_account")
    actual = query(package, call, connection=overridden)
    assert actual.rows == expected.rows

    defaults = dict(connection)
    for name in ("host", "user"):
        variable = connection[f"{name}_env"]
        defaults[name] = os.environ[variable]
        monkeypatch.setenv(variable, " \t")
    assert query(package, call, connection=defaults).rows == expected.rows


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_a_live_warehouse_answers_as_duckdb_does(live, shop, plain, call):
    package, connection = live
    expected = query(shop.package, call, connection=shop.connection)
    result = query(package, call, connection=connection)
    assert expected.verdict in {"defined", "composed"}, expected.message
    assert (result.verdict, result.reason) == (expected.verdict, None), result.message
    assert plain(result.rows) == plain(expected.rows)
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


LISTING_OPERATIONS = {
    "null_predicates": (
        {
            "metrics": ["orders"],
            "by": ["status"],
            "where": ["promo IS NULL"],
            "having": ["orders IS NOT NULL"],
        },
        [["paid", 2]],
    ),
    "hidden_attribute": (
        {"by": ["customer.tier"], "order": ["region.name desc"]},
        [["basic"], ["gold"], [None]],
    ),
    "hidden_measure": (
        {"by": ["status"], "order": ["revenue_per_order asc"], "limit": 1},
        [["void"]],
    ),
    "cohort": (
        {"by": ["customer"], "for": ["customer with (orders where status = 'paid') > 1"]},
        [[10]],
    ),
    "observation_rows": (
        {"by": ["status"], "distinct": False, "order": ["customer desc"], "limit": 4},
        [["paid"], ["void"], ["paid"], ["paid"]],
    ),
    "hidden_attribute_grouped": (
        {"metrics": ["orders"], "by": ["status"], "order": ["customer.tier asc"]},
        [["paid", 4], ["void", 1]],
    ),
    "hidden_metric_population": (
        {"metrics": ["orders"], "by": ["customer"], "order": ["customers asc"]},
        [[10, 2], [11, 1], [12, 1], [13, 1]],
    ),
    "hidden_measure_ties": (
        {"by": ["customer"], "order": ["orders desc"], "limit": 2, "offset": 2},
        [[12], [13]],
    ),
}


def _check_listing(package, connection, call, expected):
    answer = query(package, call, connection=connection)
    assert answer.verdict == "defined", (answer.message, answer.errors)
    assert answer.rows == expected
    assert [c.name for c in answer.columns] == call["by"] + call.get("metrics", [])
    if call.get("distinct") is False or call.get("offset") == 2:
        assert answer.rows_total == 5


@pytest.mark.parametrize(("call", "expected"), LISTING_OPERATIONS.values(), ids=LISTING_OPERATIONS)
def test_listing_operations_live(live, call, expected):
    _check_listing(*live, call, expected)


@pytest.mark.parametrize(("call", "expected"), LISTING_OPERATIONS.values(), ids=LISTING_OPERATIONS)
def test_listing_operations_duckdb(shop, call, expected):
    _check_listing(shop.package, shop.connection, call, expected)
