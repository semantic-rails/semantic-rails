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
