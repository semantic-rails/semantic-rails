"""A value column's formula, read as the parts each group computes.

A formula is cut into atoms, the numbers one grouped read gives: a measure over its own rows (with
any extra row condition and ``for`` a metric adds), a row-level statistic of a measure, a
``count_distinct`` of a dimension, a ``per`` statistic over members or periods, and a
``conversion(...)`` read on its base measure's table. Time functions
and ``share`` are computed after the groups, over the atoms; arithmetic joins them. A metric is
read through its own formula, its ``where`` and ``for:`` carried to every measure inside it.
"""

from __future__ import annotations

import datetime as dt
import operator
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from typing import Any

from semantic_rails._grammar.checks import window_form
from semantic_rails._grammar.names import names_in
from semantic_rails._grammar.words import _SUMMING
from semantic_rails.grammar import (
    Arithmetic,
    At,
    Conversion,
    DistinctCount,
    Extremum,
    ForEntry,
    Lit,
    NameRef,
    Negative,
    Rank,
    Reference,
    Share,
    Statistic,
    TimeFunction,
)
from semantic_rails.sql_ast import SqlBinary, SqlExpr, SqlLiteral

from ._context import Ctx, Unsupported, divide, literal, reading_for, written


@dataclass(frozen=True)
class Leaf:
    """One measure over its own rows: its function, or a row-level statistic of its value."""

    measure: str  # the routed measure's name
    where: tuple[Any, ...] = ()  # extra row conditions, each a Condition
    for_: tuple[ForEntry, ...] = ()  # a metric's own for: entries
    stat: str | None = None  # a row-level statistic of the measure's value
    p: Decimal | None = None
    # count_distinct(...) composed in a call: what it counts, as written (a dimension, or an
    # entity, role or chain whose key is counted)
    distinct: str | None = None
    # min(...) or max(...) composed the same way: the function `distinct` is read with
    extremum: str | None = None
    sort_attribute: str | None = None


@dataclass(frozen=True)
class PerStat:
    """A statistic over members, or over periods of a grain (``per``)."""

    stat: str
    p: Decimal | None
    input: Any  # a Formula
    per: Reference | str
    where: tuple[Any, ...] = ()
    for_: tuple[ForEntry, ...] = ()


@dataclass(frozen=True)
class Members:
    """How many members a ``per`` statistic ran over (``columns[].per.members``)."""

    of: PerStat


@dataclass(frozen=True)
class Calc:
    """A time function or a share, computed over the groups after they are read."""

    node: TimeFunction | Share | At | Rank
    where: tuple[Any, ...] = ()
    for_: tuple[ForEntry, ...] = ()
    # The formula whose total this is a part of, when its tables are covered from a later day than
    # this part's own: the total adds up no period before that day, of this part either.
    within: Any = None


@dataclass(frozen=True)
class Converted:
    """``conversion(base, converted per <entity>, within <n> <unit>)``: the share of the base
    measure's events that have a converted event of the same entity at or after them and before
    them plus the window."""

    node: Conversion
    where: tuple[Any, ...] = ()  # extra row conditions on the base events
    for_: tuple[ForEntry, ...] = ()


@dataclass(frozen=True)
class RowsRead:
    """How many periods with a row a sum over earlier periods reads for its group."""

    calc: Calc


@dataclass(frozen=True)
class Earlier:
    """An atom or a share as a time function reads it over the periods before the call's window,
    held apart where that window cuts its first period: there the function reads the days before
    the window too, and a column beside it does not."""

    part: Atom | Calc


@dataclass(frozen=True)
class WindowRows:
    """How many rows of a group the call's own window holds, where ``Earlier`` ones are read."""


@dataclass(frozen=True)
class Known:
    """Whether a sum's own value is known: 1; 0 where it has rows and each of their values is
    blank; blank where it has no row. A sum over periods reads it, because the 0 of a period
    with no row would else make a sum of unknown amounts 0."""

    of: Leaf | PerStat


Atom = Leaf | PerStat | Members | Converted | Known | Earlier | WindowRows

# What a formula's atoms and calcs read as, in the statement that evaluates it.
AtomSql = Callable[[Atom], SqlExpr]
CalcSql = Callable[[Calc], SqlExpr]


def _no_calc(calc: Calc) -> SqlExpr:
    raise Unsupported(None, "a time function or share is not read here")


def require_numeric(ctx: Ctx, formula: Any) -> None:
    """Check the type carried through extrema, previous, and parent-level reads.
    Arithmetic and numeric statistics check their own inputs when evaluated; rank returns a number."""
    formula = _carried(ctx, formula)
    if isinstance(formula, NameRef):
        measure = ctx.package.measures.get(formula.name)
        if measure and measure.governance.numeric is None:
            ctx.numeric_inputs[formula.name] = None
        elif measure and measure.governance.numeric is False:
            raise Unsupported(formula.name, "This operation requires a numeric min/max input.")
    elif isinstance(formula, Extremum):
        ctx.numeric_inputs[extremum_operand(ctx, formula)] = None


def _carried(ctx: Ctx, formula: Any) -> Any:
    """The formula whose value ``formula`` hands on as it is, of the same type."""
    while True:
        if isinstance(formula, NameRef) and formula.name in ctx.package.metrics:
            formula = ctx.package.metrics[formula.name].tree
        elif isinstance(formula, At | TimeFunction) or (
            isinstance(formula, Statistic) and formula.stat in {"min", "max"}
        ):
            formula = formula.input
        else:
            return formula


def of_a_dimension(ctx: Ctx, formula: Any) -> bool:
    """Whether the value is one of a dimension's own (a composed min or max, or a sort by an
    attribute), so it may be a boolean, which not every warehouse takes a MIN or a MAX of, or a
    text. A measure's value is reduced by its own aggregate and is not one, but for a
    ``bound_of_any_type``."""
    if bound_of_any_type(ctx, formula):
        return True
    if isinstance(formula, Earlier):
        return of_a_dimension(ctx, formula.part)
    if isinstance(formula, Leaf):
        return formula.extremum is not None or formula.sort_attribute is not None
    if isinstance(formula, PerStat):
        return formula.stat in {"min", "max"} and of_a_dimension(ctx, formula.input)
    return isinstance(_carried(ctx, formula), Extremum)


def bound_of_any_type(ctx: Ctx, formula: Any) -> bool:
    """Whether the value is one of a measure's own min or max that is written for a column of any
    type: once the warehouse has said that it has none for a type the call reads, and the package
    does not say that the column holds numbers."""
    if not ctx.package.bounds_of_any_type:
        return False
    if isinstance(formula, Earlier):
        return bound_of_any_type(ctx, formula.part)
    if isinstance(formula, PerStat):
        return formula.stat in {"min", "max"} and bound_of_any_type(ctx, formula.input)
    carried = formula if isinstance(formula, Leaf) else _carried(ctx, formula)
    if not isinstance(carried, Leaf | NameRef):
        return False
    name = carried.measure if isinstance(carried, Leaf) else carried.name
    measure = ctx.package.measures.get(name)
    if measure is None or measure.tree.function not in {"min", "max"}:
        return False
    return measure.governance.numeric is not True


def extremum_operand(ctx: Ctx, formula: Extremum) -> tuple[str, str, bool]:
    """The model and the column a composed min or max of a dimension reads."""
    name = written(formula.dimension)
    measure = ctx.measure(f"{formula.function}({name})")
    reading = reading_for(measure, name, ("measure",))
    last = formula.dimension.steps[-1]
    if reading is None:
        return measure.model, last.name, last.quoted
    return reading.supplier, reading.columns[0], last.quoted


def evaluate(
    ctx: Ctx,
    formula: Any,
    atom: AtomSql,
    calc: CalcSql = _no_calc,
    where: tuple[Any, ...] = (),
    for_: tuple[ForEntry, ...] = (),
    window: TimeFunction | None = None,
) -> SqlExpr:
    """The formula as one expression over its atoms' and calcs' values."""
    # Window each input first so a blank in one period cannot discard another input.
    if window is not None and (
        isinstance(formula, Statistic)
        or isinstance(formula, NameRef)
        and formula.name not in ctx.package.metrics
    ):
        whole = window.input if _covered_later(ctx, window.input, formula) else None
        return calc(Calc(replace(window, input=formula), where, for_, whole))
    if isinstance(formula, Leaf):  # internal sort value over the same governed rows
        return atom(formula)
    if isinstance(formula, Lit):
        return literal(formula)
    if isinstance(formula, Negative):
        require_numeric(ctx, formula.operand)
        return SqlBinary(
            SqlLiteral(0), "-", evaluate(ctx, formula.operand, atom, calc, where, for_, window)
        )
    if isinstance(formula, Arithmetic):
        require_numeric(ctx, formula.left)
        require_numeric(ctx, formula.right)
        left = evaluate(ctx, formula.left, atom, calc, where, for_, window)
        right = evaluate(ctx, formula.right, atom, calc, where, for_, window)
        if formula.op == "/":
            return divide(ctx.dialect, left, right)
        return SqlBinary(left, formula.op, right)
    if isinstance(formula, NameRef):
        extra = where if formula.where is None else (*where, formula.where)
        metric = ctx.package.metrics.get(formula.name)
        if metric is not None:
            return evaluate(ctx, metric.tree, atom, calc, extra, (*for_, *metric.for_), window)
        return atom(Leaf(formula.name, extra, for_))
    if isinstance(formula, DistinctCount):
        return atom(_distinct(formula, where, for_))
    if isinstance(formula, Statistic):
        if formula.stat in {"avg", "median", "percentile"}:
            require_numeric(ctx, formula.input)
        return atom(_statistic(ctx, formula, where, for_))
    if isinstance(formula, TimeFunction) and formula.function in _SUMMING:

        def metric_of(ref: NameRef) -> Any:
            metric = ctx.package.metrics.get(ref.name)
            return metric.tree if metric is not None else None

        form = window_form(formula.input, metric_of, ctx.window_forms)
        if form not in {"ratio", "total"}:
            raise Unsupported(formula.function, "This expression cannot be added across periods.")
        return evaluate(ctx, formula.input, atom, calc, where, for_, formula)
    if isinstance(formula, TimeFunction | Share | At | Rank):
        return calc(Calc(formula, where, for_))
    if isinstance(formula, Conversion):
        for name in (formula.base, formula.converted):
            if name not in ctx.package.measures:
                raise Unsupported(name, "a conversion's operands are measures")
        return atom(Converted(formula, where, for_))
    raise Unsupported(None, "a part of this formula cannot be read here")


def _covered_later(ctx: Ctx, whole: Any, part: Any) -> bool:
    """Whether a formula is covered from a later day than one part of it, by the first days the
    loads table gives."""
    if whole is part or ctx.package.loads is None:
        return False
    metrics = {name: metric.tree for name, metric in ctx.package.metrics.items()}
    measures = ctx.package.measures

    def first(formula: Any) -> dt.date:
        names = [name for name in names_in(formula, metrics) if name in measures]
        days = [ctx.model(measures[name].model).covered_from for name in names]
        return max((day for day in days if day is not None), default=dt.date.min)

    return first(whole) > first(part)


def over_no_rows(
    ctx: Ctx,
    formula: Any,
    additive: Mapping[Atom, bool],
    where: tuple[Any, ...] = (),
    for_: tuple[ForEntry, ...] = (),
) -> Fraction | None:
    """The number ``evaluate`` gives where no row is read: 0 for each ``additive`` atom, blank
    (None) for any other, and blank for arithmetic with a blank part or a division by 0."""
    if isinstance(formula, Lit) and isinstance(formula.value, int | Decimal):
        return Fraction(formula.value)
    if isinstance(formula, Negative):
        value = over_no_rows(ctx, formula.operand, additive, where, for_)
        return None if value is None else -value
    if isinstance(formula, Arithmetic):
        left = over_no_rows(ctx, formula.left, additive, where, for_)
        right = over_no_rows(ctx, formula.right, additive, where, for_)
        if left is None or right is None or (formula.op == "/" and right == 0):
            return None
        return _ARITHMETIC[formula.op](left, right)
    metric = ctx.package.metrics.get(formula.name) if isinstance(formula, NameRef) else None
    if metric is not None:
        extra = where if formula.where is None else (*where, formula.where)
        return over_no_rows(ctx, metric.tree, additive, extra, (*for_, *metric.for_))
    zero = SqlLiteral(0)
    blank = SqlLiteral(None)
    read = evaluate(
        ctx, formula, lambda atom: zero if additive.get(atom) else blank, where=where, for_=for_
    )
    return Fraction(0) if read is zero else None


_ARITHMETIC: dict[str, Callable[[Fraction, Fraction], Fraction]] = {
    "+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv,
}  # fmt: skip


def _distinct(formula: DistinctCount, where: tuple[Any, ...], for_: tuple[ForEntry, ...]) -> Leaf:
    name = written(formula.dimension)
    if isinstance(formula, Extremum):
        function = formula.function
        return Leaf(f"{function}({name})", where, for_, distinct=name, extremum=function)
    return Leaf(f"count_distinct({name})", where, for_, distinct=name)


def _statistic(
    ctx: Ctx, formula: Statistic, where: tuple[Any, ...], for_: tuple[ForEntry, ...]
) -> Atom:
    if formula.per is not None:
        return PerStat(formula.stat, formula.p, formula.input, formula.per, where, for_)
    inner = formula.input
    if not isinstance(inner, NameRef) or inner.name not in ctx.package.measures:
        raise Unsupported(
            formula.stat, "a statistic with no per is taken over one measure's own rows"
        )
    extra = where if inner.where is None else (*where, inner.where)
    return Leaf(inner.name, extra, for_, stat=formula.stat, p=formula.p)


def reads_back(calc: Calc) -> bool:
    """Whether a calc reads its input before the call's window; ``running`` starts with it."""
    node = calc.node
    return isinstance(node, TimeFunction) and (node.function != "running" or node.over_all_time)


def split_calcs(ctx: Ctx, formula: Any) -> list[Calc | Earlier]:
    """The calcs of ``parts``, a share that a time function reads before the window held as
    ``Earlier``. A time function sets what its own input reads, so it is one calc wherever it
    stands."""
    found: dict[Calc | Earlier, None] = {}

    def visit(
        formula: Any, earlier: bool, where: tuple[Any, ...], for_: tuple[ForEntry, ...]
    ) -> None:
        def calc(item: Calc) -> SqlExpr:
            alone = isinstance(item.node, TimeFunction | At)
            if not isinstance(item.node, At):
                inner = reads_back(item) if alone else earlier
                visit(item.node.input, inner, item.where, item.for_)
            found[Earlier(item) if earlier and not alone else item] = None
            return SqlLiteral(0)

        evaluate(ctx, formula, lambda _: SqlLiteral(0), calc, where, for_)

    visit(formula, False, (), ())
    return list(found)


def summed_over_periods(ctx: Ctx, calcs: list[Calc]) -> list[Leaf | PerStat]:
    """The measures that the sums over earlier periods among ``calcs`` add up, each once."""
    found: dict[Leaf | PerStat, None] = {}
    for calc in calcs:
        if isinstance(calc.node, TimeFunction) and calc.node.function in _SUMMING:
            for item in parts(ctx, calc.node.input, calc.where, calc.for_):
                if isinstance(item, Leaf | PerStat):
                    found[item] = None
    return list(found)


def running_totals(ctx: Ctx, formula: Any) -> list[Calc]:
    """The sums over earlier periods that a column shows, alone or in arithmetic, a share or a
    rank; a ``previous`` around one stands for it. A share divides by such a sum whatever earlier
    period it reads, so a ``previous`` inside one is there too."""
    found: list[Calc] = []

    def visit(formula: Any, shared: bool, where: Any = (), for_: Any = ()) -> None:
        def calc(item: Calc) -> SqlExpr:
            node = item.node
            if isinstance(node, At):
                return SqlLiteral(0)
            before = len(found)
            visit(node.input, shared or isinstance(node, Share), item.where, item.for_)
            summed = shared or len(found) > before
            if isinstance(node, TimeFunction) and (node.function in _SUMMING or summed):
                found[before:] = [item]
            return SqlLiteral(0)

        evaluate(ctx, formula, lambda _: SqlLiteral(0), calc, where, for_)

    visit(formula, False)
    return found


def parts(
    ctx: Ctx,
    formula: Any,
    where: tuple[Any, ...] = (),
    for_: tuple[ForEntry, ...] = (),
    *,
    inside_parents: bool = False,
) -> Iterator[Atom | Calc]:
    """Every atom and calc the formula reads, each once, inner calcs before the calc around
    them; the atoms of a calc's input are read too."""
    found: list[Atom | Calc] = []

    def atom(item: Atom) -> SqlExpr:
        if item not in found:
            found.append(item)
        return SqlLiteral(0)

    def calc(item: Calc) -> SqlExpr:
        if inside_parents or not isinstance(item.node, At):
            evaluate(ctx, item.node.input, atom, calc, item.where, item.for_)
        if item not in found:
            found.append(item)
        return SqlLiteral(0)

    evaluate(ctx, formula, atom, calc, where, for_)
    yield from found
