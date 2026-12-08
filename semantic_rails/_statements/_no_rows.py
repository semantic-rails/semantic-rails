"""An aggregate over no rows reads blank on ClickHouse, as it does on DuckDB and PostgreSQL.

ClickHouse's ``sum``, ``min``, ``max``, ``argMax`` and ``argMin`` of a column that holds no blank
read its type's default (0) over no rows, and ``avg`` and a quantile read nan, where the other
warehouses read NULL. Only a select with no ``GROUP BY`` meets no rows (each group has at least
one), so there, on ClickHouse only, each aggregate that is not a count is read as
``CASE WHEN COUNT(1) > 0 THEN <aggregate> END``: the same value over rows, blank over none. A count
and a distinct count keep their 0; a sum that may be added up keeps the 0 the builder already
writes for it where its measure counted no row, since that guard stands
outside the aggregate. A window's aggregate (never over no rows) and a subquery (a select of its
own) are left as they are.
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass, replace
from typing import Any

from semantic_rails._statements._equi import _rebuild
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlLiteral,
    SqlParameterizedCall,
    SqlSelect,
    SqlSetQuery,
    SqlWindow,
)

# The aggregates of the statements other than COUNT, by the name a call keeps (sql_ast).
_VALUE_AGGREGATES = frozenset({"SUM", "MIN", "MAX", "AVG", "argMax", "argMin"})


def blank_over_no_rows(query: Any) -> Any:
    """``query`` with each aggregate that is not a count, in each select with no ``GROUP BY``,
    read blank when the select has no row (the module's docstring says why)."""
    return _rebuild(query, _select)


def _select(select: SqlSelect) -> SqlSelect:
    if select.group_by or select.from_table is None:
        return select
    some_row = SqlBinary(SqlCall("COUNT", [SqlLiteral(1)]), ">", SqlLiteral(0))
    fields_ = [replace(f, expression=_guarded(f.expression, some_row)) for f in select.select]
    having = [_guarded(test, some_row) for test in select.having]
    return replace(select, select=fields_, having=having)


def _guarded(node: Any, some_row: Any) -> Any:
    if isinstance(node, list):
        return [_guarded(item, some_row) for item in node]
    if isinstance(node, tuple):
        return tuple(_guarded(item, some_row) for item in node)
    if not is_dataclass(node) or isinstance(node, type):
        return node
    if isinstance(node, SqlWindow | SqlSelect | SqlSetQuery):
        return node
    if (isinstance(node, SqlCall) and node.name in _VALUE_AGGREGATES) or isinstance(
        node, SqlParameterizedCall
    ):
        return SqlCase([SqlCaseWhen(some_row, node)])
    changes = {}
    for item in fields(node):
        value = getattr(node, item.name)
        rebuilt = _guarded(value, some_row)
        if rebuilt is not value:
            changes[item.name] = rebuilt
    return replace(node, **changes) if changes else node
