"""What `create_project(from_dbt=...)` lists of a dbt project that builds into several schemas.

- A table is listed as a model file's `table:` writes it: bare in the package's own schema, with its
  schema anywhere else, and with its database when that differs too. So a listed name can be copied
  into a model file, which the live check of a DuckDB file with three schemas shows.
- The package's own tables come first, so they are the last to be left out of a reply that does not
  fit, and the reply names the tools for the ones those tools can read.
- The manifest's schema is named only when none of dbt's tables is in the package's.
"""

from __future__ import annotations

import json
import re

import pytest

pytestmark = pytest.mark.smoke

STAGING = [f"stg_{name}" for name in ("orders", "customers", "stores", "days", "returns")]
MARTS = ["fct_orders", "dim_customers"]
LISTED = re.compile(r"^(\w+) \((?:model|seed|snapshot)\): table (\S+); columns ", re.M)


@pytest.fixture(scope="module")
def workspace(architect_mcp_argv, tmp_path_factory, mcp):
    root = tmp_path_factory.mktemp("dbt_workspace")
    client = mcp([*architect_mcp_argv, "--workspace-root", str(root)])
    client.start()
    return client, root


def _node(name: str, schema: str, database: str = "shop", kind: str = "model", more: int = 0):
    columns = [f"{name}_id", *(f"{name}_column_{n}" for n in range(more))]
    return {
        "resource_type": kind,
        "name": name,
        "alias": name,
        "database": database,
        "schema": schema,
        "columns": {column: {"name": column} for column in columns},
    }


def _create(workspace, project: str, nodes: list[dict], **given) -> str:
    client, root = workspace
    manifest = root / f"{project}_dbt" / "target" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "metadata": {
                    "project_name": "shop",
                    "adapter_type": given.get("warehouse", "duckdb"),
                },
                "nodes": {f"{n['resource_type']}.shop.{n['name']}": n for n in nodes},
            }
        ),
        encoding="utf-8",
    )
    arguments = {"warehouse": "duckdb", "schema": "main", **given}
    return _call(client, "create_project", project=project, from_dbt=str(manifest), **arguments)


def _call(client, tool: str, **arguments) -> str:
    result = client.call(tool, arguments)
    text = "".join(c.get("text", "") for c in result["content"] if c["type"] == "text")
    assert result.get("isError") is False, (arguments, text)
    return text


def test_listed_names_can_be_copied_into_model_files(workspace):
    # dbt's own order: the staging tables, which are most of them, before the marts
    import duckdb

    client, root = workspace
    nodes = [
        *(_node(name, "main_staging") for name in STAGING),
        *(_node(name, "main") for name in MARTS),
        _node("customer_plans", "main_snapshots", kind="snapshot"),
    ]
    with duckdb.connect(str(root / "shop.duckdb")) as con:
        for node in nodes:
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {node['schema']}")
            con.execute(f"CREATE TABLE {node['schema']}.{node['name']} ({node['name']}_id INTEGER)")
    text = _create(workspace, "copied", nodes, connection={"path": "../shop.duckdb"})
    assert LISTED.findall(text) == [
        *((name, name) for name in MARTS),
        *((name, f"main_staging.{name}") for name in STAGING),
        ("customer_plans", "main_snapshots.customer_plans"),
    ]
    assert "The dbt manifest names" not in text and "not shown" not in text

    _call(
        client,
        "write_files",
        project="copied",
        files=[
            {"path": "graph.yml", "text": f"entities: [{', '.join(n['name'] for n in nodes)}]\n"},
            *(
                {
                    "path": f"models/{name}.yml",
                    "text": f"table: {table}\nkeys:\n  {name}_id: primary {name}\n",
                }
                for name, table in LISTED.findall(text)
            ),
        ],
    )
    checked = _call(client, "check", project="copied", only=["columns_exist"], suggest_links=False)
    assert f"columns_exist: {len(nodes)} claims hold" in checked, checked


def test_the_tables_left_out_are_the_ones_outside_the_packages_schema_first(workspace):
    marts, staging = [f"mart_{n:02d}" for n in range(6)], [f"stg_{n:02d}" for n in range(40)]
    nodes = [_node(name, "main_staging", more=8) for name in staging]
    nodes[20:20] = [_node(name, "main", more=8) for name in marts]
    text = _create(workspace, "long_list", nodes)
    assert len(text) <= 4000
    shown = [name for name, _ in LISTED.findall(text)]
    assert shown == [*marts, *staging][: len(shown)] and len(marts) < len(shown) < len(nodes)
    left = len(nodes) - len(shown)
    assert (
        f"{left} models not shown: read them from the dbt project, since none is in schema main, "
        "the only one list_tables and profile_table read."
    ) in text


def test_tables_left_out_of_the_packages_schema_are_counted_with_the_tools_that_read_them(
    workspace,
):
    marts, staging = [f"mart_{n:02d}" for n in range(40)], [f"stg_{n:02d}" for n in range(9)]
    nodes = [_node(name, "main_staging") for name in staging]
    nodes += [_node(name, "main", more=8) for name in marts]
    text = _create(workspace, "long_marts", nodes)
    assert len(text) <= 4000
    left = len(marts) - len(LISTED.findall(text))
    assert left > 0
    assert (
        f"{left + 9} models not shown: read the {left} in schema main with list_tables and "
        "profile_table, and the other 9 from the dbt project."
    ) in text


def test_the_manifests_schema_is_named_when_no_table_is_in_the_packages(workspace):
    nodes = [_node("fct_orders", "analytics"), _node("dim_customers", "analytics")]
    text = _create(workspace, "elsewhere", nodes)
    assert "The dbt manifest names schema analytics; package.yml has what was sent." in text
    assert [table for _, table in LISTED.findall(text)] == [
        "analytics.fct_orders",
        "analytics.dim_customers",
    ]


@pytest.mark.parametrize(
    ("project", "given", "schema", "database", "table"),
    [
        # `schema: catalog.schema` names both; so does a connection option
        ("catalog_own", {"schema": "shop.main"}, "main", "shop", "t"),
        ("catalog_other", {"schema": "prod.main"}, "main", "shop", "shop.main.t"),
        (
            "option_own",
            {"warehouse": "postgres", "connection": {"database": "shop"}},
            "main",
            "shop",
            "t",
        ),
        (
            "option_other",
            {"warehouse": "postgres", "connection": {"database": "prod"}},
            "main",
            "shop",
            "shop.main.t",
        ),
        # names are read in any letter case, but on ClickHouse
        ("any_case", {"warehouse": "snowflake", "schema": "analytics"}, "ANALYTICS", "SHOP", "t"),
        ("own_case", {"warehouse": "clickhouse", "schema": "shop"}, "Shop", "", "Shop.t"),
    ],
)
def test_a_table_is_bare_only_in_the_packages_schema_and_database(
    workspace, project, given, schema, database, table
):
    text = _create(workspace, project, [_node("t", schema, database)], **given)
    assert LISTED.findall(text) == [("t", table)]
    assert ("The dbt manifest names schema" in text) == (table != "t")


def test_a_table_of_the_same_schema_in_another_database_shows_its_database(workspace):
    # nothing in the package names a database: the one most of the schema's tables are in is its own
    nodes = [
        *(_node(f"stg_{n}", "staging", "lake") for n in range(4)),
        _node("fct_orders", "main"),
        _node("dim_customers", "main"),
        _node("rates", "main", "lake"),
    ]
    listed = dict(LISTED.findall(_create(workspace, "two_databases", nodes)))
    assert (listed["fct_orders"], listed["dim_customers"]) == ("fct_orders", "dim_customers")
    assert (listed["rates"], listed["stg_0"]) == ("lake.main.rates", "lake.staging.stg_0")
