"""semantic_rails.lineage: physical lineage of a statement and of a call.

One walk over a statement's compiled SQL tree resolves every name the way SQL does and
gives each warehouse table the statement reads, as the SQL names it, with the columns read; the
same walk gives each output column the table columns that feed it. It never parses SQL text, never
reads the package and never trusts the compiler's own source tags.

How a name resolves:
- A FROM or JOIN item is a table unless it names, unqualified, a CTE written before it in its own
  WITH or an enclosing one. A CTE sees the CTEs written before it.
- A qualified column belongs to whatever its qualifier names in the nearest enclosing FROM: the
  select's own items first, then those of each select around it (a subquery sees the tables around
  it); a qualifier that names two items of one FROM is ambiguous. A join condition sees only the
  items joined so far. An unqualified column belongs to the one item of the nearest scope that can
  hold it; in ORDER BY an output column's alias comes first, as SQL reads it.
- A name that resolves to nothing, or to two items at once, is an engine fault: ``ValueError``,
  and the statement is never sent.

What feeds an output column: the columns its own expression reads,
and every column read to decide which rows reach it: the select's join conditions, WHERE, HAVING
and QUALIFY, and, through a CTE it reads from, that CTE's own. A grouping key feeds its own column,
not the others.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from semantic_rails.sql_ast import (
    SqlIdentifier,
    SqlLiteral,
    SqlSelect,
    SqlSetQuery,
    SqlTableFunction,
    SqlTableRef,
    StatementSet,
    field_names,
)

# One table column read: (the table as the SQL names it, the column).
_Column = tuple[str, str]
_Reads = frozenset[_Column]
# Where in a select a name sits: ORDER BY reads an output alias first; GROUP BY, HAVING and
# QUALIFY read a column of a FROM item first and an output alias after it.
_Clause = Literal["plain", "grouping", "order"]
_NONE: _Reads = frozenset()
# The mark of a table read with no column named (``SELECT count(1) FROM t``): the table is listed,
# with no column.
_TABLE = ""


@dataclass(frozen=True)
class CallLineage:  # in lineage.py; the reply's two lineage fields
    tables_read: dict[str, list[str]]
    physical_lineage: dict[str, dict[str, list[str]]]


def physical_lineage(statement: Any) -> dict[str, frozenset[str]]:
    """Each warehouse table one statement reads, as the SQL names it, with the columns read.
    Tables come in name order."""
    return _by_table(_query(statement, {}, None).reads)


def call_lineage(statements: StatementSet) -> CallLineage:
    """The reply's two lineage fields.

    ``tables_read`` is ``physical_lineage`` merged over the answer and every statement of the set.
    ``physical_lineage`` gives each result column, in the answer's order, what feeds it: in the
    answer and the page, the columns of its own expression and those that decide which rows reach
    it; a ``total`` or ``data_through`` statement feeds the result columns it is about. A
    ``data_through`` statement is about measures; a measure that is not itself a result column
    feeds the result columns that read its table. Whatever a statement reads that no result column
    holds yet (the row count, the column summaries and the unmatched counts read the answer's own
    rows) feeds each result column that reads its table, or every result column when none does,
    so the union of ``physical_lineage`` equals ``tables_read``.
    """
    names = statements.governed_names
    answer = _query(statements.before_show or statements.answer, {}, None)
    if len(answer.columns) != len(names):
        raise ValueError("the answer's output columns are not the result columns")
    feeds: dict[str, set[_Column]] = {
        name: set(cols) for name, cols in zip(names, answer.columns, strict=True)
    }
    read = set(answer.reads)
    later: list[_Reads] = []
    for statement in statements.statements:
        out = _query(statement.tree, {}, None)
        read |= out.reads
        if out.names == names and statement.purposes & {"answer", "page"}:
            for name, cols in zip(names, out.columns, strict=True):
                feeds[name] |= cols
            continue
        about = [a for a in statement.about if a in feeds]
        if "total" in statement.purposes:
            # the ungrouped statement: each result column is fed by its own output column, a
            # per statistic's count of members included
            for output, cols in zip(out.names, out.columns, strict=True):
                name = output.removesuffix("#members")
                if name in about:
                    feeds[name] |= cols
            continue
        for tree, fed in statement.parts:
            part = _query(tree, {}, None)
            for name in fed:
                if name in feeds:
                    feeds[name] |= part.reads
        for name in about:
            feeds[name] |= out.reads
        if "data_through" in statement.purposes and len(about) < len(statement.about):
            later.append(out.reads)
    tables_of = {name: {table for table, _ in cols} for name, cols in feeds.items()}
    for reads in later:
        _spread(feeds, tables_of, reads)
    held = set().union(*feeds.values()) if feeds else set()
    _spread(feeds, tables_of, read - held)
    return CallLineage(
        tables_read=_sorted(read),
        physical_lineage={name: _sorted(feeds[name]) for name in names},
    )


def _spread(
    feeds: dict[str, set[_Column]], tables_of: Mapping[str, set[str]], reads: Iterable[_Column]
) -> None:
    """Each column to the result columns that read its table, or to all when none does."""
    for table, column in reads:
        targets = [name for name, tables in tables_of.items() if table in tables] or list(feeds)
        for name in targets:
            feeds[name].add((table, column))


def _by_table(reads: Iterable[_Column]) -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = {}
    for table, column in reads:
        columns = out.setdefault(table, set())
        if column != _TABLE:
            columns.add(column)
    return {table: frozenset(out[table]) for table in sorted(out)}


def _sorted(reads: Iterable[_Column]) -> dict[str, list[str]]:
    return {table: sorted(columns) for table, columns in _by_table(reads).items()}


# ---------------------------------------------------------------- the walk
@dataclass(frozen=True)
class _Output:
    """What one query gives the query around it."""

    names: tuple[str, ...]  # its output columns, in order
    columns: tuple[_Reads, ...]  # for each output column, what feeds it
    rows: _Reads  # what decides which rows it gives
    reads: _Reads  # every table column it reads anywhere


@dataclass(frozen=True)
class _Item:
    """One FROM or JOIN item of a select: a warehouse table, or a CTE or series by its columns."""

    name: str  # the name a qualifier uses: the alias, or the item's own name
    table: str | None  # the warehouse table; None for a CTE or a series
    columns: Mapping[str, _Reads] | None  # a CTE's or a series' output columns; None for a table
    rows: _Reads  # what decides which rows a CTE gives


@dataclass(frozen=True)
class _Scope:
    items: tuple[_Item, ...]
    aliases: Mapping[str, _Reads]  # the select's output columns, for ORDER BY and GROUP BY
    outer: _Scope | None


def _query(query: Any, ctes: Mapping[str, _Output], outer: _Scope | None) -> _Output:
    if isinstance(query, SqlSetQuery):
        return _set_query(query, ctes, outer)
    if isinstance(query, SqlSelect):
        return _select(query, ctes, outer)
    raise ValueError(f"{type(query).__name__} is not a query")


def _set_query(query: SqlSetQuery, ctes: Mapping[str, _Output], outer: _Scope | None) -> _Output:
    branches = [_select(branch, ctes, outer) for branch in query.queries]
    if not branches:
        raise ValueError("a set query holds no query")
    width = len(branches[0].names)
    if any(len(branch.names) != width for branch in branches):
        raise ValueError("the branches of a set query differ in width")
    # A branch feeds a column only where it gives that column a value: a branch that writes a
    # bare NULL for a column (a side-by-side part of another measure) neither feeds it nor
    # decides its rows. Each column carries the rows of the branches that feed it.
    columns = tuple(
        frozenset().union(
            *(
                b.columns[i]
                for b, q in zip(branches, query.queries, strict=True)
                if not _blank(q.select[i].expression)
            )
        )
        for i in range(width)
    )
    return _Output(
        branches[0].names,
        columns,
        frozenset(),
        frozenset().union(*(b.reads for b in branches)),
    )


def _blank(expression: Any) -> bool:
    return isinstance(expression, SqlLiteral) and expression.value is None


def _select(select: SqlSelect, ctes: Mapping[str, _Output], outer: _Scope | None) -> _Output:
    reads: set[_Column] = set()
    visible = dict(ctes)
    for cte in select.ctes:
        out = _query(cte.query, visible, outer)
        reads |= out.reads
        visible[cte.name] = out
    rows: set[_Column] = set()
    joined: list[tuple[Any, Any, bool]] = (
        [] if select.from_table is None else [(select.from_table, None, False)]
    )
    joined += [(join.table, join.on, join.join_type == "LEFT") for join in select.joins]
    items: list[_Item] = []
    optional: list[tuple[_Item, _Reads]] = []
    for source, on, left in joined:
        item, item_reads = _item(source, visible, _Scope(tuple(items), {}, outer))
        if any(seen.name == item.name for seen in items):
            raise ValueError(f"{item.name} names two items of one FROM")
        items.append(item)
        reads |= item_reads
        decides = set(item.rows)
        if item.table is not None:  # its rows reach the select even when no column is named
            decides.add((item.table, _TABLE))
        if on is not None:  # a join condition sees only the items joined so far
            decides |= _expression(on, _Scope(tuple(items), {}, outer), visible, "plain")
        if left:
            # A left join keeps every row of the items before it: it decides the rows only of
            # the columns that read it, and of all when the select filters or groups by it.
            optional.append((item, frozenset(decides)))
            reads |= decides
        else:
            rows |= decides
    scope = _Scope(tuple(items), {}, outer)
    for condition in select.where:
        rows |= _expression(condition, scope, visible, "plain")
    values = [_expression(f.expression, scope, visible, "plain") for f in select.select]
    names = tuple(f.alias for f in select.select)
    scope = _Scope(scope.items, dict(zip(names, values, strict=True)), scope.outer)
    for condition in [*select.having, *select.qualify]:
        rows |= _expression(condition, scope, visible, "grouping")
    grouping: set[_Column] = set()
    for key in select.group_by:
        grouping |= _expression(key, scope, visible, "grouping")
    reads |= grouping
    for order in select.order_by:
        reads |= _expression(order.expression, scope, visible, "order")
    for value in values:
        reads |= value
    rows = set(_joined(frozenset(rows | grouping), optional)) - (grouping - rows)
    reads |= rows
    fixed = frozenset(rows)
    columns = tuple(_joined(value | fixed, optional) for value in values)
    return _Output(names, columns, fixed, frozenset(reads))


def _joined(reads: _Reads, optional: Sequence[tuple[_Item, _Reads]]) -> _Reads:
    """``reads`` with what decides the rows of every left-joined item it reads, and of the
    items those join on, until nothing more is added."""
    out = set(reads)
    left = list(optional)
    changed = True
    while changed:
        changed = False
        for entry in list(left):
            item, decides = entry
            if _touches(out, item):
                out |= decides
                left.remove(entry)
                changed = True
    return frozenset(out)


def _touches(reads: set[_Column], item: _Item) -> bool:
    if item.table is not None:
        return any(table == item.table and column != _TABLE for table, column in reads)
    assert item.columns is not None
    held = frozenset().union(*item.columns.values()) if item.columns else _NONE
    return bool(reads & held)


def _item(source: Any, ctes: Mapping[str, _Output], scope: _Scope) -> tuple[_Item, _Reads]:
    """One FROM or JOIN item, and what reading it reads (a series' arguments)."""
    if isinstance(source, SqlTableRef):
        name = source.alias or source.name
        cte = ctes.get(source.name) if "." not in source.name else None
        if cte is None:
            grain = (
                frozenset((source.name, c) for c in source.distinct) if source.distinct else _NONE
            )
            return _Item(name, source.name, None, grain), _NONE
        return _Item(name, None, dict(zip(cte.names, cte.columns, strict=True)), cte.rows), _NONE
    if isinstance(source, SqlTableFunction):
        args = _expression([source.args, source.named_args], scope, ctes, "plain")
        name = source.alias or source.name
        return _Item(name, None, {column: args for column in source.columns}, args), args
    raise ValueError(f"{type(source).__name__} is not a FROM item")


def _expression(node: Any, scope: _Scope, ctes: Mapping[str, _Output], clause: _Clause) -> _Reads:
    """Every table column an expression reads; a subquery inside it sees this scope."""
    reads: set[_Column] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, list | tuple):
            stack.extend(current)
        elif isinstance(current, SqlIdentifier):
            reads |= _resolve(current.parts, scope, clause)
        elif isinstance(current, SqlSelect | SqlSetQuery):
            reads |= _query(current, ctes, scope).reads
        elif (names := field_names(current)) is not None:
            stack.extend(getattr(current, name) for name in names)
    return frozenset(reads)


def _resolve(parts: Sequence[str], scope: _Scope, clause: _Clause) -> _Reads:
    """The table columns one name reads, resolved the way SQL resolves it."""
    if not parts or any(not part for part in parts):
        raise ValueError("an empty name")
    column = parts[-1]
    if len(parts) == 1:
        return _unqualified(column, scope, clause)
    qualifier = ".".join(parts[:-1])
    at: _Scope | None = scope
    while at is not None:
        named = [item for item in at.items if _names(item, qualifier)]
        if len(named) > 1:
            raise ValueError(f"{qualifier} names more than one item of its FROM")
        if named:
            return _column_of(named[0], column)
        at = at.outer
    raise ValueError(f"{qualifier}.{column} names no item of its FROM")


def _names(item: _Item, qualifier: str) -> bool:
    if item.name == qualifier:
        return True
    return (
        item.table is not None
        and item.name == item.table
        and (item.table.rsplit(".", 1)[-1] == qualifier)
    )


def _column_of(item: _Item, column: str) -> _Reads:
    if item.table is not None:
        return frozenset({(item.table, column)})
    assert item.columns is not None
    if column not in item.columns:
        raise ValueError(f"{item.name} has no column {column}")
    return item.columns[column]


def _unqualified(column: str, scope: _Scope, clause: _Clause) -> _Reads:
    if column == "*":
        raise ValueError("a star reads every column; lineage reads none")
    if clause == "order" and column in scope.aliases:
        return scope.aliases[column]
    at: _Scope | None = scope
    while at is not None:
        known = [i for i in at.items if i.columns is not None and column in i.columns]
        tables = [i for i in at.items if i.table is not None]
        if len(known) == 1 and not tables:
            return _column_of(known[0], column)
        if len(known) > 1 or (known and tables):
            raise ValueError(f"{column} could be read from more than one item of its FROM")
        if at is scope and clause == "grouping" and column in scope.aliases:
            return scope.aliases[column]
        if len(tables) == 1:
            return _column_of(tables[0], column)
        if tables:
            raise ValueError(f"{column} could be read from more than one item of its FROM")
        at = at.outer
    raise ValueError(f"{column} names no column of any FROM around it")
