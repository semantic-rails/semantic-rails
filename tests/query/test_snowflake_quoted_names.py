"""Snowflake stand-in tests verifying exact-case quoted vs uppercase-folded unquoted resolution.

DuckDB treats quoted identifiers case-insensitively, so two columns differing only in case cannot
coexist directly in DuckDB. The executor below translates Snowflake SQL into DuckDB SQL using
Snowflake's exact identifier-folding rules (unquoted identifiers fold to upper case; double-quoted
identifiers keep their exact spelling) so both ``"amount"`` and ``AMOUNT`` coexist as distinct
columns and every query runs end to end.
"""

from __future__ import annotations

import re
from typing import Any

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query, values
from semantic_rails.loader import load_package_texts

_SQL_KEYWORDS = frozenset(
    {
        "ALL",
        "AND",
        "AS",
        "AS_DOUBLE",
        "ASC",
        "BETWEEN",
        "BY",
        "CASE",
        "CAST",
        "COALESCE",
        "COLLATE",
        "COUNT",
        "CROSS",
        "DATE",
        "DATE_TRUNC",
        "DESC",
        "DISTINCT",
        "DOUBLE",
        "ELSE",
        "END",
        "EQUAL_NULL",
        "EXISTS",
        "FALSE",
        "FIRST",
        "FROM",
        "FULL",
        "GROUP",
        "HAVING",
        "IN",
        "INNER",
        "IS",
        "JOIN",
        "LAST",
        "LEFT",
        "LIMIT",
        "LOWER",
        "MAX",
        "MAX_BY",
        "MEDIAN",
        "MIN",
        "MIN_BY",
        "NOT",
        "NULL",
        "NULLIF",
        "NULLS",
        "OFFSET",
        "ON",
        "OR",
        "ORDER",
        "OUTER",
        "OVER",
        "PARTITION",
        "RIGHT",
        "ROW_NUMBER",
        "SELECT",
        "SUM",
        "SYSTEM$TYPEOF",
        "THEN",
        "TIMESTAMP",
        "TIMESTAMP_LTZ",
        "TIMESTAMP_NTZ",
        "TIMESTAMP_TZ",
        "TIMESTAMPTZ",
        "TO_VARIANT",
        "TRUE",
        "TRY_CAST",
        "TYPEOF",
        "UNION",
        "VARCHAR",
        "WHEN",
        "WHERE",
        "WITH",
    }
)
_TOKEN = re.compile(
    r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"]|\"\")*\"|[A-Za-z_][A-Za-z0-9_$]*",
    re.DOTALL,
)


def _mangle(exact: str) -> str:
    """Encode exact Snowflake case into a case-insensitive-safe identifier for DuckDB."""
    return "".join(f"_{ch}" if ch.islower() else ch for ch in exact)


def _translate_snowflake_identifiers(sql: str) -> str:
    """Rewrite Snowflake identifiers to DuckDB identifiers preserving Snowflake case semantics:
    unquoted identifiers fold to upper case; double-quoted identifiers keep exact case."""
    out: list[str] = []
    pos = 0
    for match in _TOKEN.finditer(sql):
        out.append(sql[pos : match.start()])
        token = match.group(0)
        if token.startswith("'"):
            # Unescape Snowflake string escapes into ANSI single-quoted literal for DuckDB.
            out.append(token)
        elif token.startswith('"'):
            inner = token[1:-1].replace('""', '"')
            out.append('"' + _mangle(inner).replace('"', '""') + '"')
        elif token.upper() in _SQL_KEYWORDS:
            out.append(token)
        else:
            # Unquoted identifier: Snowflake folds it to upper case.
            out.append('"' + _mangle(token.upper()) + '"')
        pos = match.end()
    out.append(sql[pos:])
    return "".join(out)


class SnowflakeStandInExecutor:
    """Executes Snowflake SQL on DuckDB with exact Snowflake identifier case-folding."""

    supports_parameters = True

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        self.conn = conn
        self.sent: list[str] = []

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.sent.append(sql)
        # Translate Snowflake-specific function/type spellings to DuckDB equivalents while keeping
        # identifier quoting and folding 100% faithful to Snowflake.
        translated = re.sub(r"COLLATE\(([^,]+),\s*''\)", r"\1", sql)
        translated = re.sub(
            r"AS_DOUBLE\(TO_VARIANT\(([^)]+)\)\)", r"TRY_CAST(\1 AS DOUBLE)", translated
        )
        translated = re.sub(r"TO_VARIANT\(([^)]+)\)", r"\1", translated)
        translated = translated.replace("SYSTEM$TYPEOF(", "TYPEOF(")
        translated = translated.replace("TIMESTAMP_LTZ", "TIMESTAMP").replace(
            "TIMESTAMP_NTZ", "TIMESTAMP"
        )
        translated = translated.replace("LIMIT NULL", "")
        translated = _translate_snowflake_identifiers(translated)
        cursor = self.conn.execute(translated, list(params))
        # Decode output column names back from mangled form to exact Snowflake case.
        names = [_unmangle(desc[0]) for desc in cursor.description or ()]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _unmangle(name: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(name):
        if name[i] == "_" and i + 1 < len(name) and name[i + 1].islower():
            out.append(name[i + 1])
            i += 2
        else:
            out.append(name[i])
            i += 1
    return "".join(out)


def _snowflake_package(model: str, *, graph: str = "entities: [order]\n") -> Any:
    found = load_package_texts(
        {
            "package.yml": "package: shop\nwarehouse: snowflake\nschema: shop\n",
            "graph.yml": graph,
            "models/orders.yml": model,
        }
    )
    assert found.package is not None, found.findings
    return found.package


def test_snowflake_reads_lowercase_quoted_column_beside_uppercase_column():
    """When a table holds both ``"amount"`` (5, 6) and ``AMOUNT`` (500, 600), ``sum("amount")``
    answers 11 while ``sum(amount)`` answers 1100."""
    conn = duckdb.connect(":memory:")
    conn.execute(f'CREATE SCHEMA "{_mangle("SHOP")}"')
    conn.execute(
        f'CREATE TABLE "{_mangle("SHOP")}"."{_mangle("ORDERS")}" '
        f'("{_mangle("ORDER_ID")}" INT, "{_mangle("amount")}" INT, "{_mangle("AMOUNT")}" INT, '
        f'"{_mangle("region")}" VARCHAR, "{_mangle("REGION")}" VARCHAR)'
    )
    conn.execute(
        f'INSERT INTO "{_mangle("SHOP")}"."{_mangle("ORDERS")}" VALUES '
        "(1, 5, 500, 'east', 'UPPER_E'), (2, 6, 600, 'west', 'UPPER_W')"
    )
    executor = SnowflakeStandInExecutor(conn)
    pkg = _snowflake_package(
        """\
table: orders
keys: {order_id: primary order}
derived:
  amt: '"amount"'
  reg: '"region"'
dimensions: [amt, reg, region]
measures:
  quoted_total: sum("amount")
  unquoted_total: sum(amount)
  combined_total: sum("amount" + amount)
  derived_total: sum(amt)
  exact_five: count() where "amount" = 5
"""
    )

    assert query(pkg, {"metrics": ["quoted_total"]}, connection=executor).rows == [[11]]
    assert query(pkg, {"metrics": ["unquoted_total"]}, connection=executor).rows == [[1100]]
    assert query(pkg, {"metrics": ["combined_total"]}, connection=executor).rows == [[1111]]
    assert query(pkg, {"metrics": ["derived_total"]}, connection=executor).rows == [[11]]
    assert query(pkg, {"metrics": ["exact_five"]}, connection=executor).rows == [[1]]

    by_reg = query(pkg, {"metrics": ["quoted_total"], "by": ["order.reg"]}, connection=executor)
    assert by_reg.rows == [["east", 5], ["west", 6]]

    by_upper = query(
        pkg, {"metrics": ["unquoted_total"], "by": ["order.region"]}, connection=executor
    )
    assert by_upper.rows == [["UPPER_E", 500], ["UPPER_W", 600]]

    listed = values(pkg, "order.reg", connection=executor)
    assert [(v.value, v.count) for v in listed.values] == [("east", 1), ("west", 1)]

    view = CallerView(
        row_conditions={"order": RowCondition(where="reg = :r", params={"r": "east"})}
    )
    filtered = query(pkg, {"metrics": ["quoted_total"]}, caller_view=view, connection=executor)
    assert filtered.rows == [[5]]


def test_snowflake_table_with_only_lowercase_quoted_column():
    """When a table holds only ``"amount"`` (no ``AMOUNT``), ``sum("amount")`` answers 11 while
    unquoted ``sum(amount)`` fails on the missing folded column ``AMOUNT``."""
    conn = duckdb.connect(":memory:")
    conn.execute(f'CREATE SCHEMA "{_mangle("SHOP")}"')
    conn.execute(
        f'CREATE TABLE "{_mangle("SHOP")}"."{_mangle("ORDERS")}" '
        f'("{_mangle("ORDER_ID")}" INT, "{_mangle("amount")}" INT)'
    )
    conn.execute(f'INSERT INTO "{_mangle("SHOP")}"."{_mangle("ORDERS")}" VALUES (1, 5), (2, 6)')
    executor = SnowflakeStandInExecutor(conn)
    pkg = _snowflake_package(
        """\
table: orders
keys: {order_id: primary order}
measures:
  quoted_total: sum("amount")
  unquoted_total: sum(amount)
"""
    )

    assert query(pkg, {"metrics": ["quoted_total"]}, connection=executor).rows == [[11]]
    failed = query(pkg, {"metrics": ["unquoted_total"]}, connection=executor)
    assert failed.verdict == "failed"
    assert failed.warehouse_error is not None


def test_snowflake_snapshot_last_and_first_read_lowercase_quoted_column():
    conn = duckdb.connect(":memory:")
    conn.execute(f'CREATE SCHEMA "{_mangle("SHOP")}"')
    conn.execute(
        f'CREATE TABLE "{_mangle("SHOP")}"."{_mangle("ORDERS")}" '
        f'("{_mangle("ACCOUNT_ID")}" INT, "{_mangle("AS_OF")}" DATE, '
        f'"{_mangle("amount")}" INT, "{_mangle("AMOUNT")}" INT)'
    )
    conn.execute(
        f'INSERT INTO "{_mangle("SHOP")}"."{_mangle("ORDERS")}" VALUES '
        "(1, DATE '2026-01-01', 5, 500), (1, DATE '2026-01-02', 6, 600)"
    )
    executor = SnowflakeStandInExecutor(conn)
    pkg = _snowflake_package(
        """\
table: orders
keys: {account_id: foreign account}
clocks: [as_of]
snapshot: {of: account, every: as_of}
measures:
  closing_quoted: last("amount")
  opening_quoted: first("amount")
  closing_unquoted: last(amount)
""",
        graph="entities: [account]\n",
    )

    assert query(
        pkg, {"metrics": ["closing_quoted", "opening_quoted"]}, connection=executor
    ).rows == [[6, 5]]
    assert query(pkg, {"metrics": ["closing_unquoted"]}, connection=executor).rows == [[600]]


def _load(texts: dict[str, str]) -> Any:
    loaded = load_package_texts(texts)
    if loaded.package is None:
        raise AssertionError(loaded.findings)
    return loaded.package


def test_snowflake_distinct_lookup_quotes_projected_lowercase_column():
    """A ``distinct:`` lookup model whose ``derived:`` reads a quoted lowercase column must
    project that column with double quotes inside the DISTINCT subquery too."""
    conn = duckdb.connect(":memory:")
    conn.execute(f'CREATE SCHEMA "{_mangle("SHOP")}"')
    conn.execute(
        f'CREATE TABLE "{_mangle("SHOP")}"."{_mangle("ORDERS")}" '
        f'("{_mangle("ORDER_ID")}" INT, "{_mangle("REGION_ID")}" INT, '
        f'"{_mangle("month")}" VARCHAR, "{_mangle("MONTH")}" VARCHAR, '
        f'"{_mangle("AMOUNT")}" INT)'
    )
    conn.execute(
        f'INSERT INTO "{_mangle("SHOP")}"."{_mangle("ORDERS")}" VALUES '
        "(1, 10, 'jan', 'UPPER_JAN', 5), (2, 10, 'jan', 'UPPER_JAN', 6)"
    )
    executor = SnowflakeStandInExecutor(conn)
    pkg = _load(
        {
            "package.yml": "package: shop\nwarehouse: snowflake\nschema: shop\n",
            "graph.yml": "entities: [order, region]\n",
            "models/orders.yml": (
                "table: orders\n"
                "keys:\n"
                "  order_id: primary order\n"
                "  region_id: foreign region\n"
                "measures:\n"
                "  total: sum(amount)\n"
            ),
            "models/regions.yml": (
                "table: orders\n"
                "distinct: [region_id, month]\n"
                "keys: {region_id: primary region}\n"
                "derived:\n"
                "  label: '\"month\"'\n"
                "dimensions: [label]\n"
            ),
        }
    )

    res = query(pkg, {"metrics": ["total"], "by": ["region.label"]}, connection=executor)
    assert res.verdict == "defined", res
    assert res.rows == [["jan", 11]]

    region_cond = RowCondition(where="label = :tag", params={"tag": "jan"})
    filtered = query(
        pkg,
        {"metrics": ["total"], "by": ["region.label"]},
        caller_view=CallerView(row_conditions={"region": region_cond}),
        connection=executor,
    )
    assert filtered.verdict == "defined", filtered
    assert filtered.rows == [["jan", 11]]

    # Also confirm a table holding ONLY lowercase "month" (no uppercase MONTH) works.
    conn_only = duckdb.connect(":memory:")
    conn_only.execute(f'CREATE SCHEMA "{_mangle("SHOP")}"')
    conn_only.execute(
        f'CREATE TABLE "{_mangle("SHOP")}"."{_mangle("ORDERS")}" '
        f'("{_mangle("ORDER_ID")}" INT, "{_mangle("REGION_ID")}" INT, '
        f'"{_mangle("month")}" VARCHAR, "{_mangle("AMOUNT")}" INT)'
    )
    conn_only.execute(
        f'INSERT INTO "{_mangle("SHOP")}"."{_mangle("ORDERS")}" VALUES '
        "(1, 10, 'jan', 5), (2, 10, 'jan', 6)"
    )
    only_res = query(
        pkg,
        {"metrics": ["total"], "by": ["region.label"]},
        connection=SnowflakeStandInExecutor(conn_only),
    )
    assert only_res.verdict == "defined", only_res
    assert only_res.rows == [["jan", 11]]


class _DuckDBExecutor:
    supports_parameters = True

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        self.conn = conn

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        cursor = self.conn.execute(sql, list(params))
        names = [desc[0] for desc in cursor.description or ()]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def test_quoted_entity_in_count_distinct_counts_entity_key_not_column():
    """``count_distinct("customer")`` resolves the entity key just like ``count_distinct(customer)``,
    even when the table also contains a same-named column ``customer``."""
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE orders (order_id INT, customer_id INT, customer VARCHAR)")
    conn.execute("INSERT INTO orders VALUES (1, 1, 'Ann'), (2, 2, 'Ann'), (3, 3, 'Bob')")

    pkg = _load(
        {
            "package.yml": "package: shop\nwarehouse: duckdb\nschema: main\n",
            "graph.yml": "entities: [order, customer]\n",
            "models/orders.yml": (
                "table: orders\n"
                "keys:\n"
                "  order_id: primary order\n"
                "  customer_id: foreign customer\n"
                "measures:\n"
                '  buyers_quoted: count_distinct("customer")\n'
                "  buyers_unquoted: count_distinct(customer)\n"
            ),
        }
    )

    res = query(
        pkg,
        {"metrics": ["buyers_quoted", "buyers_unquoted"]},
        connection=_DuckDBExecutor(conn),
    )
    assert res.verdict == "defined", res
    assert res.rows == [[3, 3]]

    # Without any ``customer`` text column on the table, it must still resolve to customer_id.
    conn2 = duckdb.connect(":memory:")
    conn2.execute("CREATE TABLE orders (order_id INT, customer_id INT)")
    conn2.execute("INSERT INTO orders VALUES (1, 1), (2, 2), (3, 3)")
    res2 = query(
        pkg,
        {"metrics": ["buyers_quoted", "buyers_unquoted"]},
        connection=_DuckDBExecutor(conn2),
    )
    assert res2.verdict == "defined", res2
    assert res2.rows == [[3, 3]]


def test_quoted_and_unquoted_semantic_names_answer_identically():
    """Quoted semantic references in by, order, having, time.clock, share across, avg per,
    entity where, caller-view RowCondition, and measure clock pin match unquoted ones."""
    conn = duckdb.connect(":memory:")
    conn.execute(
        "CREATE TABLE orders (order_id INT, customer_id INT, region VARCHAR, ts DATE, amount INT)"
    )
    conn.execute(
        "INSERT INTO orders VALUES "
        "(1, 1, 'east', DATE '2026-01-01', 10), "
        "(2, 1, 'east', DATE '2026-01-02', 5), "
        "(3, 2, 'west', DATE '2026-01-01', 4)"
    )
    exec_conn = _DuckDBExecutor(conn)

    pkg = _load(
        {
            "package.yml": "package: shop\nwarehouse: duckdb\nschema: main\n",
            "graph.yml": "entities: [order, customer]\n",
            "models/orders.yml": (
                "table: orders\n"
                "keys:\n"
                "  order_id: primary order\n"
                "  customer_id: foreign customer\n"
                "clocks: [ts]\n"
                "dimensions: [region]\n"
                "measures:\n"
                "  total: sum(amount)\n"
                '  pinned_quoted: sum(amount) by "ts"\n'
                "  pinned_unquoted: sum(amount) by ts\n"
            ),
        }
    )

    # 1. by + order
    q_by_quoted = query(
        pkg,
        {"metrics": ["total"], "by": ['"region"'], "order": ['"region" desc']},
        connection=exec_conn,
    )
    q_by_unquoted = query(
        pkg,
        {"metrics": ["total"], "by": ["region"], "order": ["region desc"]},
        connection=exec_conn,
    )
    assert q_by_quoted.verdict == "defined", q_by_quoted
    assert q_by_quoted.rows == q_by_unquoted.rows == [["west", 4], ["east", 15]]

    # 2. having
    q_hav_quoted = query(
        pkg,
        {"metrics": ["total"], "by": ["region"], "having": ['"total" > 5']},
        connection=exec_conn,
    )
    q_hav_unquoted = query(
        pkg,
        {"metrics": ["total"], "by": ["region"], "having": ["total > 5"]},
        connection=exec_conn,
    )
    assert q_hav_quoted.verdict == "defined", q_hav_quoted
    assert q_hav_quoted.rows == q_hav_unquoted.rows == [["east", 15]]

    # 3. time.clock + pinned clock measure
    q_time_quoted = query(
        pkg,
        {
            "metrics": ["pinned_quoted"],
            "time": {"clock": '"ts"', "grain": "day"},
        },
        connection=exec_conn,
    )
    q_time_unquoted = query(
        pkg,
        {
            "metrics": ["pinned_unquoted"],
            "time": {"clock": "ts", "grain": "day"},
        },
        connection=exec_conn,
    )
    assert q_time_quoted.verdict == "defined", q_time_quoted
    assert q_time_quoted.rows == q_time_unquoted.rows

    # 4. share(... across "region") and avg(... per "customer")
    q_share_quoted = query(
        pkg,
        {
            "metrics": [{"s": 'share(total across "region")'}],
            "by": ["region"],
            "order": ["region"],
        },
        connection=exec_conn,
    )
    q_share_unquoted = query(
        pkg,
        {
            "metrics": [{"s": "share(total across region)"}],
            "by": ["region"],
            "order": ["region"],
        },
        connection=exec_conn,
    )
    assert q_share_quoted.verdict == "composed", q_share_quoted
    assert q_share_quoted.rows == q_share_unquoted.rows

    q_per_quoted = query(
        pkg,
        {"metrics": [{"p": 'avg(total per "customer")'}]},
        connection=exec_conn,
    )
    q_per_unquoted = query(
        pkg,
        {"metrics": [{"p": "avg(total per customer)"}]},
        connection=exec_conn,
    )
    assert q_per_quoted.verdict == "composed", q_per_quoted
    assert q_per_quoted.rows == q_per_unquoted.rows

    # 5. entity where
    q_where_quoted = query(
        pkg,
        {"metrics": ["total"], "where": ['"customer" = 1']},
        connection=exec_conn,
    )
    q_where_unquoted = query(
        pkg,
        {"metrics": ["total"], "where": ["customer = 1"]},
        connection=exec_conn,
    )
    assert q_where_quoted.verdict == "defined", q_where_quoted
    assert q_where_quoted.rows == q_where_unquoted.rows == [[15]]

    # 6. caller-view RowCondition
    view_quoted = CallerView(
        row_conditions={"order": RowCondition(where='"region" = :r', params={"r": "east"})}
    )
    view_unquoted = CallerView(
        row_conditions={"order": RowCondition(where="region = :r", params={"r": "east"})}
    )
    q_view_quoted = query(
        pkg, {"metrics": ["total"]}, caller_view=view_quoted, connection=exec_conn
    )
    q_view_unquoted = query(
        pkg, {"metrics": ["total"]}, caller_view=view_unquoted, connection=exec_conn
    )
    assert q_view_quoted.verdict == "defined", q_view_quoted
    assert q_view_quoted.rows == q_view_unquoted.rows == [[15]]


@pytest.mark.parametrize("key", ["customer_id", "whole_id"])
def test_snowflake_reads_a_renamed_valid_column_in_the_letter_case_it_is_quoted_in(key):
    """``"began"`` and ``"ended"`` date a plan's versions; ``BEGAN`` and ``ENDED`` beside them say
    that none ever held. The answer and the counts beside it read the first two, by
    a key of the table and by a derived one, for which the table is projected first."""
    conn = duckdb.connect(":memory:")
    conn.execute(f'CREATE SCHEMA "{_mangle("SHOP")}"')

    def table(name: str, columns: dict[str, str], rows: str) -> None:
        held = ", ".join(f'"{_mangle(column)}" {kind}' for column, kind in columns.items())
        conn.execute(f'CREATE TABLE "{_mangle("SHOP")}"."{_mangle(name)}" ({held})')
        conn.execute(f'INSERT INTO "{_mangle("SHOP")}"."{_mangle(name)}" VALUES {rows}')

    table(
        "ORDERS",
        {"CUSTOMER_ID": "INT", "ORDERED_AT": "TIMESTAMP"},
        "(7, '2026-01-05'), (7, '2026-02-05')",
    )
    dates = dict.fromkeys(("began", "ended", "BEGAN", "ENDED"), "TIMESTAMP")
    never = "'2030-01-01', '2030-01-02'"
    table(
        "PLANS",
        {"CUSTOMER_ID": "INT", "PLAN": "VARCHAR", **dates},
        f"(7, 'basic', NULL, '2026-02-01', {never}), (7, 'pro', '2026-02-01', NULL, {never})",
    )
    pkg = _load(
        {
            "package.yml": "package: shop\nwarehouse: snowflake\nschema: shop\n",
            "graph.yml": "entities: [customer]\n",
            "models/orders.yml": (
                "table: orders\nkeys: {customer_id: foreign customer}\n"
                "clocks: [ordered_at]\nmeasures: {orders: count() by ordered_at}\n"
            ),
            "models/plans.yml": f"""\
table: plans
keys: {{{key}: unique customer}}
derived:
  whole_id: customer_id + 0
  valid_from: '"began"'
  valid_to: '"ended"'
valid: [valid_from, valid_to]
dimensions: [plan]
""",
        }
    )
    executor = SnowflakeStandInExecutor(conn)
    call = {
        "metrics": ["orders"],
        "by": ["customer.plan"],
        "time": {"now": "2026-04-01T00:00:00Z"},
    }
    reply = query(pkg, call, connection=executor)
    assert reply.verdict == "defined", reply
    assert (reply.rows, reply.not_measured) == ([["basic", 1], ["pro", 1]], [])
    assert {u.case: u.rows for u in reply.unmatched if u.step == "customer"} == {
        "blank_key": 0,
        "no_member": 0,
        "no_version": 0,
        "two_versions": 0,
    }
