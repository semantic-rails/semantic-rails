"""semantic_rails._catalog: what catalog lists, for api.py only.

Lists the seven kinds and a measure's extra fields: its `entities`, and what a measure or a
metric can be grouped by and dated by. It sits beside api.py rather than in loader.py because it
builds the report types of reports.py and result.py, which sit below the loader.

These grouping and dating lists are the router's own answers, read from the loaded package with
no warehouse call: a name is in a measure's `dimensions` exactly when `by: [<name>]` beside that
measure alone is routed with no ask-back and no refusal. They depend on the package alone, so they
are worked out once per loaded package, under a lock, and the caller's hidden names are taken out
of them on each call.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import get_args

from semantic_rails._hidden import entry_hidden, hidden_names, reference_hidden
from semantic_rails._ownership import agreed_owner, metric_models
from semantic_rails._routing.clocks import hidden_day
from semantic_rails._routing.memo import _once
from semantic_rails.call import Call, parse_call
from semantic_rails.caller_view import CallerView
from semantic_rails.grammar import (
    ChainStep,
    GrammarError,
    MeasureFacts,
    Reference,
    check_formula,
    names_in,
)
from semantic_rails.package_model import LoadedPackage, MeasureDef
from semantic_rails.reports import Catalog, CatalogEntry, MeasureEntry, MetricEntry, Reachability
from semantic_rails.result import MayBeAddedUp
from semantic_rails.routing import Reading, RoutedCall, resolve_reference, route_call
from semantic_rails.seam import condition_reach
from semantic_rails.shapes import Operation

KINDS = ("measure", "metric", "dimension", "attribute", "entity", "role", "clock")

Entry = MeasureEntry | MetricEntry | CatalogEntry
Suppliers = dict[tuple[str, str], set[str]]


def inspection_index(
    package: LoadedPackage, view: CallerView | None
) -> tuple[list[Entry], Suppliers]:
    """Match visible metadata before routing. Never cache a caller's view."""

    def build() -> tuple[list[Entry], Suppliers]:
        suppliers: Suppliers = {}
        return catalog_entries(package, view, names_only=True, suppliers=suppliers), suppliers

    return build() if view is not None else _once(package, ("catalog_inspection",), build)


def catalog_entries(
    package: LoadedPackage,
    view: CallerView | None = None,
    *,
    exact: set[str] | None = None,
    names_only: bool = False,
    suppliers: Suppliers | None = None,
) -> list[Entry]:
    """Every name a caller may use, under one of the seven kinds, sorted by kind then name.
    An internal measure or metric is never listed; no model or table name is.
    Suggestion lookups only consume the name and kind and can skip grouping calculations.

    Under a caller's view the catalog follows the seam's answer and decides nothing of its own: a
    name the view hides, in any spelling, a metric hidden by what it reads among them, is left out;
    a measure's `dimensions` hold a name exactly when the caller's own call `by: [<name>]` beside it
    alone is answered, so a name the call would write hidden goes, and a measure the view refuses
    has none; `cannot_reach` lists, for a measure, a metric, a dimension and an attribute, the
    filtered entities its table cannot reach (or reaches by no single plain way), and is empty for a
    clock, a role and an entity.
    """
    hidden = hidden_names(package, view)
    unreached = _unreached(package, view)
    reach = _reach(package)
    order = {name: i for i, name in enumerate(get_args(Operation))}
    entries: dict[tuple[str, str], Entry] = {}

    for measure in package.measures.values():
        if exact is not None and measure.name not in exact:
            continue
        if measure.internal or measure.name in hidden:
            continue
        gov = measure.governance
        cannot = unreached.get(measure.model, [])
        if hidden.intersection(cannot):
            continue  # it cannot reach an entity the view hides: nothing may say why, or that it is
        entries[("measure", measure.name)] = MeasureEntry.model_validate(
            {
                "name": measure.name,
                "kind": "measure",
                "description": measure.description,
                "tags": list(measure.tags),
                "business_owner": measure.business_owner,
                "technical_owner": measure.technical_owner,
                "label": measure.label,
                "class": gov.measure_class,
                "allows": sorted(gov.advertised, key=lambda op: order.get(op, len(order))),
                "may_be_added_up": MayBeAddedUp(
                    across_groups=gov.across_groups, across_periods=gov.across_periods
                ),
                "clocks": _visible_clocks(package, reach, measure.name, hidden),
                "entities": {  # a role of a hidden entity goes with it
                    held: how
                    for held, how in table_holds(package, measure.model).items()
                    if held not in hidden and how.removeprefix("role of ") not in hidden
                },
                "dimensions": []
                if cannot or names_only
                else _visible_dimensions(package, reach, measure, hidden),
                "cannot_reach": cannot,
            }
        )
    for metric in package.metrics.values():
        if exact is not None and metric.name not in exact:
            continue
        if metric.internal or metric.name in hidden:
            continue
        measures = reach.metric_measures[metric.name]
        cannot = sorted(
            {e for model in reach.metric_models[metric.name] for e in unreached.get(model, [])}
        )
        if hidden.intersection(cannot):
            continue
        dimensions = (
            []
            if names_only or cannot
            else [
                set(_visible_dimensions(package, reach, package.measures[m], hidden))
                for m in measures
            ]
        )
        clocks = [set(_visible_clocks(package, reach, m, hidden)) for m in measures]
        entries[("metric", metric.name)] = MetricEntry.model_validate(
            {
                "name": metric.name,
                "kind": "metric",
                "description": metric.description,
                "tags": list(metric.tags),
                "business_owner": metric.business_owner,
                "technical_owner": metric.technical_owner,
                "label": metric.label,
                "dimensions": sorted(set.intersection(*dimensions))
                if dimensions and not cannot
                else [],
                "clocks": sorted(set().union(*clocks)),
                "cannot_reach": cannot,
            }
        )
    # A bare dimension, clock or role can be supplied by several models.
    if suppliers is None:
        suppliers = {}
    for entity in package.graph.entities.values():
        suppliers["entity", entity.name] = (
            {entity.primary_model}
            if entity.primary_model is not None
            else set(entity.unique_models)
        )
        for attribute, supplier in entity.attributes.items():
            suppliers["attribute", f"{entity.name}.{attribute}"] = {supplier}
    for model, defn in package.models.items():
        for dimension in defn.dimensions:
            suppliers.setdefault(("dimension", dimension), set()).add(model)
        for clock in defn.clocks:
            if clock.borrowed is None:
                suppliers.setdefault(("clock", clock.name), set()).add(model)
        for key in defn.keys:
            if key.role is not None and key.entity in package.graph.entities:
                suppliers.setdefault(("role", key.role), set()).add(model)
                for attribute, supplier in package.graph.entities[key.entity].attributes.items():
                    suppliers.setdefault(("role", f"{key.role}.{attribute}"), set()).add(supplier)
    for (kind, name), models in suppliers.items():
        if exact is not None and name not in exact:
            continue
        cannot = (
            sorted({entity for model in models for entity in unreached.get(model, [])})
            if kind in ("dimension", "attribute")
            else []
        )
        if entry_hidden(package, name, kind, hidden) or hidden.intersection(cannot):
            continue
        entries[kind, name] = CatalogEntry.model_validate(
            {
                "name": name,
                "kind": kind,
                "description": None,
                "tags": [],
                "cannot_reach": cannot,
                "business_owner": agreed_owner(
                    (package.models[m].business_owner for m in models), package.business_owner
                ),
                "technical_owner": agreed_owner(
                    (package.models[m].technical_owner for m in models), package.technical_owner
                ),
            }
        )
    return [entries[key] for key in sorted(entries)]


def _unreached(package: LoadedPackage, view: CallerView | None) -> dict[str, list[str]]:
    """Each model, with the filtered entities of the view it cannot reach for a condition and is
    not shared for, sorted; none with no view."""
    if view is None:
        return {}
    filtered = sorted(e for e in view.row_conditions if e in package.graph.entities)
    return {
        model: [e for e in filtered if condition_reach(package, model, e, view).cause is not None]
        for model in package.models
    }


def table_holds(package: LoadedPackage, model: str) -> dict[str, str]:
    """A measure's `entities`: the entities its table holds a plain key of, in
    the order graph.yml lists them, then its roles by name, each with the entity it names."""
    keys = package.models[model].keys
    plain = {k.entity for k in keys if k.role is None}
    held = {entity: "own key" for entity in package.graph.entities if entity in plain}
    roles = sorted({(k.role, k.entity) for k in keys if k.role is not None})
    held.update({role: f"role of {entity}" for role, entity in roles})
    return held


# ---------------------------------------------------------------- grouping and dating lists


class _Reach:
    """What each measure of one package can be grouped by and dated by, before any view."""

    def __init__(self, package: LoadedPackage) -> None:
        self.clocks: dict[str, list[tuple[str, frozenset[str]]]] = {}
        formulas = {name: metric.tree for name, metric in package.metrics.items()}
        self.facts = _facts(package)
        self.formulas = formulas
        self.prefixes = _prefixes(package)
        self.edges: dict[str, set[str]] = {}
        for link in package.graph.links:
            if link.arrow == "->":
                self.edges.setdefault(link.source, set()).add(link.target)
                if link.cardinality == "one_to_one":
                    self.edges.setdefault(link.target, set()).add(link.source)
        for measure in package.measures.values():
            self.clocks[measure.name] = _dated_by(package, measure, self.prefixes)
        # the measures a metric's value reads, at any depth; a measure read only inside a for:
        # entry groups and dates nothing of the value and is not among them
        self.metric_measures: dict[str, list[str]] = {}
        for name, metric in package.metrics.items():
            try:
                read = names_in(metric.tree, formulas)
            except GrammarError:  # a loop between metrics never loads; read nothing of it
                read = ()
            self.metric_measures[name] = [n for n in read if n in package.measures]
        # the tables each metric's value counts, which a view's filtered entities are tested on
        self.metric_models = metric_models(package)


def _reach(package: LoadedPackage) -> _Reach:
    """Share package-scoped data with the router's existing thread-safe memo."""
    return _once(package, ("catalog_reach",), lambda: _Reach(package))


def _grouped_by(
    package: LoadedPackage,
    measure: MeasureDef,
    reach: _Reach,
) -> list[str]:
    """The measure's `dimensions`: each name whose `by: [<name>]` beside the measure alone is
    answered with no ask-back and no refusal, by the router and by `check_formula` both, as `query`
    decides. Candidates are its table's own listed dimensions, bare, and every attribute of every
    entity and role in their two-part form; a longer chain is never listed.

    A measure whose table lists several clocks and pins none is always asked for its clock, so
    the call is read with the clock named: a name is listed when it is answered under every one
    of the table's clocks.

    An `internal: true` measure has a list too, though no call may name it: a metric's list is
    read from its measures' lists."""
    defn = package.models[measure.model]
    # A conservative superset of possible destinations. Keep every role and every
    # explicitly routed endpoint. The router still decides all ambiguous paths.
    possible = {k.entity for k in defn.keys if k.role is None}
    possible.update(r.entity for r in package.graph.routes if r.model == measure.model)
    pending = list(possible)
    while pending:
        for target in reach.edges.get(pending.pop(), ()):
            if target not in possible:
                possible.add(target)
                pending.append(target)
    candidates = list(defn.dimensions)
    for prefix, entity in reach.prefixes.items():
        if prefix == entity and entity not in possible:
            continue
        candidates += [
            f"{prefix}.{attribute}" for attribute in package.graph.entities[entity].attributes
        ]
    clocks: list[str | None] = [None]
    if measure.pinned_clock is None and len(defn.clocks) > 1:
        clocks = [clock.name for clock in defn.clocks]
    found = []
    for name in candidates:
        answered = True
        for clock in clocks:
            asked: dict[str, object] = {"metrics": [measure.name], "by": [name]}
            if clock is not None:
                asked["time"] = {"clock": clock}
            parsed = parse_call(Call.model_validate(asked))
            routed = route_call(package, parsed)
            if not isinstance(routed, RoutedCall) or check_formula(
                parsed.metrics[0].formula,
                measures=reach.facts,
                metrics=reach.formulas,
                by=list(parsed.by),
            ):
                answered = False
                break
        if answered:
            found.append(name)
    return found


def _facts(package: LoadedPackage) -> dict[str, MeasureFacts]:
    """What `check_formula` reads of each measure, as `query` gives it."""
    out: dict[str, MeasureFacts] = {}
    for name, measure in package.measures.items():
        model = package.models[measure.model]
        primary = next((k.entity for k in model.keys if k.kind == "primary"), None)
        snapshot = model.snapshot
        out[name] = MeasureFacts(
            name,
            measure.governance,
            primary,
            None if snapshot is None else snapshot.of,
            None if snapshot is None else snapshot.every,
        )
    return out


def _prefixes(package: LoadedPackage) -> Mapping[str, str]:
    """Every entity, by its own name, and every role a model's key line names, with its entity."""
    prefixes = {name: name for name in package.graph.entities}
    for defn in package.models.values():
        for key in defn.keys:
            if key.role is not None and key.entity in package.graph.entities:
                prefixes.setdefault(key.role, key.entity)
    return prefixes


def _dated_by(
    package: LoadedPackage, measure: MeasureDef, prefixes: Mapping[str, str]
) -> list[tuple[str, frozenset[str]]]:
    """A measure's `clocks`: the clock its line pins, else its table's; each
    with the entities and roles a borrowed clock passes (the names before its last dot) and the
    entity each of those names."""
    if measure.pinned_clock:
        names = [measure.pinned_clock]
    else:
        names = [clock.name for clock in package.models[measure.model].clocks]
    found = []
    for name in names:
        steps = name.split(".")[:-1]
        found.append((name, frozenset(steps) | {prefixes.get(step, step) for step in steps}))
    return found


def _visible_dimensions(
    package: LoadedPackage, reach: _Reach, measure: MeasureDef, hidden: frozenset[str]
) -> list[str]:
    """The names of the measure's list that the caller's own call may write: a call by one that
    writes a hidden name, in any spelling, is refused at the seam;
    a route through a hidden entity is no name the call writes."""
    models = {measure.model}
    # Cache a complete unfiltered list only. Apply the caller's view on every read.
    dimensions = _once(
        package, ("catalog_dimensions", measure.name), lambda: _grouped_by(package, measure, reach)
    )
    return sorted(
        name
        for name in dimensions
        if not hidden or reference_hidden(package, _spelled(name), hidden, models) is None
    )


def _spelled(name: str) -> Reference:
    """A listed name, `plan` or `account.plan`, as a call writes it."""
    return Reference(tuple(ChainStep(part) for part in name.split(".")))


def _visible_clocks(
    package: LoadedPackage, reach: _Reach, measure: str, hidden: frozenset[str]
) -> list[str]:
    """A hidden clock is left out, and so is a clock borrowed through a hidden entity or role
    (the names before its last dot). A snapshot kept by a hidden clock is dated by no other."""
    defn = package.measures[measure]
    if defn.pinned_clock is None and hidden_day(package.models[defn.model], hidden) is not None:
        return []
    return [
        clock
        for clock, passed in reach.clocks[measure]
        if clock not in hidden and not passed & hidden
    ]


def summarize_reachability(package: LoadedPackage, catalog: Catalog) -> Reachability:
    measures = [entry for entry in catalog.entries if isinstance(entry, MeasureEntry)]
    dimensions = {
        entry.name
        for entry in catalog.entries
        if entry.kind in ("dimension", "attribute") or (entry.kind == "role" and "." in entry.name)
    }
    reached = {package.measures[m.name].model for m in measures}
    for model, name in {
        (package.measures[m.name].model, name) for m in measures for name in m.dimensions
    }:
        reading = resolve_reference(package, model, _spelled(name), place="by")
        if isinstance(reading, Reading):
            reached.add(reading.supplier)
            if reading.way:
                reached.update(hop.model for hop in reading.way.hops)
    holders: dict[str, set[str]] = {}
    for definition in package.models.values():
        for key in definition.keys:
            holders.setdefault(key.entity, set()).add(definition.name)
    connected = {model for group in holders.values() if len(group) > 1 for model in group}
    return Reachability(
        measures=len(measures),
        dimensions=len(dimensions),
        reachable_pairs=sum(len(m.dimensions) for m in measures),
        possible_pairs=len(measures) * len(dimensions),
        isolated_models=sorted(package.models.keys() - connected),
        unreachable_models=sorted(package.models.keys() - reached),
        entityless_models=sorted(m.name for m in package.models.values() if not m.keys),
        models_without_measures=sorted(m.name for m in package.models.values() if not m.measures),
    )
