"""`stranded_sibling_dimensions`: a model with no key of its own lists dimensions that no entity
offers, while another model keys the same table."""

from __future__ import annotations

import pytest

CODE = "stranded_sibling_dimensions"
SALES = "models/sales.yml"
CUSTOMERS = "models/customers.yml"
KEYED = (
    "table: sales\ndistinct: [customer_id, customer_name]\nkeys:\n  customer_id: unique customer\n"
    "dimensions: [customer_name]\n"
)
SIBLING = (
    "table: sales\nkeys:\n  customer_id: foreign customer\n  store_id: foreign store\n"
    "dimensions: [customer_segment, home_city]\nmeasures:\n  revenue: sum(amount)\n"
)
STORES = "table: stores\nkeys:\n  store_id: primary store\ndimensions: [store_name]\n"


@pytest.fixture
def shop(load, found):
    """The findings of the code for a shop, with files changed, added or, as None, left out."""

    def run(warehouse="duckdb", schema="shop", graph="entities: [customer, store]\n", **models):
        files = {
            "package.yml": f"warehouse: {warehouse}\nschema: {schema}\n",
            "graph.yml": graph,
            CUSTOMERS: KEYED,
            SALES: SIBLING,
            "models/stores.yml": STORES,
        }
        files |= {f"models/{name}.yml": text for name, text in models.items()}
        result = load({path: text for path, text in files.items() if text is not None})
        assert result.package is not None, result.findings  # it never stops a load
        assert {f.code for f in result.findings} <= {CODE}, result.findings
        return found(result, CODE)

    return run


def with_dimensions(names: str, text: str = SIBLING) -> str:
    return text.replace("[customer_segment, home_city]", names)


# ---------------------------------------------------------------- found
def test_a_keyless_sibling_with_more_dimensions_is_named_with_each_of_them(shop):
    (finding,) = shop()
    assert (finding.severity, finding.file, finding.line) == ("info", SALES, 5)
    assert "customer_segment, home_city" in finding.problem
    assert f"{CUSTOMERS} (customer)" in finding.problem
    assert f"one value per customer to {CUSTOMERS}" in finding.fix
    assert "distinct:" in finding.fix  # the lookup needs the column in its projection too
    assert f"keep in {SALES}" in finding.fix  # a value that changes by row stays


def test_only_the_dimensions_the_keyed_model_lacks_are_named(shop):
    (finding,) = shop(sales=with_dimensions("[customer_name, customer_segment]"))
    assert "lists customer_segment, and has" in finding.problem


def test_a_primary_key_without_distinct_is_a_keyed_model_too(shop):
    keyed = "table: sales\nkeys:\n  sale_id: primary sale\ndimensions: [channel]\n"
    (finding,) = shop(graph="entities: [customer, store, sale]\n", customers=keyed)
    assert "one value per sale" in finding.fix and "distinct:" not in finding.fix


def test_a_sibling_with_no_key_at_all_is_found(shop):
    bare = "table: sales\ndimensions: [customer_segment]\nmeasures:\n  revenue: sum(amount)\n"
    assert len(shop(sales=bare)) == 1


def test_two_keyed_models_of_one_table_give_one_finding_that_names_both(shop):
    stores = "table: sales\ndistinct: [store_id]\nkeys:\n  store_id: unique store\n"
    (finding,) = shop(stores=stores)
    assert f"per customer to {CUSTOMERS} or per store to models/stores.yml" in finding.fix


def test_a_long_list_is_cut_and_counted(shop):
    names = [f"note_{n}" for n in range(15)]
    (finding,) = shop(sales=with_dimensions(f"[{', '.join(names)}]"))
    assert "note_11 and 3 more" in finding.problem and "note_12" not in finding.problem


@pytest.mark.parametrize(
    ("warehouse", "schema", "table"),
    [
        ("duckdb", "shop", "shop.sales"),
        ("duckdb", "shop", "Shop.SALES"),
        ("snowflake", "retail.shop", "RETAIL.SHOP.SALES"),
        ("snowflake", "shop", "SALES"),
        ("databricks", "retail.shop", "retail.shop.sales"),
        ("postgres", "shop", "shop.sales"),
        ("bigquery", "retail-data.shop", "retail-data.shop.sales"),
    ],
)
def test_two_spellings_of_one_table_match(shop, warehouse, schema, table):
    sibling = SIBLING.replace("table: sales", f"table: {table}")
    assert len(shop(warehouse=warehouse, schema=schema, sales=sibling)) == 1


# ---------------------------------------------------------------- not found
@pytest.mark.parametrize(
    ("warehouse", "schema", "table"),
    [
        ("duckdb", "shop", "archive.sales"),
        ("duckdb", "shop", "main.sales"),
        ("duckdb", "shop", "sales_history"),
        ("snowflake", "retail.shop", "retail.archive.sales"),
        ("snowflake", "retail.shop", "other.shop.sales"),
        ("snowflake", "shop", "other.shop.sales"),  # the default database is not known here
        ("postgres", "shop", "Sales"),  # quoted, so another table than sales
        ("clickhouse", "shop", "Sales"),
        ("bigquery", "shop", "Sales"),
    ],
)
def test_another_table_does_not_match(shop, warehouse, schema, table):
    sibling = SIBLING.replace("table: sales", f"table: {table}")
    assert shop(warehouse=warehouse, schema=schema, sales=sibling) == []


@pytest.mark.parametrize(
    "dimensions",
    [
        "[]",  # measures only
        "[customer_name]",  # the keyed model's own
        "[Customer_Name]",
        "[customer_id, store_id]",  # keys, which a call reads as their entity
        "[store_name]",  # an attribute of the store these rows reach
        "[customer_name, store_id, store_name]",
    ],
)
def test_a_sibling_whose_dimensions_are_all_offered_elsewhere_is_silent(shop, dimensions):
    assert shop(sales=with_dimensions(dimensions)) == []


def test_a_rename_of_a_column_the_keyed_model_lists_is_silent(shop):
    renamed = SIBLING.replace("keys:", "derived:\n  buyer: customer_name\nkeys:")
    assert shop(sales=with_dimensions("[buyer]", renamed)) == []


def test_an_attribute_reached_along_a_link_or_by_a_role_is_silent(shop):
    graph = "entities: [customer, store, region]\nlinks:\n  store -> region:\n"
    stores = STORES.replace("primary store\n", "primary store\n  region_id: foreign region\n")
    regions = "table: regions\nkeys:\n  region_id: primary region\ndimensions: [region_name]\n"
    linked = with_dimensions("[region_name]")
    assert shop(graph=graph, stores=stores, regions=regions, sales=linked) == []
    by_role = with_dimensions("[store_name]").replace("foreign store", "foreign store as seller")
    assert shop(sales=by_role) == []


def test_a_name_that_only_an_unreachable_entity_offers_is_found(shop):
    apart = with_dimensions("[store_name]").replace("  store_id: foreign store\n", "")
    assert len(shop(sales=apart)) == 1


def test_the_columns_of_the_row_key_are_silent(shop):
    lines = SIBLING.replace("keys:", "unique: [receipt_no, line_no]\nkeys:")
    assert shop(sales=with_dimensions("[receipt_no, line_no]", lines)) == []


@pytest.mark.parametrize("kind", ["unique customer", "unique customer as buyer"])
def test_a_sibling_with_a_unique_key_is_no_keyless_one(shop, kind):
    assert shop(sales=SIBLING.replace("foreign customer", kind)) == []


def test_two_keyless_models_of_one_table_are_silent(shop):
    returns = SIBLING.replace("revenue: sum(amount)", "returned: sum(refund)")
    assert shop(customers=None, returns=returns) == []


def test_a_role_key_alone_offers_no_attribute_so_it_makes_no_keyed_model(shop):
    keyed = KEYED.replace("unique customer", "unique customer as buyer")
    assert shop(customers=keyed) == []


def test_it_waits_for_a_package_that_loads(load, found):
    files = {
        "package.yml": "warehouse: duckdb\nschema: shop\n",
        "graph.yml": "entities: [customer]\n",  # store is not listed
        CUSTOMERS: KEYED,
        SALES: SIBLING,
    }
    result = load(files)
    assert result.package is None and found(result, CODE) == []


def test_the_example_package_has_none(pigeon_load):
    assert pigeon_load.findings == ()
