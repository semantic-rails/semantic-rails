"""On ClickHouse the rows a view shows are read in a step of their own, before a test computes.

ClickHouse computes a value once for all the steps of a statement that need it, in the first of
them. A value in a WHERE and again in the list is then computed for every row the WHERE reads,
whatever ``CASE`` stands around it, so the ``CASE`` that shows a row (``_shown``) does not say which
rows it is computed for. Under row conditions a SELECT whose WHERE computes is written as two:

- ``<table>_shown`` lists the columns the SELECT reads, of the rows that its joins, the view's tests
  and every test on the short list (``_safe_forms``) keep. It computes nothing a value can stop. It
  ends in a LIMIT that no table reaches, since a warehouse moves no test across a LIMIT;
- the SELECT itself reads those rows, with the tests that are left.

Every other warehouse is given the statement as it was built.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from semantic_rails.dialects import ClickHouseDialect
from semantic_rails.sql_ast import (
    SqlCte,
    SqlField,
    SqlIdentifier,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    field_names,
    relation_names,
    sql_nodes,
)

from ._context import Ctx, ViewTest
from ._equi import _fresh, _rebuild
from ._safe_forms import Names, needs
from ._shown import mapped
from ._source import conditions_on

_EVERY_ROW = 2**63 - 1


def rows_first(ctx: Ctx, query: Any) -> Any:
    """``query`` with each SELECT that tests a computed value beside the view's tests written as
    two (the module's docstring says how)."""
    if not isinstance(ctx.dialect, ClickHouseDialect):
        return query
    ctes = {node.name: node for node in sql_nodes(query) if isinstance(node, SqlCte)}
    names = relation_names(query)
    return _rebuild(query, lambda select: _select(ctx, select, ctes, names))


def _select(ctx: Ctx, select: SqlSelect, ctes: Mapping[str, SqlCte], taken: set[str]) -> SqlSelect:
    counted = select.from_table
    model = ctx.aliases.get(counted.alias or "") if isinstance(counted, SqlTableRef) else None
    if model is None or not conditions_on(ctx, model):
        return select
    names = Names(ctx, select, ctes)
    first = [t for t in select.where if isinstance(t, ViewTest) or _listed(ctx, t, names)]
    if len(first) == len(select.where):
        return select
    name = _fresh(taken, f"{model}_shown")
    aliases = names.tables.keys() | names.relations.keys()
    columns: dict[tuple[tuple[str, ...], bool], str] = {}
    called: set[str] = set()  # the names given, in lower case

    def over(node: Any, own: frozenset[str] = frozenset()) -> Any:
        """``node`` with each column of the SELECT's tables read from ``name``. A query inside it
        reads its ``own`` tables, which may be a relation of the same name."""
        if isinstance(node, SqlIdentifier):
            place = tuple(node.parts)
            if len(place) != 2 or place[0] not in aliases or place[0] in own:
                return node
            key = (place, node.quoted)
            if key not in columns:
                taken_by_another = place[1].lower() in called
                columns[key] = _fresh(called, place[1]) if taken_by_another else place[1]
                called.add(columns[key].lower())
            return SqlIdentifier([name, columns[key]])
        if isinstance(node, SqlSelect):
            tables = [node.from_table, *(join.table for join in node.joins)]
            own |= {t.alias or t.name for t in tables if isinstance(t, SqlTableRef)}
        return mapped(node, lambda part: over(part, own))

    left = [test for test in select.where if test not in first]
    outer = over(replace(select, from_table=None, joins=[], where=left, ctes=[]))
    listed = [
        SqlField(SqlIdentifier(list(place), quoted=is_quoted), alias)
        for (place, is_quoted), alias in columns.items()
    ]
    rows = SqlSelect(
        listed or [SqlField(SqlLiteral(1), "one")],
        counted,
        joins=select.joins,
        where=first,
        limit=_EVERY_ROW,
    )
    made: SqlSelect = replace(
        outer, from_table=SqlTableRef(name, name), ctes=[*select.ctes, SqlCte(name, rows)]
    )
    return made


def _listed(ctx: Ctx, test: Any, names: Names) -> bool:
    """Whether each operation of ``test`` is on the short list, for columns of the types that are
    read before the statement runs."""
    for node in sql_nodes(test, descend_into_queries=False):
        if field_names(node) is None or isinstance(node, SqlIdentifier | SqlLiteral | SqlSelect):
            continue
        found = needs(ctx.dialect, node, names)
        if found is None or not found <= ctx.relied_on:
            return False
    return True
