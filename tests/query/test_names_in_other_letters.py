"""`columns_exist` finds a name where a call reads it. DuckDB takes `Amount` for `amount`. ClickHouse
tells them apart, and so does PostgreSQL, where a call writes a name with a capital in quotes."""

import pytest

from semantic_rails import check_package, query

TABLES = {"orders": ([("id", "int"), ("amount", "int"), ('"Kind"', "text")], [(1, 10, "a")])}
# The table and the column as a model writes them.
STORED = {
    "small": ("orders", "amount"),
    "capital": ("orders", "Kind"),
    "quoted": ("orders", "'\"Kind\"'"),
}
OTHER = {
    "small_for_capital": ("orders", "kind"),
    "capital_for_small": ("orders", "Amount"),
    "quoted_for_small": ("orders", "'\"AMOUNT\"'"),
    "table_in_capitals": ("ORDERS", "amount"),
}


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    return verifier_warehouse.build(
        graph="entities: [order]\n",
        models={
            name: f"table: {table}\nderived: {{{name}: {column}}}\ndimensions: [{name}]\n"
            f"measures: {{{name}_rows: count()}}\n"
            for name, (table, column) in (STORED | OTHER).items()
        },
        tables=TABLES,
    )


@pytest.mark.parametrize("name", [*STORED, *OTHER])
def test_the_live_check_finds_a_name_where_a_call_reads_it(verifier_warehouse, shop, name):
    reads = name in STORED or verifier_warehouse.name == "duckdb"
    connection = verifier_warehouse.connection
    found = check_package(shop, only=["columns_exist"], models=[name], connection=connection)
    assert [item.status for item in found.live.items] == ["ok" if reads else "fail"]
    answer = query(shop, {"metrics": [f"{name}_rows"], "by": [name]}, connection=connection)
    assert answer.verdict == ("defined" if reads else "failed"), answer.message
