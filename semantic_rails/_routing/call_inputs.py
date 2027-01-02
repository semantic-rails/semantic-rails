from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import replace
from typing import Any

from semantic_rails._hidden import written_hidden
from semantic_rails.call import ParsedCall
from semantic_rails.grammar import (
    And,
    AnyEntry,
    Arithmetic,
    At,
    ChainStep,
    Comparison,
    Conversion,
    DistinctCount,
    Extremum,
    ForEntry,
    InList,
    IsNull,
    MetricLine,
    NameRef,
    Negative,
    Not,
    Or,
    Rank,
    Reference,
    Share,
    Statistic,
    TextMatch,
    TimeFunction,
    _children,
    _rebuilt,
    print_tree,
)
from semantic_rails.package_files import references_in
from semantic_rails.package_model import UNNAMED, LoadedPackage, ModelDef
from semantic_rails.refusal import CallError

from .references import (
    _ANY_IN_WHERE_FIX,
    _MEASURE_IN_WHERE_FIX,
    _MODEL_NAME_FIX,
    _model_name_fault,
    _own_columns,
    _split_columns,
)
from .types import RoutedCall, RoutedMeasure
from .ways import _hangs_off, _member_role, _plain_keys


# ---------------------------------------------------------------- what the text alone cannot tell
def names_read(package: LoadedPackage, call: ParsedCall) -> ParsedCall:
    """The call with each composed min or max of a dimension (`_extrema_read`) and each `any()`
    entry of its `for` (`_members_read`) read from the package. A call already read comes back as
    it was."""
    return _members_read(package, _extrema_read(package, call))


def _members_read(package: LoadedPackage, call: ParsedCall) -> ParsedCall:
    """The call with the table each `any()` entry counts, and the names of its `where` as that
    table reads them. Two entries that test the same member on different tables are told apart by
    name. An entry with no such table is left as it is, for the router to refuse."""
    tables: dict[str, str] = {}
    entries: list[ForEntry] = []
    for entry in call.for_:
        if isinstance(entry, AnyEntry) and not entry.model:
            entry = _member_table(package, entry)
            if tables.setdefault(entry.measure, entry.model) != entry.model:
                entry = replace(entry, measure=f"{entry.measure} of {entry.entity}")
                tables.setdefault(entry.measure, entry.model)
        entries.append(entry)
    return call if tuple(entries) == call.for_ else replace(call, for_=tuple(entries))


def _member_table(package: LoadedPackage, entry: AnyEntry) -> AnyEntry:
    """An entry with its table: the one that holds the link by which the members hang off the
    entity, as `by` reads any(), else the members' own, whose rows reach the entity by its default
    way. A table with no clock, or with versions, holds no row of a period, so its entry is over
    all time unless it says otherwise."""
    member = package.graph.entities.get(entry.member)
    if member is None:
        return entry
    link = _hangs_off(package, entry.member, entry.entity)
    model = member.primary_model if link is None else link.model
    holder = None if model is None else package.models.get(model)
    if holder is None or entry.member not in _plain_keys(holder):
        return entry
    timeless = holder.valid is not None or not holder.clocks
    scope = "all_time" if entry.scope is None and timeless else entry.scope
    where = None if entry.where is None else _of_member(package, entry.member, holder, entry.where)
    return replace(entry, model=holder.name, scope=scope, where=where)


def _of_member(package: LoadedPackage, member: str, holder: ModelDef, node: Any) -> Any:
    """A condition with each name as the holder's rows read it: an attribute or a role of the
    member with the member before it, and a column that only the holder lists by itself."""
    if isinstance(node, Reference):
        first, *rest = node.steps
        attributes = package.graph.entities[member].attributes
        if first.name == member and len(rest) == 1:
            name = rest[0].name
            own = name in _own_columns(holder) or any(c.name == name for c in holder.clocks)
            return Reference((rest[0],)) if own and name not in attributes else node
        theirs = (not rest and first.name in attributes) or (
            first.name not in package.graph.entities
            and _member_role(package, member, first.name) is not None
        )
        return Reference((ChainStep(member), *node.steps)) if theirs else node
    if isinstance(node, tuple):
        return tuple(_of_member(package, member, holder, item) for item in node)
    if isinstance(node, Comparison):
        value = _of_member(package, member, holder, node.value)
        return replace(node, name=_of_member(package, member, holder, node.name), value=value)
    if isinstance(node, InList | IsNull | TextMatch):
        return replace(node, name=_of_member(package, member, holder, node.name))
    if isinstance(node, And | Or):
        return replace(node, args=_of_member(package, member, holder, node.args))
    if isinstance(node, Not):
        return replace(node, arg=_of_member(package, member, holder, node.arg))
    return node


def _extrema_read(package: LoadedPackage, call: ParsedCall) -> ParsedCall:
    """The call with each composed `min(<name>)` or `max(<name>)` of a dimension or an attribute
    read as one (`Extremum`). The text alone cannot tell it from a statistic of a measure: a name
    a definition has is that definition's, a name with its way (`customer.tier`) never is one,
    and a bare name is a dimension where a table lists it. Any other name is left as it is, for
    the refusal it has always had."""
    metrics = tuple(
        replace(metric, formula=_extrema_in(package, metric.formula)) if metric.composed else metric
        for metric in call.metrics
    )
    return call if metrics == call.metrics else replace(call, metrics=metrics)


def _extrema_in(package: LoadedPackage, node: Any) -> Any:
    if (
        isinstance(node, Statistic)
        and node.stat in ("min", "max")
        and node.per is None
        and isinstance(node.input, NameRef)
        and node.input.where is None
        and (dimension := _dimension_named(package, node.input.name)) is not None
    ):
        return Extremum(dimension, "min" if node.stat == "min" else "max")
    children = _children(node)
    rebuilt = [_extrema_in(package, child) for child in children]
    if all(new is old for new, old in zip(rebuilt, children, strict=True)):
        return node
    return _rebuilt(node, rebuilt)


def _filtered_extremum(package: LoadedPackage, formula: Any) -> str | None:
    """The dimension of the first `min(<name> where ...)` or `max(<name> where ...)` of a formula,
    written so or by a filter on an earlier composed column; None when there is none."""
    stack = [formula]
    while stack:
        node = stack.pop()
        inner = node.input if isinstance(node, Statistic) and node.stat in ("min", "max") else None
        if (
            isinstance(inner, NameRef)
            and inner.where is not None
            and _dimension_named(package, inner.name) is not None
        ):
            return inner.name
        stack += reversed(_children(node))
    return None


def _dimension_named(package: LoadedPackage, name: str) -> Reference | None:
    """The dimension or attribute a formula's name stands for, or None. An `internal: true`
    definition leaves its name free."""
    if "." not in name:
        for definitions in (package.measures, package.metrics):
            if name in definitions and not definitions[name].internal:
                return None
        if not any(name in _split_columns(m) for m in package.models.values()):
            return None
    reference = Reference(tuple(ChainStep(step) for step in name.split(".")))
    # a column written with its table (`orders.amount`) is a raw column still
    return None if _model_name_fault(package, reference) else reference


# ---------------------------------------------------------------- a whole call
def call_faults(
    package: LoadedPackage, call: ParsedCall, hidden: Collection[str] = ()
) -> tuple[CallError, ...]:
    """The three call faults that need the package's names:
    a table or model name where an entity is due, any() and a measure in where, and a time.clock
    no measure's table lists. Each at its entry. `hidden` holds the names the caller's view
    hides: a fault that turns on what such a name is, is left to the seam, which refuses the
    name, and the clocks listed are those the caller may use."""
    errors: list[CallError] = []
    for index, metric in enumerate(call.metrics):  # a composed count names what by names
        for node in _call_counts(metric.formula):
            if _model_name_fault(package, node.dimension):
                text = print_tree(node.dimension)
                errors.append(
                    CallError(
                        at=f"metrics[{index}]",
                        problem=f"{text} names a table.",
                        fix=_MODEL_NAME_FIX,
                    )
                )
                break
        name = _filtered_extremum(package, metric.formula)
        if name is not None and name not in hidden:
            errors.append(
                CallError(
                    at=f"metrics[{index}]",
                    problem=f"a condition cannot stand inside min() or max() of {name}",
                    fix="write the condition in where, or define the measure",
                )
            )
    for index, reference in enumerate(call.by):
        if _model_name_fault(package, reference):
            text = print_tree(reference)
            errors.append(
                CallError(at=f"by[{index}]", problem=f"{text} names a table.", fix=_MODEL_NAME_FIX)
            )
    for index, condition in enumerate(call.where):
        fault = _condition_fault(package, condition, hidden)
        if fault is not None:
            errors.append(CallError(at=f"where[{index}]", problem=fault[0], fix=fault[1]))
    for index, entry in enumerate(call.for_):
        fault = None
        slots = [entry.entity, *([entry.member] if isinstance(entry, AnyEntry) else [])]
        tables = [
            slot
            for slot in slots
            if slot not in hidden
            and _model_name_fault(package, Reference((ChainStep(slot),)), entity_slot=True)
        ]
        if tables:
            fault = (f"{tables[0]} names a table.", _MODEL_NAME_FIX)
        elif entry.where is not None:
            fault = _condition_fault(package, entry.where, hidden)
        if fault is not None:
            errors.append(CallError(at=f"for[{index}]", problem=fault[0], fix=fault[1]))
    clock = None if call.time is None or call.time.clock is None else print_tree(call.time.clock)
    if clock is not None and not _asks_hidden(package, call, hidden):
        listed = _call_clocks(package, call, hidden)
        if listed is not None and clock not in listed:
            offered = [name for name in listed if name not in hidden]
            fix = ", ".join(offered) if offered else "leave out clock: these measures have none"
            errors.append(
                CallError(
                    at="time.clock", problem=f"No measure of the call is dated by {clock}.", fix=fix
                )
            )
    return tuple(errors)


def _call_counts(formula: Any) -> Iterator[DistinctCount]:
    """The composed `count_distinct(...)` of a call's formula, in pre-order, with no recursion."""
    stack = [formula]
    while stack:
        node = stack.pop()
        if isinstance(node, DistinctCount):
            yield node
        elif isinstance(node, MetricLine):
            stack.append(node.formula)
        elif isinstance(node, Statistic | TimeFunction | Share | At | Rank):
            stack.append(node.input)
        elif isinstance(node, Arithmetic):
            stack += [node.right, node.left]
        elif isinstance(node, Negative):
            stack.append(node.operand)


def _asks_hidden(package: LoadedPackage, call: ParsedCall, hidden: Collection[str]) -> bool:
    """Whether the call names a measure or a metric the view hides. A composed column's own name
    is the call's, whatever else has it."""
    own = {metric.name for metric in call.metrics if metric.composed}
    return any(
        name in package.measures or name in package.metrics
        for name in written_hidden(package, call, hidden)
        if name not in own
    )


def _condition_fault(
    package: LoadedPackage, condition: Any, hidden: Collection[str]
) -> tuple[str, str] | None:
    for reference in references_in(condition):
        text = print_tree(reference)
        if _model_name_fault(package, reference):
            return f"{text} names a table.", _MODEL_NAME_FIX
        if any(step.any for step in reference.steps):
            return f"any() is for by and for only: {text}.", _ANY_IN_WHERE_FIX
        if text in hidden:
            continue
        if len(reference.steps) == 1 and (
            reference.steps[0].name in package.measures
            or reference.steps[0].name in package.metrics
        ):
            return f"{text} is a measure or a metric.", _MEASURE_IN_WHERE_FIX
    return None


def _swap(condition: Any, old: Reference, new: Reference) -> Any:
    """The condition with the one reference node `old` (by identity) put back as `new`."""
    if isinstance(condition, Comparison) and condition.value is old:
        return replace(condition, value=new)
    if isinstance(condition, Comparison | InList | IsNull | TextMatch):
        return replace(condition, name=new) if condition.name is old else condition
    if isinstance(condition, And | Or):
        return replace(condition, args=tuple(_swap(a, old, new) for a in condition.args))
    if isinstance(condition, Not):
        return replace(condition, arg=_swap(condition.arg, old, new))
    return condition


def _written(text: str) -> Reference:
    """A reference the router printed itself, as a tree: steps joined by dots, any(x) kept."""
    return Reference(
        tuple(
            ChainStep(step[4:-1], True) if step.startswith("any(") else ChainStep(step)
            for step in text.split(".")
        )
    )


def _call_clocks(
    package: LoadedPackage, call: ParsedCall, hidden: Collection[str]
) -> list[str] | None:
    """Every clock the tables of the call's measures list; None when a name is unknown, so the
    clock cannot be judged. A hidden name is read as unknown; one left out of an edition is no
    clock of it."""
    names: list[str] = []
    for metric in call.metrics:
        names += _formula_names(package, metric.formula, hidden=hidden)
    for entry in call.for_:
        names += _formula_names(package, NameRef(entry.measure), hidden=hidden)
    tested = [entry.model for entry in call.for_ if isinstance(entry, AnyEntry) and entry.model]
    if call.needs_detail_model and call.detail_model is None:
        return None  # the inferred model's clocks will be checked during routing
    anchor = package.models.get(call.detail_model) if call.detail_model else None
    clocks = [clock.name for clock in anchor.clocks] if anchor else []
    measured = [m.model for name in names if (m := package.measures.get(name)) is not None]
    for model in (*measured, *tested):
        for clock in package.models[model].clocks:
            if clock.name not in clocks:
                clocks.append(clock.name)
    clocks = [name for name in clocks if not name.startswith(UNNAMED)]
    return clocks if names or tested or anchor else None


def answer_measures(
    package: LoadedPackage, routed: RoutedCall, *, converted: bool = False
) -> tuple[RoutedMeasure, ...]:
    """Measures counted in the requested metrics' own window, in routing order.
    Cohort conditions and conversion matches can read a different interval; ``converted``
    adds the measures a conversion matches, which end with the window's data all the same."""
    names: set[str] = set()
    for metric in routed.call.metrics:
        names.update(_formula_names(package, metric.formula, with_for=False, converted=converted))
        names.update(print_tree(count) for count in _call_counts(metric.formula))
    return tuple(measure for measure in routed.measures if measure.name in names)


def _formula_names(
    package: LoadedPackage,
    formula: Any,
    *,
    with_for: bool = True,
    converted: bool = True,
    hidden: Collection[str] = (),
) -> list[str]:
    """Every measure name a formula reads, metrics opened; with ``with_for`` false, not the
    measures a metric's ``for:`` entries count; with ``converted`` false, not the measure a
    conversion matches its base events against; never what a ``hidden`` name stands for."""
    found: list[str] = []

    def walk(node: Any, opened: tuple[str, ...]) -> None:
        if isinstance(node, MetricLine):
            walk(node.formula, opened)
        elif isinstance(node, NameRef):
            if node.name in hidden:
                return
            if node.name in package.measures:
                found.append(node.name)
            elif node.name in package.metrics and node.name not in opened:
                walk(package.metrics[node.name].tree, (*opened, node.name))
                for entry in package.metrics[node.name].for_ if with_for else ():
                    walk(NameRef(entry.measure), (*opened, node.name))
        elif isinstance(node, Conversion):
            walk(NameRef(node.base), opened)
            if converted:
                walk(NameRef(node.converted), opened)
        elif isinstance(node, Statistic | TimeFunction | Share | At | Rank):
            walk(node.input, opened)
        elif isinstance(node, Arithmetic):
            walk(node.left, opened)
            walk(node.right, opened)
        elif isinstance(node, Negative):
            walk(node.operand, opened)

    walk(formula, ())
    return list(dict.fromkeys(found))
