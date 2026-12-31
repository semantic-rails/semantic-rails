"""The statement that computes, before the answer, each value the call computes.

A warehouse chooses the order in which it tests, joins and computes, and it chooses by what a whole
table holds. Whether an answer meets a value that cannot be computed (a text cast to a number, a
number out of range) would follow from that choice. Under row conditions a reply depends on nothing
but the rows the caller may see, so one statement runs first (purpose ``computed_values``) and
computes every such value of the call, its checks included. When it fails, the call fails. When it
does not, no value the call computes can.

The rule has one form, for every operation of every statement:

- it is on the short list of what no value can stop (``_safe_forms``); or
- it is computed first, for every row there is where it stands:

  - from a row of a table, over every row of the counted table the caller may see, whatever the
    call's window and conditions, and over every such row of a table looked up (of one with no
    condition that is not shared, those the rows shown lead to);
  - from groups, or from what a statement made of them, over the statement's own groups, before
    any condition on them; or

- the call is refused. So it is with a test that decides which rows there are, a join's or the
  view's own: it is made for every row, hidden or not, and nothing in it can be computed first.

The statement is read off the finished trees, so it holds what they compute, whoever wrote it. Each
operation is a column of its own, so none is skipped because the operation around it needs no value,
and it is computed as the statement writes it: inside the ``CASE`` that shows the row (``_shown``),
and inside those the package and the builder wrote. One that stands in several places is computed on
every way to it through those (``_Part``), but in a package of another zone than UTC not on a way
whose rows all take another way to it too (``_widest``).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

from semantic_rails.dialects import SqlDialect
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlInQuery,
    SqlJoin,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    Statement,
    field_names,
    sql_nodes,
)

from ._context import Ctx, Unsupported, ViewTest
from ._safe_forms import (
    AROUND_A_CALL,
    Names,
    Need,
    decides,
    is_moment,
    is_number,
    is_test,
    name_of,
    needs,
    relied,
)
from ._shown import aggregates, aliases_in, blank_on_blank, is_aggregate, mapped
from ._source import MARK, Source, conditions_on, seen_alone

_NOT_FIRST = (
    "This call needs a value that cannot be computed before the rows are read, so it is not "
    "answered under a caller's row conditions."
)
_DECIDES = (
    "This call joins or tests rows by a value that is computed or converted, so it is not "
    "answered under a caller's row conditions. Join and test by columns the tables hold."
)


@dataclass(frozen=True)
class _Step:
    """A place inside a CASE: none of ``before`` holds, and ``test`` does (None: its ELSE)."""

    before: tuple[SqlExpr, ...]
    test: SqlExpr | None

    @cached_property
    def reads(self) -> list[str]:
        """The aliases its tests read."""
        return aliases_in(self)

    @cached_property
    def of_groups(self) -> bool:
        return aggregates(self)

    def around(self, expr: SqlExpr) -> SqlExpr:
        whens = [SqlCaseWhen(test, SqlLiteral(None)) for test in self.before]
        if self.test is None:
            return SqlCase(whens, expr)
        return SqlCase([*whens, SqlCaseWhen(self.test, expr)])


@dataclass(frozen=True)
class _Part:
    """One operation that is not on the short list, and the way to it through the CASEs around."""

    expr: SqlExpr
    way: tuple[_Step, ...] = ()

    def written(self) -> SqlExpr:
        made = self.expr
        for step in reversed(self.way):
            made = step.around(made)
        return made

    def covers(self, other: _Part) -> bool:
        """Whether this computes the operation of ``other`` wherever ``other`` does: every step of
        its way is one of the other's too, so no row takes the other's way and not this one."""
        return (
            self.expr == other.expr
            and all(step in other.way for step in self.way)
            # both for each row, or both for each group
            and any(s.of_groups for s in self.way) == any(s.of_groups for s in other.way)
        )


@dataclass
class _Rows:
    """The rows of one SELECT with no list, and what is computed for them: for each row, or over
    its groups. The names in both are numbered by where they stand (``_numbered``), so that the
    same rows are the same tree whichever statement they were read off."""

    select: SqlSelect
    grouped: bool
    values: list[SqlExpr] = field(default_factory=list)


@dataclass(frozen=True)
class _Read:
    """Rows by number, and the number of each name."""

    select: SqlSelect
    names: dict[str, str]


class _Computed:
    """Every value the statements of a call compute, and the rows each is computed for."""

    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.rows: list[_Rows] = []
        self.relied_on: set[Need] = set()  # what the short list relies on, for the type check
        self._sources: dict[str, tuple[Source, _Read]] = {}

    # ------------------------------------------------------------ reading the statements
    def read(self, tree: Any) -> None:
        nodes = list(sql_nodes(tree))
        ctes = {n.name: n for n in nodes if isinstance(n, SqlCte)}
        for select in nodes:
            if isinstance(select, SqlSelect):
                self._select(select, ctes)

    def _select(self, select: SqlSelect, ctes: dict[str, SqlCte]) -> None:
        names = Names(self.ctx, select, ctes)
        counted = select.from_table
        others: set[str] = set()  # the tables looked up from the one counted
        if isinstance(counted, SqlTableRef) and counted.alias in names.tables:
            others = set(names.tables) - {counted.alias}
        reads: dict[Any, _Read] = {}
        parts: list[_Part] = []
        for part in self._all_parts(select, names):
            if part not in parts:
                parts.append(part)
        for part in parts:
            made_of = [*aliases_in(part.expr), *(a for step in part.way for a in step.reads)]
            if not (isinstance(counted, SqlTableRef) and all(map(names.holds, made_of))):
                raise Unsupported(None, _NOT_FIRST)
        if self.ctx.zone != "UTC":  # there a clock is read by a CASE on its type, so by many ways
            parts = _widest(parts)
        for part in parts:
            value = _ordered(self.ctx.dialect, part, names)
            if aggregates(value):
                self._of_groups(select, ctes, value)
                continue
            read = aliases_in(part.expr)
            if len(read) == 1 and read[0] in others and self._read_alone(read[0]):
                self._looked_up(read[0], part, names)
                if blank_on_blank(part.expr):
                    continue
                # A row that found none reads blank, which no row of the table shows.
            self._of_rows(select, ctes, value, reads)

    def _all_parts(self, select: SqlSelect, names: Names) -> Iterator[_Part]:
        """What one SELECT computes that is not on the short list."""
        computed = [f.expression for f in select.select] + [o.expression for o in select.order_by]
        computed += [*select.group_by, *select.having]
        deciding = [join.on for join in select.joins if join.on is not None]
        for test in select.where:
            (deciding if isinstance(test, ViewTest) else computed).append(test)
        for expr in computed:
            yield from self._parts(expr, names)
        for test in deciding:
            found = decides(self.ctx.dialect, test, names)
            if found is None:
                raise Unsupported(None, _DECIDES)
            self.relied_on |= found
        for join in select.joins:  # a clock or a date a join reads as a moment
            if join.on is not None:
                yield from self._parts(join.on, names, deciding=True)

    def _parts(
        self, expr: Any, names: Names, way: tuple[_Step, ...] = (), *, deciding: bool = False
    ) -> Iterator[_Part]:
        """The operations of ``expr`` that are not on the short list, the innermost first. An
        aggregate takes its input from every row, whatever a CASE around it says of the group.
        ``deciding`` leaves out a comparison, which ``decides`` has passed."""
        if isinstance(expr, SqlSelect):  # read by itself
            return
        if is_aggregate(expr):
            way = ()

        def inside(part: Any, reached: tuple[_Step, ...]) -> Iterator[_Part]:
            yield from self._parts(part, names, reached, deciding=deciding)

        if isinstance(expr, SqlCase):
            before: tuple[SqlExpr, ...] = ()
            for when in expr.whens:
                reached = (*way, _Step(before, None)) if before else way
                yield from inside(when.condition, reached)
                yield from inside(when.result, (*way, _Step(before, when.condition)))
                before = (*before, when.condition)
            if expr.else_expr is not None:
                yield from inside(expr.else_expr, (*way, _Step(before, None)))
        else:
            reached = way
            operands = list(_operands(expr))
            for i, operand in enumerate(operands):
                yield from inside(operand, reached)
                if isinstance(expr, SqlCall) and name_of(expr) == "COALESCE":
                    blank = [SqlBinary(o, "IS NOT", SqlLiteral(None)) for o in operands[: i + 1]]
                    reached = (*way, _Step(tuple(blank), None))
        if isinstance(expr, SqlIdentifier) or field_names(expr) is None:
            return
        if deciding and (is_test(expr) or isinstance(expr, SqlInQuery)):
            return
        found = needs(self.ctx.dialect, expr, names)
        if found is None:
            yield _Part(expr, way)
        else:
            self.relied_on |= found

    # ------------------------------------------------------------ the rows of each value
    def _of_rows(
        self, select: SqlSelect, ctes: dict[str, SqlCte], value: SqlExpr, reads: dict[Any, _Read]
    ) -> None:
        """A value of a row: for every row the SELECT reads, with no condition but the view's."""
        counted = select.from_table
        if (
            isinstance(counted, SqlTableRef)
            and counted.alias in self.ctx.aliases
            and counted.name not in ctes
            and not self._read_alone(counted.alias)
        ):
            raise Unsupported(None, _NOT_FIRST)
        where = _of_the_view(select)
        joins = _needed(select.joins, [value, *where])
        key = tuple(join.table.alias for join in joins if isinstance(join.table, SqlTableRef))
        if key not in reads:
            made = SqlSelect([], select.from_table, joins=joins, where=where)
            reads[key] = self._numbers(replace(made, ctes=_named_in(made, ctes)))
        self._keep(reads[key].select, self._under(reads[key].names, value))

    def _of_groups(self, select: SqlSelect, ctes: dict[str, SqlCte], value: SqlExpr) -> None:
        """A value of a group, or one computed over several rows: for every group the SELECT makes,
        before a condition on it. The group columns stay listed where they are named by place."""
        by_place = any(isinstance(key, SqlLiteral) for key in select.group_by)
        made = replace(
            select,
            select=select.select if by_place else [],
            having=[],
            order_by=[],
            limit=None,
            offset=None,
            distinct=False,
            ctes=[],
        )
        read = self._numbers(replace(made, ctes=_named_in(made, ctes)))
        self._keep(read.select, self._under(read.names, value))

    def _read_alone(self, alias: str) -> bool:
        return seen_alone(self.ctx, self.ctx.aliases[alias])

    def _looked_up(self, alias: str, part: _Part, names: Names) -> None:
        """A value of a row looked up, for every row of its table the caller may see."""
        model = self.ctx.aliases[alias]
        if model not in self._sources:
            source = Source(self.ctx, model)
            source.apply_view(None)
            self._sources[model] = (source, self._numbers(source.select([])))
        source, read = self._sources[model]
        way = tuple(step for step in part.way if _of_a_row(step, alias))
        value = _renamed(
            _ordered(self.ctx.dialect, replace(part, way=way), names), {alias: source.alias}
        )
        guarded = source.select([SqlField(value, "v")]).select[0].expression
        self._keep(read.select, self._under(read.names, guarded))

    def _keep(self, select: SqlSelect, value: SqlExpr) -> None:
        grouped = bool(aggregates(value))
        same = next((r for r in self.rows if (r.select, r.grouped) == (select, grouped)), None)
        if same is None:
            self.rows.append(same := _Rows(select, grouped))
        if value not in same.values:
            same.values.append(value)

    # ------------------------------------------------------------ names by number
    def _numbers(self, select: SqlSelect) -> _Read:
        names: dict[str, str] = {}
        _numbered(self.ctx, (select.from_table, select.joins, select.where, select.ctes), names)
        return _Read(_renamed(select, names), names)

    def types(self) -> list[tuple[SqlSelect, list[tuple[str, str]]]]:
        """The reads that hold the columns the short list relies on, each as the statement that
        reads the column reaches it, with no row."""
        found: list[tuple[SqlSelect, list[tuple[str, str]]]] = []
        for column in sorted({column for need in self.relied_on for column in relied(need)}):
            names, read = self.ctx.read_at[column]
            where = _of_the_view(names.select)
            joins = _needed(names.select.joins, [read, *where])
            made = SqlSelect([], names.select.from_table, joins=joins, where=where)
            numbers = self._numbers(replace(made, ctes=_named_in(made, names.ctes)))
            listed = self._under(numbers.names, read)
            same = next(
                (each for each in found if replace(each[0], select=[]) == numbers.select), None
            )
            if same is None:
                found.append(same := (replace(numbers.select, select=[]), []))
            same[0].select.append(SqlField(listed, f"v{len(same[1])}"))
            same[1].append(column)
        return found

    def _under(self, names: dict[str, str], expr: Any) -> Any:
        """``expr`` with ``names``, and a number for each it names besides."""
        names = dict(names)
        _numbered(self.ctx, expr, names)
        return _renamed(expr, names)

    # ------------------------------------------------------------ the statement
    def statement(self) -> Statement:
        """One row with the greatest of each value, which no warehouse finds without computing
        every one of them. Nothing reads it but whether it came."""
        self.ctx.fresh()
        shared: dict[str, str] = {}
        ctes: list[SqlCte] = []
        reads: list[SqlSelect] = []
        for rows in self.rows:
            made = _shared(self.ctx, self._listing(rows), ctes, shared)
            reads.append(made)
        if len(reads) == 1:
            return Statement(frozenset({"computed_values"}), replace(reads[0], ctes=ctes))
        names = [self.ctx.name("computed") for _ in reads]
        ctes += [SqlCte(name, read) for name, read in zip(names, reads, strict=True)]
        columns = [(name, f.alias) for name, r in zip(names, reads, strict=True) for f in r.select]
        first, *others = (SqlTableRef(name, name) for name in names)
        tree = SqlSelect(
            [SqlField(SqlIdentifier([n, a]), f"v{i}") for i, (n, a) in enumerate(columns)],
            first,
            joins=[SqlJoin("CROSS", table) for table in others],
            ctes=ctes,
        )
        return Statement(frozenset({"computed_values"}), tree)

    def _listing(self, rows: _Rows) -> SqlSelect:
        """The greatest of each value of ``rows``: of groups, over a SELECT that lists them."""
        if not rows.grouped:
            fields = [SqlField(SqlCall("MAX", [v]), f"v{i}") for i, v in enumerate(rows.values)]
            return named(self.ctx, replace(rows.select, select=fields))
        listed = [SqlField(value, f"computed#{i}") for i, value in enumerate(rows.values)]
        inner = replace(rows.select, select=[*rows.select.select, *listed])
        made = named(self.ctx, inner)
        name = self.ctx.name("groups_computed")
        greatest = [
            SqlField(SqlCall("MAX", [SqlIdentifier([name, f.alias])]), f"v{i}")
            for i, f in enumerate(listed)
        ]
        ctes = [*made.ctes, SqlCte(name, replace(made, ctes=[]))]
        return SqlSelect(greatest, SqlTableRef(name, name), ctes=ctes)


def _widest(parts: Sequence[_Part]) -> list[_Part]:
    """``parts`` without each one that another covers."""
    kept: list[_Part] = []
    for part in parts:
        if not any(other.covers(part) for other in kept):
            kept = [*(other for other in kept if not part.covers(other)), part]
    return kept


def _of_the_view(select: SqlSelect) -> list[SqlExpr]:
    return [test for test in select.where if isinstance(test, ViewTest)]


def _operands(expr: Any) -> Iterator[Any]:
    """The nodes directly under ``expr``; under a window or an ordered aggregate, those its call
    takes, since the call is no operation without it."""
    for name in field_names(expr) or ():
        value = getattr(expr, name)
        for part in value if isinstance(value, list | tuple) else [value]:
            if isinstance(expr, AROUND_A_CALL) and isinstance(part, AROUND_A_CALL | SqlCall):
                yield from _operands(part)
            elif field_names(part) is not None:
                yield part


def _of_a_row(step: _Step, alias: str) -> bool:
    """Whether a CASE around a value of a row looked up tests that row's own columns. One that
    reads another table's, or tells which rows are shown, does not say for which rows of this
    table the value is computed: it is, for every one the caller may see."""
    for node in sql_nodes([*step.before, step.test]):
        if isinstance(node, SqlSelect):
            return False
        if isinstance(node, SqlIdentifier) and (
            node.parts[0] != alias or node.parts[-1] == MARK  # tells which rows are shown
        ):
            return False
    return True


def _needed(joins: Sequence[SqlJoin], read: Sequence[Any]) -> list[SqlJoin]:
    """The joins that ``read`` reads a column of, and those they are joined by themselves, each
    keeping the rows that find none. A join that adds rows of its own is kept, and every other."""
    if any(join.join_type not in {"INNER", "LEFT", "CROSS"} for join in joins):
        return list(joins)
    wanted = set(aliases_in(read))
    kept: list[SqlJoin] = []
    for join in reversed(joins):
        assert isinstance(join.table, SqlTableRef)
        if (join.table.alias or join.table.name) in wanted:
            wanted.update(aliases_in(join.on))
            kept.insert(0, join if join.on is None else replace(join, join_type="LEFT"))
    return kept


def _named_in(select: SqlSelect, ctes: Mapping[str, SqlCte]) -> list[SqlCte]:
    """The CTEs ``select`` reads, and those they read, each after what it reads."""
    found: dict[str, SqlCte] = {}

    def add(query: Any) -> None:
        for node in sql_nodes(query):
            if isinstance(node, SqlTableRef) and node.name in ctes and node.name not in found:
                read = ctes[node.name].query
                add(read)
                inner = replace(read, ctes=[]) if isinstance(read, SqlSelect) else read
                found[node.name] = SqlCte(node.name, inner)

    add(select)
    return list(found.values())


def _numbered(ctx: Ctx, node: Any, names: dict[str, str]) -> None:
    """Add to ``names`` a name for each alias and CTE of ``node`` that has none: what it is and its
    number, ``accounts#1``, which no statement writes."""
    for part in sql_nodes(node):
        if isinstance(part, SqlCte | SqlTableRef):
            name = part.name if isinstance(part, SqlCte) else part.alias
            if name not in names:
                kind = ctx.aliases.get(name)
                stem = f"{kind}#" if kind else re.sub(r"(~?_?\d+)?$", "~", name, count=1)
                names[name] = f"{stem}{len(names) + 1}"


def _renamed(node: Any, names: Mapping[str, str]) -> Any:
    if isinstance(node, SqlIdentifier):
        if len(node.parts) == 2 and node.parts[0] in names:
            return replace(node, parts=[names[node.parts[0]], node.parts[1]])
        return node
    if isinstance(node, SqlTableRef):
        named = names.get(node.name, node.name) if "." not in node.name else node.name
        return replace(node, name=named, alias=names.get(node.alias, node.alias))
    made = mapped(node, lambda part: _renamed(part, names))
    return replace(made, name=names[node.name]) if isinstance(node, SqlCte) else made


# The stem of a name the builder numbers from 1 that is a word of SQL without its number.
_WORDS = {"for": "for_rows"}


def named(ctx: Ctx, select: SqlSelect) -> SqlSelect:
    """``select`` with a name a statement can write for each numbered one."""
    names: dict[str, str] = {}
    for node in sql_nodes(select):
        if isinstance(node, SqlCte | SqlTableRef):
            name = node.name if isinstance(node, SqlCte) else node.alias
            if name not in names:
                model, _, number = name.partition("#")
                stem = name.partition("~")[0]
                names[name] = ctx.alias(model) if number else ctx.name(_WORDS.get(stem, stem))
    made: SqlSelect = _renamed(select, names)
    return made


def _shared(ctx: Ctx, select: SqlSelect, ctes: list[SqlCte], shared: dict[str, str]) -> SqlSelect:
    """``select`` without its CTEs, each moved to ``ctes`` unless one there reads the same: a
    relation several values are computed from is made once."""
    final: dict[str, str] = {}  # the name a CTE of the select has among the shared ones
    for cte in select.ctes:
        query = _renamed(cte.query, final)
        numbers: dict[str, str] = {}
        _numbered(ctx, query, numbers)
        there = set(shared.values())
        used = [n.name for n in sql_nodes(query) if isinstance(n, SqlTableRef) and n.name in there]
        key = repr((_renamed(query, numbers), used))
        if key not in shared:
            shared[key] = cte.name
            ctes.append(SqlCte(cte.name, query))
        final[cte.name] = shared[key]
    made: SqlSelect = _renamed(replace(select, ctes=[]), final)
    return made


def _ordered(dialect: SqlDialect, part: _Part, names: Names) -> SqlExpr:
    """The value of ``part`` as one that has a greatest on every warehouse: a test as 1 or 0, and
    what is not known to be a number or a moment by its text."""
    value = part.written()
    if is_test(part.expr):
        return SqlCase([SqlCaseWhen(value, SqlLiteral(1))], SqlLiteral(0))
    if is_number(part.expr, names) or is_moment(part.expr, names):
        return value
    return SqlCast(value, dialect.cast_type_name("VARCHAR"))


def _open(ctx: Ctx, model: str) -> bool:
    """Whether the caller may see every row of ``model``."""
    return seen_alone(ctx, model) and not conditions_on(ctx, model)


def computed_first(ctx: Ctx, statements: list[Statement]) -> list[Statement]:
    """``statements`` with the one that computes their values first, under a view that hides rows
    of a table they read. What the short list relies on is kept on ``ctx`` for
    the type check. ``Unsupported`` is raised for a value that cannot be computed first."""
    tables = {
        ctx.aliases.get(node.alias)
        for statement in statements
        for node in sql_nodes(statement.tree)
        if isinstance(node, SqlTableRef)
    }
    if all(model is None or _open(ctx, model) for model in tables):
        return statements  # as under no view
    computed = _Computed(ctx)
    for statement in statements:
        computed.read(statement.tree)
    ctx.relied_on |= computed.relied_on
    ctx.typed_by += computed.types()
    return [computed.statement(), *statements] if computed.rows else statements
