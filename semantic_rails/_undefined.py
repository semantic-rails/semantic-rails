"""semantic_rails._undefined: a hidden name answered as a name the package does not define.

For a caller's view whose `hidden_as` is `"not_defined"`. Private to the engine, for api.py.

- **The edition** (`edition`) is the package one caller may name: the loaded package with every
  hidden definition left out, so what a refusal says, offers and lists is worked out where those
  definitions are not. The names left out mean nothing in it (`LoadedPackage.unknown`), also where
  a table or a column of the warehouse is spelled the same.
- **What answers.** A call the whole package answers under the view is answered by it, so the
  numbers of an answer never depend on the setting. Any other call, and one whose reply would name
  a column by a name left out (`_spells`), is decided in the edition: it is
  refused there, or answered by what is left (the one date, or the one way, the caller may use).
  Statements are always built from the whole package, and the row conditions are always its own.
- **What stays as it is.** A definition the caller may use can rest on one the view hides. The
  edition keeps those: a table's only clock, the clock a measure pins, the clock a snapshot is
  taken by, and the way the package picks. A clock it keeps has `UNNAMED` before its name, which
  no call can write; a sentence that would show one is said without it (`said`), and a call that
  needs one is refused as `not_permitted`, as it is without the setting.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import Any

from semantic_rails import _hidden
from semantic_rails._query_route import _route, order_inputs
from semantic_rails.call import Call, ParsedCall, parse_call
from semantic_rails.caller_view import CallerView
from semantic_rails.grammar import print_tree
from semantic_rails.package_model import UNNAMED, ClockDef, LoadedPackage, ModelDef, Package
from semantic_rails.refusal import NotPermitted, Refusal
from semantic_rails.result import QueryResult
from semantic_rails.routing import UNANSWERED, RoutedCall, RoutedMeasure
from semantic_rails.seam import (
    not_permitted_fix,
    not_permitted_message,
    permit,
    permit_clocks,
)


# ---------------------------------------------------------------- the package a caller may name
def edition(package: Package, hidden: frozenset[str]) -> Package:
    """The package with every name in `hidden` left out; `hidden` is `_hidden.hidden_names`'s, so
    what is left names none of them. It is worked out for the call and kept nowhere: it belongs
    to one caller's view."""
    loaded: LoadedPackage = package._loaded
    entities = {
        name: replace(
            entity,
            attributes={
                attribute: supplier
                for attribute, supplier in entity.attributes.items()
                if f"{name}.{attribute}" not in hidden
                and not (attribute in hidden and attribute in loaded.models[supplier].dimensions)
            },
        )
        for name, entity in loaded.graph.entities.items()
        if name not in hidden
    }
    graph = replace(
        loaded.graph,
        entities=entities,
        links=tuple(
            link
            for link in loaded.graph.links
            if link.source not in hidden and link.target not in hidden
        ),
    )
    left = replace(
        loaded,
        graph=graph,
        models={name: _model(loaded, model, hidden) for name, model in loaded.models.items()},
        measures={
            name: replace(m, pinned_clock=UNNAMED + m.pinned_clock)
            if m.pinned_clock is not None and m.pinned_clock in hidden
            else m
            for name, m in loaded.measures.items()
            if name not in hidden
        },
        metrics={name: m for name, m in loaded.metrics.items() if name not in hidden},
        unknown=hidden,
        whole=loaded,
    )
    seen = package.model_copy()
    seen._loaded = left
    return seen


def _model(package: LoadedPackage, model: ModelDef, hidden: frozenset[str]) -> ModelDef:
    """One table with the hidden columns, keys, clocks and measures of it left out."""

    def shown(column: str) -> bool:
        # as `_hidden.reference_hidden` reads a bare name beside a measure of this table
        return column not in hidden and not any(
            entity.attributes.get(column) == model.name
            and (entity.name in hidden or f"{entity.name}.{column}" in hidden)
            for entity in package.graph.entities.values()
        )

    snapshot = model.snapshot
    if snapshot is not None:
        snapshot = replace(
            snapshot,
            of=None if snapshot.of in hidden else snapshot.of,
            every=UNNAMED + snapshot.every if snapshot.every in hidden else snapshot.every,
        )
    return replace(
        model,
        keys=tuple(k for k in model.keys if k.entity not in hidden and k.role not in hidden),
        derived={name: column for name, column in model.derived.items() if shown(name)},
        clocks=_clocks(model.clocks, hidden),
        dimensions=tuple(name for name in model.dimensions if shown(name)),
        measures=tuple(name for name in model.measures if name not in hidden),
        snapshot=snapshot,
    )


def _clocks(clocks: tuple[ClockDef, ...], hidden: frozenset[str]) -> tuple[ClockDef, ...]:
    """The clocks a caller may name. A table's only clock is kept when it is hidden: it dates the
    rows whatever a caller sees, and `permit_clocks` refuses the call that would show it."""
    shown = tuple(clock for clock in clocks if clock.name not in hidden)
    if shown or len(clocks) != 1:
        return shown
    return (replace(clocks[0], name=UNNAMED + clocks[0].name),)


def built_from_whole(routed: RoutedCall) -> RoutedCall:
    """What an edition routed, with each clock it kept named as the whole package names it, for
    the statements and the row conditions, which are built from that one."""

    def own(clock: str | None) -> str | None:
        return None if clock is None else clock.removeprefix(UNNAMED)

    def named(measure: RoutedMeasure) -> RoutedMeasure:
        moments = tuple(replace(m, clock=own(m.clock)) for m in measure.moments)
        return replace(measure, clock=own(measure.clock), moments=moments)

    return replace(
        routed,
        measures=tuple(named(measure) for measure in routed.measures),
        listing=None if routed.listing is None else named(routed.listing),
    )


def said(refusal: Refusal, unknown: Collection[str]) -> Refusal:
    """A refusal of an edition, with nothing in it of a name it had to keep: a sentence that would
    show a clock is said without it, and an entry says no way that passes a name left out."""
    return replace(
        refusal,
        message=UNANSWERED if _shows(refusal.message) else refusal.message,
        subject=None if _shows(refusal.subject) else refusal.subject,
        options=tuple(o for o in refusal.options if not _shows((o.send, o.means))),
        instead=tuple(i for i in refusal.instead if not _shows((i.send, i.means))),
        routing=tuple(
            entry
            if entry.used is None or set(entry.used.split(".")).isdisjoint(unknown)
            else entry.model_copy(update={"used": None})
            for entry in refusal.routing
        ),
    )


def _shows(part: Any) -> bool:
    """Whether a text, or any text of a call fragment, writes a name with `UNNAMED` before it."""
    if isinstance(part, str):
        return UNNAMED in part
    if isinstance(part, dict):
        return any(_shows(key) or _shows(value) for key, value in part.items())
    return isinstance(part, list | tuple) and any(_shows(item) for item in part)


def route_names(package: LoadedPackage, hidden: frozenset[str]) -> frozenset[str]:
    """The hidden names a statement of the whole package may pass without the call writing one:
    the entities, the roles and the clocks."""
    clocks = {clock.name for model in package.models.values() for clock in model.clocks}
    return hidden & {*package.graph.entities, *_hidden.roles(package), *clocks}


# ---------------------------------------------------------------- what a call gets
def decide_seen(
    package: Package, seen: Package, call: Call, view: CallerView, hidden: frozenset[str]
) -> RoutedCall | Refusal:
    """The routed call when the whole package answers it under the view, and otherwise what the
    edition `seen` decides: the routed call, or the refusal of a package that defines no hidden
    name."""
    loaded: LoadedPackage = package._loaded
    try:
        routed = _permitted(loaded, call, view, hidden)
    except RecursionError:  # what a hidden metric nests is not this caller's to be told
        routed = None
    if isinstance(routed, RoutedCall) and not _spells(routed, hidden):
        return _dated_as_seen(loaded, routed, hidden)
    return _permitted(seen._loaded, call, view, hidden)


def _permitted(
    package: LoadedPackage, call: Call, view: CallerView, hidden: frozenset[str]
) -> RoutedCall | Refusal:
    """What the view lets a call read of a package, or of an edition of it, routed."""
    whole = package.whole or package
    parsed: ParsedCall = order_inputs(package, parse_call(call))
    found = permit(package, parsed, view)
    if found is not None:
        return _refused(found)
    routed = _route(package, parsed, () if package.whole else hidden)
    if isinstance(routed, Refusal):
        return routed
    if package.whole is not None:
        routed = built_from_whole(routed)
        # The guard of the edition: nothing it routes is hidden. A clock no measure of the call
        # lists has been refused, or dates nothing, as any other word there does
        time = parsed.time
        read = parsed if time is None else replace(parsed, time=replace(time, clock=None))
        listed = () if routed.listing is None else (routed.listing.model,)
        written = _hidden.written_hidden(whole, read, hidden, listed)
        if written:
            return _refused(not_permitted_fix("hidden_name", None, written))
    dated = permit_clocks(whole, routed, view)
    return routed if dated is None else _refused(dated)


def _refused(found: NotPermitted) -> Refusal:
    message = not_permitted_message(found)
    return Refusal("not_available", "not_permitted", None, message, not_permitted=found)


def _spells(routed: RoutedCall, hidden: Collection[str]) -> bool:
    """Whether a column of the reply would be named by a hidden name the call did not write: the
    long form of `any(user).country` names the entity the members hang off."""
    reads = (*routed.measures, *(() if routed.listing is None else (routed.listing,)))
    return any(
        not set(reading.name.split(".")).isdisjoint(hidden)
        for measure in reads
        for reading in measure.readings
        if reading.place != "measure" and reading.name != reading.reference
    )


def _dated_as_seen(
    package: LoadedPackage, routed: RoutedCall, hidden: frozenset[str]
) -> RoutedCall:
    """A measure dated by the only clock the caller may use is said to be, whether or not the call
    named it."""

    def seen(measure: RoutedMeasure) -> RoutedMeasure:
        shown = [c.name for c in package.models[measure.model].clocks if c.name not in hidden]
        if measure.clock_set_by == "call" and shown == [measure.clock]:
            return replace(measure, clock_set_by="only_clock")
        return measure

    return replace(routed, measures=tuple(seen(measure) for measure in routed.measures))


def answered_as_seen(result: QueryResult, call: ParsedCall) -> QueryResult:
    """An answer that says nothing of how a measure is dated where its clock is left out, and
    repeats the clock the call wrote, whatever it is spelled like."""
    time = result.time
    if time is None:
        return result
    if call.time is not None and call.time.clock is not None:
        time = time.model_copy(update={"clock": print_tree(call.time.clock)})
    measures: list[Any] = [
        m.model_copy(update={"clock_set_by": None}) if m.clock is None else m for m in time.measures
    ]
    reasons = result.null_reasons
    if all(m.clock is None for m in time.measures):  # no date, so none that a run would read
        reasons = {at: why for at, why in reasons.items() if not at.startswith(_DATED_THROUGH)}
    return result.model_copy(
        update={
            "time": time.model_copy(update={"measures": measures}),
            "null_reasons": reasons,
        }
    )


_DATED_THROUGH = "time.measures[].data_through"
