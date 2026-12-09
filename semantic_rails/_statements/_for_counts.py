"""The counts of ``for[].passing`` and ``for[].of``: one statement of the call.

It is one of the counts the answer cannot take, listed in ``sql_also`` with
``for`` ``unmatched`` and run after the unmatched-row counts. One statement serves every ``for``
entry of the call: the call's entries, then each entry of a metric the call reads. Each entry's
entities are the ones its own test keeps, the test the answer applies (``for_cte``), not narrowed
by the call's ``where`` or ``by``. The statement's rows are ``(for_entry, for_start, for_count,
for_part)``:

- ``for_part`` 0: the entities that pass; 1: the entities that fail, for an entry an entity with no
  row passes (``= 0``, ``< 1``), counted among the members only; 2: the members, the different
  keys of the table that lists the entity's members (a blank key is no member).
- ``for_start`` is null on the row over the entry's whole scope, which every entry has, so its
  part says which of 0 and 1 the entry counts; when the scope is per period, one more row per
  period that has an entity gives that period's first moment.

An entity with no member table has no ``for_part`` 2 row (``of`` is null), and an entry counted
by its failures then has no passing count either.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from semantic_rails.grammar import ForEntry, names_in
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlInQuery,
    SqlLiteral,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    Statement,
)

from ._context import Ctx
from ._frame import Shape, for_cte
from ._source import Source, _own_table

if TYPE_CHECKING:
    from semantic_rails.call import ParsedCall
    from semantic_rails.package_model import LoadedPackage

# The statement's output columns, in order; none ends in a suffix of the unmatched counts.
FOR_COLUMNS = ("for_entry", "for_start", "for_count", "for_part")
PASSING, FAILING, MEMBERS = 0, 1, 2


def for_entries(package: LoadedPackage, call: ParsedCall) -> list[ForEntry]:
    """Every ``for`` entry the answer applies, in the order ``for[]`` lists them: the call's,
    then each entry of a metric the call reads, once."""
    entries: list[ForEntry] = list(call.for_)
    metrics = {name: metric.tree for name, metric in package.metrics.items()}
    for metric in call.read_metrics:
        for name in names_in(metric.formula, metrics):
            defined = package.metrics.get(name)
            for entry in () if defined is None else defined.for_:
                if all(entry is not seen for seen in entries):
                    entries.append(entry)
    return entries


def for_counts(ctx: Ctx) -> Statement | None:
    """The one statement that counts every entry's passing entities and members; None when the
    call applies no ``for`` entry."""
    entries = for_entries(ctx.package, ctx.call)
    if not entries:
        return None
    shape = Shape((), ctx.call_window(), ctx.grain, ())
    ctes: list[SqlCte] = []
    branches: list[SqlSelect] = []
    parts: list[tuple[SqlSelect, tuple[str, ...]]] = []
    for index, entry in enumerate(entries):
        cte, passing, by_period = for_cte(ctx, shape, entry)
        ctes.append(cte)
        members = _members(ctx, entry.entity)
        part = PASSING if passing else FAILING
        kept: list[SqlExpr] = []
        if not passing and members is not None:
            kept.append(SqlInQuery(SqlIdentifier([cte.name, "k0"]), members))
        own = [_count(ctx, index, cte.name, part, kept, by_period=False)]
        if by_period:
            own.append(_count(ctx, index, cte.name, part, kept, by_period=True))
        if members is not None:
            own.append(_members_count(ctx, index, members))
        branches += own
        # what this entry reads feeds the columns it narrows, and no other
        alone = ctx.name("for_entry")
        lineage = SqlSelect(
            select=[SqlField(SqlIdentifier([alone, name]), name) for name in FOR_COLUMNS],
            from_table=SqlTableRef(alone, alone),
            ctes=[cte, SqlCte(alone, SqlSetQuery("UNION ALL", own))],
        )
        parts.append((lineage, _narrowed(ctx, entry)))
    union = ctx.name("for_counts")
    ctes.append(SqlCte(union, SqlSetQuery("UNION ALL", branches)))
    query = SqlSelect(
        select=[SqlField(SqlIdentifier([union, name]), name) for name in FOR_COLUMNS],
        from_table=SqlTableRef(union, union),
        ctes=ctes,
    )
    return Statement(frozenset({"unmatched"}), query, parts=tuple(parts))


def _count(
    ctx: Ctx, index: int, name: str, part: int, kept: list[SqlExpr], *, by_period: bool
) -> SqlSelect:
    """The different entities of one entry's CTE: over its whole scope, or per period."""
    entity = SqlIdentifier([name, "k0"])
    period: SqlExpr = SqlIdentifier([name, "k1"]) if by_period else _no_period(ctx)
    return SqlSelect(
        select=[
            SqlField(SqlLiteral(index), FOR_COLUMNS[0]),
            SqlField(period, FOR_COLUMNS[1]),
            SqlField(SqlCall("COUNT", [entity], distinct=True), FOR_COLUMNS[2]),
            SqlField(SqlLiteral(part), FOR_COLUMNS[3]),
        ],
        from_table=SqlTableRef(name, name),
        where=list(kept),
        group_by=[period] if by_period else [],
    )


def _members_count(ctx: Ctx, index: int, members: SqlSelect) -> SqlSelect:
    """How many members the entity has: the different keys of its member table."""
    name = ctx.name("for_members")
    return SqlSelect(
        select=[
            SqlField(SqlLiteral(index), FOR_COLUMNS[0]),
            SqlField(_no_period(ctx), FOR_COLUMNS[1]),
            SqlField(SqlCall("COUNT", [SqlIdentifier([name, "k"])], distinct=True), FOR_COLUMNS[2]),
            SqlField(SqlLiteral(MEMBERS), FOR_COLUMNS[3]),
        ],
        from_table=SqlTableRef(name, name),
        ctes=[SqlCte(name, members)],
    )


def _members(ctx: Ctx, entity: str) -> SqlSelect | None:
    """The keys of the table that lists the entity's members, read through the caller's
    condition; None when the entity has no such table or its key has several columns."""
    model = _own_table(ctx, entity)
    if model is None:
        return None
    key = ctx.entity_key(model, entity)
    if key is None or len(key) != 1:
        return None
    source = Source(ctx, model)
    source.apply_view(None)
    column = source.column(key[0])
    return source.select(
        [SqlField(column, "k")], where=[SqlBinary(column, "IS NOT", SqlLiteral(None))]
    )


def _no_period(ctx: Ctx) -> SqlExpr:
    """A blank period typed as a moment, so every warehouse reads the union's column as one."""
    return ctx.dialect.timestamp_cast(SqlLiteral(None))


def _narrowed(ctx: Ctx, entry: ForEntry) -> tuple[str, ...]:
    """The value columns an entry narrows: every one for a call's entry, for a metric's own
    entry the columns that read that metric; its reads (the member table's key among them)
    join their lineage and no other's."""
    if any(entry is own for own in ctx.call.for_):
        return tuple(metric.name for metric in ctx.call.metrics)
    metrics = {name: metric.tree for name, metric in ctx.package.metrics.items()}
    return tuple(
        metric.name
        for metric in ctx.call.metrics
        if any(
            any(entry is own for own in ctx.package.metrics[name].for_)
            for name in names_in(metric.formula, metrics)
            if name in ctx.package.metrics
        )
    )
