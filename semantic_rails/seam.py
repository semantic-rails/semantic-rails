"""semantic_rails.seam: the seam between a caller's view and the engine.

The six entry functions:

- `check_view`: the checks on a view that need the package, one `CallError` per fault, the same
  on every warehouse: a hidden name the package does not define among them, so a view never
  hides nothing in silence. No value of a parameter, and no text of a condition, is in any of
  them.
- `condition_reach`: the way a condition takes is the package's: the table's
  own plain key, else its plain `routes` line, else its single plain way. Several ways and no plain
  route, a route that starts or ends with a role, a way through a dated link or over a key of
  several columns: `no_single_way`. No plain way at all: `cannot_reach`, unless the table is
  `shared: true` and the view accepts shared.
- `permit`: on the parsed call, a hidden name the call wrote (in any spelling, a metric hidden by
  what it reads among them), then the fail-closed rule over every table the call counts or lists.
- `permit_clocks`: on the routed call, a measure of a call that asks by time whose clock, the
  one the router chose and the call never wrote, is hidden.
- `bind_view`: once `permit` has passed, every model the call reads that reaches a filtered
  entity, each with that entity's condition and the slots of its parameters; the
  models read with no condition; the entities applied. A row condition on a warehouse whose
  adapter binds nothing is refused as `unsupported` before anything is built.
- `verify_statement`: the check on one compiled tree, by the statement's own
  lineage: every table read is a model's table, and every place a table that reaches a filtered
  entity is read carries that entity's condition. Anything else is `unchecked_read`.

None raises for anything in a view, a package or a call.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import types
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Literal, cast

from semantic_rails import _hidden
from semantic_rails._view_slots import placed, slots_for
from semantic_rails.call import ParsedCall
from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.grammar import (
    AnyEntry,
    Comparison,
    Conversion,
    DistinctCount,
    GrammarError,
    Lit,
    NameRef,
    Parameter,
    Period,
    Reference,
    TextMatch,
    names_in,
    parse,
    print_tree,
)
from semantic_rails.lineage import physical_lineage
from semantic_rails.package_model import LoadedPackage
from semantic_rails.refusal import CallError, NotPermitted, Refusal
from semantic_rails.routing import (
    EntityWay,
    Reading,
    RoutedCall,
    RoutedMeasure,
    default_way,
    listing_anchor,
    listing_candidates,
    listing_possible,
    plain_ways,
    resolve_reference,
)
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlIdentifier,
    SqlInQuery,
    SqlJoin,
    SqlSelect,
    SqlTableRef,
    field_names,
)
from semantic_rails.sql_preparation import ParameterSlot


@dataclass(frozen=True)
class ConditionReach:  # one cell of the table of the ways a condition takes
    model: str
    entity: str
    reaches: bool  # the model reaches the filtered entity by the package's own way
    way: EntityWay | None  # that way; None when it does not reach
    shared: bool  # the model is shared: true and the view accepts shared
    cause: (
        Literal["cannot_reach", "no_single_way"] | None
    )  # why not, when it does not reach and is not shared


@dataclass(frozen=True)
class TableCondition:  # one model read through one entity's condition
    model: str
    entity: str
    way: EntityWay
    where: Any  # the parsed RowCondition.where, a Condition
    # Each parameter name of the condition -> its slots in placeholder order
    # (one slot with no index for a single value, one per item for a list); read-only, empty by
    # default. bind_view fills it from _view_slots.slots_for.
    slots: Mapping[str, tuple[ParameterSlot, ...]] = field(
        default_factory=lambda: types.MappingProxyType({})
    )


@dataclass(frozen=True)
class BoundView:  # what the builder is given
    conditions: tuple[
        TableCondition, ...
    ]  # every model the call reads that reaches a filtered entity
    unconditioned: tuple[
        str, ...
    ]  # models read with no condition: shared, or read only for attributes
    applied: tuple[str, ...]  # sorted entity names: the reply's caller_view.row_conditions_applied
    # the member tables the call's `by` names with any(): the only tables read for
    # attributes that may be joined on a key they carry of another entity
    any_members: tuple[str, ...] = ()


_AT = "caller_view.row_conditions"
_AT_HIDDEN = "caller_view.hidden_names"
_HIDDEN_FIX = (
    "Hide a name catalog() lists with no view: a measure, a metric, an entity, a role, an "
    "attribute written <entity>.<attribute> or <role>.<attribute>, a dimension or a clock."
)
_LITERAL_FIX = (
    "Write each value as a parameter, such as `region = :region`, and pass it in `params`."
)
_ENGINE_FAULT = "This is an engine fault. Report the call."
_COMPUTED_KEY_FIX = (
    "Ask the package author to link these tables by a stored column. A key computed under "
    "derived: cannot be checked in this call."
)
Detail = Literal["several", "dated"]


# ---------------------------------------------------------------- the view itself
def check_view(package: LoadedPackage, view: CallerView) -> tuple[CallError, ...]:
    """Every fault of the view that needs the package, one entry each, in the order the view
    writes its conditions: a key that is no entity; a condition outside the filter grammar or
    holding a value written in it; a word that is neither the entity's key nor one of its declared
    attributes; an attribute read from a dated table; a parameter used and not passed, passed and
    not used, an empty list, or a value that cannot be bound. Before them, each hidden name the
    package does not define, in order of name: a name that hides nothing (a misspelling, a path
    no catalog entry has) is a fault, so a view never fails open on it."""
    errors: list[CallError] = []
    entities = package.graph.entities
    defined = _hidden.defined_names(package)
    for name in sorted(view.hidden_names):
        if name not in defined:
            errors.append(
                CallError(
                    at=_AT_HIDDEN,
                    problem=f"{_shown(name)} is not a name of the package, so it would hide nothing.",
                    fix=_HIDDEN_FIX,
                )
            )
    slots = slots_for(view)
    for entity, condition in view.row_conditions.items():
        at = f"{_AT}.{entity}"
        if entity not in entities:
            # a key that is no name is shown quoted, so a line break or a dot stays in its place
            shown = _shown(entity, dotted=False)
            errors.append(
                CallError(
                    at=f"{_AT}.{shown}",
                    problem=f"{shown} is not an entity of the package.",
                    fix=f"Use an entity the package lists: {', '.join(entities)}.",
                )
            )
            continue
        used: list[str] | None = None
        try:
            tree = parse(condition.where, "row_condition")
        except GrammarError:
            errors.append(
                CallError(
                    at=f"{at}.where",
                    problem=(
                        f"The row condition on {entity} is not in the filter grammar, or holds "
                        "a value written in it."
                    ),
                    fix=_LITERAL_FIX,
                )
            )
        else:
            errors += _word_faults(package, entity, tree, at)
            used = list(dict.fromkeys(_parameters(tree)))
        errors += _parameter_faults(entity, condition, used, slots.get(entity, {}), at)
        if used is not None:
            errors += _use_faults(entity, tree, condition, slots.get(entity, {}), at)
    return tuple(errors)


def _shown(name: str, *, dotted: bool = True) -> str:
    """A name of the view as a fault prints it: as written when it is a name (a chain of names
    when ``dotted``), quoted otherwise, so a line break or a dot stays in its place."""
    word = r"[A-Za-z_][A-Za-z0-9_]*"
    pattern = rf"{word}(?:\.{word})*" if dotted else word
    return name if re.fullmatch(pattern, name) else json.dumps(name)


def _use_faults(
    entity: str,
    tree: Any,
    condition: RowCondition,
    slots: Mapping[str, tuple[ParameterSlot, ...]],
    at: str,
) -> list[CallError]:
    """A value of a type the comparison cannot take. A list is
    matched with `=`, `!=` and `in` only, never with an order (`>`) or a text word; a text word
    takes one text. Each fault at the parameter's own name, naming no value."""
    errors: list[CallError] = []
    seen: set[str] = set()
    for node in _nodes(tree):
        if isinstance(node, Comparison) and node.op in ("<", "<=", ">", ">="):
            name, why = _param_name(node.value), "is compared by order, so it takes one value"
            bad = name is not None and isinstance(condition.params.get(name), list)
        elif isinstance(node, TextMatch):
            name, why = _param_name(node.text), f"is matched with {node.word}, so it takes one text"
            bad = name is not None and type(condition.params.get(name)) is not str
        else:
            continue
        if bad and name is not None and slots.get(name) and name not in seen:  # no slots: faulted
            seen.add(name)
            errors.append(
                CallError(
                    at=f"{at}.params.{name}",
                    problem=f":{name} {why} in the row condition on {entity}.",
                    fix=f"Pass `:{name}` as one value of the type the condition compares.",
                )
            )
    return errors


def _param_name(value: Any) -> str | None:
    return value.name if isinstance(value, Parameter) else None


def _word_faults(package: LoadedPackage, entity: str, tree: Any, at: str) -> list[CallError]:
    """A word that is not the entity's key or a declared attribute; a value written in the
    condition; an attribute read from a dated table."""
    errors: list[CallError] = []
    attributes = package.graph.entities[entity].attributes
    keys = _key_words(package, entity)
    allowed = ", ".join([*sorted(keys - {entity}), *sorted(attributes)])
    if any(isinstance(node, Lit) and node.kind != "null" for node in _nodes(tree)):
        errors.append(
            CallError(
                at=f"{at}.where",
                problem=f"The row condition on {entity} holds a value written in it.",
                fix=_LITERAL_FIX,
            )
        )
    seen: set[str] = set()
    for reference in (n for n in _nodes(tree) if isinstance(n, Reference)):
        word = print_tree(reference)
        if word in seen:
            continue
        seen.add(word)
        plain = len(reference.steps) == 1 and not reference.steps[0].any
        if not plain or (word not in keys and word not in attributes):
            errors.append(
                CallError(
                    at=f"{at}.where",
                    problem=f"{word} is not the key of {entity} or one of its attributes.",
                    fix=(
                        f"A row condition on {entity} reads only its key and its attributes: "
                        f"{allowed}."
                    ),
                )
            )
        elif word in attributes and package.models[attributes[word]].valid is not None:
            errors.append(
                CallError(
                    at=f"{at}.where",
                    problem=f"{word} comes from a dated table.",
                    fix=(
                        "A row condition may not read an attribute from a dated table. Use the "
                        "entity's key or an attribute of a table without `valid:`."
                    ),
                )
            )
    return errors


def _parameter_faults(
    entity: str,
    condition: RowCondition,
    used: list[str] | None,
    slots: Mapping[str, tuple[ParameterSlot, ...]],
    at: str,
) -> list[CallError]:
    """A parameter used and not passed, passed and not used, an empty list, or a value that
    cannot be bound: each fault at the parameter's own name; the problem names the parameter,
    never its value."""
    errors: list[CallError] = []
    names = list(dict.fromkeys([*(used or []), *condition.params]))
    for name in names:
        problem = None
        if used is not None and name not in condition.params:
            problem = f":{name} is used in the row condition on {entity} and not passed."
        elif used is not None and name not in used:
            problem = f":{name} is passed for the row condition on {entity} and not used."
        elif name in condition.params and not slots.get(name):
            value = condition.params[name]
            problem = (
                f":{name} is an empty list."
                if isinstance(value, list) and not value
                else f":{name} is not a text, a whole number, true or false, a UUID, or a "
                "list of one of those."
            )
        if problem is not None:
            errors.append(
                CallError(
                    at=f"{at}.params.{name}",
                    problem=problem,
                    fix=f"Pass `:{name}` as a value or a non-empty list.",
                )
            )
    return errors


def _parameters(tree: Any) -> Iterator[str]:
    for node in _nodes(tree):
        if isinstance(node, Parameter):
            yield node.name


def _nodes(node: Any) -> Iterator[Any]:
    """Every node of a parsed tree, in the order its fields are written."""
    yield node
    if isinstance(node, list | tuple):
        for item in node:
            yield from _nodes(item)
    elif is_dataclass(node) and not isinstance(node, type):
        for f in fields(node):
            yield from _nodes(getattr(node, f.name))


def own_table(package: LoadedPackage, entity: str) -> str | None:
    """The table that lists an entity's members: its primary table, else a unique side table."""
    found = package.graph.entities.get(entity)
    if found is None:
        return None
    for name in (found.primary_model, *found.unique_models):
        if name is not None and name in package.models:
            return name
    return None


def _key_words(package: LoadedPackage, entity: str) -> set[str]:
    """How a condition writes the entity's key: the entity's own name, or the column that holds
    its key in its own table."""
    words = {entity}
    own = own_table(package, entity)
    if own is not None:
        for key in package.models[own].keys:
            if key.entity == entity and key.role is None and key.kind in ("primary", "unique"):
                if len(key.columns) == 1:
                    words.add(key.columns[0])
                break
    return words


# ---------------------------------------------------------------- the package's way
def condition_reach(
    package: LoadedPackage, model: str, entity: str, view: CallerView
) -> ConditionReach:
    """Whether a model reaches a filtered entity for a condition, by the package's way and never
    the caller's; when it does not, whether it is shared and why not."""
    return _reach(package, model, entity, view)[0]


def _reach(
    package: LoadedPackage, model: str, entity: str, view: CallerView
) -> tuple[ConditionReach, Detail | None]:
    """The cell, and for `no_single_way` whether the ways were several or the one way crosses a
    dated link or a key of several columns (the two fixes a refusal can name)."""
    defn = package.models.get(model)
    if defn is None or entity not in package.graph.entities:
        return ConditionReach(model, entity, False, None, False, "cannot_reach"), None
    way, detail = _package_way(package, model, entity)
    if way is not None:
        return ConditionReach(model, entity, True, way, False, None), None
    if detail is None and defn.shared and view.shared == "accept":
        return ConditionReach(model, entity, False, None, True, None), None
    cause: Literal["cannot_reach", "no_single_way"] = (
        "cannot_reach" if detail is None else "no_single_way"
    )
    return ConditionReach(model, entity, False, None, False, cause), detail


def _package_way(
    package: LoadedPackage, model: str, entity: str
) -> tuple[EntityWay | None, Detail | None]:
    """Own key, else the package's routes line, else the single plain way (with no caller
    chain); a way with a role step, a dated link or a key of several columns never
    carries a condition, and the package's route never falls back to another way."""
    ways = plain_ways(package, model, entity)
    route = next((r for r in package.graph.routes if r.model == model and r.entity == entity), None)
    if not ways and route is None:
        return None, None
    choice = default_way(package, model, entity)
    way = choice.way
    if way is None:
        return None, "several" if ways or route is not None else None
    if route is not None and choice.chosen_by != "package_route" and choice.chosen_by != "own_key":
        return None, "several"  # a routes line the router could not follow
    if any(hop.kind == "role" for hop in way.hops):
        return None, "several"  # a routes line that starts or ends in a role
    if any(hop.dated for hop in way.hops) or any(len(hop.columns) != 1 for hop in way.hops):
        return None, "dated"
    return way, None


# ---------------------------------------------------------------- may the call go on
def permit(package: LoadedPackage, call: ParsedCall, view: CallerView) -> NotPermitted | None:
    """None when the call may go on; otherwise the one `NotPermitted`, the first cause in this
    order: a hidden name the call wrote; a table the call counts or lists that
    cannot reach a filtered entity; one that has no single plain way to it.

    A call with no metric is judged on its anchor. With no anchor, each possible candidate
    (`listing_possible`) is judged as an anchor would be; when every one is refused, the
    refusal of the first by name is returned, so the call never offers a way the view refuses.

    An edition of a package (`_undefined.edition`) defines no hidden name, so a call writes none
    of it; the row conditions are those of the whole package, whatever the edition leaves out."""
    whole = package.whole or package
    hidden = package.unknown if package.whole else _hidden.hidden_names(package, view)
    filtered = sorted(e for e in view.row_conditions if e in whole.graph.entities)
    if not hidden and not filtered:
        return None
    anchor = call.detail_model if call.metrics else listing_anchor(package, call)
    if not call.metrics and anchor is None:
        judged = [
            _judged(package, call, view, hidden, filtered, model)
            for model in sorted(listing_possible(package, call))
        ]
        if judged and all(found is not None for found in judged):
            return judged[0]
    return _judged(package, call, view, hidden, filtered, anchor)


def _judged(
    package: LoadedPackage,
    call: ParsedCall,
    view: CallerView,
    hidden: Collection[str],
    filtered: list[str],
    anchor: str | None,
) -> NotPermitted | None:
    """`permit` for one reading of the call: a listing's rows read from ``anchor``."""
    if package.whole is None:
        written = _hidden.written_hidden(package, call, hidden, () if anchor is None else (anchor,))
        if written:
            return _not_permitted("hidden_name", None, written)
    if not filtered:
        return None
    # The tables the call counts or lists first; then the member tables the call's `for`
    # entries and its metrics' `for:` entries count (their statement counts members, and every
    # count a reply carries under a view is over visible rows).
    # Both are decided here, before anything asks whether the warehouse binds.
    counted = _counted(package, call) + _listed_tables(call, anchor)
    for queried in (counted, members_counted(package, call)):
        for wanted in ("cannot_reach", "no_single_way"):
            for entity in filtered:
                names: list[str] = []
                detail: Detail | None = None
                for name, model in queried:
                    cell, why = _reach(package.whole or package, model, entity, view)
                    if cell.cause == wanted and name not in names:
                        names.append(name)
                        detail = detail or why
                if names and entity in hidden:  # a hidden entity is never named
                    return _hidden_rows(call, names)
                if names:
                    return _not_permitted(wanted, entity, names, detail)
    return None


def permit_clocks(
    package: LoadedPackage, routed: RoutedCall, view: CallerView
) -> NotPermitted | None:
    """None when no measure of a call is read by a hidden clock; otherwise the one
    `NotPermitted`. A call with a window or a grain reads each measure's rows by the clock the
    router chose for it: its table's only clock, the one its line pins, or one another table
    lends it (`order.ordered_at`). The call wrote no clock, so `permit` saw none; when that clock
    is hidden the rows would be cut and grouped by it and the reply would say how far its data
    runs. A measure of a snapshot table is read at a day of its clock whether or not the call
    asks by time, and whatever clock it names, and the reply says which day; a listing of such a
    table is refused with it. Either call is `hidden_name`, naming what the call wrote that the
    clock dates and never the clock: the measures of snapshot tables first, which no change to the
    call's time lets it read. A measure of any other table, with no window, no grain and no `for`
    entry over a period of its own, is read without its clock, and the call goes on."""
    time = routed.call.time
    by_time = time is not None and not (
        time.start is None and time.end is None and time.grain is None
    )
    # a `for` entry over a period of its own reads its measure's clock too
    by_time = by_time or any(isinstance(entry.scope, Period) for entry in routed.call.for_)
    hidden = _hidden.hidden_names(package, view)
    if not hidden:
        return None
    dated = {m.model for m in routed.measures if m.clock is not None and m.clock in hidden}
    if view.hidden_as == "not_defined":  # several clocks, each hidden: none was chosen
        dated |= {
            m.model
            for m in routed.measures
            if m.clock is None
            and (clocks := package.models[m.model].clocks)
            and all(clock.name in hidden for clock in clocks)
        }
    listed = routed.listing
    if listed is not None and (snapshot := package.models[listed.model].snapshot) is not None:
        dated |= {listed.model} if snapshot.every in hidden else set()
    kept_by = {model for model in dated if package.models[model].snapshot is not None}
    if kept_by or not by_time:
        dated, by_time = kept_by, False
    if not dated:
        return None
    names = list(
        dict.fromkeys(name for name, model in _counted(package, routed.call) if model in dated)
    ) or [m.name for m in routed.measures if m.model in dated]
    if not names:  # a listing, by its own words
        return _hidden_rows(routed.call, _listed_names(routed.call))
    joined = ", ".join(names)
    fix = _BY_TIME_FIX.format(joined) if by_time else f"Ask without {joined}."
    return NotPermitted(cause="hidden_name", entity=None, names=names, fix=fix)


# The fix of a call by time whose measure a hidden clock dates; its message is told apart by it.
_BY_TIME_FIX = "Ask for {} without time."


def _hidden_rows(call: ParsedCall, names: list[str]) -> NotPermitted:
    """The rows the call counts or lists reach a hidden entity: `hidden_name`, naming what the
    call wrote; a listing's own words when the names are its by entries."""
    listing = not call.metrics and set(names) <= set(_listed_names(call))
    return _not_permitted("hidden_name", None, names, listing=listing)


def members_counted(package: LoadedPackage, call: ParsedCall) -> list[tuple[str, str]]:
    """The member tables whose members a `for` statement counts, each with
    the name the call wrote that brings it: the entity of each of the call's `for` entries, and
    the metric (as the call wrote it) whose own `for:` entries, at any depth, name an entity."""
    out: list[tuple[str, str]] = []
    for entry in call.for_:
        own = own_table(package, entry.entity)
        if own is not None:
            out.append((entry.entity, own))
    formulas = {name: m.tree for name, m in package.metrics.items()}
    for metric in call.read_metrics:
        written: list[tuple[str, Any]] = (
            [(n.name, n) for n in _nodes(metric.formula) if isinstance(n, NameRef)]
            if metric.composed
            else [(metric.name, metric.formula)]
        )
        for name, formula in written:
            try:
                read = list(names_in(formula, formulas))
            except GrammarError:
                read = list(names_in(formula))
            for held in dict.fromkeys(n for n in read if n in package.metrics):
                for entry in package.metrics[held].for_:
                    own = own_table(package, entry.entity)
                    if own is not None:
                        out.append((name, own))
    return out


def _queried(package: LoadedPackage, call: ParsedCall) -> list[tuple[str, str]]:
    """Each table the call counts or lists, with the name the call wrote that brings it: what
    it counts (`_counted`), and the anchor of a call with no metric, which lists the groups of
    its rows."""
    anchor = call.detail_model if call.metrics else listing_anchor(package, call)
    return _counted(package, call) + _listed_tables(call, anchor)


def _listed_tables(call: ParsedCall, anchor: str | None) -> list[tuple[str, str]]:
    """A listing's anchor, once per by entry as the call wrote it; nothing with no anchor."""
    return [] if anchor is None else [(name, anchor) for name in _listed_names(call)]


def _counted(package: LoadedPackage, call: ParsedCall) -> list[tuple[str, str]]:
    """Each table the call counts, with the name the call wrote that brings it: the
    table of each measure it asks for, inside a metric, a composed
    column or a `for` entry; and the table that lists what a composed `count_distinct` of an
    attribute counts. (The member table a `for` entry's own statement counts is
    `bind_view`'s to hold: the tables listed here are this decision's.)"""
    out: list[tuple[str, str]] = []
    for metric in call.read_metrics:
        if not metric.composed:
            out += [(metric.name, m) for m in _measure_models(package, metric.formula)]
            continue
        for node in _nodes(metric.formula):
            if isinstance(node, NameRef):
                out += [(node.name, m) for m in _measure_models(package, node)]
            elif isinstance(node, Conversion):
                for name in (node.base, node.converted):
                    out += [(name, m) for m in _measure_models(package, NameRef(name))]
            elif isinstance(node, DistinctCount):
                supplier = (
                    call.detail_model
                    if call.needs_detail_model
                    else _attribute_supplier(package, node.dimension)
                )
                if supplier is not None:
                    out.append((print_tree(node.dimension), supplier))
    for entry in call.for_:
        if isinstance(entry, AnyEntry) and entry.model:
            out.append((entry.measure, entry.model))
        out += [(entry.measure, m) for m in _measure_models(package, NameRef(entry.measure))]
    return out


def _listed_names(call: ParsedCall) -> list[str]:
    """A listing as the call wrote it: its by entries, each a name."""
    return list(dict.fromkeys(print_tree(reference) for reference in call.by))


def queried_tables(package: LoadedPackage, call: ParsedCall) -> list[tuple[str, str]]:
    """Each table the call counts or lists, with the name the call wrote that brings it, for
    the engine's other modules; for a listing refused before its anchor is found, the tables it
    was read from."""
    found = _queried(package, call)
    if not call.metrics and not found:
        found = [
            (name, m) for m in listing_candidates(package, call) for name in _listed_names(call)
        ]
    return found


def _measure_models(package: LoadedPackage, formula: Any) -> list[str]:
    """The tables of every measure a formula reads at any depth, its metrics' `for:` entries
    included."""
    formulas = {name: m.tree for name, m in package.metrics.items()}
    try:
        read = list(names_in(formula, formulas))
    except GrammarError:
        read = list(names_in(formula))
    for name in list(read):
        metric = package.metrics.get(name)
        if metric is not None:
            for entry in metric.for_:
                read += [n for n in _for_measures(package, entry.measure) if n not in read]
    return list(dict.fromkeys(package.measures[n].model for n in read if n in package.measures))


def _for_measures(package: LoadedPackage, name: str) -> list[str]:
    try:
        return list(names_in(NameRef(name), {n: m.tree for n, m in package.metrics.items()}))
    except GrammarError:
        return [name]


def _attribute_supplier(package: LoadedPackage, reference: Reference) -> str | None:
    """The table that lists the attribute a chain ends in (`account.plan`: the accounts table);
    None for a key, an entity, a role or a bare column of the counted table."""
    steps = reference.steps
    if len(steps) < 2:
        return None
    entities = package.graph.entities
    before = steps[-2].name
    entity = before if before in entities else _hidden.roles(package).get(before)
    if entity is None or entity not in entities:
        return None
    return entities[entity].attributes.get(steps[-1].name)


def _not_permitted(
    cause: Literal["hidden_name", "cannot_reach", "no_single_way", "unchecked_read"],
    entity: str | None,
    names: Sequence[str],
    detail: Detail | None = None,
    *,
    listing: bool = False,
) -> NotPermitted:
    """The `not_permitted` object for a cause, its fix filled for that cause; a listing refused
    for a hidden entity its rows reach (``listing``) has a fix of its own."""
    joined = ", ".join(names)
    if cause == "hidden_name" and listing:
        fix = _LISTING_HIDDEN_FIX
    elif cause == "hidden_name":
        fix = f"Ask without {joined}."
    elif cause == "cannot_reach":
        fix = (
            f"Ask about a measure whose rows reach {entity} (the catalog lists them), or ask the "
            f"package author to link the model that holds {joined} to {entity}, or to mark it "
            f"shared: true if it holds no {entity}'s rows."
        )
    elif cause == "no_single_way" and detail == "dated":
        fix = (
            "Ask the package author for a plain single-column link from the model that holds "
            f"{joined} to {entity}."
        )
    elif cause == "no_single_way":
        fix = f"Ask the package author to add a routes line for the model that holds {joined}."
    else:
        fix = _ENGINE_FAULT
    return NotPermitted(cause=cause, entity=entity, names=list(names), fix=fix)


# The fix of a listing whose rows reach a hidden entity; its message is told apart by it.
_LISTING_HIDDEN_FIX = "List other entries, or ask for a metric."


def not_permitted_fix(cause: str, entity: str | None, names: Sequence[str]) -> NotPermitted:
    """The `not_permitted` object for a cause the seam names, its fix filled."""
    known: dict[str, Literal["hidden_name", "cannot_reach", "no_single_way", "unchecked_read"]] = {
        "hidden_name": "hidden_name",
        "cannot_reach": "cannot_reach",
        "no_single_way": "no_single_way",
    }
    return _not_permitted(known.get(cause, "unchecked_read"), entity, names)


def not_permitted_message(found: NotPermitted) -> str:
    """The reply's `message` for a `not_permitted` refusal: it names only
    what the call wrote and the filtered entity."""
    joined = ", ".join(found.names)
    if found.cause == "hidden_name" and found.fix == _LISTING_HIDDEN_FIX:
        return f"A listing by {joined} is not available to you."
    if found.cause == "hidden_name" and found.fix == _BY_TIME_FIX.format(joined):
        return f"{joined} is not available to you by time."
    if found.cause == "hidden_name":
        return f"{joined} is not available to you."
    if found.cause == "cannot_reach":
        return (
            f"{joined} cannot be answered under your row condition on {found.entity}: its rows "
            f"have no plain way to {found.entity}."
        )
    if found.cause == "no_single_way":
        return (
            f"{joined} cannot be answered under your row condition on {found.entity}: its rows "
            f"have no single plain way to {found.entity}."
        )
    if found.fix == _COMPUTED_KEY_FIX:
        return "This call cannot be checked against your row conditions, so nothing ran."
    return "A statement would have read rows outside your row conditions, so nothing ran."


# ---------------------------------------------------------------- binding
def bind_view(
    package: LoadedPackage, routed: RoutedCall, view: CallerView, *, connection: object = None
) -> BoundView | Refusal:
    """What each model the routed call reads is read through, once `permit` has passed.

    The models read: each measure's table (a listing's anchor among them), every table on the way
    of each reading (the tables in between, those looked up, the members of `any()`), the table
    that supplies each attribute,
    the member table of each `for` entry's entity, and, for each filtered entity a
    read table reaches, the tables applying its condition reads (the tables on the package's way,
    the entity's own table, the tables of the attributes the condition reads). Each that reaches a
    filtered entity carries that entity's condition; the others are read with no condition.

    Refused, as a `Refusal`, with nothing bound: a view `check_view` faults (`invalid_request`); a
    row condition on a warehouse whose adapter binds nothing (`unsupported`);
    a table the call counts that neither reaches a filtered entity nor is shared (`not_permitted`,
    which `permit` decides first, so this is the fail-closed guard)."""
    filtered = sorted(view.row_conditions)
    if not filtered:
        return BoundView(conditions=(), unconditioned=(), applied=())
    faults = check_view(package, view)
    if faults:
        return Refusal(
            "invalid_request", None, None, "the caller's view could not be read", errors=faults
        )
    wheres = {e: parse(view.row_conditions[e].where, "row_condition") for e in filtered}
    slots = slots_for(view)
    read, counted = _read_models(package, routed)
    for entity in filtered:  # what applying each condition reads, until nothing new is added
        index = 0
        while index < len(read):
            cell = condition_reach(package, read[index], entity, view)
            index += 1
            if cell.way is None:
                continue
            extra = [hop.model for hop in cell.way.hops]
            extra.append(own_table(package, entity) or "")
            extra += _condition_tables(package, entity, wheres[entity])
            read += [m for m in dict.fromkeys(extra) if m and m not in read]
    conditions: list[TableCondition] = []
    unconditioned: list[str] = []
    applied: set[str] = set()
    for model in read:
        held = 0
        for entity in filtered:
            cell, detail = _reach(package, model, entity, view)
            if cell.way is not None:
                own = {name: placed(each, model) for name, each in slots[entity].items()}
                proxy = types.MappingProxyType(own)
                conditions.append(TableCondition(model, entity, cell.way, wheres[entity], proxy))
                applied.add(entity)
                held += 1
            elif model in counted and not cell.shared:
                names = counted[model]
                assert cell.cause is not None
                found = (
                    _hidden_rows(routed.call, names)
                    if entity in _hidden.hidden_names(package, view)
                    else _not_permitted(cell.cause, entity, names, detail)
                )
                return Refusal(
                    "not_available",
                    "not_permitted",
                    None,
                    not_permitted_message(found),
                    not_permitted=found,
                )
        if not held:
            unconditioned.append(model)
    from semantic_rails._connection import native_refuses_row_conditions

    if native_refuses_row_conditions(package, connection):  # after not_permitted
        return Refusal(
            "not_available",
            "unsupported",
            None,
            "A row condition needs a warehouse whose adapter binds parameters, and this one "
            "binds none, so nothing ran.",
        )
    return BoundView(
        conditions=tuple(conditions),
        unconditioned=tuple(unconditioned),
        applied=tuple(sorted(applied)),
        any_members=_any_members(routed),
    )


def _any_members(routed: RoutedCall) -> tuple[str, ...]:
    """The member tables the call's `by` names with `any()`: the model of each `any`
    step on the way of a `by` reading."""
    found = {
        hop.model
        for measure in _routed_reads(routed)
        for reading in measure.readings
        if reading.place == "by" and reading.way is not None
        for hop in reading.way.hops
        if hop.kind == "any"
    }
    return tuple(sorted(found))


def _read_models(
    package: LoadedPackage, routed: RoutedCall
) -> tuple[list[str], dict[str, list[str]]]:
    """Every model the routed call reads, in order of first use; and the models it counts, each
    with the names the call wrote that count it: each measure's table, and the member table of a
    `for` entry's entity, whose members the statement of `for[].passing` and `for[].of`
    counts."""
    read: list[str] = []
    counted: dict[str, list[str]] = {}

    def add(model: str | None) -> None:
        if model and model in package.models and model not in read:
            read.append(model)

    for measure in _routed_reads(routed):
        add(measure.model)
        names = [measure.name] if measure.name else _listed_names(routed.call)
        for name in names:
            if name not in counted.setdefault(measure.model, []):
                counted[measure.model].append(name)
        for reading in measure.readings:
            for way in (reading.way,) if reading.way is not None else ():
                for hop in way.hops:
                    add(hop.model)
            add(reading.supplier)
        for clock in package.models[measure.model].clocks:
            for model in _clock_models(package, measure.model, clock.borrowed):
                add(model)
    for name, own in members_counted(package, routed.call):
        add(own)
        if name not in counted.setdefault(own, []):
            counted[own].append(name)
    return read, counted


def _routed_reads(routed: RoutedCall) -> tuple[RoutedMeasure, ...]:
    """Every routed read of a call: its measures, and the table it lists members from."""
    return (*routed.measures, *routed.listed)


def _clock_models(package: LoadedPackage, model: str, borrowed: Reference | None) -> list[str]:
    """The tables a borrowed clock (`order.ordered_at`) is read through: the tables on the plain
    way its chain takes and the entity's primary table, which holds the clock's column."""
    if borrowed is None or len(borrowed.steps) < 2:
        return []
    try:
        got = resolve_reference(package, model, Reference(borrowed.steps[:-1]), place="by")
    except Exception:  # noqa: BLE001 - a clock read no way is not built; the check refuses it
        return []
    if not isinstance(got, Reading) or got.way is None or got.entity is None:
        return []
    entity = package.graph.entities.get(got.entity)
    primary = [] if entity is None or entity.primary_model is None else [entity.primary_model]
    return [hop.model for hop in got.way.hops] + primary


def _condition_tables(package: LoadedPackage, entity: str, tree: Any) -> list[str]:
    """The tables a condition reads: its entity's own table for the key, and the table that lists
    each attribute it reads."""
    attributes = package.graph.entities[entity].attributes
    found: list[str] = []
    for node in _nodes(tree):
        if isinstance(node, Reference):
            word = print_tree(node)
            found.append(attributes.get(word) or own_table(package, entity) or "")
    return found


# ---------------------------------------------------------------- after compile
def verify_statement(
    package: LoadedPackage, statement: Any, bound: BoundView
) -> NotPermitted | None:
    """None when the statement may be sent; otherwise `unchecked_read`.

    By the statement's own lineage, every table it reads is a model's table (or, with no row
    condition, a rollup table a model declares); a table function is a generated series of days.
    When the view filters (the bound view lists a model), every place a model's table is read
    carries each condition the bound view gives that model, and a table no condition is given is
    one the bound view reads with none.

    "Carries" is tested on the tree, against the test the condition itself makes. The test is
    made again from the `TableCondition` (its way, its parsed condition, its slots) and must stand
    in the statement unchanged up to the names of the aliases: for a table a select reads in its
    FROM, as one whole entry of that select's WHERE (an AND of the WHERE's entries, so nothing can
    widen it), with every lookup the test reads joined as the condition joins it; for a table
    looked up, as AND-parts of its join's ON, a test of its key against a select of the same
    table that carries the condition the same way, or, for a table whose key several rows share
    (a dated table's versions, a bridge's rows), one such test for each distinct column its
    conditions start from, every one of them there. A test made otherwise, a part widened by an OR,
    negated or changed in any way, or a tree the check cannot read is `unchecked_read`.

    A read by a computed key may be written in a form this check does not know. When every read
    that does not pass is one of those, the refusal says so, and its fix is the package author's."""
    tree = getattr(statement, "tree", statement)
    try:
        tables = physical_lineage(tree)
        fault = _verify_tree(package, tree, bound, set(tables))
    except Exception:  # noqa: BLE001 - a tree the check cannot read is never sent
        fault = "unread"
    if fault is None:
        return None
    refused = _not_permitted("unchecked_read", None, [])
    return refused.model_copy(update={"fix": _COMPUTED_KEY_FIX}) if fault == "key" else refused


def _verify_tree(
    package: LoadedPackage, tree: Any, bound: BoundView, tables: set[str]
) -> Literal["unread", "key"] | None:
    """None when the tree reads nothing outside its conditions; ``key`` when each read that does
    not pass is by a computed key; ``unread`` for any other."""
    strict = bool(bound.conditions or bound.unconditioned)
    models_of = _models_of_tables(package, rollups=not strict)
    if any(table not in models_of for table in tables):
        return "unread"
    nodes = list(_tree_nodes(tree))  # walked once, read by every test below
    if not strict:
        return None
    expected = _Expected(package, bound)
    ctes = {cte.name for node in nodes if isinstance(node, SqlSelect) for cte in node.ctes}
    unshared = {m for m in bound.unconditioned if not package.models[m].shared}
    labels = _Labels(nodes, expected, models_of, set(bound.any_members))
    expected.ctes = labels.ctes
    fault: Literal["key"] | None = None
    for select in (n for n in nodes if isinstance(n, SqlSelect)):
        reads: list[tuple[SqlTableRef, SqlJoin | None]] = []
        if isinstance(select.from_table, SqlTableRef):
            reads.append((select.from_table, None))
        reads += [(j.table, j) for j in select.joins if isinstance(j.table, SqlTableRef)]
        for ref, join in reads:
            if "." not in ref.name and ref.name in ctes:
                continue
            models = labels.models_for(ref)
            if not models:
                return "unread"
            wanted = [c for c in bound.conditions if c.model in models]
            if not wanted:
                if not models & set(bound.unconditioned):
                    return "unread"
                read_for_attributes = models & set(bound.unconditioned) <= unshared
                if read_for_attributes and not labels.only_labels(select, ref, join, models):
                    if not expected.key_computed(models):
                        return "unread"
                    fault = "key"
                continue
            alias = ref.alias or ref.name
            if join is None:
                # a table two models read is read as one of them: every condition of that model
                by_model: dict[str, list[TableCondition]] = {}
                for condition in wanted:
                    by_model.setdefault(condition.model, []).append(condition)
                if not any(
                    all(expected.in_where(select, alias, c) for c in given)
                    for given in by_model.values()
                ):
                    if not any(
                        all(expected.in_where(select, alias, c, computed_key=True) for c in given)
                        for given in by_model.values()
                    ):
                        return "unread"
                    fault = "key"
            elif ref.distinct or not expected.in_lookup(join, alias, {c.model for c in wanted}):
                return "unread"
    return fault


class _Labels:
    """Where a table read only for attributes may stand: it adds no rows, it only labels
    visible ones. So it is the right
    side of a LEFT (or INNER) join whose ON ties it to the row it labels, or the source of rows of
    a select that is either a key-membership subquery (`x IN (SELECT ...)`) or a CTE read only
    that way itself, on one of its columns that is the table's key. The ON ties the table by every
    column of one of its own primary or unique key lines (one row at most). A key it carries of
    another entity ties it only when it is a member table the call's `by` names with `any()`
    (the member's rows and that `any()`'s unmatched counts), and
    then to that same entity's key on the visible row. Anything else (a RIGHT, FULL or CROSS join,
    an ON that ties no key, a carried key of any other table, a carried key tied to another
    entity's key, a key test widened by OR, the table as the source of rows a statement returns or
    counts) is an `unchecked_read`."""

    _KEEPING = frozenset({"LEFT", "LEFT OUTER", "INNER"})

    def __init__(
        self,
        nodes: Sequence[Any],
        expected: _Expected,
        models_of: Mapping[str, set[str]],
        any_members: set[str],
    ) -> None:
        self.expected = expected
        self.models_of = models_of
        self.any_members = any_members
        self.selects = [n for n in nodes if isinstance(n, SqlSelect)]
        self.ctes = {cte.name: cte.query for s in self.selects for cte in s.ctes}
        self.membership = {id(n.query) for n in nodes if isinstance(n, SqlInQuery)}

    def models_for(self, ref: SqlTableRef) -> set[str]:
        """A projected lookup and its raw facts may have different keys and conditions."""
        definitions = self.expected.package.models
        return {
            m for m in self.models_of.get(ref.name, ()) if definitions[m].distinct == ref.distinct
        }

    def only_labels(
        self, select: SqlSelect, ref: SqlTableRef, join: SqlJoin | None, models: set[str]
    ) -> bool:
        alias = ref.alias or ref.name
        carried = bool(models & self.any_members)
        if join is not None:
            return self._keyed(select, join, alias, self._key_lines(alias, models), carried)
        if id(select) in self.membership:
            return True
        names = [cte.name for s in self.selects for cte in s.ctes if cte.query is select]
        if len(names) != 1:
            return False
        # Every part of a declared key must survive projection and be tied by the outer join.
        keyed: list[list[tuple[Any, str | None]]] = []
        distinct_names = len({f.alias for f in select.select}) == len(select.select)
        for line in self._key_lines(alias, models):
            parts = [
                [
                    (SqlIdentifier(["", f.alias]), entity)
                    for f in select.select
                    if f.expression == read
                ]
                for read, entity in line
            ]
            if len(parts) == 1:
                keyed.extend([part] for part in parts[0])
            elif distinct_names and all(len(part) == 1 for part in parts):
                keyed.append([part[0] for part in parts])
        return self._joined_only(names[0], keyed, carried)

    def _key_lines(self, alias: str, models: set[str]) -> list[list[tuple[Any, str | None]]]:
        """Each key line of ``models`` as columns read under ``alias``, each with the entity its
        value must be the key of on the other row: None for the table's own primary or unique
        key (it finds one row at most whatever it is tied to)."""
        package = self.expected.package
        return [
            [
                (
                    self.expected.key_read(m, alias, c),
                    key.entity if key.kind == "foreign" else None,
                )
                for c in key.columns
            ]
            for m in sorted(models)
            for key in package.models[m].keys
        ]

    def _joined_only(
        self, name: str, keyed: list[list[tuple[Any, str | None]]], carried: bool
    ) -> bool:
        """The CTE ``name`` is read somewhere, and only as the right side of a join that keeps
        the rows it is joined to, on one of its ``keyed`` columns (a carried one only when
        ``carried``: the CTE reads a member table of the call's `any()`)."""
        found = False
        for select in self.selects:
            if isinstance(select.from_table, SqlTableRef) and select.from_table.name == name:
                return False
            for join in select.joins:
                if isinstance(join.table, SqlTableRef) and join.table.name == name:
                    alias = join.table.alias or name
                    lines = [
                        [
                            (SqlIdentifier([alias, read.parts[1]], quoted=read.quoted), entity)
                            for read, entity in line
                        ]
                        for line in keyed
                    ]
                    if not self._keyed(select, join, alias, lines, carried):
                        return False
                    found = True
        return found

    def _keyed(
        self,
        select: SqlSelect,
        join: SqlJoin,
        alias: str,
        lines: Sequence[Sequence[tuple[Any, str | None]]],
        carried: bool,
    ) -> bool:
        """A join that keeps the rows it is joined to, whose ON ties every column of one of
        ``lines``: an AND-part equates it with a value of another row (never with the table's
        own row, never a constant); a line of a key the table carries of another entity counts
        only when ``carried`` (a member table of the call's `any()`), and then only tied to a
        value that is that entity's key."""
        if join.join_type.upper() not in self._KEEPING or join.on is None:
            return False
        tied: list[tuple[Any, Any]] = []
        for part in _conjuncts([join.on]):
            if not isinstance(part, SqlBinary) or part.op != "=":
                continue
            for mine, other in ((part.left, part.right), (part.right, part.left)):
                read = _aliases_read(other)
                if read and alias not in read:
                    tied.append((mine, other))

        def holds(column: Any, entity: str | None) -> bool:
            return any(
                mine == column
                and (entity is None or (carried and entity in self._entities(select, other, 0)))
                for mine, other in tied
            )

        return any(line and all(holds(c, e) for c, e in line) for line in lines)

    def _entities(self, select: SqlSelect, expr: Any, depth: int) -> set[str]:
        """The entities whose key ``expr`` reads in ``select``: it reads one column, a key
        column of a model's table, or a column of a CTE that reads one (followed through)."""
        columns = {tuple(n.parts) for n in _tree_nodes(expr) if isinstance(n, SqlIdentifier)}
        if len(columns) != 1 or depth > 8:
            return set()
        ((alias, *rest),) = columns
        if len(rest) != 1:
            return set()
        column = rest[0]
        refs = [select.from_table, *(j.table for j in select.joins)]
        for ref in refs:
            if not isinstance(ref, SqlTableRef) or (ref.alias or ref.name) != alias:
                continue
            query = self.ctes.get(ref.name) if "." not in ref.name else None
            if isinstance(query, SqlSelect):
                return {
                    e
                    for f in query.select
                    if f.alias == column
                    for e in self._entities(query, f.expression, depth + 1)
                }
            return {
                key.entity
                for m in self.models_for(ref)
                for key in self.expected.package.models[m].keys
                if column in key.columns
            }
        return set()


def _aliases_read(expr: Any) -> set[str]:
    """The aliases an expression reads columns of (a subquery's own included)."""
    return {
        n.parts[0] for n in _tree_nodes(expr) if isinstance(n, SqlIdentifier) and len(n.parts) == 2
    }


def _models_of_tables(package: LoadedPackage, *, rollups: bool) -> dict[str, set[str]]:
    """Each warehouse table as the SQL names it, with the models that read it."""
    found: dict[str, set[str]] = {}

    def qualified(table: str) -> str:
        return table if "." in table else f"{package.schema}.{table}"

    for name, defn in package.models.items():
        found.setdefault(qualified(defn.table), set()).add(name)
        if rollups:
            for rollup in defn.rollups.values():
                found.setdefault(qualified(rollup.table), set()).add(name)
    return found


# The moment a dated table on a condition's way is read at: the statement's own (a row's clock or
# now). The test made again matches it to whatever the statement reads it at.
_MOMENT = SqlIdentifier(["the moment of the read"])
# The same moment in UTC, which a version's dates are compared with outside UTC (`Source.covers`).
_MOMENT_UTC = SqlIdentifier(["the moment of the read, in UTC"])
_OUTER = "the table looked up"  # the alias of a table looked up, in the test made again


class _Expected:
    """The test each condition makes, made again from the bound view by the builder's own
    lowering, on a build of its own (its aliases are its own and matched by `_Names`)."""

    def __init__(self, package: LoadedPackage, bound: BoundView) -> None:
        from semantic_rails._statements._context import Ctx

        self.package = package
        self.ctx = Ctx(package, cast(RoutedCall, None), dt.datetime(2000, 1, 1), bound)
        self.ctx.carries(_MOMENT, _MOMENT_UTC, True)
        self.ctes: Mapping[str, Any] = {}  # the statement's own, by name

    def in_where(
        self,
        select: SqlSelect,
        alias: str,
        condition: TableCondition,
        *,
        computed_key: bool = False,
    ) -> bool:
        """The table the select reads under `alias` carries the condition: one entry of its
        WHERE is the condition's test, its lookups joined as the condition joins them. With
        ``computed_key`` a table read before its lookup counts as the same by its table alone,
        which passes no statement: it only tells why one did not pass."""
        from semantic_rails._statements._source import Source

        source = Source(self.ctx.fresh(), condition.model)
        test = source.view_test(condition, _MOMENT)
        joins = source.joins()
        made = {cte.name: cte.query for cte in source.ctes}
        first = {cte.name: cte.query for cte in source.lookup_ctes()} if computed_key else {}
        for entry in select.where:
            names = _Names({source.alias: alias}, made, self.ctes, first)
            if names.same(test, entry) and _joined(joins, select.joins, names):
                return True
        return False

    def in_lookup(self, join: SqlJoin, alias: str, models: set[str]) -> bool:
        """The table a join looks up under `alias` carries its conditions: one AND-part of the
        join's ON tests its key against the keys of the rows its own conditions keep; for a
        table whose key several rows share (a dated table's versions, a bridge's rows), one
        AND-part for each distinct column its conditions start from, every one of them there."""
        from semantic_rails._statements._source import visible

        parts = list(_conjuncts([join.on] if join.on is not None else []))
        for model in sorted(models):
            for on in self._keys(model):
                # one test in all, or one per distinct column a condition's way starts from
                tests = visible(self.ctx.fresh(), _OUTER, model, on)
                if tests and all(
                    any(_Names({_OUTER: alias}).same(test, part) for part in parts)
                    for test in tests
                ):
                    return True
        return False

    def key_computed(self, models: set[str]) -> bool:
        """Whether one of ``models`` has a computed key whose value alone does not tell whether a
        row was found, so that the builder reads the table before it looks it up."""
        from semantic_rails._statements._shown import blank_without_a_row

        return any(
            not blank_without_a_row(self.key_read(m, _OUTER, c))
            for m in models
            for key in self.package.models[m].keys
            for c in key.columns
        )

    def key_read(self, model: str, alias: str, column: str) -> Any:
        """A key column of ``model`` as the builder reads it under ``alias``."""
        from semantic_rails._statements._source import Source

        return Source(self.ctx.fresh(), model).column(column, alias, model)

    def _keys(self, model: str) -> list[tuple[str, ...]]:
        """The columns a table is looked up on: each key line of one column, its own keys first,
        then the keys it carries (a member table of `any()` is looked up on the entity's key it
        carries, and the join beside the test ties it to the counted row)."""
        keys = sorted(self.package.models[model].keys, key=lambda k: k.kind == "foreign")
        found: list[tuple[str, ...]] = []
        for key in keys:
            if len(key.columns) == 1 and tuple(key.columns) not in found:
                found.append(tuple(key.columns))
        return found


class _Names:
    """Two trees read as the same up to the names of their aliases: each alias of the test made
    again stands for one alias of the statement, and no two for the same one."""

    def __init__(
        self,
        seed: Mapping[str, str],
        made_ctes: Mapping[str, Any] | None = None,
        actual_ctes: Mapping[str, Any] | None = None,
        read_first: Mapping[str, Any] | None = None,
    ) -> None:
        self.forward = dict(seed)
        self.backward = {actual: made for made, actual in seed.items()}
        self.made_ctes = made_ctes or {}
        self.actual_ctes = actual_ctes or {}
        self.read_first = read_first or {}

    def copy(self) -> _Names:
        twin = _Names({}, self.made_ctes, self.actual_ctes, self.read_first)
        twin.forward, twin.backward = dict(self.forward), dict(self.backward)
        return twin

    def bind(self, made: str, actual: str) -> bool:
        if made in self.forward or actual in self.backward:
            return self.forward.get(made) == actual and self.backward.get(actual) == made
        self.forward[made], self.backward[actual] = actual, made
        return True

    def same_cte(self, made: str, actual: str) -> bool:
        """A statement that builds one lookup twice numbers the second name. The two stand for
        each other only when the whole queries match."""
        one, two = self.made_ctes.get(made), self.actual_ctes.get(actual)
        first = self.read_first.get(made)
        if first is not None and two is not None:
            return bool(first.from_table.name == getattr(two.from_table, "name", None))
        if one is None or two is None:
            return False
        return _Names({}, self.made_ctes, self.actual_ctes).same(one, two)

    def same(self, made: Any, actual: Any) -> bool:
        if made is _MOMENT or made is _MOMENT_UTC:
            return True
        if type(made) is not type(actual):
            return False
        if isinstance(made, SqlTableRef):
            return (
                (made.name == actual.name or self.same_cte(made.name, actual.name))
                and made.distinct == actual.distinct
                and made.quoted == actual.quoted
                and made.quoted_distinct == actual.quoted_distinct
                and self.bind(made.alias or made.name, actual.alias or actual.name)
            )
        if isinstance(made, SqlIdentifier):
            if len(made.parts) == 2 and len(actual.parts) == 2:
                return (
                    self.bind(made.parts[0], actual.parts[0])
                    and made.parts[1] == actual.parts[1]
                    and made.quoted == actual.quoted
                )
            return bool(made.parts == actual.parts and made.quoted == actual.quoted)
        if isinstance(made, list | tuple):
            return len(made) == len(actual) and all(
                self.same(m, a) for m, a in zip(made, actual, strict=True)
            )
        names = field_names(made)
        if names is not None:
            return all(self.same(getattr(made, name), getattr(actual, name)) for name in names)
        return bool(made == actual)


def _joined(made: Sequence[SqlJoin], actual: Sequence[SqlJoin], names: _Names) -> bool:
    """Every lookup of the test made again is a join of the select, the same up to the names of
    the aliases. Taken last first: a lookup's ON names the alias of the one before it."""
    for join in reversed(made):
        wanted = (
            names.forward.get(join.table.alias or "")
            if isinstance(join.table, SqlTableRef)
            else None
        )
        for candidate in actual:
            ref = candidate.table
            if not isinstance(ref, SqlTableRef):
                continue
            name = ref.alias or ref.name
            if (wanted is not None and name != wanted) or (
                wanted is None and name in names.backward
            ):
                continue
            trial = names.copy()
            if trial.same(join, candidate):
                names.forward, names.backward = trial.forward, trial.backward
                break
        else:
            return False
    return True


def _conjuncts(parts: Sequence[Any]) -> Iterator[Any]:
    """The parts of a list of tests read as one AND, an AND of them opened up."""
    for part in parts:
        if isinstance(part, SqlBinary) and part.op.upper() == "AND":
            yield from _conjuncts([part.left, part.right])
        else:
            yield part


def _tree_nodes(node: Any) -> Iterator[Any]:
    """Every node of an SQL tree: selects inside CTEs, joins, subqueries and set queries too."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, list | tuple):
            stack.extend(reversed(current))
            continue
        yield current
        names = field_names(current)
        if names is not None:
            stack.extend(reversed([getattr(current, name) for name in names]))
