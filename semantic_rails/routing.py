"""semantic_rails.routing: the router.

Plain ways, the default way, what one reference reads, and a whole call (every reference each
measure must reach, the moments a dated model is read at, the clock that dates each measure), with
the routing refusals. Also the unmatched cases the SQL piece counts. The router reads a
`LoadedPackage`, never a warehouse, and raises nothing for anything in a package or a call; where
the routing rules are silent the answer is `not_available`, reason `unsupported`.
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from semantic_rails.call import ParsedCall, ParsedTime
from semantic_rails.grammar import (
    And,
    Arithmetic,
    ChainStep,
    Comparison,
    Conversion,
    DistinctCount,
    ForEntry,
    GrammarError,
    InList,
    IsNull,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Not,
    Or,
    Reference,
    Share,
    Statistic,
    TextMatch,
    TimeFunction,
    parse,
    print_tree,
)
from semantic_rails.package_model import (
    EntityDef,
    KeyLine,
    LinkDef,
    LoadedPackage,
    ModelDef,
    RouteDef,
)
from semantic_rails.refusal import ByName, CallError, Instead, Option, Refusal, RoutingEntry, Way

Place = Literal["by", "where", "for", "measure", "per", "clock"]
ChosenBy = Literal["own_key", "caller_chain", "package_route", "single_way", "measure_prefix"]


# ---------------------------------------------------------------- the routes of a table, once
# The ways of a loaded package depend on the package alone, which never changes once loaded, so
# each is worked out once per package and kept: a catalog that asks the router one question per
# table and name, or a contract that walks every way, reads each table's routes once.
# The memo is keyed by the package through a weak reference with no callback and
# holds no strong reference to it. The memo is read and written under one lock, which is never
# held for a computation; a key one thread is working out is waited for by the
# others rather than worked out again. No reply depends on whether it is warm.
_MEMO_LOCK = threading.Lock()
_MEMOS: dict[int, tuple[weakref.ref[LoadedPackage], dict[tuple[Any, ...], Any]]] = {}


def _memo(package: LoadedPackage) -> dict[tuple[Any, ...], Any]:
    """The package's memo; the caller holds `_MEMO_LOCK`."""
    held = _MEMOS.get(id(package))
    if held is not None and held[0]() is package:
        return held[1]
    for key in [key for key, (ref, _) in _MEMOS.items() if ref() is None]:
        del _MEMOS[key]
    memo: dict[tuple[Any, ...], Any] = {}
    _MEMOS[id(package)] = (weakref.ref(package), memo)
    return memo


def _once(package: LoadedPackage, key: tuple[Any, ...], work: Callable[[], Any]) -> Any:
    """What `work` gives for this package and key, worked out the first time it is asked. A
    work that raises leaves nothing behind: the next asker works it out again."""
    with _MEMO_LOCK:
        memo = _memo(package)
        held = memo.get(key, _MISSING)
        while held is _WORKING:  # another thread is working it out
            _MEMO_DONE.wait()
            held = memo.get(key, _MISSING)
        if held is not _MISSING:
            return held
        memo[key] = _WORKING
    try:
        value = work()
    except BaseException:
        with _MEMO_LOCK:
            del memo[key]
            _MEMO_DONE.notify_all()
        raise
    with _MEMO_LOCK:
        memo[key] = value
        _MEMO_DONE.notify_all()
    return value


_MEMO_DONE = threading.Condition(_MEMO_LOCK)
_MISSING = object()
_WORKING = object()


# ---------------------------------------------------------------- plain ways
def plain_ways(package: LoadedPackage, model: str, entity: str) -> tuple[EntityWay, ...]:
    """Every plain way from a model to an entity; see `_plain_ways`. Worked out once."""
    found: tuple[EntityWay, ...] = _once(
        package, ("plain_ways", model, entity), lambda: _plain_ways(package, model, entity)
    )
    return found


def _plain_ways(package: LoadedPackage, model: str, entity: str) -> tuple[EntityWay, ...]:
    """Every plain way from a model to an entity.

    Own key: a model that holds a plain key of the entity reaches it by that column, and by no
    other way. Otherwise a way starts from a plain key the model holds and goes along `->` links,
    from the many side to the one side, or across a one-to-one link in either direction; it never
    passes an entity the model holds a plain key of, nor the same entity twice. Two chains over the
    same columns are one way. A role key is never a plain way. In the order of the model's key
    lines, then of graph.yml's links. The model's own rows are read directly, so an own-key hop is
    never dated."""
    defn = package.models[model]  # KeyError for a model or an entity the package does not have
    package.graph.entities[entity]
    plain = _plain_keys(defn)
    if entity in plain:
        return (EntityWay(model, entity, (_own_hop(model, entity, plain[entity]),)),)
    ways: dict[tuple[tuple[str, tuple[str, ...]], ...], EntityWay] = {}
    for start, key in plain.items():
        first = _own_hop(model, start, key)
        for hops in _along_links(package, (first,), frozenset(plain), entity):
            ways.setdefault(
                tuple((h.model, h.columns) for h in hops), EntityWay(model, entity, hops)
            )
    return tuple(ways.values())


def _own_hop(model: str, entity: str, key: KeyLine) -> Hop:
    return Hop(entity, entity, "own_key", model, key.columns, False)


def _plain_keys(defn: ModelDef) -> dict[str, KeyLine]:
    """A model's plain keys, by entity: the first plain key line of each entity."""
    plain: dict[str, KeyLine] = {}
    for key in defn.keys:
        if key.role is None:
            plain.setdefault(key.entity, key)
    return plain


def _roles(defn: ModelDef) -> dict[str, KeyLine]:
    """A model's role keys, by role name."""
    return {key.role: key for key in defn.keys if key.role is not None}


def _link_step(
    package: LoadedPackage, at: str, step: str
) -> tuple[Literal["many_to_one", "one_to_one"], LinkDef] | None:
    """The `->` link that goes from `at` to `step` forwards, if there is one."""
    for link in package.graph.links:
        if link.arrow != "->":
            continue
        if link.source == at and link.target == step:
            return ("one_to_one" if link.cardinality == "one_to_one" else "many_to_one"), link
        if link.target == at and link.source == step and link.cardinality == "one_to_one":
            return "one_to_one", link
    return None


def _along_links(
    package: LoadedPackage, hops: tuple[Hop, ...], held: frozenset[str], entity: str
) -> Iterator[tuple[Hop, ...]]:
    at = hops[-1].entity
    if at == entity:
        yield hops
        return
    passed = {hop.entity for hop in hops}
    for link in package.graph.links:
        step = link.target if link.source == at else link.source if link.target == at else None
        if step is None or step in passed or step in held:
            continue
        hop = _link_hop(package, at, step)
        if hop is not None and hop.model == link.model:
            yield from _along_links(package, (*hops, hop), held, entity)


def _link_hop(package: LoadedPackage, at: str, step: str) -> Hop | None:
    found = _link_step(package, at, step)
    if found is None:
        return None
    kind, link = found
    holder = package.models.get(link.model)
    carried = _plain_keys(holder).get(step) if holder is not None else None
    if holder is None or carried is None:
        return None
    return Hop(step, step, kind, link.model, carried.columns, link.dated)


# ---------------------------------------------------------------- the default way
def default_way(package: LoadedPackage, model: str, entity: str) -> WayChoice:
    """The default way with no caller chain, and the suggestions when it picks none."""
    way, chosen, ways = _pick(package, model, entity)
    if way is not None:
        return WayChoice(model, entity, way, chosen, ways, (), None)
    if ways:
        return WayChoice(model, entity, None, None, ways, (), _first_line(model, entity, ways, []))
    found = _suggest(package, model, entity)
    by_name = tuple(ByName(send=s.send, kind=s.kind, overlapping=s.kind == "any") for s in found)
    return WayChoice(model, entity, None, None, (), by_name, _first_line(model, entity, (), found))


def _pick(
    package: LoadedPackage, model: str, entity: str
) -> tuple[
    EntityWay | None,
    Literal["own_key", "package_route", "single_way"] | None,
    tuple[EntityWay, ...],
]:
    """Own key, else the routes line, else the single plain way; hop count never decides.
    Worked out once per package, model and entity."""
    picked: tuple[
        EntityWay | None,
        Literal["own_key", "package_route", "single_way"] | None,
        tuple[EntityWay, ...],
    ] = _once(package, ("pick", model, entity), lambda: _picked(package, model, entity))
    return picked


def _picked(
    package: LoadedPackage, model: str, entity: str
) -> tuple[
    EntityWay | None,
    Literal["own_key", "package_route", "single_way"] | None,
    tuple[EntityWay, ...],
]:
    ways = plain_ways(package, model, entity)
    if ways and ways[0].hops[0].kind == "own_key" and len(ways[0].hops) == 1:
        return ways[0], "own_key", ways
    route = next((r for r in package.graph.routes if r.model == model and r.entity == entity), None)
    routed = None if route is None else _route_way(package, route)
    if routed is not None:
        return routed, "package_route", ways
    if len(ways) == 1:
        return ways[0], "single_way", ways
    return None, None, ways


def _route_way(package: LoadedPackage, route: RouteDef) -> EntityWay | None:
    """The way a routes line names: its first name may be a role key of the
    model; then plain links; then `as <role>`, a role of the model or of the reached member table."""
    defn = package.models.get(route.model)
    if defn is None:
        return None
    hops: list[Hop] = []
    for index, name in enumerate(route.through):
        if index == 0 and name in _roles(defn):
            key = _roles(defn)[name]
            hops.append(Hop(name, key.entity, "role", route.model, key.columns, False))
        elif index == 0 and name in _plain_keys(defn):
            hops.append(_own_hop(route.model, name, _plain_keys(defn)[name]))
        else:
            hop = _link_hop(package, hops[-1].entity, name) if hops else None
            if hop is None:
                return None
            hops.append(hop)
    if route.as_role is not None:
        if not hops:
            own = _roles(defn).get(route.as_role)
            if own is None:
                return None
            hops.append(Hop(route.as_role, own.entity, "role", route.model, own.columns, False))
        else:
            held = _member_role(package, hops[-1].entity, route.as_role)
            if held is None:
                return None
            hops.append(held)
    elif hops and hops[-1].entity != route.entity:
        last = _link_hop(package, hops[-1].entity, route.entity)
        if last is None:
            return None
        hops.append(last)
    if not hops or hops[-1].entity != route.entity:
        return None
    return EntityWay(route.model, route.entity, tuple(hops))


def _members(package: LoadedPackage, entity: str) -> tuple[str, ...]:
    """The tables that list an entity's members: its primary table, then its unique side tables."""
    found = package.graph.entities.get(entity)
    if found is None:
        return ()
    names = (found.primary_model, *found.unique_models)
    return tuple(name for name in names if name is not None and name in package.models)


def _member_role(package: LoadedPackage, entity: str, role: str) -> Hop | None:
    """A role held by a member table of an entity, as a hop."""
    for member in _members(package, entity):
        key = _roles(package.models[member]).get(role)
        if key is not None:
            dated = package.models[member].valid is not None
            return Hop(role, key.entity, "role", member, key.columns, dated)
    return None


def _reached(
    package: LoadedPackage, model: str, *, plain_only: bool
) -> list[tuple[str, EntityWay]]:
    """Every entity a default way is picked to from the model, in graph.yml's order; with
    `plain_only`, only ways with no role step (a role never sets where any() starts). Worked out
    once."""
    found: tuple[tuple[str, EntityWay], ...] = _once(
        package,
        ("reached", model, plain_only),
        lambda: tuple(_reached_from(package, model, plain_only=plain_only)),
    )
    return list(found)


def _reached_from(
    package: LoadedPackage, model: str, *, plain_only: bool
) -> list[tuple[str, EntityWay]]:
    out: list[tuple[str, EntityWay]] = []
    for entity in package.graph.entities:
        way = _pick(package, model, entity)[0]
        if way is not None and not (plain_only and any(h.kind == "role" for h in way.hops)):
            out.append((entity, way))
    return out


def _hangs_off(package: LoadedPackage, member: str, entity: str) -> LinkDef | None:
    """The link by which members of `member` hang off one `entity` in a many relation."""
    for link in package.graph.links:
        if link.arrow == "->" and link.source == member and link.target == entity:
            if link.cardinality != "one_to_one":
                return link
        elif (
            link.arrow == "<->"
            and {link.source, link.target} == {member, entity}
            and member != entity
        ):
            return link
    return None


def _any_hop(package: LoadedPackage, link: LinkDef, member: str) -> Hop | None:
    holder = package.models.get(link.model)
    if holder is None:
        return None
    key = _plain_keys(holder).get(member)
    if key is None:
        return None
    return Hop(f"any({member})", member, "any", link.model, key.columns, holder.valid is not None)


# ---------------------------------------------------------------- what a reply suggests
@dataclass(frozen=True)
class _Suggestion:
    send: str  # the prefix alone: "owner", "account.owner", "any(user)"
    kind: Literal["role", "any"]
    route: str | None  # the routes value that would make it the default, when one can


def _suggest(package: LoadedPackage, model: str, entity: str) -> list[_Suggestion]:
    """What a reply suggests; see `_suggested`. Worked out once."""
    found: tuple[_Suggestion, ...] = _once(
        package, ("suggest", model, entity), lambda: tuple(_suggested(package, model, entity))
    )
    return list(found)


def _suggested(package: LoadedPackage, model: str, entity: str) -> list[_Suggestion]:
    """What a reply suggests: the model's own roles, then roles held by the member tables
    of the entities the default way reaches, then any(); each with plain links after it, never
    returning to an entity already passed; each printed once, short unless the short form has
    two meanings."""
    defn = package.models[model]
    held = frozenset(_plain_keys(defn))
    own = _roles(defn)
    found: list[_Suggestion] = []
    for role, key in own.items():
        if key.entity in held:
            continue
        for path in _onward(package, key.entity, entity, held | {key.entity}):
            route = f"as {role}" if not path else None
            found.append(_Suggestion(".".join((role, *path)), "role", route))
    reached = _reached(package, model, plain_only=False)
    by_role: dict[str, list[tuple[str, EntityWay, Hop]]] = {}
    for start, way in reached:
        for member in _members(package, start):
            if member == model:
                continue
            for role in _roles(package.models[member]):
                hop = _member_role(package, start, role)
                if hop is not None and start not in [s for s, _, _ in by_role.get(role, [])]:
                    by_role.setdefault(role, []).append((start, way, hop))
    for role, places in by_role.items():
        long = role in own or len({start for start, _, _ in places}) > 1
        for start, way, hop in places:
            passed = held | {h.entity for h in way.hops}
            if hop.entity in passed:
                continue  # a role cycle such as account, owner, account is pruned
            prefix = f"{start}.{role}" if long else role
            for path in _onward(package, hop.entity, entity, passed | {hop.entity}):
                found.append(
                    _Suggestion(".".join((prefix, *path)), "role", _role_route(way, role, path))
                )
    plain = _reached(package, model, plain_only=True)
    for member in package.graph.entities:
        if member in held or plain_ways(package, model, member):
            continue
        starts = [(start, way) for start, way in plain if _hangs_off(package, member, start)]
        for start, way in starts:
            prefix = f"any({member})" if len(starts) == 1 else f"{start}.any({member})"
            passed = held | {h.entity for h in way.hops} | {member}
            for path in _onward(package, member, entity, passed):
                found.append(_Suggestion(".".join((prefix, *path)), "any", None))
    unique: dict[str, _Suggestion] = {}
    for suggestion in found:
        unique.setdefault(suggestion.send, suggestion)
    return list(unique.values())


def _role_route(way: EntityWay, role: str, path: tuple[str, ...]) -> str | None:
    """The routes value for a role reached along a way, when a routes line can name it: a role
    step may only start a route, and a role in the middle is not in 0.4.0."""
    if (
        path
        or any(h.kind == "role" for h in way.hops[1:])
        or any(h.kind == "any" for h in way.hops)
    ):
        return None
    return f"through {'.'.join(h.name for h in way.hops)} as {role}"


def _onward(
    package: LoadedPackage, start: str, target: str, passed: frozenset[str]
) -> list[tuple[str, ...]]:
    """The plain-link paths from `start` to `target` that pass no entity in `passed`."""
    if start == target:
        return [()]
    out: list[tuple[str, ...]] = []
    for step in package.graph.entities:
        if step in passed or _link_step(package, start, step) is None:
            continue
        out += [(step, *rest) for rest in _onward(package, step, target, passed | {step})]
    return out


def _first_line(
    model: str, entity: str, ways: tuple[EntityWay, ...], found: list[_Suggestion]
) -> str | None:
    """The graph.yml line that would set a default: for several
    ways the first; with readings by name the first a routes line may name (never an any())."""
    value: str | None = f"through {'.'.join(h.name for h in ways[0].hops[:-1])}" if ways else None
    if value is None:
        value = next((s.route for s in found if s.route is not None), None)
    if value is None:
        return None
    return f"graph.yml, under routes:  {model} -> {entity}: {value}"


# ---------------------------------------------------------------- one reference
@dataclass(frozen=True)
class _Fail:
    """A refusal, with what a routing entry needs to say about it and the readings it offers."""

    refusal: Refusal
    entity: str | None = None  # the entity a routing entry names; None when there is no entry
    ways: tuple[EntityWay, ...] = ()
    by_name: tuple[ByName, ...] = ()  # sends written in full
    to_set_one: str | None = None
    rest: str = ""  # what the reference writes after the entity, for each way's send
    readings: tuple[
        tuple[str, str, bool], ...
    ] = ()  # the references offered: (text, means, overlapping)
    fault: tuple[str, str] | None = None  # invalid_request: (problem, fix)


def resolve_reference(
    package: LoadedPackage,
    model: str,
    reference: Reference,
    *,
    place: Place,
) -> Reading | Refusal:
    """What one written reference reads from one model at one place in a call."""
    package.models[model]  # KeyError for a model the package does not have
    got = _read(package, model, reference, place)
    if isinstance(got, Reading):
        return got
    return _with_options(got, lambda text: {_call_key(place): [text]}, place).refusal


def _call_key(place: Place) -> str:
    return place if place in ("by", "where", "for") else "by"


def _with_options(fail: _Fail, send: Any, place: Place, at: str | None = None) -> _Fail:
    """The refusal with its options or its error filled for the place it was asked at."""
    refusal = fail.refusal
    if fail.fault is not None:
        problem, fix = fail.fault
        error = CallError(at=at or place, problem=problem, fix=fix)
        refusal = _replace_refusal(refusal, errors=(error,))
    elif (
        refusal.verdict == "more_than_one_meaning"
        and fail.readings
        and place not in ("measure", "for")
    ):
        # A for entry names its entity with no way, so no reading of one
        # can be sent: the ways are in routing.
        options = tuple(
            Option(send=send(text), means=means, overlapping=overlapping)
            for text, means, overlapping in fail.readings
        )
        refusal = _replace_refusal(refusal, options=options)
    by_name = fail.by_name
    if place == "for":
        # any() is read in by only, so a for is never offered one
        by_name = tuple(b for b in by_name if b.kind != "any")
        if fail.by_name and not by_name:
            refusal = _replace_refusal(refusal, message=_NOTHING_REACHES.format(fail.entity))
    return _Fail(
        refusal, fail.entity, fail.ways, by_name, fail.to_set_one, fail.rest, fail.readings
    )


def _replace_refusal(refusal: Refusal, **changes: Any) -> Refusal:
    values = {name: getattr(refusal, name) for name in refusal.__dataclass_fields__}
    values.update(changes)
    return Refusal(**values)


def _invalid(problem: str, fix: str) -> _Fail:
    return _Fail(
        Refusal("invalid_request", None, None, "the call could not be read"), fault=(problem, fix)
    )


def _refuse(
    reason: Literal["not_defined", "raw_column", "forbidden_by_rule", "unsupported", "no_route"],
    subject: str,
    message: str,
    *,
    instead: tuple[Instead, ...] = (),
    closest: tuple[Any, ...] = (),
) -> _Fail:
    return _Fail(
        Refusal("not_available", reason, subject, message, instead=instead, closest=closest)
    )


def _ask(subject: str, message: str, readings: tuple[tuple[str, str, bool], ...]) -> _Fail:
    return _Fail(Refusal("more_than_one_meaning", None, subject, message), readings=readings)


def _is_model_name(package: LoadedPackage, name: str) -> bool:
    return name in package.models or name in _tables(package)


def _tables(package: LoadedPackage) -> frozenset[str]:
    """Every model's `table:`, read once per package."""
    found: frozenset[str] = _once(
        package, ("tables",), lambda: frozenset(m.table for m in package.models.values())
    )
    return found


def _defined_elsewhere(package: LoadedPackage, name: str) -> bool:
    """A name that is something a call may write besides a model: entity, role, measure, metric,
    dimension or clock."""
    if name in package.graph.entities or name in package.measures or name in package.metrics:
        return True
    for defn in package.models.values():
        if name in _roles(defn) or name in defn.dimensions or name in defn.derived:
            return True
        if any(clock.name == name for clock in defn.clocks):
            return True
    return False


def _model_name_fault(
    package: LoadedPackage, reference: Reference, *, entity_slot: bool = False
) -> bool:
    """A table or model name where a call names entities. A dotted
    warehouse name (schema.table) is found in the steps it spans. In an entity slot (a for entry's
    entity) only an entity or a role is due, so a model name that is also a measure is a fault."""
    steps = reference.steps
    names = [step.name for step in steps]
    tables = _tables(package)
    if not any(step.any for step in steps) and any(
        ".".join(names[:end]) in tables for end in range(2, len(names) + 1)
    ):
        return True
    heads = steps if len(steps) == 1 else steps[:-1]
    for step in heads:
        if step.any or not _is_model_name(package, step.name):
            continue
        if len(steps) == 1 and not entity_slot and _defined_elsewhere(package, step.name):
            continue
        if step.name in package.graph.entities or any(
            step.name in _roles(d) for d in package.models.values()
        ):
            continue
        return True
    return False


_MODEL_NAME_FIX = "write the entity or role: account.plan, owner.country"
_ANY_IN_WHERE_FIX = "filter entities in for: account with users > 0 where country = 'US'"
_MEASURE_IN_WHERE_FIX = "filter entities by it in for: account with sms_sent > 1"


def _disallowed(package: LoadedPackage, name: str) -> str | None:
    """The entity whose disallowed names hold this one, in any letter case."""
    lowered = name.lower()
    for entity in package.graph.entities.values():
        if lowered in (n.lower() for n in entity.disallowed_names):
            return entity.name
    return None


def _read(
    package: LoadedPackage, model: str, reference: Reference, place: Place
) -> Reading | _Fail:
    text = print_tree(reference)
    if _model_name_fault(package, reference):
        return _invalid(f"{text} names a table, where the call names entities.", _MODEL_NAME_FIX)
    if any(step.any for step in reference.steps):
        if place in ("where", "for"):
            return _invalid(f"any() is for by only: {text}.", _ANY_IN_WHERE_FIX)
        if place != "by":
            return _refuse("unsupported", text, f"any() is read in by only: {text}.")
    if len(reference.steps) == 1 and not reference.steps[0].any:
        return _single(package, model, reference.steps[0].name, text, place)
    return _Chain(package, model, reference, place, text).walk()


def _single(
    package: LoadedPackage, model: str, name: str, text: str, place: Place
) -> Reading | _Fail:
    defn = package.models[model]
    clock_names = [clock.name for clock in defn.clocks]
    if place == "clock":
        if name in clock_names:
            return Reading(
                text, text, place, "clock", None, None, None, None, (), model, (name,), False
            )
        return _refuse("not_defined", text, f"{text} is not a clock of the counted rows.")
    disallowed = _disallowed(package, name)
    if disallowed is not None:
        return _not_defined_disallowed(text, disallowed)
    own = _roles(defn)
    if name in own:
        return _role_reading(package, model, own[name], name, text, place, "")
    if name in package.graph.entities:
        return _entity_reading(package, model, name, text, place, "")
    if name in defn.dimensions or (name in defn.derived and not _is_key_column(defn, name)):
        return Reading(
            text, text, place, "dimension", None, None, None, None, (), model, (name,), False
        )
    if name in clock_names:
        if place == "where":
            return Reading(
                text, text, place, "clock", None, None, None, None, (), model, (name,), False
            )
        return _refuse(
            "unsupported",
            text,
            f"{text} is a clock; a call groups by time with time.grain, not in by.",
            instead=(
                Instead(send={"time": {"grain": "day"}}, means=f"group by the day of {text}"),
            ),
        )
    key = next((k for k in defn.keys if name in k.columns), None)
    if key is not None:
        written = key.role or key.entity
        return _refuse(
            "raw_column",
            text,
            f"{text} is a key column; a call names the {'role' if key.role else 'entity'} {written}.",
            instead=(Instead(send={_call_key(place): [written]}, means=f"write {written}"),),
        )
    if name in package.measures or name in package.metrics:
        if place == "where":
            return _invalid(
                f"{text} is a measure or a metric, not a column of the rows.", _MEASURE_IN_WHERE_FIX
            )
        return _refuse(
            "unsupported", text, f"{text} is a measure or a metric, which is not grouped on."
        )
    reached = _reached_role(package, model, name, text, place, "")
    if reached is not None:
        return reached
    return _elsewhere(package, model, name, text, place)


def column_readers(
    package: LoadedPackage, name: str, models: Sequence[str] | None = None
) -> list[str]:
    """The measures (of ``models``, or of every table) whose argument or own ``where`` reads the
    column ``name``. The package holds no list of a table's columns, so what its measures read
    is what is known of them."""
    found = []
    for model in package.models if models is None else models:
        for measure in package.models[model].measures:
            tree = package.measures[measure].tree
            if name in _row_names(tree.argument) or name in _row_names(tree.where):
                found.append(measure)
    return found


def _raw_column(package: LoadedPackage, model: str, name: str) -> bool:
    """A column the counted table holds that no line lists for a call: one its own measures
    read."""
    return bool(column_readers(package, name, [model]))


def unlisted_column_message(text: str) -> str:
    """The sentence of a column of the counted rows that no line lists: the one `raw_column`
    refusal known only by the measures that read
    the column."""
    return f"{text} is a column of these rows that is not listed."


def _is_key_column(defn: ModelDef, name: str) -> bool:
    return any(name in key.columns for key in defn.keys)


def _not_defined_disallowed(text: str, entity: str) -> _Fail:
    from semantic_rails.refusal import Closest

    return _refuse(
        "not_defined",
        text,
        f"{text} is not a name this package uses; the entity is called {entity}.",
        closest=(Closest(name=entity, kind="entity", expr=None),),
    )


def _elsewhere(package: LoadedPackage, model: str, name: str, text: str, place: Place) -> _Fail:
    """A bare name that is not of the counted rows: a column of another table,
    or nothing defined. An attribute is offered written with its entity only when these rows
    reach that entity; otherwise the reply is the one the written form would get (a
    refusal never offers what would itself be refused)."""
    holders = [d for d in package.models.values() if d.name != model and name in d.dimensions]
    if not holders:
        if _raw_column(package, model, name):
            # a column of these rows that is not listed: only listed dimensions can be named in
            # a call
            return _refuse("raw_column", text, unlisted_column_message(text))
        return _refuse("not_defined", text, f"{text} is not defined for these rows.")
    for holder in holders:
        entity = _row_entity(holder)
        if entity is not None and name in package.graph.entities[entity].attributes:
            written = f"{entity}.{name}"
            reference = Reference((ChainStep(entity), ChainStep(name)))
            got = _read(package, model, reference, place)
            if isinstance(got, _Fail):
                if got.refusal.verdict != "not_available":
                    return got
                refusal = _replace_refusal(got.refusal, subject=text)
                return _Fail(refusal, got.entity, got.ways, got.by_name, got.to_set_one, got.rest)
            return _refuse(
                "unsupported",
                text,
                f"{text} is an attribute of {entity}, written with its entity.",
                instead=(Instead(send=None, means=f"write {written}"),),
            )
    entities = [e for holder in holders for e in _plain_keys(holder)]
    means = (
        f"define count_distinct({entities[0]}) where {text} is a column, and group it by {text}"
        if entities
        else f"define a measure where {text} is a column, and group it by {text}"
    )
    return _refuse(
        "unsupported",
        text,
        f"{text} is a column of rows that belong to no entity, so other rows cannot be grouped by it.",
        instead=(Instead(send=None, means=means),),
    )


def _row_entity(defn: ModelDef) -> str | None:
    """The entity a model's rows are members of: its primary or unique key's entity."""
    return next((k.entity for k in defn.keys if k.role is None and k.kind != "foreign"), None)


def _role_reading(
    package: LoadedPackage,
    model: str,
    key: KeyLine,
    role: str,
    text: str,
    place: Place,
    attribute: str,
) -> Reading | _Fail:
    way = EntityWay(model, key.entity, (Hop(role, key.entity, "role", model, key.columns, False),))
    return _finish(package, model, way, "caller_chain", text, text, place, attribute, False)


def _entity_reading(
    package: LoadedPackage, model: str, entity: str, text: str, place: Place, attribute: str
) -> Reading | _Fail:
    way, chosen, _ = _pick(package, model, entity)
    if way is None:
        return _no_way(package, model, entity, text, attribute)
    return _finish(package, model, way, chosen, text, text, place, attribute, False)


_NOTHING_REACHES = "Nothing declared reaches {} from these rows."
_BY_NAME = "Nothing declared reaches {} from these rows; it can be read by name."


def _no_way(package: LoadedPackage, model: str, entity: str, text: str, attribute: str) -> _Fail:
    """No way picked: several ways ask back; none gives the readings by name, or nothing."""
    rest = f".{attribute}" if attribute else ""
    ways = plain_ways(package, model, entity)
    line = _first_line(model, entity, ways, _suggest(package, model, entity) if not ways else [])
    if ways:
        readings = tuple(
            (
                ".".join(h.name for h in w.hops) + rest,
                "by way of " + " then ".join(h.name for h in w.hops),
                False,
            )
            for w in ways
        )
        fail = _ask(
            text,
            f"{text} can be reached more than one way, and the package names no default.",
            readings,
        )
        return _Fail(fail.refusal, entity, ways, (), line, rest, readings)
    found = _suggest(package, model, entity)
    by_name = tuple(
        ByName(send=s.send + rest, kind=s.kind, overlapping=s.kind == "any") for s in found
    )
    message = _BY_NAME.format(entity) if found else _NOTHING_REACHES.format(entity)
    fail = _refuse("no_route", text, message)
    return _Fail(fail.refusal, entity, (), by_name, line, rest)


def _reached_role(
    package: LoadedPackage, model: str, role: str, text: str, place: Place, attribute: str
) -> Reading | _Fail | None:
    """A short role name held by the member table of an entity the model reaches."""
    places: list[tuple[str, EntityWay, Hop]] = []
    for start, way in _reached(package, model, plain_only=False):
        if model in _members(package, start):
            continue
        hop = _member_role(package, start, role)
        if hop is not None:
            places.append((start, way, hop))
    if not places:
        return None
    rest = f".{attribute}" if attribute else ""
    if len(places) > 1:
        readings = tuple(
            (f"{s}.{role}{rest}", f"the {role} of the {s}", False) for s, _, _ in places
        )
        return _ask(text, f"Two entities have a role {role}; write which.", readings)
    _, way, hop = places[0]
    routed = EntityWay(model, hop.entity, (*way.hops, hop))
    return _finish(package, model, routed, "caller_chain", text, text, place, attribute, False)


def _finish(
    package: LoadedPackage,
    model: str,
    way: EntityWay,
    chosen: ChosenBy | None,
    text: str,
    name: str,
    place: Place,
    attribute: str,
    overlapping: bool,
) -> Reading | _Fail:
    """The reading at the end of a way: the key, or an attribute of the entity reached."""
    entity = way.hops[-1].entity
    ways = plain_ways(package, model, entity)
    if not attribute:
        last = way.hops[-1]
        return Reading(
            text,
            name,
            place,
            "key",
            entity,
            None,
            way,
            chosen,
            ways,
            last.model,
            last.columns,
            overlapping,
        )
    supplier = package.graph.entities[entity].attributes.get(attribute)
    if supplier is not None:
        return Reading(
            text,
            name,
            place,
            "attribute",
            entity,
            attribute,
            way,
            chosen,
            ways,
            supplier,
            (attribute,),
            overlapping,
        )
    if place == "clock":
        owner = package.graph.entities[entity].primary_model
        if owner is not None and attribute in [c.name for c in package.models[owner].clocks]:
            return Reading(
                text,
                name,
                place,
                "clock",
                entity,
                None,
                way,
                chosen,
                ways,
                owner,
                (attribute,),
                overlapping,
            )
    prefix = text[: -len(attribute) - 1]
    if not _members(package, entity):
        return _refuse(
            "not_defined",
            text,
            f"{entity} has no table that lists its members, so it has no attribute {attribute}.",
            instead=(
                Instead(send={_call_key(place): [prefix]}, means=f"group by the {entity} key"),
                Instead(send=None, means=f"add a table that holds {entity} as primary or unique"),
            ),
        )
    return _refuse("not_defined", text, f"{entity} has no attribute {attribute}.")


class _Chain:
    """A reference of several steps, walked from the model."""

    def __init__(
        self, package: LoadedPackage, model: str, reference: Reference, place: Place, text: str
    ) -> None:
        self.package = package
        self.model = model
        self.steps = reference.steps
        self.place = place
        self.text = text

    def walk(self) -> Reading | _Fail:
        package, steps = self.package, self.steps
        first = steps[0]
        defn = package.models[self.model]
        entities = package.graph.entities
        rest = steps[1:]
        if first.any:
            started = self.any_start(first.name)
            if not isinstance(started, tuple):
                return started
            hops, name_prefix = started
            chosen: ChosenBy | None = "caller_chain"
            overlapping = True
        elif first.name in _roles(defn):
            key = _roles(defn)[first.name]
            hops = (Hop(first.name, key.entity, "role", self.model, key.columns, False),)
            name_prefix, chosen, overlapping = first.name, "caller_chain", False
        elif first.name in entities:
            way, picked, _ = _pick(package, self.model, first.name)
            if way is None:
                return _no_way(package, self.model, first.name, self.text, _print_steps(rest))
            hops, name_prefix, chosen, overlapping = way.hops, first.name, picked, False
        else:
            entity = _disallowed(package, first.name)
            if entity is not None:
                return _not_defined_disallowed(self.text, entity)
            reached = _reached_role(package, self.model, first.name, self.text, self.place, "")
            if isinstance(reached, _Fail):
                rest_text = _print_steps(rest)
                return _with_rest(reached, rest_text)
            if reached is None or reached.way is None:
                return _refuse(
                    "not_defined",
                    self.text,
                    f"{first.name} is not an entity or a role these rows reach.",
                )
            hops, name_prefix, chosen, overlapping = (
                reached.way.hops,
                first.name,
                "caller_chain",
                False,
            )
        return self.onward(tuple(hops), name_prefix, chosen, overlapping, rest)

    def any_start(self, member: str) -> tuple[tuple[Hop, ...], str] | _Fail:
        """Where it starts, for the short form any(x)."""
        package, model = self.package, self.model
        rest = _print_steps(self.steps[1:])
        tail = f".{rest}" if rest else ""
        if member not in package.graph.entities:
            if any(member in _roles(d) for d in package.models.values()):
                return _refuse("unsupported", self.text, "any() names an entity, never a role.")
            return _refuse("not_defined", self.text, f"{member} is not an entity.")
        plain = _reached(package, model, plain_only=True)
        starts = [
            (s, w, link) for s, w in plain if (link := _hangs_off(package, member, s)) is not None
        ]
        if plain_ways(package, model, member) and not starts:
            plain_name = f"{member}{tail}"
            return _refuse(
                "unsupported",
                self.text,
                f"These rows reach {member} already, and no entity they reach holds every {member}.",
                instead=(
                    Instead(
                        send={_call_key(self.place): [plain_name]},
                        means=f"the {member} of each counted row",
                    ),
                ),
            )
        if plain_ways(package, model, member):
            readings = ((f"{member}{tail}", f"the {member} of each counted row", False),) + tuple(
                (f"{s}.any({member}){tail}", f"every {member} of the {s}", True)
                for s, _, _ in starts
            )
            return _ask(
                self.text,
                f"These rows reach {member} already; write {member}{tail} for that one, or the long form for every {member} of the {starts[0][0] if starts else member}.",
                readings,
            )
        if not starts:
            return _no_way(package, model, member, self.text, rest)
        if len(starts) > 1:
            readings = tuple(
                (f"{s}.any({member}){tail}", f"every {member} of the {s}", True)
                for s, _, _ in starts
            )
            return _ask(
                self.text,
                f"any({member}) could hang off more than one entity; write which.",
                readings,
            )
        start, way, link = starts[0]
        hop = _any_hop(package, link, member)
        if hop is None:
            return _refuse(
                "unsupported", self.text, f"any({member}) cannot be read from these rows."
            )
        return (*way.hops, hop), f"{start}.any({member})"

    def onward(
        self,
        hops: tuple[Hop, ...],
        name: str,
        chosen: ChosenBy | None,
        overlapping: bool,
        rest: tuple[ChainStep, ...],
    ) -> Reading | _Fail:
        package = self.package
        for index, step in enumerate(rest):
            at = hops[-1].entity
            last = index == len(rest) - 1
            if step.any:
                link = _hangs_off(package, step.name, at)
                hop = None if link is None else _any_hop(package, link, step.name)
                if hop is None:
                    return _refuse(
                        "unsupported",
                        self.text,
                        f"no {step.name} hangs off the {at} in a many relation.",
                    )
                hops, overlapping = (*hops, hop), True
            elif step.name in package.graph.entities and _link_step(package, at, step.name):
                hop = _link_hop(package, at, step.name)
                if hop is None or step.name in _since_member_step(hops):
                    return _refuse(
                        "unsupported", self.text, f"{self.text} returns to an entity it passed."
                    )
                hops = (*hops, hop)
            elif (role := _member_role(package, at, step.name)) is not None:
                hops = (*hops, role)
            elif step.name in package.graph.entities:
                fail = _refuse(
                    "no_route",
                    self.text,
                    f"Nothing declared leads from {at} to {step.name}; a key is never read backwards.",
                )
                return _Fail(fail.refusal, step.name)
            elif last:
                return self.end(hops, name, chosen, overlapping, step.name)
            else:
                return _refuse(
                    "not_defined", self.text, f"{step.name} is not an entity or a role of the {at}."
                )
            name = f"{name}.{_print_steps((step,))}"
        return self.end(hops, name, chosen, overlapping, "")

    def end(
        self,
        hops: tuple[Hop, ...],
        name: str,
        chosen: ChosenBy | None,
        overlapping: bool,
        attribute: str,
    ) -> Reading | _Fail:
        written = len(self.steps) - (1 if attribute else 0)
        if written > 1 or (written == 1 and self.steps[0].any):
            chosen = "measure_prefix" if self.place == "measure" else "caller_chain"
        full = f"{name}.{attribute}" if attribute else name
        way = EntityWay(self.model, hops[-1].entity, hops)
        return _finish(
            self.package,
            self.model,
            way,
            chosen,
            self.text,
            full,
            self.place,
            attribute,
            overlapping,
        )


def _since_member_step(hops: tuple[Hop, ...]) -> set[str]:
    """The entities passed since the last role or any() step: a role names a different member, so a
    chain written in full may land again on an entity it passed before one."""
    last = max((i for i, h in enumerate(hops) if h.kind in ("role", "any")), default=-1)
    return {h.entity for h in hops[last + 1 :]} | ({hops[last].entity} if last >= 0 else set())


def _with_rest(fail: _Fail, rest: str) -> _Fail:
    if not rest:
        return fail
    readings = tuple((f"{text}.{rest}", means, o) for text, means, o in fail.readings)
    return _Fail(
        fail.refusal, fail.entity, fail.ways, fail.by_name, fail.to_set_one, fail.rest, readings
    )


def _print_steps(steps: tuple[ChainStep, ...]) -> str:
    return print_tree(Reference(steps)) if steps else ""


# ---------------------------------------------------------------- a whole call
def call_faults(package: LoadedPackage, call: ParsedCall) -> tuple[CallError, ...]:
    """The three call faults that need the package's names:
    a table or model name where an entity is due, any() and a measure in where, and a time.clock
    no measure's table lists. Each at its entry."""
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
    for index, reference in enumerate(call.by):
        if _model_name_fault(package, reference):
            text = print_tree(reference)
            errors.append(
                CallError(at=f"by[{index}]", problem=f"{text} names a table.", fix=_MODEL_NAME_FIX)
            )
    for index, condition in enumerate(call.where):
        fault = _condition_fault(package, condition)
        if fault is not None:
            errors.append(CallError(at=f"where[{index}]", problem=fault[0], fix=fault[1]))
    for index, entry in enumerate(call.for_):
        fault = None
        if _model_name_fault(package, Reference((ChainStep(entry.entity),)), entity_slot=True):
            fault = (f"{entry.entity} names a table.", _MODEL_NAME_FIX)
        elif entry.where is not None:
            fault = _condition_fault(package, entry.where)
        if fault is not None:
            errors.append(CallError(at=f"for[{index}]", problem=fault[0], fix=fault[1]))
    clock = None if call.time is None or call.time.clock is None else print_tree(call.time.clock)
    if clock is not None:
        listed = _call_clocks(package, call)
        if listed is not None and clock not in listed:
            fix = ", ".join(listed) if listed else "leave out clock: these measures have none"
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
        elif isinstance(node, Statistic | TimeFunction | Share):
            stack.append(node.input)
        elif isinstance(node, Arithmetic):
            stack += [node.right, node.left]
        elif isinstance(node, Negative):
            stack.append(node.operand)


def _condition_fault(package: LoadedPackage, condition: Any) -> tuple[str, str] | None:
    for reference in _condition_references(condition):
        text = print_tree(reference)
        if _model_name_fault(package, reference):
            return f"{text} names a table.", _MODEL_NAME_FIX
        if any(step.any for step in reference.steps):
            return f"any() is for by only: {text}.", _ANY_IN_WHERE_FIX
        if len(reference.steps) == 1 and (
            reference.steps[0].name in package.measures
            or reference.steps[0].name in package.metrics
        ):
            return f"{text} is a measure or a metric.", _MEASURE_IN_WHERE_FIX
    return None


def _condition_references(condition: Any) -> Iterator[Reference]:
    if isinstance(condition, Comparison | InList | IsNull | TextMatch):
        yield condition.name
    elif isinstance(condition, And | Or):
        for arg in condition.args:
            yield from _condition_references(arg)
    elif isinstance(condition, Not):
        yield from _condition_references(condition.arg)


def _swap(condition: Any, old: Reference, new: Reference) -> Any:
    """The condition with the one reference node `old` (by identity) put back as `new`."""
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


def _call_clocks(package: LoadedPackage, call: ParsedCall) -> list[str] | None:
    """Every clock the tables of the call's measures list; None when a name is unknown, so the
    clock cannot be judged."""
    names: list[str] = []
    for metric in call.metrics:
        names += _formula_names(package, metric.formula)
    for entry in call.for_:
        names += _formula_names(package, NameRef(entry.measure))
    clocks: list[str] = []
    for name in names:
        measure = package.measures.get(name)
        if measure is None:
            continue
        for clock in package.models[measure.model].clocks:
            if clock.name not in clocks:
                clocks.append(clock.name)
    return clocks if names else None


def _formula_names(
    package: LoadedPackage, formula: Any, *, with_for: bool = True, converted: bool = True
) -> list[str]:
    """Every measure name a formula reads, metrics opened; with ``with_for`` false, not the
    measures a metric's ``for:`` entries count; with ``converted`` false, not the measure a
    conversion matches its base events against."""
    found: list[str] = []

    def walk(node: Any, opened: tuple[str, ...]) -> None:
        if isinstance(node, MetricLine):
            walk(node.formula, opened)
        elif isinstance(node, NameRef):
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
        elif isinstance(node, Statistic | TimeFunction | Share):
            walk(node.input, opened)
        elif isinstance(node, Arithmetic):
            walk(node.left, opened)
            walk(node.right, opened)
        elif isinstance(node, Negative):
            walk(node.operand, opened)

    walk(formula, ())
    return list(dict.fromkeys(found))


def route_call(package: LoadedPackage, call: ParsedCall) -> RoutedCall | Refusal:
    """A whole parsed call: every measure it reads, every reference each must reach, the moments
    of its dated models and the clock of each measure; or the refusal that ranks first."""
    return route_call_ranked(package, call)[0]


def route_call_ranked(
    package: LoadedPackage, call: ParsedCall
) -> tuple[RoutedCall | Refusal, tuple[int, int, int] | None]:
    """`route_call`, with the rank of the refusal that won: (verdict, call key, index), so
    `query` can weigh it against `check_formula`'s. The rank is None when the call is routed."""
    errors = call_faults(package, call)
    if errors:
        refusal = Refusal(
            "invalid_request", None, None, "the call could not be read", errors=errors
        )
        return refusal, (VERDICT_RANK["invalid_request"], 0, 0)
    if not call.metrics:  # a call with no metric is a listing: it is read from its anchor
        listed = route_listing(package, call)
        if isinstance(listed, RoutedCall):
            return listed, None
        return listed, (VERDICT_RANK[listed.verdict], _PLACE_RANK["by"], 0)
    router = _CallRouter(package, call)
    routed = router.run()
    if isinstance(routed, RoutedCall):
        return routed, None
    return routed, min(rank for rank, *_ in router.fails)


def route_listing(package: LoadedPackage, call: ParsedCall) -> RoutedCall | Refusal:
    """A call with no metric: the distinct groups of its `by`, read from one anchor model.

    The candidates are the home models of every `by` entry and every reference inside `where`,
    in the order they are written: an entity's primary table, each table that holds a role, each
    table that lists a bare dimension. Each reference is read from a candidate as a measure of
    that table reads it. A candidate is possible when every reference reads from it, or fails
    from it only because it can be reached more than one way. The one possible candidate is the
    anchor when it reads everything, and otherwise its question back is the reply; several
    possible candidates are several sets of rows, and refused. With none, the failure of the
    first candidate; with no candidate at all, what the models, read by name in turn, give the
    references (`_unlisted`). An anchor with several clocks is refused when a reference reads a
    dated table at the row's clock (`_dated_by_several`), and a dated anchor when a reference
    reads its entity back from the anchor's own rows (`_reads_own_versions`)."""
    if not call.by:
        return Refusal(
            "not_available",
            "unsupported",
            "by",
            "a call with no metric lists its by entries, and this one has none.",
        )
    references = _listing_references(call)
    tried = _tried(package, call)
    possible = [(router, routed) for _, router, routed in tried if _possible(router, routed)]
    entries = ", ".join(print_tree(r) for r in call.by)
    subject = print_tree(call.by[0])
    if len(possible) == 1:
        router, routed = possible[0]
        if routed is None:
            return _no_any(router.refusal())
        return _dated_by_several(package, routed) or _reads_own_versions(package, routed) or routed
    if possible:
        return Refusal(
            "not_available",
            "unsupported",
            subject,
            f"{entries} can be listed from more than one set of rows; name a metric to say "
            "which rows are meant.",
            instead=(Instead(send=None, means="name a metric in metrics, and keep by"),),
        )
    refused = [_no_any(router.refusal()) for _, router, _ in tried]
    if refused:
        return refused[0]
    unread = _unlisted(package, call)
    if unread is not None:
        return unread
    lone = next(
        (
            r.steps[0].name
            for r, _ in references
            if len(r.steps) == 1 and r.steps[0].name in package.graph.entities
        ),
        None,
    )
    if lone is None:
        return Refusal(
            "not_available",
            "unsupported",
            subject,
            f"no one table lists {entries}; name a metric to say which rows are meant.",
            instead=(Instead(send=None, means="name a metric in metrics, and keep by"),),
        )
    return Refusal(
        "not_available",
        "unsupported",
        lone,
        f"no table lists the members of {lone}; name a metric to list the {lone} values it counts.",
        instead=(Instead(send=None, means="name a measure in metrics, and the entity in by"),),
    )


def _tried(
    package: LoadedPackage, call: ParsedCall
) -> list[tuple[str, _CallRouter, RoutedCall | None]]:
    """Each candidate of a listing, its router (holding its failures) and the routed listing
    read from it, or None when a reference fails from it."""
    tried: list[tuple[str, _CallRouter, RoutedCall | None]] = []
    for model in listing_candidates(package, call):
        router = _CallRouter(package, call)
        tried.append((model, router, router.listing(model)))
    return tried


def _possible(router: _CallRouter, routed: RoutedCall | None) -> bool:
    """A candidate every reference reads from, or fails from only because it is reached more
    than one way."""
    return routed is not None or all(
        fail.refusal.verdict == "more_than_one_meaning" for _, fail, _, _ in router.fails
    )


def listing_possible(package: LoadedPackage, call: ParsedCall) -> list[str]:
    """The possible candidates of a call with no metric, in the order they are written: the
    models every reference reads from, or fails from only because it is reached more than one
    way. Empty for a call that names a metric."""
    if call.metrics or not call.by:
        return []
    return [model for model, router, routed in _tried(package, call) if _possible(router, routed)]


def _dated_by_several(package: LoadedPackage, routed: RoutedCall) -> Refusal | None:
    """A listing whose anchor has more than one clock, and that reads a dated table at a moment a
    clock sets (a row's clock, a snapshot's day): nothing in the call says which clock, so it is
    refused naming the first such reference. None when nothing it reads depends on the clock."""
    listed = routed.listing
    if listed is None:
        return None
    clocks = [c.name for c in package.models[listed.model].clocks]
    if len(clocks) < 2:
        return None
    dated = _moments(package, listed.model, list(listed.readings), clocks[0], routed.call.time)
    first = next((m.reads for m in dated if m.moment != "now"), None)
    if first is None:
        return None
    return Refusal(
        "not_available",
        "unsupported",
        first,
        f"{first} is read from a dated table, and the rows listed can be dated by "
        f"{' or '.join(clocks)}; nothing in a listing says which.",
        instead=(Instead(send=None, means="name a metric in metrics and a clock in time.clock"),),
    )


def _reads_own_versions(package: LoadedPackage, routed: RoutedCall) -> Refusal | None:
    """A listing whose anchor is a dated table, so that its rows are versions over time, and that
    reads through an entity an attribute or a step the listed row itself holds: each row would
    read its own version, not the entity as of now. Refused, naming the first such reference and
    the name that reads what each listed row holds; None when no reference does. A way that
    leaves the listed row (through a role, or a table looked up) reads another row at a moment,
    as a measure of the anchor reads it."""
    listed = routed.listing
    if listed is None or package.models[listed.model].valid is None:
        return None
    for reading in listed.readings:
        if reading.way is not None and _in_listed_row(package, listed.model, reading):
            held = _as_the_rows_hold(reading)
            moment = "as of now"
            if listed.clock is not None:
                moment = _moment_words(
                    package, listed.model, reading, [listed.clock], routed.call.time, listed=True
                )
            return Refusal(
                "not_available",
                "unsupported",
                reading.reference,
                f"{reading.reference} would be read from each listed row's own version, not "
                f"{moment}; write {held} for what each listed row holds.",
                instead=(Instead(send=None, means=f"write {held}, read from each listed row"),),
            )
    return None


def moment_text(moment: MomentRead) -> str:
    """When a dated table is read, as a reply words it: `as of now`, `as of each period's closing
    day`, `as of each row's <clock>` or `as of each member's <clock>`."""
    if moment.moment == "row_time":
        return f"as of each row's {moment.clock}"
    if moment.moment == "period_closing_day":
        return "as of each period's closing day"
    if moment.moment == "member_time":
        return f"as of each member's {moment.clock}"
    return "as of now"


def _moment_words(
    package: LoadedPackage,
    model: str,
    reading: Reading,
    clocks: Sequence[str | None],
    time: ParsedTime | None,
    *,
    listed: bool = False,
) -> str:
    """The moment a reply reading `reading` from `model` would state, worded: under each of
    `clocks` in turn (the one that dates the rows, or each a call could name), the clocks of a
    moment they set joined with " or "; as of now when no dated table is read. `listed` reads
    the moment as a listing does, at each listed row's clock."""
    found: list[MomentRead] = []
    for clock in clocks:
        moments = _moments(package, model, [reading], clock, time)
        if listed:
            moments = _row_moments(moments, clock)
        found += [m for m in moments if m not in found]
    if not found:
        return "as of now"
    named = [m.clock for m in found if m.clock is not None]
    if len(found) > 1 and len(named) == len(found):
        return moment_text(replace(found[0], clock=" or ".join(named)))
    return moment_text(found[0])


def _as_the_rows_hold(reading: Reading) -> str:
    """A reading that takes its first step into the listed or counted row, written from that row:
    the chain after the first step, then the attribute (`customer.store.city` is `store.city`,
    `customer.level` is `level`)."""
    assert reading.way is not None
    names = [hop.name for hop in reading.way.hops[1:]]
    if reading.attribute is not None:
        names.append(reading.attribute)
    return ".".join(names)


def _in_listed_row(package: LoadedPackage, anchor: str, reading: Reading) -> bool:
    """Whether a reading takes a step, or an attribute, from the listed or counted row itself, as
    the statement reads it: the step after the first stays in the row when the anchor holds the
    entity before it on the very columns the first step stands on (nothing is looked up); past a
    step that leaves the row, every read is a lookup. With no later step, an attribute the anchor
    supplies is read from the row when the first step stands on the anchor's own key of it."""
    assert reading.way is not None
    hops = reading.way.hops
    at = hops[0].columns
    if len(hops) > 1:
        before, hop = hops[0], hops[1]
        on = _own_key(package.models[hop.model], before.entity)
        return hop.kind != "any" and hop.model == anchor and on is not None and set(on) == set(at)
    if reading.reads != "attribute" or reading.supplier != anchor or reading.entity is None:
        return False
    held = _own_key(package.models[anchor], reading.entity)
    return held is not None and set(held) == set(at)


def _own_key(defn: ModelDef, entity: str) -> tuple[str, ...] | None:
    """The columns that hold an entity's key as a model's own row: its plain primary or unique
    key; None when the model holds none."""
    for key in defn.keys:
        if key.entity == entity and key.kind in {"primary", "unique"} and key.role is None:
            return key.columns
    return None


def _row_moments(moments: tuple[MomentRead, ...], clock: str | None) -> tuple[MomentRead, ...]:
    """A listing reads every row of its anchor, a snapshot's every day included, so a dated table
    that is not read as of now is read at each row's own clock."""
    if clock is None:
        return moments
    out: list[MomentRead] = []
    for moment in moments:
        row = moment if moment.moment == "now" else MomentRead(moment.reads, "row_time", clock)
        if row not in out:
            out.append(row)
    return tuple(out)


def _unlisted(package: LoadedPackage, call: ParsedCall) -> Refusal | None:
    """A listing whose references have no home, read from each model by name in turn: None when
    one model reads them all; else the refusal of the first model that knows a name it refuses
    (a key column, a clock, a column it does not list), or the first model's refusal."""
    refused: list[Refusal] = []
    for model in sorted(package.models):
        router = _CallRouter(package, call)
        if router.listing(model) is not None:
            return None
        refused.append(_no_any(router.refusal()))
    return next((r for r in refused if r.reason != "not_defined"), refused[0])


def _no_any(refusal: Refusal) -> Refusal:
    """A listing's refusal with no reading by name through any(), which a listing does not
    read; an entry left with no reading by name says nothing reaches its entity."""
    if not any(b.kind == "any" for entry in refusal.routing for b in entry.by_name):
        return refusal
    routing = []
    for entry in refusal.routing:
        kept = [b for b in entry.by_name if b.kind != "any"]
        routing.append(entry.model_copy(update={"by_name": kept}))
    message = refusal.message
    first = routing[0]
    if message == _BY_NAME.format(first.entity) and not first.by_name:
        message = _NOTHING_REACHES.format(first.entity)
    return _replace_refusal(refusal, routing=tuple(routing), message=message)


def listing_anchor(package: LoadedPackage, call: ParsedCall) -> str | None:
    """The anchor model of a call with no metric; None when the call names a metric or its
    listing is refused."""
    if call.metrics:
        return None
    routed = route_listing(package, call)
    if isinstance(routed, Refusal) or routed.listing is None:
        return None
    return routed.listing.model


def listing_candidates(package: LoadedPackage, call: ParsedCall) -> list[str]:
    """The home models of a listing's references, in the order they are written, each once."""
    found: list[str] = []
    for reference, _ in _listing_references(call):
        for model in _homes(package, reference):
            if model not in found:
                found.append(model)
    return found


def _listing_references(call: ParsedCall) -> list[tuple[Reference, Place]]:
    """Every `by` entry, then every reference inside `where`."""
    found: list[tuple[Reference, Place]] = [(r, "by") for r in call.by]
    found += [(r, "where") for c in call.where for r in _condition_references(c)]
    return found


def _homes(package: LoadedPackage, reference: Reference) -> list[str]:
    """The models a reference starts from: an entity's primary table, the tables that hold a
    role, the tables that list a bare dimension or derived column. A name that is none of these
    has no home."""
    head = reference.steps[0]
    if head.any:
        return []
    found: list[str] = []
    entity = package.graph.entities.get(head.name)
    primary = None if entity is None else entity.primary_model
    if primary is not None and primary in package.models:
        found.append(primary)
    found += [name for name, d in package.models.items() if head.name in _roles(d)]
    if len(reference.steps) == 1:
        found += [
            name
            for name, d in package.models.items()
            if head.name in d.dimensions or head.name in d.derived
        ]
    return list(dict.fromkeys(found))


VERDICT_RANK = {"invalid_request": 0, "not_available": 1, "more_than_one_meaning": 2}
_PLACE_RANK = {"metrics": 0, "by": 1, "where": 2, "for": 3, "having": 4, "time": 5}


@dataclass
class _Use:
    """One measure the call reads, and what it must reach."""

    name: str
    model: str
    asks: list[tuple[Reference, Place, str, tuple[str, int], Any]] = field(default_factory=list)
    # (reference, place, asked_by, (call key, index), the condition it sits in or None)


class _CallRouter:
    def __init__(self, package: LoadedPackage, call: ParsedCall) -> None:
        self.package = package
        self.call = call
        self.uses: dict[str, _Use] = {}
        self.fails: list[
            tuple[tuple[int, int, int], _Fail, str, str]
        ] = []  # (rank, fail, measure, asked_by)
        self.distinct: list[tuple[DistinctCount, int]] = []
        # a composed count of an entity, role, chain or attribute: the listed measure anchoring
        # it, the name as written, and what it reads
        self.composed: dict[str, tuple[str, str, Reading]] = {}
        self.for_only: set[str] = set()  # measures read only by a for entry: not grouped
        # measures a for entry with no scope counts in each row's own period of the call's grain
        self.for_by_period: set[str] = set()
        # a composed count beside listed measures of the table it counts, all pinned to one clock:
        # one of them, whose clock dates it
        self.anchor_of: dict[str, str] = {}
        # (measure, reference as written) -> the package metric or measure whose own text asks it
        self.defined_in: dict[tuple[str, str], str] = {}

    # -- collecting the measures
    def fail(self, fail: _Fail, key: tuple[str, int], measure: str, asked_by: str) -> None:
        rank = (VERDICT_RANK[fail.refusal.verdict], _PLACE_RANK[key[0]], key[1])
        self.fails.append((rank, fail, measure, asked_by))

    def note_definition(self, measure: str, reference: Reference, opened: tuple[str, ...]) -> None:
        """Notes that a package definition's own text (the innermost of `opened`: a metric, or the
        measure itself) asks `reference` of `measure`; nothing when the call itself writes it."""
        if opened:
            self.defined_in.setdefault((measure, print_tree(reference)), opened[-1])

    def use(self, name: str) -> _Use:
        if name not in self.uses:
            self.uses[name] = _Use(name, self.package.measures[name].model)
        return self.uses[name]

    def gather(self, node: Any, index: int, opened: tuple[str, ...]) -> list[str]:
        """The measures under a formula node, each added once in order of first use; the
        references their own text asks for are noted on them."""
        package = self.package
        if isinstance(node, MetricLine):
            return self.gather(node.formula, index, opened)
        if isinstance(node, NameRef):
            if node.name in package.measures:
                found = [node.name]
                self.use(node.name)
            elif node.name in package.metrics and node.name not in opened:
                metric = package.metrics[node.name]
                found = self.gather(metric.tree, index, (*opened, node.name))
                for entry in metric.for_:
                    self.for_entry(
                        entry, ("metrics", index), f"inside {node.name}", found, node.name
                    )
            elif node.name in package.metrics:
                self.fail(
                    _refuse(
                        "unsupported",
                        node.name,
                        f"The metrics {node.name} name each other in a loop.",
                    ),
                    ("metrics", index),
                    node.name,
                    node.name,
                )
                return []
            else:
                self.fail(
                    _refuse("not_defined", node.name, f"{node.name} is not a measure or a metric."),
                    ("metrics", index),
                    node.name,
                    node.name,
                )
                return []
            if node.where is not None:
                for name in found:
                    for reference in _condition_references(node.where):
                        self.note_definition(name, reference, opened)
                        self.uses[name].asks.append(
                            (
                                reference,
                                "where",
                                print_tree(reference),
                                ("metrics", index),
                                node.where,
                            )
                        )
            return found
        if isinstance(node, Statistic):
            found = self.gather(node.input, index, opened)
            if isinstance(node.per, Reference):
                for name in found:
                    self.note_definition(name, node.per, opened)
                    self.uses[name].asks.append(
                        (node.per, "per", print_tree(node.per), ("metrics", index), None)
                    )
            return found
        if isinstance(node, TimeFunction | Share):
            return self.gather(node.input, index, opened)
        if isinstance(node, Conversion):
            found = self.gather(NameRef(node.base), index, opened) + self.gather(
                NameRef(node.converted), index, opened
            )
            per = Reference((ChainStep(node.per),))
            for name in found:
                self.uses[name].asks.append((per, "per", node.per, ("metrics", index), None))
            return found
        if isinstance(node, DistinctCount):
            self.distinct.append((node, index))
            return []
        if isinstance(node, Arithmetic):
            return self.gather(node.left, index, opened) + self.gather(node.right, index, opened)
        if isinstance(node, Negative):
            return self.gather(node.operand, index, opened)
        return []

    def for_entry(
        self,
        entry: ForEntry,
        key: tuple[str, int],
        asked_by: str,
        counted: list[str],
        defined_in: str | None = None,
    ) -> None:
        """A for entry: its entity, reached by the counted measures and by its own measure, and its
        where, read by its own measure. `defined_in` names the package metric that writes the
        entry, None for the call's own."""
        entity = Reference((ChainStep(entry.entity),))
        for name in counted:
            self.uses[name].asks.append((entity, "for", asked_by, key, None))
        before = set(self.uses)
        own = self.gather(NameRef(entry.measure), key[1], ())
        self.for_only |= set(self.uses) - before
        if entry.scope is None:
            self.for_by_period |= set(own)
        opened = () if defined_in is None else (defined_in,)
        for name in own:
            self.uses[name].asks.append((entity, "for", asked_by, key, None))
            if entry.where is not None:
                for reference in _condition_references(entry.where):
                    self.note_definition(name, reference, opened)
                    self.uses[name].asks.append(
                        (reference, "where", print_tree(reference), key, entry.where)
                    )

    def distinct_model(self, node: DistinctCount, index: int, others: list[str]) -> str | None:
        """The table a composed count_distinct counts rows of. An attribute beside listed
        measures is counted as `by` would read it; asked with no other measure, on the entity's
        own member table."""
        package = self.package
        reference = node.dimension
        text = print_tree(node)
        shown = print_tree(reference)
        steps = reference.steps
        key = ("metrics", index)
        if self.counts_key(reference) or (len(steps) > 1 and others):
            return self.key_model(node, reference, key, others)
        if len(steps) > 1:
            for step in steps:  # disallowed_names hold in a chain too
                disallowed = _disallowed(package, step.name)
                if disallowed is not None:
                    self.fail(_not_defined_disallowed(shown, disallowed), key, text, text)
                    return None
            if len(steps) > 2:
                return self.chain_model(node, key)
            entity = steps[-2].name
            found = package.graph.entities.get(entity)
            supplier = None if found is None else found.attributes.get(steps[-1].name)
            if found is None or supplier is None:
                self.fail(
                    _refuse("not_defined", shown, f"{shown} is not an attribute."), key, text, text
                )
                return None
            return self.member_model(node, found, supplier, key)
        return self.dimension_model(node, key, others)

    def member_model(
        self, node: DistinctCount, entity: EntityDef, supplier: str, key: tuple[str, int]
    ) -> str | None:
        """`count_distinct(<entity>.<attribute>)` asked
        with no other measure is counted on the entity's own member table, the attribute read
        from there as `by` reads it: a dated table of the entity is read as of now.
        An attribute the member table lists itself is its own column, joining nothing.
        Every version of a dated table at once is not in 0.4.0, so with no
        member table, or a longer chain, a dated attribute has no moment and is refused."""
        package = self.package
        text = print_tree(node)
        reference = node.dimension
        shown = print_tree(reference)
        member = entity.primary_model
        if member == supplier or (
            package.models[supplier].valid is None and (member is None or len(reference.steps) > 2)
        ):
            return supplier
        if member is None or len(reference.steps) > 2:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{shown} comes from a dated table, and {text} asked alone has no moment "
                    "to read it at.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"count {shown} beside a measure of {entity.name}'s table, "
                            "or define the count as a measure in the model",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        got = _read(package, member, reference, "by")
        if isinstance(got, _Fail):
            self.fail(got, key, text, shown)
            return None
        self.composed[text] = (self.call.metrics[key[1]].name, shown, got)
        return member

    def chain_model(self, node: DistinctCount, key: tuple[str, int]) -> str | None:
        """A lone `count_distinct` of a chain of more than one link counts
        the values reached from the rows of the chain's first entity, the blank left out: the
        groups `by` on the same name gives beside a measure of that entity's own table.
        Never the last table's own count. A chain that
        starts with a role starts from the one table that holds the role. A chain whose first
        step has no such table is refused as unsupported."""
        package = self.package
        text = print_tree(node)
        reference = node.dimension
        shown = print_tree(reference)
        start = reference.steps[0].name
        first = package.graph.entities.get(start)
        if first is not None:
            member = first.primary_model or next(iter(sorted(first.unique_models)), None)
        else:
            holders = [
                name
                for name, model in package.models.items()
                if any(k.role == start for k in model.keys)
            ]
            member = holders[0] if len(holders) == 1 else None
        if member is None:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{text} asked alone counts the values reached from the rows that list "
                    f"{start}, and no one table lists them.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"count {shown} beside a measure whose rows reach it",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        got = _read(package, member, reference, "by")
        if isinstance(got, _Fail):
            self.fail(got, key, text, shown)
            return None
        self.composed[text] = (self.call.metrics[key[1]].name, shown, got)
        return member

    def dimension_model(
        self, node: DistinctCount, key: tuple[str, int], others: list[str]
    ) -> str | None:
        """A composed count of a bare dimension, counted on
        the one table of the call's other measures that lists it."""
        package = self.package
        reference = node.dimension
        text = print_tree(node)
        shown = print_tree(reference)
        steps = reference.steps
        name = steps[0].name
        disallowed = _disallowed(package, name)
        if disallowed is not None:
            self.fail(_not_defined_disallowed(shown, disallowed), key, text, text)
            return None
        if any(_is_key_column(d, name) for d in package.models.values()):
            self.fail(
                _refuse(
                    "raw_column", shown, f"{shown} is a key column; write its entity in a measure."
                ),
                key,
                text,
                text,
            )
            return None
        holders = [
            d.name for d in package.models.values() if name in d.dimensions or name in d.derived
        ]
        tables = list(dict.fromkeys(self.uses[o].model for o in others))
        if not holders and not self.is_column(name) and len(tables) == 1:
            # no dimension and no raw column (a clock, an entity's attribute, a name no table
            # lists): beside one table's measures, as `by` decides it
            got = _read(package, tables[0], reference, "by")
            if isinstance(got, _Fail):
                anchor = next(o for o in others if self.uses[o].model == tables[0])
                self.fail_as_by(got, node, key, anchor)
                return None
        if not holders:
            self.fail(
                _refuse(
                    "raw_column" if self.is_column(name) else "not_defined",
                    shown,
                    f"{shown} is not a declared dimension.",
                ),
                key,
                text,
                text,
            )
            return None
        # a raw column is decided above; a declared dimension beside one
        # table's measures is refused as `by` refuses it, and beside the
        # measures of more than one table none anchors the count
        if len(tables) == 1:
            got = _read(package, tables[0], reference, "by")
            if isinstance(got, _Fail):
                anchor = next(o for o in others if self.uses[o].model == tables[0])
                self.fail_as_by(got, node, key, anchor)
                return None
        tables = [m for m in tables if m in holders] if len(tables) == 1 else tables
        if len(tables) != 1:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{text} needs one table of the call's other measures to count, and has {'none' if not tables else 'several'}.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"define the count of {shown} as a measure in the model that lists it",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        return tables[0]

    def counts_key(self, reference: Reference) -> bool:
        """The reference names an entity, a role or a chain ending in one,
        whose key is counted, not a dimension or an attribute."""
        last = reference.steps[-1].name
        roles = {role for d in self.package.models.values() for role in _roles(d)}
        return last in self.package.graph.entities or last in roles

    def key_model(
        self, node: DistinctCount, reference: Reference, key: tuple[str, int], others: list[str]
    ) -> str | None:
        """The one table of the call's listed measures
        that anchors the count, and what the count reads there, resolved exactly as the same
        name in `by` beside those measures. A key the table holds is read alone; a name reached by
        a way is looked up as `by` looks it up, with by's routing entry; a name `by` would ask back
        about is asked back with the composed entry, the chain written in full; a name `by` would
        refuse is refused with by's verdict and reason."""
        package = self.package
        text = print_tree(node)
        shown = print_tree(reference)
        for step in reference.steps:
            disallowed = _disallowed(package, step.name)
            if disallowed is not None:
                self.fail(_not_defined_disallowed(shown, disallowed), key, text, text)
                return None
        # Beside the measures of more than one table there is no
        # one table to count on, also when only one of them holds the key.
        tables = list(dict.fromkeys(self.uses[o].model for o in others))
        if len(tables) != 1:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{text} needs one table of the call's other measures to count, and has {'none' if not tables else 'several'}.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"define the count of {shown} as a measure in the model that holds it",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        model = tables[0]
        anchor = next(o for o in others if self.uses[o].model == model)
        got = _read(package, model, reference, "by")
        if isinstance(got, _Fail):
            self.fail_as_by(got, node, key, anchor)
            return None
        self.composed[text] = (anchor, shown, got)
        return model

    def fail_as_by(
        self, got: _Fail, node: DistinctCount, key: tuple[str, int], anchor: str
    ) -> None:
        """A composed count refused, or asked back about,
        as `by` on the same name beside the same measures would be; each option's `send` is the
        composed entry alone, the name inside it written in full."""
        text = print_tree(node)
        metric = self.call.metrics[key[1]]
        written = print_tree(metric.formula)

        def send(new: str) -> dict[str, Any]:
            entry = written.replace(text, f"count_distinct({new})")
            return {"metrics": [{metric.name: entry}]}

        refusal = _with_options(got, send, "by", f"metrics[{key[1]}]")
        self.fail(refusal, key, anchor, print_tree(node.dimension))

    def is_column(self, name: str) -> bool:
        return bool(column_readers(self.package, name))

    # -- the call
    def run(self) -> RoutedCall | Refusal:
        call = self.call
        for index, metric in enumerate(call.metrics):
            self.gather(metric.formula, index, ())
        # A conversion is grouped and filtered by its base side: a measure
        # only a conversion matches against is asked for its entity and clock alone.
        plain = {
            name
            for metric in call.metrics
            for name in _formula_names(self.package, metric.formula, converted=False)
        }
        main = [name for name in self.uses if name not in self.for_only and name in plain]
        self.converted_side(main)
        for node, at in self.distinct:
            model = self.distinct_model(node, at, main)
            if model is not None:
                name = print_tree(node)
                self.uses.setdefault(name, _Use(name, model))
                beside = [
                    m for m in main if m in self.package.measures and self.uses[m].model == model
                ]
                # measures of the table that date their rows by different clocks count different
                # rows: no one of them anchors the count, which is then dated as before (and
                # refused when the call does not say which clock), never by the order of the list
                if len({self.package.measures[m].pinned_clock for m in beside}) == 1:
                    self.anchor_of[name] = beside[0]
                main.append(name)
        for name in main:
            self.ask_call(self.uses[name])
        for index, entry in enumerate(call.for_):
            self.for_entry(entry, ("for", index), f"for[{index}]", main)
        measures = []
        entries: list[RoutingEntry] = []
        for use in self.uses.values():
            routed = self.route_measure(use, entries)
            if routed is not None:
                measures.append(routed)
        if self.fails:
            return self.refusal()
        return RoutedCall(call, tuple(measures), tuple(entries))

    def ask_call(self, use: _Use) -> None:
        """Every `by` entry and every reference inside `where`, asked of one use."""
        for index, reference in enumerate(self.call.by):
            use.asks.append((reference, "by", print_tree(reference), ("by", index), None))
        for index, condition in enumerate(self.call.where):
            for reference in _condition_references(condition):
                use.asks.append(
                    (reference, "where", print_tree(reference), ("where", index), condition)
                )

    def listing(self, model: str) -> RoutedCall | None:
        """The call's `by` and `where` read from one model, as a measure of that model reads
        them, dated as a measure of that model with no pinned clock is in a call with no time:
        by the model's only clock, else by none. The routed listing, its routing entries naming
        no measure; None when a reference fails (each failure is noted)."""
        use = _Use("", model)
        self.ask_call(use)
        entries: list[RoutingEntry] = []
        readings = self.read_asks(use, entries, "")
        if self.fails:
            return None
        clocks = [c.name for c in self.package.models[model].clocks]
        clock = clocks[0] if len(clocks) == 1 else None
        set_by: Literal["only_clock"] | None = None if clock is None else "only_clock"
        moments = _row_moments(
            _moments(self.package, model, readings, clock, self.call.time), clock
        )
        listed = RoutedMeasure("", model, clock, set_by, None, tuple(_unique(readings)), moments)
        return RoutedCall(self.call, (), tuple(entries), listed)

    def own_versions(self, use: _Use, readings: list[Reading]) -> bool:
        """A measure of a dated table counts every version of its rows: a reference that reads
        the table's entity back from each counted row (an attribute the row supplies, or a step
        the row holds) would read that row's own version, not the entity at the moment the reply
        states. Refused, naming the first such reference and the name that reads what each
        counted row holds, as a listing of the same rows is. A snapshot table is read on each
        period's closing day and is not refused here; nor is a measure of a table with no clock
        that the call's grain groups (one the call counts, or a for entry with no scope counts
        in each period), refused when its statement is built. A for entry's measure counted over
        a scope of its own is not grouped by the grain and is refused here. False when
        refused."""
        package = self.package
        defn = package.models[use.model]
        time = self.call.time
        grain = time is not None and time.grain is not None
        grouped = use.name not in self.for_only or use.name in self.for_by_period
        if (
            defn.valid is None
            or defn.snapshot is not None
            or (grain and not defn.clocks and grouped)
        ):
            return True
        for reading in readings:
            if reading.way is None or not _in_listed_row(package, use.model, reading):
                continue
            key = next(
                (k for r, _, _, k, _ in use.asks if print_tree(r) == reading.reference),
                ("metrics", 0),
            )
            self.fail(self.read_back(use, reading), key, use.name, reading.reference)
            return False
        return True

    def read_back(self, use: _Use, reading: Reading) -> _Fail:
        """The refusal of a reference a measure of a dated table would read from each counted
        row's own version: it names the moment the reply would state, and what to write instead.
        A package metric or measure whose own text asks the reference can be changed by its
        author only; beside a measure of another table that the call groups or filters by the
        same reference, the measure is asked in a call of its own, where the name each counted row
        holds is read. An internal definition, which no call may name, is not named: its text
        says a definition the call uses, and an internal measure beside another table's has no
        call of its own, so nothing is offered."""
        chosen, _ = self.chosen_clock(use)
        clocks: list[str | None] = [c.name for c in self.package.models[use.model].clocks]
        if chosen is not None or not clocks:
            clocks = [chosen]
        moment = _moment_words(self.package, use.model, reading, clocks, self.call.time)
        held = _as_the_rows_hold(reading)
        said = (
            f"{reading.reference} would be read from each counted row's own version, not {moment}; "
        )
        definition = self.defined_in.get((use.name, reading.reference))
        # a for entry's own measure reads its where alone, so the name its rows hold answers there
        others = [
            other.name
            for other in self.uses.values()
            if other.model != use.model
            and use.name not in self.for_only
            and other.name not in self.for_only
            and any(print_tree(r) == reading.reference for r, _, _, _, _ in other.asks)
        ]
        instead: tuple[Instead, ...]
        if definition is not None and self.internal(definition):
            text = (
                f"{said}a definition the call uses reads it, and only its author can write "
                f"{held} there for what each counted row holds."
            )
            instead = (Instead(send=None, means=f"its author writes {held} in that definition"),)
        elif definition is not None:
            text = (
                f"{said}{definition} reads it in its definition, and only its author can write "
                f"{held} there for what each counted row holds."
            )
            means = f"the author of {definition} writes {held} in its definition"
            instead = (Instead(send=None, means=means),)
        elif others and self.internal(use.name):
            text = (
                f"{said}the measure that counts those rows is read beside a measure of another "
                "table and cannot be asked in a call of its own."
            )
            instead = ()
        elif others:
            text = (
                f"{said}ask {use.name} in a call of its own and write {held} for what each "
                "counted row holds."
            )
            instead = (
                Instead(send=None, means=f"ask {use.name} in a call of its own, and write {held}"),
            )
        else:
            text = f"{said}write {held} for what each counted row holds."
            instead = (Instead(send=None, means=f"write {held}, read from each counted row"),)
        return _refuse("unsupported", reading.reference, text, instead=instead)

    def internal(self, name: str) -> bool:
        """Whether a package measure or metric is `internal: true`: no call may name it."""
        definition = self.package.measures.get(name) or self.package.metrics.get(name)
        return definition is not None and definition.internal

    def member_clocks(self, use: _Use, readings: list[Reading]) -> bool:
        """Past any(x), a dated lookup is read at the members' own clock; when the member table
        has more than one, nothing in a call says which, so the call is refused naming them.
        False when refused."""
        package = self.package
        for reading in readings:
            if reading.way is None:
                continue
            hops = reading.way.hops
            dated = any(h.dated for h in hops) or (
                reading.reads == "attribute" and package.models[reading.supplier].valid is not None
            )
            after_any = [h for h in hops if h.kind == "any"]
            if not (dated and after_any):
                continue
            member = package.models[after_any[-1].model]
            own = [c.name for c in member.clocks if c.borrowed is None]
            if len(own) > 1:
                key = ("by", 0)
                for place, written in (("by", self.call.by), ("where", self.call.where)):
                    texts = [print_tree(r) for r in written] if place == "by" else []
                    if reading.reference in texts:
                        key = (place, texts.index(reading.reference))
                        break
                self.fail(
                    _refuse(
                        "unsupported",
                        reading.reference,
                        f"{reading.reference} reads a dated table past any(); the members' "
                        f"table has the clocks {', '.join(own)}, and nothing in a call says "
                        "which one dates the lookup.",
                    ),
                    key,
                    use.name,
                    reading.reference,
                )
                return False
        return True

    def converted_side(self, main: list[str]) -> None:
        """A filter on the converted side of a conversion: a `where` name that is a column of
        the converted measure's table and of no table the call groups and filters is refused,
        `unsupported`; its instead is to define a metric that filters the converted measure and
        to convert to that."""
        package = self.package
        converted = [name for name in self.uses if name not in main and name not in self.for_only]
        if not converted:
            return
        own = {package.measures[n].model for n in main if n in package.measures}
        for index, condition in enumerate(self.call.where):
            for reference in _condition_references(condition):
                if len(reference.steps) != 1:
                    continue
                column = reference.steps[0].name
                held = [
                    name
                    for name in converted
                    if name in package.measures
                    and column in _own_columns(package.models[package.measures[name].model])
                ]
                if not held or any(column in _own_columns(package.models[m]) for m in own):
                    continue
                means = (
                    f"define a metric that filters {held[0]} (a measure line with "
                    f"where {print_tree(condition)}) and convert to that"
                )
                self.fail(
                    _refuse(
                        "unsupported",
                        print_tree(reference),
                        f"{column} is a column of the converted side of a conversion; a "
                        "conversion is filtered by its base side only.",
                        instead=(Instead(send=None, means=means),),
                    ),
                    ("where", index),
                    held[0],
                    print_tree(reference),
                )

    def route_measure(self, use: _Use, entries: list[RoutingEntry]) -> RoutedMeasure | None:
        package = self.package
        readings: list[Reading] = []
        measure = package.measures.get(use.name)
        if (
            measure is not None
            and measure.tree.function == "count_distinct"
            and isinstance(measure.tree.argument, Reference)
        ):
            got = _read(package, use.model, measure.tree.argument, "measure")
            # the measure's own definition asks its argument
            self.note_definition(use.name, measure.tree.argument, (use.name,))
            asked = f"inside {use.name}"
            if isinstance(got, Reading):
                readings.append(got)
                if got.entity is not None:
                    entries.append(_entry(use.name, asked, got, inside=True))
            else:
                self.fail(got, ("metrics", 0), use.name, asked)
        composed = self.composed.get(use.name)
        if composed is not None:  # read as by reads it
            anchor, shown, reading = composed
            readings.append(replace(reading, place="measure"))
            if reading.entity is not None:
                entries.append(_entry(anchor, shown, reading, inside=False))
        # a composed count's entries name what anchors it
        named = use.name if composed is None else composed[0]
        readings += self.read_asks(use, entries, named)
        if not self.own_versions(use, readings):
            return None
        clock = self.clock(use)
        if clock is None:
            return None
        chosen, set_by = clock
        time = self.call.time
        window = None if time is None or time.start is None else chosen is not None
        if not self.member_clocks(use, readings):
            return None
        moments = _moments(package, use.model, readings, chosen, time)
        return RoutedMeasure(
            use.name, use.model, chosen, set_by, window, tuple(_unique(readings)), moments
        )

    def read_asks(self, use: _Use, entries: list[RoutingEntry], named: str) -> list[Reading]:
        """What each reference asked of a use reads from its model; a reference that fails is
        noted, placed where the call wrote it. Every entity reached adds a routing entry naming
        ``named``."""
        package = self.package
        readings: list[Reading] = []
        for reference, place, asked_by, key, condition in use.asks:
            got = _read(package, use.model, reference, place)
            if isinstance(got, _Fail):
                if place == "per":
                    # a per has no asked_by: the refusal has no entry,
                    # so it names no reading by name either
                    refusal = got.refusal
                    if got.by_name and got.entity is not None:
                        refusal = _replace_refusal(
                            refusal, message=_NOTHING_REACHES.format(got.entity)
                        )
                    got = _Fail(refusal, fault=got.fault)
                self.fail(
                    self.placed(got, place, key, reference, condition), key, use.name, asked_by
                )
                continue
            readings.append(got)
            if got.entity is not None:  # every entity the question reached
                shown = f"per {asked_by}" if place == "per" else asked_by
                entry = _entry(named, shown, got, inside=False)
                if entry not in entries:
                    entries.append(entry)
        return readings

    def placed(
        self, fail: _Fail, place: Place, key: tuple[str, int], reference: Reference, condition: Any
    ) -> _Fail:
        at = f"{key[0]}[{key[1]}]" if key[0] in ("by", "where", "for", "metrics") else key[0]

        def send(new: str) -> dict[str, Any]:
            if key[0] == "by":
                by = [print_tree(r) for r in self.call.by]
                by[key[1]] = new
                return {"by": by}
            if key[0] == "where" and condition is not None:
                where = [print_tree(c) for c in self.call.where]
                where[key[1]] = print_tree(_swap(condition, reference, _written(new)))
                return {"where": where}
            return {_call_key(place): [new]}

        return _with_options(fail, send, place if key[0] != "metrics" else "measure", at)

    def clock(
        self, use: _Use
    ) -> tuple[str | None, Literal["only_clock", "measure_pin", "call"] | None] | None:
        """Which clock dates the measure."""
        package = self.package
        clocks = [c.name for c in package.models[use.model].clocks]
        time = self.call.time
        asked = None if time is None or time.clock is None else print_tree(time.clock)
        chosen, set_by = self.chosen_clock(use)
        anchor = self.anchor_of.get(use.name)
        anchored = anchor is not None and package.measures[anchor].pinned_clock is not None
        # a clock the call names against the anchor's pin is the anchor's refusal, not the count's
        if set_by == "measure_pin" and not anchored:
            assert chosen is not None
            if asked is not None and asked != chosen and asked in clocks:
                self.fail(self.forbidden(use, chosen, asked), ("time", 0), use.name, "time.clock")
                return None
        if set_by is not None or not clocks:
            return chosen, set_by
        readings = tuple((c, f"date {use.name} by {c}", False) for c in clocks)
        fail = _Fail(
            Refusal(
                "more_than_one_meaning",
                None,
                use.name,
                f"{use.name} can be dated by {' or '.join(clocks)}; name one in time.clock.",
                options=tuple(
                    Option(send={"time": {"clock": c}}, means=m, overlapping=o)
                    for c, m, o in readings
                ),
            )
        )
        self.fail(fail, ("time", 0), use.name, "time.clock")
        return None

    def chosen_clock(
        self, use: _Use
    ) -> tuple[str | None, Literal["only_clock", "measure_pin", "call"] | None]:
        """The clock that dates a measure, by the first rule that holds: the pin of the measure
        a composed count is anchored by (it counts among that measure's rows, dated as that
        measure dates them), the measure's own pin, its table's only clock, the clock the call
        names among its table's. (None, None) when the table has no clock, or several and the
        call names none of them. Nothing is refused here."""
        package = self.package
        clocks = [c.name for c in package.models[use.model].clocks]
        time = self.call.time
        asked = None if time is None or time.clock is None else print_tree(time.clock)
        anchor = self.anchor_of.get(use.name)
        if anchor is not None and package.measures[anchor].pinned_clock is not None:
            return package.measures[anchor].pinned_clock, "measure_pin"
        measure = package.measures.get(use.name)
        if measure is not None and measure.pinned_clock is not None:
            return measure.pinned_clock, "measure_pin"
        if len(clocks) == 1:
            return clocks[0], "only_clock"
        if asked in clocks:
            return asked, "call"
        return None, None

    def forbidden(self, use: _Use, pinned: str, asked: str) -> _Fail:
        """A call clock other than a measure's pin; instead the call with no
        clock, or one sendable call per measure when another measure needs the clock."""
        time = _time_send(self.call.time, keep_clock=False)
        needs = [
            other.name
            for other in self.uses.values()
            if other.name != use.name
            and other.model == use.model
            and (
                self.package.measures.get(other.name) is None
                or self.package.measures[other.name].pinned_clock is None
            )
            and len(self.package.models[other.model].clocks) > 1
        ]
        if needs:
            sends = [
                Instead(
                    send={"metrics": [use.name], "time": time},
                    means=f"ask {use.name} on its own, dated by {pinned}",
                )
            ]
            sends += [
                Instead(
                    send={"metrics": [n], "time": _time_send(self.call.time, keep_clock=True)},
                    means=f"ask {n} on its own, dated by {asked}",
                )
                for n in needs
            ]
        else:
            sends = [
                Instead(
                    send={"time": time}, means=f"leave out clock: {use.name} is dated by {pinned}"
                )
            ]
        return _refuse(
            "forbidden_by_rule",
            asked,
            f"{use.name} is dated by {pinned}, which its definition pins; the call names {asked}.",
            instead=tuple(sends),
        )

    def refusal(self) -> Refusal:
        """The refusal read first; its routing names every entity the question could not reach
        with that verdict, one entry per measure, entity and reference."""
        ranked = sorted(self.fails, key=lambda item: item[0])
        _, fail, measure, asked_by = ranked[0]
        refusal = fail.refusal
        if fail.entity is None or refusal.verdict == "invalid_request":
            return refusal
        entries: list[RoutingEntry] = []
        for _, other, name, asked in ranked:
            if other.entity is None or other.refusal.verdict != refusal.verdict:
                continue
            entry = _failed_entry(other, name, asked)
            if entry not in entries:
                entries.append(entry)
        return _replace_refusal(refusal, routing=tuple(entries))


def _failed_entry(fail: _Fail, measure: str, asked_by: str) -> RoutingEntry:
    assert fail.entity is not None
    inside = asked_by.startswith("inside ")
    sends = [
        Way(
            send=None if inside else ".".join(h.name for h in w.hops) + fail.rest,
            chain=[h.name for h in w.hops],
            steps=[_step_word(h) for h in w.hops],
        )
        for w in fail.ways
    ]
    return RoutingEntry(
        measure=measure,
        entity=fail.entity,
        asked_by=asked_by,
        used=None,
        chosen_by=None,
        ways=sends,
        by_name=list(fail.by_name),
        to_set_one=fail.to_set_one,
    )


def _own_columns(model: Any) -> set[str]:
    """The columns a model lists for filtering its own rows: its dimensions and derived
    columns."""
    return {*model.dimensions, *model.derived}


def _row_names(node: Any) -> set[str]:
    """The column names a row value or condition reads, by walking its dataclass fields."""
    found: set[str] = set()
    if isinstance(node, Reference):
        found.add(node.steps[-1].name)
    elif isinstance(node, tuple):
        for item in node:
            found |= _row_names(item)
    elif hasattr(node, "__dataclass_fields__"):
        for name in node.__dataclass_fields__:
            found |= _row_names(getattr(node, name))
    return found


def _time_send(time: ParsedTime | None, *, keep_clock: bool) -> dict[str, Any]:
    """The call's time block as a call writes it."""
    if time is None:
        return {}
    out: dict[str, Any] = {}
    if time.start is not None:
        out["from"] = time.start.text
    if time.end is not None:
        out["to"] = time.end.text
    if time.grain is not None:
        out["grain"] = time.grain
    if keep_clock and time.clock is not None:
        out["clock"] = print_tree(time.clock)
    if time.fill is not None:
        out["fill"] = time.fill
    if time.now is not None:
        out["now"] = time.now.isoformat()
    return out


def _step_word(hop: Hop) -> str:
    """A hop as a reply's `steps` writes it."""
    if hop.kind == "role":
        return f"role {hop.name}"
    if hop.kind == "any":
        return "any()"
    return hop.kind.replace("_", " ")


def _entry(measure: str, asked_by: str, reading: Reading, *, inside: bool) -> RoutingEntry:
    assert reading.entity is not None and reading.way is not None
    rest = f".{reading.attribute}" if reading.attribute else ""
    ways = [
        Way(
            send=None if inside else ".".join(h.name for h in w.hops) + rest,
            chain=[h.name for h in w.hops],
            steps=[_step_word(h) for h in w.hops],
        )
        for w in reading.ways
    ]
    return RoutingEntry(
        measure=measure,
        entity=reading.entity,
        asked_by=asked_by,
        used=".".join(h.name for h in reading.way.hops),
        chosen_by=reading.chosen_by,
        ways=ways,
        by_name=[],
        to_set_one=None,
    )


def _unique(readings: list[Reading]) -> list[Reading]:
    out: list[Reading] = []
    for reading in readings:
        if reading not in out:
            out.append(reading)
    return out


def _moments(
    package: LoadedPackage,
    model: str,
    readings: list[Reading],
    clock: str | None,
    time: ParsedTime | None,
) -> tuple[MomentRead, ...]:
    """The moment each dated table a measure reads is read at."""
    defn = package.models[model]
    out: list[MomentRead] = []
    for reading in readings:
        way = reading.way
        if way is None:
            continue
        hops = way.hops
        dated_supplier = (
            reading.reads == "attribute" and package.models[reading.supplier].valid is not None
        )
        if not (dated_supplier or any(h.dated for h in hops)):
            continue
        after_any = [h for h in hops if h.kind == "any"]
        if after_any:
            member = package.models[after_any[-1].model]
            own = [c.name for c in member.clocks if c.borrowed is None]
            # the members' own clock; with none, as of now.
            # Several clocks are refused before this (Router.member_clocks).
            moment = (
                MomentRead(reading.reference, "member_time", own[0])
                if len(own) == 1
                else MomentRead(reading.reference, "now", None)
            )
        elif defn.snapshot is not None:
            moment = MomentRead(reading.reference, "period_closing_day", defn.snapshot.every)
        elif reading.entity is not None and model in _members(package, reading.entity):
            grain = time is not None and time.grain is not None
            moment = MomentRead(reading.reference, "period_closing_day" if grain else "now", None)
        elif clock is not None:
            moment = MomentRead(reading.reference, "row_time", clock)
        else:
            moment = MomentRead(reading.reference, "now", None)
        if moment not in out:
            out.append(moment)
    return tuple(out)


# ---------------------------------------------------------------- what the SQL piece counts
@dataclass(frozen=True)
class UnmatchedCheck:
    """One case a measure's rows are checked for."""

    measure: str
    step: str  # a chain as a call writes it, or a clock; never a table or a column
    case: Literal[
        "blank_key",
        "no_member",
        "no_version",
        "two_versions",
        "no_any_member",
        "filter_untested",
        "blank_clock",
        "snapshot_missing",
    ]
    filter: str | None  # for filter_untested: the where reference that could not be tested


def unmatched_checks(package: LoadedPackage, routed: RoutedCall) -> tuple[UnmatchedCheck, ...]:
    """Every (measure, step, case) the reply's `unmatched` holds an entry for, each once: a blank
    key on every step read; a key with no row on the step whose key is looked up in another table
    (for the next step's key, or for the attribute read); no version and two versions on a dated
    step; no member after any(); a filter or a counted measure's for entry the chain could not
    test; a blank clock when the question has a window or a grain; and a snapshot's
    missing members."""
    out: list[UnmatchedCheck] = []
    counted = {
        name
        for metric in routed.call.metrics
        for name in _formula_names(package, metric.formula, with_for=False)
    }

    def add(check: UnmatchedCheck) -> None:
        if check not in out:
            out.append(check)

    time = routed.call.time
    for measure in routed.measures:
        for reading in measure.readings:
            if reading.way is None:
                continue
            names: list[str] = []
            hops = reading.way.hops
            for index, hop in enumerate(hops):
                names.append(hop.name)
                step = ".".join(names)
                add(UnmatchedCheck(measure.name, step, "blank_key", None))
                # The key carried here is looked up when the next step reads another table for
                # its key, or when the attribute read sits in another table (a key-only read
                # looks nothing up).
                after = hops[index + 1] if index + 1 < len(hops) else None
                looked_up = (
                    after.kind != "any" and after.model != hop.model
                    if after is not None
                    else reading.reads == "attribute" and reading.supplier != hop.model
                )
                if looked_up:
                    add(UnmatchedCheck(measure.name, step, "no_member", None))
                # The versions are counted on the step whose key is looked up in the dated
                # table, beside its no_member
                dated = (
                    (index == 0 and hop.dated)
                    or (after is not None and after.dated)
                    or (
                        after is None
                        and reading.reads == "attribute"
                        and package.models[reading.supplier].valid is not None
                    )
                )
                if dated:
                    add(UnmatchedCheck(measure.name, step, "no_version", None))
                    add(UnmatchedCheck(measure.name, step, "two_versions", None))
                if hop.kind == "any":
                    # named by the chain up to the any() step, whatever is read after it
                    add(UnmatchedCheck(measure.name, step, "no_any_member", None))
            filtering = (reading.place == "where" and reading.reads == "attribute") or (
                reading.place == "for" and measure.name in counted
            )
            if filtering:
                add(
                    UnmatchedCheck(
                        measure.name, ".".join(names), "filter_untested", reading.reference
                    )
                )
            elif reading.place == "where" and reading.reads == "key":
                # A filter on a key carried by another table (user.account read from an email)
                # cannot test a row whose lookup of that table broke: named
                # by the step whose row carries the key.
                looked = [
                    index
                    for index in range(len(hops) - 1)
                    if hops[index + 1].kind != "any" and hops[index + 1].model != hops[index].model
                ]
                if looked:
                    step = ".".join(names[: looked[-1] + 1])
                    add(UnmatchedCheck(measure.name, step, "filter_untested", reading.reference))
        asked_by_time = time is not None and (time.start is not None or time.grain is not None)
        if asked_by_time and measure.clock is not None:
            add(UnmatchedCheck(measure.name, measure.clock, "blank_clock", None))
        snapshot = package.models[measure.model].snapshot
        if snapshot is not None:
            add(UnmatchedCheck(measure.name, snapshot.of, "snapshot_missing", None))
    return tuple(out)


# ---------------------------------------------------------------- the forms a refusal offers
def drop_unreached(package: LoadedPackage, refusal: Refusal) -> Refusal:
    """Drop from a refusal's `instead` every per-entity form whose entity does
    not reach the measure, so a refusal never offers a form the engine would then refuse."""
    kept = tuple(entry for entry in refusal.instead if _reaches(package, entry))
    return refusal if kept == refusal.instead else _replace_refusal(refusal, instead=kept)


def _reaches(package: LoadedPackage, entry: Instead) -> bool:
    send = entry.send
    if not isinstance(send, Mapping) or not isinstance(send.get("metrics"), list):
        return True
    for metric in send["metrics"]:
        if not isinstance(metric, Mapping):
            continue
        for text in metric.values():
            try:
                tree = parse(text, "call_formula")
            except GrammarError:
                continue
            for node in _statistics(tree):
                per = node.per
                if not isinstance(per, Reference) or len(per.steps) != 1:
                    continue
                entity = per.steps[0].name
                if entity not in package.graph.entities:
                    continue
                for name in _formula_names(package, node.input):
                    if _pick(package, package.measures[name].model, entity)[0] is None:
                        return False
    return True


def _statistics(node: Any) -> Iterator[Statistic]:
    if isinstance(node, Statistic):
        yield node
        yield from _statistics(node.input)
    elif isinstance(node, TimeFunction | Share):
        yield from _statistics(node.input)
    elif isinstance(node, Arithmetic):
        yield from _statistics(node.left)
        yield from _statistics(node.right)
    elif isinstance(node, Negative):
        yield from _statistics(node.operand)
    elif isinstance(node, MetricLine):
        yield from _statistics(node.formula)


def counted_entities(package: LoadedPackage, entity: str) -> tuple[str, ...]:
    """The measures that count an entity: a distinct count of it, or a count of its member rows
    (`closest` for a composed count_distinct of an entity or of its key)."""
    out: list[str] = []
    for measure in package.measures.values():
        if measure.internal:
            continue
        tree: MeasureLine = measure.tree
        if tree.function == "count_distinct" and isinstance(tree.argument, Reference):
            if tree.argument.steps[-1].name == entity:
                out.append(measure.name)
        elif (
            tree.function == "count"
            and tree.where is None
            and _row_entity(package.models[measure.model]) == entity
        ):
            out.append(measure.name)
    return tuple(out)


# ---------------------------------------------------------------- the types
@dataclass(frozen=True)
class Hop:  # one step of a way
    name: str  # as a chain writes it: "user", "owner", "any(user)"
    entity: str  # the entity this step lands on
    kind: Literal["own_key", "many_to_one", "one_to_one", "role", "any"]
    model: str  # the model whose row carries the key read at this step
    columns: tuple[
        str, ...
    ]  # that model's column(s) carrying the key; a derived name may stand here
    dated: bool  # that model has valid:, so the step is read at a moment


@dataclass(frozen=True)
class EntityWay:  # a way from a model to an entity
    model: str  # where it starts
    entity: str  # where it ends
    hops: tuple[Hop, ...]  # at least one; the chain is the hops' names


@dataclass(frozen=True)
class WayChoice:  # the default way from one model to one entity
    model: str
    entity: str
    way: EntityWay | None  # the default way, with no caller chain; None when it picks none
    chosen_by: Literal["own_key", "package_route", "single_way"] | None
    ways: tuple[EntityWay, ...]  # every plain way
    by_name: tuple[
        ByName, ...
    ]  # when there is no plain way: the readings by name; send holds the prefix alone
    to_set_one: str | None  # the graph.yml line that would set a default;
    # None when one is picked, and None when the only readings
    # are any(), which a routes line may never name


@dataclass(frozen=True)
class Reading:  # what one written reference reads
    reference: str  # as the call wrote it: "account.plan"
    name: str  # as the reply names it: any() in its long form
    place: Literal["by", "where", "for", "measure", "per", "clock"]
    reads: Literal[
        "key", "attribute", "dimension", "clock"
    ]  # dimension: a column of the counted model's own rows
    entity: str | None  # the entity whose key or attribute is read; None for a dimension
    attribute: str | None  # None for a key
    way: EntityWay | None  # None when nothing is travelled
    chosen_by: (
        Literal["own_key", "caller_chain", "package_route", "single_way", "measure_prefix"] | None
    )
    ways: tuple[EntityWay, ...]  # every plain way to that entity, for the reply
    supplier: str  # the model the value is read from: for a key, the nearest that carries it
    columns: tuple[str, ...]  # the column(s) read there
    overlapping: bool  # an any() step: one counted row may stand in several groups


@dataclass(frozen=True)
class MomentRead:  # when a dated model is read
    reads: str  # the reference that reads it
    moment: Literal["row_time", "now", "period_closing_day", "member_time"]
    clock: str | None  # the clock that sets the moment, by its own name


@dataclass(frozen=True)
class RoutedMeasure:
    name: str  # a measure the call reads: named, inside a metric or composition, or in a for entry
    model: str
    clock: str | None  # the clock that dates it; None when its table has none
    clock_set_by: Literal["only_clock", "measure_pin", "call"] | None
    window_applied: (
        bool | None
    )  # False: the call has a window and the table has no clock; None: no window
    readings: tuple[Reading, ...]  # one per reference this measure had to reach
    moments: tuple[MomentRead, ...]


@dataclass(frozen=True)
class RoutedCall:
    call: ParsedCall
    measures: tuple[RoutedMeasure, ...]  # in order of first use
    routing: tuple[RoutingEntry, ...]  # the reply's routing
    # a call with no metric: the anchor model and what by and where read from it, shaped as a
    # routed measure with an empty name; never in `measures`
    listing: RoutedMeasure | None = None
