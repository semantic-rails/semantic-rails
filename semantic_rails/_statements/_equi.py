"""A left join ClickHouse 24.8 can run, for a lookup whose condition compares the two sides with
more than equality: a dated table read at a moment.

ClickHouse takes only equalities between the two sides in a join's ``ON`` under
``join_use_nulls = 1``, which every statement sets. So such a join is
rewritten, on ClickHouse only, into one that compares by equality alone, with the same rows:

- ``<name>_moments``: each different value the left side carries into the join (the key, the
  moment), read from the same tables and lookups as the statement, before the join;
- ``<name>_matches``: each such value with the rows of the looked-up table its whole condition
  keeps, the comparisons other than equality now within one side;
- the join itself reads ``<name>_matches`` on equality to those values (a blank moment equal to a
  blank one), as a left join, so a row that finds nothing is kept and reads blank, and a row that
  two versions cover lands once with each, as before.

Every other warehouse is given the statement as it was built.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields, is_dataclass, replace
from typing import Any

from semantic_rails.dialects import SqlDialect
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlJoin,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    boolean_chain,
    field_names,
    sql_nodes,
)


def equal_joins(query: Any, dialect: SqlDialect, *, scoped: bool = False) -> Any:
    """``query`` with every left join that compares its sides other than by equality rewritten
    as one that compares them by equality alone (the module's docstring says how)."""
    names = _names(query)
    return _rebuild(query, lambda select: _select(select, dialect, names, scoped))


def _rebuild(node: Any, on_select: Callable[[SqlSelect], SqlSelect]) -> Any:
    """``node`` with each SELECT in it, innermost first, replaced by ``on_select`` of it."""
    if isinstance(node, list):
        return [_rebuild(item, on_select) for item in node]
    if isinstance(node, tuple):
        return tuple(_rebuild(item, on_select) for item in node)
    names = field_names(node)
    if names is None:
        return node
    changes = {}
    for name in names:
        value = getattr(node, name)
        rebuilt = _rebuild(value, on_select)
        if rebuilt is not value:
            changes[name] = rebuilt
    built = replace(node, **changes) if changes else node
    return on_select(built) if isinstance(built, SqlSelect) else built


def _names(query: Any) -> set[str]:
    """Every alias and CTE name the statement uses, so a new one is like none of them."""
    found: set[str] = set()
    for node in sql_nodes(query):
        if isinstance(node, SqlTableRef):
            # a table's schema or database too, which a CTE of that name would hide
            found |= {node.name, node.alias, *node.name.split(".")}
        elif isinstance(node, SqlCte):
            found.add(node.name)
    return {name.lower() for name in found}


def _fresh(names: set[str], stem: str) -> str:
    number = 1
    while f"{stem}_{number}".lower() in names:
        number += 1
    name = f"{stem}_{number}"
    names.add(name.lower())
    return name


def _conjuncts(expr: SqlExpr | None) -> list[SqlExpr]:
    if isinstance(expr, SqlBinary) and expr.op == "AND":
        return _conjuncts(expr.left) + _conjuncts(expr.right)
    return [] if expr is None else [expr]


def _aliases(expr: Any) -> set[str]:
    """The aliases an expression reads in its own scope (not inside a subquery of it)."""
    return {
        node.parts[0]
        for node in sql_nodes(expr, descend_into_queries=False)
        if isinstance(node, SqlIdentifier) and len(node.parts) == 2
    }


def _select(select: SqlSelect, dialect: SqlDialect, names: set[str], scoped: bool) -> SqlSelect:
    joins = list(select.joins)
    ctes = list(select.ctes)
    for index, join in enumerate(joins):
        if join.join_type != "LEFT" or not isinstance(join.table, SqlTableRef):
            continue
        right = join.table.alias or join.table.name
        left = _left_aliases(select, index)
        equal, mixed, own = [], [], []
        for test in _conjuncts(join.on):
            read = _aliases(test)
            if read <= {right}:
                own.append(test)
            elif _equal_across(test, right, left):
                equal.append(test)
            else:
                mixed.append(test)
        if not mixed or not any(isinstance(t, SqlBinary) and t.op == "=" for t in equal):
            continue  # nothing to rewrite, or no plain equality to tell a match by
        rewritten = _rewrite(select, index, right, equal, mixed, own, dialect, names, scoped)
        ctes += rewritten[0]
        joins[index] = rewritten[1]
        select = replace(select, joins=joins, ctes=ctes)
    return select


def _left_aliases(select: SqlSelect, index: int) -> set[str]:
    tables = [select.from_table, *(join.table for join in select.joins[:index])]
    return {t.alias or t.name for t in tables if isinstance(t, SqlTableRef)}


# The comparisons ClickHouse takes between the two sides of a join: equality, blank-safe or not.
_EQUAL = frozenset({"=", "<=>", "IS NOT DISTINCT FROM"})


def _equal_across(test: SqlExpr, right: str, left: set[str]) -> bool:
    """``<right side> = <left side>``, either way round."""
    if not isinstance(test, SqlBinary) or test.op not in _EQUAL:
        return False
    sides = (_aliases(test.left), _aliases(test.right))
    return (sides[0] == {right} and bool(sides[1]) and sides[1] <= left) or (
        sides[1] == {right} and bool(sides[0]) and sides[0] <= left
    )


def _scope_moments(select: SqlSelect, index: int) -> tuple[list[SqlJoin], list[SqlExpr]]:
    """Keep the filters on this second read of the left rows, with the lookups they need.

    A lookup used by a filter may be planned after the dated lookup. Only a LEFT equality
    lookup independent of the dated table can be brought across it. A condition that needs
    the dated table cannot constrain this read, so the final statement check still refuses
    a conditioned source if its condition is missing here.
    """
    available = _left_aliases(select, index)
    independent: list[tuple[str, SqlJoin]] = []
    for join in select.joins[index + 1 :]:
        if join.join_type != "LEFT" or not isinstance(join.table, SqlTableRef):
            continue
        alias = join.table.alias or join.table.name
        if all(
            _aliases(test) <= {alias} or _equal_across(test, alias, available)
            for test in _conjuncts(join.on)
        ):
            independent.append((alias, join))
            available.add(alias)
    where = [test for test in select.where if _aliases(test) <= available]
    needed = {alias for test in where for alias in _aliases(test)}
    later = []
    for alias, join in reversed(independent):
        if alias in needed:
            later.append(join)
            needed.update(_aliases(join.on))
    return [*select.joins[:index], *reversed(later)], where


def _rewrite(
    select: SqlSelect,
    index: int,
    right: str,
    equal: list[SqlExpr],
    mixed: list[SqlExpr],
    own: list[SqlExpr],
    dialect: SqlDialect,
    names: set[str],
    scoped: bool,
) -> tuple[list[SqlCte], SqlJoin]:
    join = select.joins[index]
    assert isinstance(join.table, SqlTableRef)
    moments_name = _fresh(names, f"{right}_moments")
    matches_name = _fresh(names, f"{right}_matches")
    carried: list[SqlExpr] = []  # the left side's values, each once: column v<i>

    def value(expr: SqlExpr) -> SqlIdentifier:
        texts = [repr(c) for c in carried]
        if repr(expr) not in texts:
            carried.append(expr)
            texts.append(repr(expr))
        return SqlIdentifier([moments_name, f"v{texts.index(repr(expr))}"])

    def inside(expr: Any) -> Any:
        """``expr`` with each part read only from the left side replaced by its value."""
        read = _aliases(expr)
        if read and right not in read:
            return value(expr)
        if not is_dataclass(expr) or isinstance(expr, type | SqlIdentifier | SqlSelect):
            return expr
        changes = {}
        for item in fields(expr):
            part = getattr(expr, item.name)
            if isinstance(part, list):
                new = [inside(p) for p in part]
            elif is_dataclass(part) and not isinstance(part, type):
                new = inside(part)
            else:
                continue
            changes[item.name] = new
        return replace(expr, **changes)

    pairs: list[tuple[SqlExpr, str, SqlExpr]] = []  # right side, comparison, left side
    for test in equal:
        assert isinstance(test, SqlBinary)
        if _aliases(test.left) == {right}:
            pairs.append((test.left, test.op, test.right))
        else:
            pairs.append((test.right, test.op, test.left))
    matched_on: list[SqlExpr] = [SqlBinary(r, op, value(left)) for r, op, left in pairs]
    compared = [inside(test) for test in mixed]
    moment_joins = list(select.joins[:index])
    moment_where: list[SqlExpr] = []
    if scoped:
        moment_joins, moment_where = _scope_moments(select, index)
    moments = SqlSelect(
        select=[SqlField(c, f"v{i}") for i, c in enumerate(carried)],
        from_table=select.from_table,
        joins=moment_joins,
        where=moment_where,
        distinct=True,
    )
    columns = sorted(
        {
            node.parts[1]
            for node in sql_nodes(select)
            if isinstance(node, SqlIdentifier) and len(node.parts) == 2 and node.parts[0] == right
        }
    )
    plain = next(r for r, op, _ in pairs if op == "=")
    found = SqlBinary(plain, "IS NOT", SqlLiteral(None))
    if scoped:
        # Visibility belongs on the join that reads the physical table.
        matched_on.extend(own)
    else:
        compared.extend(own)
    matches = SqlSelect(
        select=[SqlField(SqlIdentifier([right, c]), c) for c in columns]
        + [
            SqlField(SqlIdentifier([moments_name, f"v{i}"]), f"sr_v{i}")
            for i in range(len(carried))
        ],
        from_table=SqlTableRef(moments_name, moments_name),
        joins=[SqlJoin("LEFT", join.table, boolean_chain("AND", matched_on))],
        where=[found, *compared],
    )
    back = [
        dialect.null_safe_eq(SqlIdentifier([right, f"sr_v{i}"]), c) for i, c in enumerate(carried)
    ]
    new_join = SqlJoin("LEFT", SqlTableRef(matches_name, right), boolean_chain("AND", back))
    return [SqlCte(moments_name, moments), SqlCte(matches_name, matches)], new_join
