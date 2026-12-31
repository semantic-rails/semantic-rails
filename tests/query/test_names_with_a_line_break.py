"""A column or a table named by a word with a line break behind it, as the header of a loaded file
can make it, is read as itself, on each supported test warehouse, and not as the word."""

import pytest

from semantic_rails import check_package, profile

MODELS = {
    "sales": "table: sales\nkeys: {sale_id: primary sale}\nmeasures: {sales: count()}\n",
    "clients": "table: clients\nkeys: {client_id: primary client}\n",
}
TABLES = {
    "sales": (
        [("sale_id", "int"), ("client", "int"), ('"client\n"', "int")],
        [(1, 1, 71), (2, 2, 72), (3, 1, 73)],
    ),
    '"sales\n"': ([("sale_id", "int"), ('"client\n"', "int")], [(4, 74), (5, 75)]),
    "clients": ([("client_id", "int")], [(1,), (2,)]),
}


@pytest.fixture(scope="module")
def package(verifier_warehouse):
    return verifier_warehouse.build(graph="entities: [sale, client]", models=MODELS, tables=TABLES)


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        ("sales", {"sale_id": [1, 2, 3], "client": [1, 2], "client\n": [71, 72, 73]}),
        ("sales\n", {"sale_id": [4, 5], "client\n": [74, 75]}),
    ],
    ids=["a_column", "a_table"],
)
def test_the_profile_is_of_that_name(verifier_warehouse, package, table, expected):
    found = profile(package, table, connection=verifier_warehouse.connection)
    assert found.status == "ok", found.warehouse_error
    assert {c.name: sorted(v.value for v in c.values) for c in found.columns} == expected


def test_no_link_is_suggested_for_the_other_column(verifier_warehouse, package):
    live = check_package(package, suggest_links=True, connection=verifier_warehouse.connection).live
    found = {(c["source_column"], c["target_model"]) for c in live.suggestions["candidates"]}
    assert ("client", "clients") in found and ("client\n", "clients") not in found
