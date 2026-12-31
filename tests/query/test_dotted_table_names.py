"""A dot parts a path: `shop.other.prices` is the table prices of a schema other. A table whose own
name holds a dot is listed, no package can name it, and `profile` and the link tools say why they do
not read it."""

from __future__ import annotations

import pytest

from semantic_rails import load_package, profile
from semantic_rails.architect_mcp._links import inventory

WHY = "its name holds a dot, which parts a path, so read it through a view with a plain name"
DOTTED = "other.prices"
SALES = "table: sales\nkeys: {sale_id: primary sale}\nmeasures: {sales: count()}\n"
TABLES = {
    "sales": ([("sale_id", "int")], [(1,), (2,)]),
    f'"{DOTTED}"': ([("price_id", "int")], [(7,)]),
}


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    return verifier_warehouse.build(
        graph="entities: [sale]\n", models={"sales": SALES}, tables=TABLES
    )


def _unread(seen) -> None:
    """Nothing but the catalog was read, and the reply says why."""
    assert (seen.status, seen.rows, seen.warehouse_error) == ("failed", None, None)
    assert seen.message == f"{DOTTED}: {WHY}; nothing was profiled."
    assert all("information_schema" in statement.lower() for statement in seen.sql)


def test_a_table_with_a_dot_in_its_name_is_listed_and_not_read(verifier_warehouse, shop):
    connection = verifier_warehouse.connection
    listed = profile(shop, connection=connection)
    assert {DOTTED, "sales"} <= {table.name for table in listed.tables}
    _unread(profile(shop, DOTTED, connection=connection))
    assert profile(shop, "sales", connection=connection).rows == 2


@pytest.mark.parametrize("verifier_warehouse", ["postgres"], indirect=True)
def test_it_is_never_read_as_the_table_that_its_path_names(verifier_warehouse, tmp_path):
    """PostgreSQL reads `database.schema.table` in its own database, so where the database and the
    schema share a name, the path of the dotted table is that of a table in another schema."""
    ((database,),) = verifier_warehouse.run("SELECT current_database()")
    other = f"{verifier_warehouse.schema}_other"
    run = verifier_warehouse.run
    run(f'CREATE SCHEMA "{database}"')
    try:
        run(f"CREATE SCHEMA {other}")
        run(f"CREATE TABLE {other}.prices AS SELECT 1 AS price_id UNION ALL SELECT 2")
        run(f'CREATE TABLE "{database}"."{other}.prices" AS SELECT 7 AS price_id')
        (tmp_path / "package.yml").write_text(
            f"package: shop\nwarehouse: postgres\nschema: {database}\n"
        )
        seen = profile(tmp_path, f"{other}.prices", connection=verifier_warehouse.connection)
    finally:
        run(f"DROP SCHEMA IF EXISTS {other} CASCADE")
        run(f'DROP SCHEMA "{database}" CASCADE')
    assert (seen.status, seen.rows) == ("failed", None)
    assert WHY in seen.message


def test_the_link_tools_say_so_too(tmp_path):
    import duckdb

    path = tmp_path / "data.duckdb"
    with duckdb.connect(str(path)) as db:
        db.execute("CREATE TABLE sales AS SELECT 1 AS sale_id")
        db.execute(f'CREATE TABLE "{DOTTED}" AS SELECT 1 AS price_id')
    head = f"package: shop\nwarehouse: duckdb\nschema: main\nconnection: {{path: '{path}'}}\n"
    (tmp_path / "package.yml").write_text(head)
    (tmp_path / "graph.yml").write_text("entities: [sale]\n")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "sales.yml").write_text(SALES)
    load_package(tmp_path)

    keys = inventory(tmp_path, {}, 10, solve=False)
    assert not keys.is_error
    assert f"{DOTTED} ? int=price_id" in keys.text
    pair = {"from": "sales", "from_cols": ["sale_id"], "to": DOTTED, "to_cols": ["price_id"]}
    links = inventory(tmp_path, {"candidates": [pair]}, 10, solve=True)
    assert (links.is_error, links.text) == (True, f"{DOTTED}: {WHY}.")
