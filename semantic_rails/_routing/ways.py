from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from semantic_rails.package_model import KeyLine, LinkDef, LoadedPackage, ModelDef, RouteDef
from semantic_rails.refusal import ByName

from .memo import _once
from .types import EntityWay, Hop, WayChoice


# ---------------------------------------------------------------- plain ways
def plain_ways(package: LoadedPackage, model: str, entity: str) -> tuple[EntityWay, ...]:
    """Every plain way from a model to an entity; see `_plain_ways`. Worked out once. Those of an
    edition are the whole package's that pass no name left out."""
    if package.whole is not None:
        every = plain_ways(package.whole, model, entity)
        return tuple(w for w in every if not _passes(w, package.unknown))
    found: tuple[EntityWay, ...] = _once(
        package, ("plain_ways", model, entity), lambda: _plain_ways(package, model, entity)
    )
    return found


def shadowed_ways(package: LoadedPackage, model: str, entity: str) -> tuple[EntityWay, ...]:
    """Indirect plain ways from a model to an entity that the model also holds an own key for,
    so callers can see alternatives shadowed by own-key precedence. Worked out once. Those of an
    edition are the whole package's that pass no name left out."""
    if package.whole is not None:
        every = shadowed_ways(package.whole, model, entity)
        return tuple(w for w in every if not _passes(w, package.unknown))
    found: tuple[EntityWay, ...] = _once(
        package, ("shadowed_ways", model, entity), lambda: _shadowed_ways(package, model, entity)
    )
    return found


def _passes(way: EntityWay, names: frozenset[str]) -> bool:
    """Whether a way takes a step one of the names writes: a role, or the entity it lands on."""
    return any(hop.name in names or hop.entity in names for hop in way.hops)


_MAX_SHADOWED_WAYS = 64


def _shadowed_ways(package: LoadedPackage, model: str, entity: str) -> tuple[EntityWay, ...]:
    """Indirect plain ways to an entity when `model` holds its own plain key for `entity`,
    bounded to `_MAX_SHADOWED_WAYS` paths."""
    defn = package.models[model]
    package.graph.entities[entity]
    plain = _plain_keys(defn)
    if entity not in plain:
        return ()
    links = _links(package)
    leading = _leading_to(links, entity, frozenset(plain))
    ways: dict[tuple[tuple[str, tuple[str, ...]], ...], EntityWay] = {}
    for start, key in plain.items():
        if start == entity:
            continue
        first = _own_hop(model, start, key)
        for hops in _along_links(links, (first,), leading, entity):
            if any(h.model == model for h in hops[1:]):
                continue
            ways.setdefault(
                tuple((h.model, h.columns) for h in hops), EntityWay(model, entity, hops)
            )
            if len(ways) >= _MAX_SHADOWED_WAYS:
                return tuple(ways.values())
    return tuple(ways.values())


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
    links = _links(package)
    leading = _leading_to(links, entity, frozenset(plain))
    ways: dict[tuple[tuple[str, tuple[str, ...]], ...], EntityWay] = {}
    for start, key in plain.items():
        first = _own_hop(model, start, key)
        for hops in _along_links(links, (first,), leading, entity):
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


@dataclass(frozen=True)
class _Links:
    """A package's links by the entities they join, so that no step reads all of them again."""

    # The hop over the first `->` link that goes from one entity to another forwards; None where
    # the link's table carries no plain key of the other.
    hops: dict[tuple[str, str], Hop | None]
    after: dict[str, dict[str, Hop]]  # from an entity, by the next one, in graph.yml's order
    before: dict[str, list[str]]  # the entities from which a link goes to an entity
    hanging: dict[tuple[str, str], LinkDef]  # see `_hangs_off`


def _links(package: LoadedPackage) -> _Links:
    """The package's links; see `_read_links`. Read once."""
    found: _Links = _once(package, ("links",), lambda: _read_links(package))
    return found


def _read_links(package: LoadedPackage) -> _Links:
    """Between two entities the first line of graph.yml that goes the way asked for counts."""
    plain = {name: _plain_keys(defn) for name, defn in package.models.items()}
    links = _Links({}, {}, {}, {})
    for link in package.graph.links:
        there, back = (link.source, link.target), (link.target, link.source)
        if link.arrow != "->":
            if link.source != link.target:
                links.hanging.setdefault(there, link)
                links.hanging.setdefault(back, link)
            continue
        both = link.cardinality == "one_to_one"
        if not both:
            links.hanging.setdefault(there, link)
        for at, step in (there, back) if both else (there,):
            if (at, step) in links.hops:
                continue
            key = plain.get(link.model, {}).get(step)
            kind: Literal["one_to_one", "many_to_one"] = "one_to_one" if both else "many_to_one"
            links.hops[at, step] = (
                None if key is None else Hop(step, step, kind, link.model, key.columns, link.dated)
            )
            links.before.setdefault(step, []).append(at)
    for link in package.graph.links:
        for at, step in ((link.source, link.target), (link.target, link.source)):
            hop = links.hops.get((at, step))
            if hop is not None and hop.model == link.model:
                links.after.setdefault(at, {}).setdefault(step, hop)
    return links


def _leading_to(links: _Links, entity: str, held: frozenset[str]) -> set[str]:
    """The entity and those from which links lead to it past no entity in `held`. A search enters
    no other, so it never walks a corner of the graph that has no way to the entity."""
    leading, left = {entity}, [entity]
    while left:
        for at in links.before.get(left.pop(), ()):
            if at not in leading and at not in held:
                leading.add(at)
                left.append(at)
    return leading


def _along_links(
    links: _Links, hops: tuple[Hop, ...], leading: set[str], entity: str
) -> Iterator[tuple[Hop, ...]]:
    at = hops[-1].entity
    if at == entity:
        yield hops
        return
    passed = {hop.entity for hop in hops}
    for step, hop in links.after.get(at, {}).items():
        if step in leading and step not in passed:
            yield from _along_links(links, (*hops, hop), leading, entity)


def _link_step(package: LoadedPackage, at: str, step: str) -> bool:
    """Whether a `->` link goes from `at` to `step` forwards."""
    return (at, step) in _links(package).hops


def _link_hop(package: LoadedPackage, at: str, step: str) -> Hop | None:
    return _links(package).hops.get((at, step))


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
    Worked out once per package, model and entity. In an edition, the way the whole package
    picks, so no caller's rows are reached another way than everyone's; where it picks none, the
    single way that passes no name left out."""
    if package.whole is not None:
        way, chosen, _ = _pick(package.whole, model, entity)
        seen = plain_ways(package, model, entity)
        if way is None and len(seen) == 1:
            return seen[0], "single_way", seen
        return way, chosen, seen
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
    """The link by which members of `member` hang off one `entity` in a many relation: the first
    `->` link to it that is not one-to-one, or bridge between the two."""
    return _links(package).hanging.get((member, entity))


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
    links = _links(package)
    leading = _leading_to(links, entity, held)
    steps = tuple(e for e in package.graph.entities if e in leading)
    found: list[_Suggestion] = []
    for role, key in own.items():
        if key.entity in held:
            continue
        for path in _onward(links, steps, key.entity, entity, held | {key.entity}):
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
            for path in _onward(links, steps, hop.entity, entity, passed | {hop.entity}):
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
            for path in _onward(links, steps, member, entity, passed):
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
    links: _Links,
    steps: tuple[str, ...],
    start: str,
    target: str,
    passed: frozenset[str],
) -> list[tuple[str, ...]]:
    """The plain-link paths from `start` to `target` over entities of `steps`, in their order,
    that pass no entity in `passed`."""
    if start == target:
        return [()]
    out: list[tuple[str, ...]] = []
    for step in steps:
        if step in passed or (start, step) not in links.hops:
            continue
        out += [(step, *rest) for rest in _onward(links, steps, step, target, passed | {step})]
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
