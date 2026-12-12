"""Compare the declared caller surface of two loaded packages without a warehouse."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from semantic_rails._query_route import decide
from semantic_rails._routing.ways import _hangs_off, _pick, _reached, _route_way
from semantic_rails._statements._context import matched
from semantic_rails.api import _plain, query
from semantic_rails.call import Call
from semantic_rails.grammar import ChainStep, Reference, print_tree
from semantic_rails.loader import route_line, route_ways
from semantic_rails.package_model import LoadedPackage, ModelDef, Package, RouteDef
from semantic_rails.reports import RoutePatch
from semantic_rails.routing import EntityWay, Reading, RoutedCall, resolve_reference


@dataclass(frozen=True)
class _Result:
    verdict: str
    reason: str | None = None
    physical: Any = None
    way: EntityWay | None = field(default=None, compare=False)

    @property
    def supported(self) -> bool:
        return self.verdict in {"defined", "composed"}

    def report(self) -> dict[str, Any]:
        values = {"verdict": self.verdict, "reason": self.reason, "route": self.physical}
        return {k: v for k, v in values.items() if v is not None}


_MISSING = _Result("not_available", "not_defined")
_NO_ROUTE = _Result("not_available", "no_route")
_AMBIGUOUS = _Result("more_than_one_meaning")
RoutePair = tuple[str, EntityWay, EntityWay]


def _table(pkg: LoadedPackage, model: ModelDef) -> str:
    bare = "." in model.table or not pkg.schema
    return model.table if bare else f"{pkg.schema}.{model.table}"


def _columns(model: ModelDef, names: Sequence[str]) -> list[str]:
    return [print_tree(model.derived[n].value) if n in model.derived else n for n in names]


def _key(model: ModelDef, entity: str, *, foreign: bool = False) -> tuple[str, ...]:
    for key in model.keys:
        if key.entity == entity and key.role is None and (key.kind == "foreign") == foreign:
            return key.columns
    return ()


def _physical(
    pkg: LoadedPackage, way: EntityWay | None, reading: Reading | None = None
) -> list[dict[str, Any]]:
    steps = []
    hops = way.hops if way else ()
    for index, hop in enumerate(hops):
        table = pkg.models[hop.model]
        item = {
            "step": hop.name,
            "kind": hop.kind,
            "warehouse": pkg.warehouse,
            "table": _table(pkg, table),
            "columns": _columns(table, hop.columns),
        }
        if index:
            prior = hops[index - 1]
            owner = pkg.graph.entities[prior.entity].primary_model
            on = _key(table, prior.entity, foreign=hop.kind == "any")
            primary = _key(pkg.models[owner], prior.entity) if owner else None
            item["on"] = _columns(table, matched(prior.columns, on, primary))
        if hop.dated and table.valid:
            item["valid"] = list(table.valid)
        if table.distinct:
            item["distinct"] = list(table.distinct)
        steps.append(item)
    if reading and reading.reads != "key":
        table = pkg.models[reading.supplier]
        value = dict(table=_table(pkg, table), columns=_columns(table, reading.columns))
        if table.distinct:
            value["distinct"] = list(table.distinct)
        if reading.entity:
            value["on"] = _columns(table, _key(table, reading.entity))
        steps.append(value)
    return steps


def _scope(pkg: LoadedPackage, way: EntityWay) -> tuple[Any, ...]:
    """What endpoint evidence stands on beside the route itself: the source's table and grain,
    and the member table and key of each entity on the way."""
    source = pkg.models[way.model]
    snap = source.snapshot
    of = snap.of if snap else None
    grain = [
        (k.kind, k.entity, k.columns)
        for k in source.keys
        if k.role is None and (k.kind != "foreign" or k.entity == of)
    ]
    members = []
    for hop in way.hops:
        held = pkg.graph.entities[hop.entity]
        owner = held.primary_model or (
            held.unique_models[0] if len(held.unique_models) == 1 else ""
        )
        table = pkg.models.get(owner)
        members.append(
            table and (_table(pkg, table), table.distinct, _columns(table, _key(table, hop.entity)))
        )
    return (
        _table(pkg, source),
        source.distinct,
        grain,
        source.valid,
        snap and (snap.of, snap.every),
        members,
    )


def _explicit(pkg: Package, call: Mapping[str, Any]) -> _Result:
    result = query(pkg, call, dry_run=True)
    if result.verdict not in {"defined", "composed"}:
        return _Result(result.verdict, result.reason)
    routed = decide(pkg, Call.model_validate(_plain(call)), dry_run=True, view_echo=None)
    assert isinstance(routed, RoutedCall)
    loaded: LoadedPackage = pkg._loaded
    routes = []
    way = None
    for measure in routed.measures if routed.listing is None else (routed.listing,):
        source = _table(loaded, loaded.models[measure.model])
        paths = [_physical(loaded, r.way, r) for r in measure.readings]
        routes.append({"source": source, "clock": measure.clock, "readings": paths})
        # An unfiltered count grouped by one key has this model's source population.
        definition = loaded.measures.get(measure.name)
        if (
            set(call) <= {"metrics", "by", "dry_run"}
            and call.get("metrics") == [measure.name]
            and definition
            and definition.text == "count()"
            and len(measure.readings) == 1
            and measure.readings[0].reads == "key"
            and all(m.moment == "now" for m in measure.moments)
        ):
            way = measure.readings[0].way
    # Lineage includes the compiled reads for borrowed clocks, derived expressions and
    # auxiliary statements. Ordered hops distinguish routes reading the same set of columns.
    physical = dict(warehouse=loaded.warehouse, readings=routes, lineage=result.physical_lineage)
    return _Result(result.verdict, physical=physical, way=way)


def _surface(pkg: Package, calls: Sequence[Mapping[str, Any]]) -> dict[str, _Result]:
    loaded: LoadedPackage = pkg._loaded
    out = {}
    entities = loaded.graph.entities
    starts = {e: {s for s in entities if _hangs_off(loaded, e, s)} for e in entities}
    for model in loaded.models:
        reached = {s for s, _ in _reached(loaded, model, plain_only=True)}
        for entity in loaded.graph.entities:
            name = f"{model} -> {entity}"
            way, _, ways = _pick(loaded, model, entity)
            if way:
                out[name] = _Result("defined", physical=_physical(loaded, way), way=way)
            else:
                out[name] = _AMBIGUOUS if ways else _NO_ROUTE
            name = f"{model} -> any({entity})"
            # No many-side start: the short selector cannot be read. Avoid enumerating
            # unrelated role/qualified alternatives for every absent model/entity pair.
            if reached.isdisjoint(starts[entity]):
                out[name] = _Result("not_available", "unsupported" if ways else "no_route")
                continue
            selector = Reference((ChainStep(entity, any=True),))
            read = resolve_reference(loaded, model, selector, place="by")
            if isinstance(read, Reading):
                assert read.way
                out[name] = _Result("defined", physical=_physical(loaded, read.way), way=read.way)
            else:
                out[name] = _Result(read.verdict, read.reason)
    out.update({f"call[{i}]": _explicit(pkg, call) for i, call in enumerate(calls)})
    return out


def _kind(old: _Result, new: _Result) -> str | None:
    if old.verdict == new.verdict:
        return "physical_route_changed" if old.supported and old != new else None
    if new.verdict == "more_than_one_meaning":
        return "ambiguous"
    if old.supported and not new.supported:
        return "broken"
    if new.supported and not old.supported:
        return "newly_enabled"
    return "verdict_changed"


def _pin(candidate: LoadedPackage, prior: _Result, current: _Result) -> RouteDef | None:
    way = prior.way
    assert way is not None
    if current.way and current.way.hops[-1].kind == "own_key":
        return None  # a pin cannot override the source model's own key
    if any(r.model == way.model and r.entity == way.entity for r in candidate.graph.routes):
        return None  # preserve an authored choice
    through = tuple(h.name for h in way.hops[:-1])
    last = way.hops[-1]
    role = last.name if last.kind == "role" else None
    if not (through or role) or (through, role) not in route_ways(candidate, way.model, way.entity):
        return None
    pin = RouteDef(way.model, way.entity, through, role, 0)
    picked = _route_way(candidate, pin)
    return pin if picked and _physical(candidate, picked) == prior.physical else None


def compare_packages(
    baseline: Package, candidate: Package, calls: Sequence[Mapping[str, Any]] = ()
) -> tuple[dict[str, Any], list[RoutePair]]:
    """Compare defaults, short any selectors and the supplied calls; verify proposed pins together."""
    old = _surface(baseline, calls)
    new = _surface(candidate, calls)
    names = sorted(old.keys() | new.keys())
    changes = []
    pairs = []
    pins = []
    for name in names:
        before, after = old.get(name, _MISSING), new.get(name, _MISSING)
        kind = _kind(before, after)
        # Endpoint evidence is for a route that changed, or one whose source or members did.
        if before.way and after.way:
            scopes = _scope(baseline._loaded, before.way), _scope(candidate._loaded, after.way)
            if kind or scopes[0] != scopes[1]:
                pairs.append((name, before.way, after.way))
        if kind is None:
            continue
        change = dict(selector=name, kind=kind, before=before.report(), after=after.report())
        if kind == "physical_route_changed" and not (before.way and after.way):
            change["data_evidence"] = "The call needs its own population, grain or effective time."
        changes.append(change)
        if before.way and name == f"{before.way.model} -> {before.way.entity}":
            pin = _pin(candidate._loaded, before, after)
            if pin:
                pins.append(pin)

    patched = new
    if pins:
        trial = candidate.model_copy()
        loaded: LoadedPackage = candidate._loaded
        trial._loaded = replace(
            loaded, graph=replace(loaded.graph, routes=(*loaded.graph.routes, *pins))
        )
        patched = _surface(trial, calls)
    patch = RoutePatch(routes={}, repaired=[], remaining=[], introduced=[])
    for pin in pins:
        key, value = route_line(pin.model, pin.entity, (pin.through, pin.as_role)).split(": ", 1)
        patch.routes[key] = value
    for name in names:
        before, after = old.get(name, _MISSING), new.get(name, _MISSING)
        fix = patched.get(name, _MISSING)
        if before.supported and before != after:
            (patch.repaired if fix == before else patch.remaining).append(name)
        if after.supported and after != fix and not (before.supported and fix == before):
            patch.introduced.append(name)
    return {
        "baseline_revision": baseline.revision,
        "candidate_revision": candidate.revision,
        "compared": len(names),
        "changes": changes,
        "patch": patch.model_dump(),
    }, pairs
