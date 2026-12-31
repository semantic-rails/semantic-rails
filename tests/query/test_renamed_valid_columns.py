"""`valid:` takes a renamed column, as every place for a column does, and a call reads the column that
the rename stands for. `tiers` has columns of the renames' own names too, which hold other dates."""

from __future__ import annotations

import pytest

from semantic_rails import check_package, export_contract, load_package, query, values
from semantic_rails.dialects import supported_warehouses

GRAPH = "entities: [customer]\n"
MODELS = {
    "orders": (
        "table: orders\nkeys: {customer_id: foreign customer}\nclocks: [ordered_at]\n"
        "measures: {orders: count()}\n"
    ),
    **{
        f"{word}s": f"""\
table: {word}s
keys: {{customer_id: unique customer}}
derived: {{valid_from: '"starts on"', valid_to: '"ends on"'}}
valid: [valid_from, valid_to]
dimensions: [{word}]
"""
        for word in ("plan", "tier")
    },
}
JANUARY, FEBRUARY = "2026-01-01 00:00:00", "2026-02-01 00:00:00"
DATES = [
    ("customer_id", "int"),
    ('"starts on"', "timestamp"),
    ('"ends on"', "timestamp?"),
]
OTHER_DATES = [("valid_from", "timestamp"), ("valid_to", "timestamp?")]
TABLES = {
    "orders": (
        [("customer_id", "int"), ("ordered_at", "timestamp")],
        [(1, f"2026-0{month}-05 00:00:00") for month in (1, 2, 3)],
    ),
    "plans": (
        [*DATES, ("plan", "text")],
        [(1, JANUARY, FEBRUARY, "basic"), (1, FEBRUARY, None, "pro")],
    ),
    "tiers": (
        [*DATES, ("tier", "text"), *OTHER_DATES],
        [
            (1, JANUARY, FEBRUARY, "silver", "2025-01-01 00:00:00", None),
            (1, FEBRUARY, None, "gold", "2027-01-01 00:00:00", None),
        ],
    ),
}
NOW = {"now": "2026-04-01T00:00:00Z"}


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


@pytest.mark.parametrize(
    ("name", "rows"),
    [
        ("customer.plan", [["basic", 1], ["pro", 2]]),
        ("customer.tier", [["gold", 2], ["silver", 1]]),
    ],
)
def test_a_call_reads_each_version_by_the_columns_the_renames_stand_for(
    verifier_warehouse, shop, name, rows
):
    call = {"metrics": ["orders"], "by": [name], "time": NOW}
    reply = query(shop, call, connection=verifier_warehouse.connection)
    assert reply.warehouse_error is None, reply.warehouse_error
    assert (reply.rows, reply.not_measured) == (rows, [])
    page = values(shop, name, connection=verifier_warehouse.connection)
    assert [value.value for value in page.values] == [rows[-1][0] if "plan" in name else "gold"]


def test_check_reads_them_too(verifier_warehouse, shop):
    live = check_package(
        shop, only=["valid_overlaps"], connection=verifier_warehouse.connection
    ).live
    assert [item.status for item in live.items] == ["ok", "ok"]  # `plans` and `tiers`


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_statements_and_contract_name_only_columns_of_the_table(warehouse, tmp_path):
    files = {"package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop\n"}
    files |= {"graph.yml": GRAPH, **{f"models/{name}.yml": text for name, text in MODELS.items()}}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    package = load_package(tmp_path)
    call = {"metrics": ["orders"], "by": ["customer.plan"], "time": NOW}
    reply = query(package, call, dry_run=True)
    for sql in (reply.sql, *(statement.sql for statement in reply.sql_also)):
        assert "valid_from" not in sql, sql
        assert "valid_to" not in sql, sql
    contract = export_contract(package, physical_types=False).model_dump_json()
    assert '"valid_from"' not in contract, contract
    assert '"valid_to"' not in contract, contract
