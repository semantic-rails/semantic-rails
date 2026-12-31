"""Snowflake folds unquoted identifiers to upper case, so quoted lower-case names stay quoted.

Unquoted column references such as ``sum(amount)`` continue to render unquoted so Snowflake folds
them to ``AMOUNT``. Double-quoted references such as ``sum("amount")`` or ``derived: {amt: '"amount"'}``
keep their double quotes on Snowflake so lower-case and mixed-case quoted columns resolve to the
exact spelling written. Catalog-driven operations (``profile``, ``check_package``, link suggestions,
and ``solve_links``) quote lower-case catalog table and column names while leaving
``information_schema`` metadata queries unquoted.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, check_package, profile, query, values
from semantic_rails.dialects import supported_warehouses
from semantic_rails.grammar import ChainStep, Reference, parse, print_tree
from semantic_rails.loader import load_package_texts
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlField, SqlIdentifier, SqlSelect, SqlTableRef


def _package(
    warehouse: str,
    model: str,
    *,
    graph: str = "entities: [order]\n",
    schema: str = "shop",
) -> Any:
    found = load_package_texts(
        {
            "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: {schema}\n",
            "graph.yml": graph,
            "models/orders.yml": model,
        }
    )
    assert found.package is not None, found.findings
    return found.package


def test_grammar_preserves_quoted_flag_on_single_step_and_round_trips():
    quoted = parse('sum("amount")', "measure_line")
    unquoted = parse("sum(amount)", "measure_line")
    assert quoted.argument == Reference((ChainStep("amount", quoted=True),))
    assert unquoted.argument == Reference((ChainStep("amount", quoted=False),))
    assert print_tree(quoted) == 'sum("amount")'
    assert print_tree(unquoted) == "sum(amount)"
    assert parse(print_tree(quoted), "measure_line") == quoted
    assert parse(print_tree(unquoted), "measure_line") == unquoted

    cond = parse('count() where "amount" > 0', "measure_line")
    assert cond.where.name == Reference((ChainStep("amount", quoted=True),))
    assert print_tree(cond) == 'count() where "amount" > 0'
    assert parse(print_tree(cond), "measure_line") == cond


def test_snowflake_quotes_lowercase_and_mixed_case_quoted_columns_only():
    pkg = _package(
        "snowflake",
        """\
table: orders
keys: {order_id: primary order}
derived:
  amt: '"amount"'
  mixed: '"Amount"'
  upper_amt: '"AMOUNT"'
  plain: amount
  diff: '"amount" - amount'
dimensions: [amt, mixed, upper_amt, plain]
measures:
  quoted_total: sum("amount")
  unquoted_total: sum(amount)
  both_total: sum("amount" + amount)
  derived_total: sum(amt)
  filtered_count: count() where "amount" > 0
""",
    )
    out_q = query(pkg, {"metrics": ["quoted_total"]}, dry_run=True)
    assert 'SUM(orders_1."amount")' in out_q.sql

    out_u = query(pkg, {"metrics": ["unquoted_total"]}, dry_run=True)
    assert "SUM(orders_1.amount)" in out_u.sql
    assert 'orders_1."amount"' not in out_u.sql

    out_both = query(pkg, {"metrics": ["both_total"]}, dry_run=True)
    assert 'SUM(orders_1."amount" + orders_1.amount)' in out_both.sql

    out_d = query(
        pkg,
        {
            "metrics": ["derived_total"],
            "by": ["order.amt", "order.mixed", "order.upper_amt", "order.plain"],
        },
        dry_run=True,
    )
    assert 'orders_1."amount"' in out_d.sql
    assert 'orders_1."Amount"' in out_d.sql
    assert "orders_1.AMOUNT" in out_d.sql
    assert "orders_1.amount" in out_d.sql

    out_where = query(pkg, {"metrics": ["filtered_count"]}, dry_run=True)
    assert 'orders_1."amount" > 0' in out_where.sql

    out_diff = query(
        pkg,
        {"metrics": ["unquoted_total"], "where": ["order.amt > 5"]},
        dry_run=True,
    )
    assert 'orders_1."amount" END > 5' in out_diff.sql


def test_snowflake_preserves_quoted_case_in_snapshot_measures_values_and_caller_view():
    pkg = _package(
        "snowflake",
        """\
table: balances
keys: {account_id: foreign account}
clocks: [as_of_date]
snapshot: {of: account, every: as_of_date}
derived:
  region_name: '"region"'
dimensions: [region_name]
measures:
  closing: last("balance")
  opening: first("balance")
""",
        graph="entities: [account]\n",
    )
    out = query(pkg, {"metrics": ["closing", "opening"]}, dry_run=True)
    assert 'orders_1."balance"' in out.sql or '."balance"' in out.sql

    sent: list[str] = []

    class Recorder:
        supports_parameters = True

        def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
            sent.append(sql)
            return []

    values(pkg, "region_name", connection=Recorder())
    assert any('."region"' in sql for sql in sent)

    pkg_view = _package(
        "snowflake",
        """\
table: orders
keys: {order_id: primary order}
derived:
  region_name: '"region"'
dimensions: [region_name]
measures:
  total: sum("amount")
""",
    )
    view = CallerView(
        row_conditions={"order": RowCondition(where="region_name = :r", params={"r": "west"})}
    )
    out_view = query(pkg_view, {"metrics": ["total"]}, caller_view=view, dry_run=True)
    assert 'orders_1."region" END = ?' in out_view.sql
    assert 'SUM(orders_1."amount")' in out_view.sql


def test_snowflake_column_comparison_type_check_keeps_quoted_case():
    pkg = _package(
        "snowflake",
        """\
table: orders
keys: {order_id: primary order}
measures:
  matched: count() where "amount" = "limit_amt"
""",
    )
    sent: list[str] = []

    class Recorder:
        supports_parameters = True

        def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
            sent.append(sql)
            if "SYSTEM$TYPEOF" in sql:
                return [{"c0_type": "NUMBER", "c1_type": "NUMBER"}]
            return [{"matched": 1}]

    query(pkg, {"metrics": ["matched"]}, connection=Recorder())
    type_sql = next(sql for sql in sent if "SYSTEM$TYPEOF" in sql)
    assert 'orders_1."amount"' in type_sql
    assert 'orders_1."limit_amt"' in type_sql


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_non_snowflake_warehouses_keep_plain_lowercase_unquoted(warehouse):
    tree = SqlSelect(
        [SqlField(SqlIdentifier(["orders_1", "amount"], quoted=True), "total")],
        SqlTableRef("shop.orders", "orders_1"),
    )
    sql = render_statement(tree, warehouse).sql
    if warehouse == "snowflake":
        assert 'orders_1."amount"' in sql
    else:
        assert "orders_1.amount" in sql


def test_snowflake_profile_and_check_quote_lowercase_catalog_names_only():
    pkg = _package(
        "snowflake",
        """\
table: orders
keys: {order_id: primary order}
derived:
  amt: '"amount"'
dimensions: [amt]
measures:
  total: sum("amount")
""",
        schema="SHOP",
    )

    class SnowflakeCatalog:
        supports_parameters = True

        def __init__(self, *, rows: int = 2) -> None:
            self.rows = rows
            self.sent: list[str] = []

        def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
            self.sent.append(sql)
            if "information_schema.tables" in sql:
                return [{"catalog": "DB", "schema": "SHOP", "name": "orders", "kind": "BASE TABLE"}]
            if "information_schema.columns" in sql:
                return [
                    {
                        "catalog": "DB",
                        "schema": "SHOP",
                        "name": "orders",
                        "column": "ORDER_ID",
                        "type": "NUMBER",
                    },
                    {
                        "catalog": "DB",
                        "schema": "SHOP",
                        "name": "orders",
                        "column": "amount",
                        "type": "NUMBER",
                    },
                    {
                        "catalog": "DB",
                        "schema": "SHOP",
                        "name": "orders",
                        "column": "AMOUNT",
                        "type": "NUMBER",
                    },
                ]
            if "short_lists" in sql:
                return []
            if "COUNT(" in sql:
                names = re.findall(r'AS "([\w.]+)"', sql)
                row = dict.fromkeys(names, self.rows)
                for zero in (
                    "blank_total",
                    "repeated_total",
                    "extra_total",
                    "null_source",
                    "zero_matches",
                    "multiple_matches",
                ):
                    if zero in row:
                        row[zero] = 0
                return [row]
            return []

    # Unsampled profile: information_schema stays unquoted; lowercase table/column quoted;
    # uppercase catalog names stay unquoted.
    cat = SnowflakeCatalog()
    res = profile(pkg, "orders", connection=cat)
    assert res.status == "ok", res.warehouse_error
    info_sqls = [s for s in cat.sent if "information_schema." in s]
    assert len(info_sqls) == 2
    assert [re.findall(r'(?<! AS )"\w+"', s) for s in info_sqls] == [[], []]
    data_sqls = [s for s in cat.sent if "information_schema." not in s]
    assert any('FROM SHOP."orders"' in s for s in data_sqls)
    counts_sql = next(s for s in data_sqls if "c0_valued" in s)
    assert 'COUNT("amount")' in counts_sql
    assert "COUNT(AMOUNT)" in counts_sql
    assert "COUNT(ORDER_ID)" in counts_sql

    # Sampled profile: sampling CTE quotes both the column and its alias.
    sampled_cat = SnowflakeCatalog(rows=50)
    res_sampled = profile(pkg, "orders", max_rows=5, connection=sampled_cat)
    assert res_sampled.status == "ok", res_sampled.warehouse_error
    sampled_sql = next(s for s in sampled_cat.sent if "sampled AS (" in s)
    assert '"amount" AS "amount"' in sampled_sql
    assert "AMOUNT AS AMOUNT" in sampled_sql

    # Live check: columns_exist passes and key_unique quotes lowercase table name.
    check_cat = SnowflakeCatalog()
    report = check_package(pkg, only=["columns_exist", "key_unique"], connection=check_cat)
    assert report.summary.fail == 0
    assert any('FROM SHOP."orders"' in s for s in check_cat.sent)
