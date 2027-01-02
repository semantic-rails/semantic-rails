"""Cross-file rules for routes, borrowed clocks, and the route census."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from semantic_rails._loader.formulas import _bare_entities
from semantic_rails._loader.models import _stored
from semantic_rails._loader.state import _LoadState, _Metric
from semantic_rails._routing.references import _row_entity
from semantic_rails.findings import Finding
from semantic_rails.grammar import GrammarError, NameRef, RouteKey, RouteValue, parse
from semantic_rails.package_model import (
    DerivedColumn,
    KeyLine,
    LoadedPackage,
    ModelDef,
    RouteDef,
    physical_table,
)
from semantic_rails.routing import EntityWay, plain_ways

# How many dimensions a finding names before it counts the rest.
_NAMED = 12


def _columns(names: Iterable[str], derived: Mapping[str, DerivedColumn]) -> set[str]:
    """The names, and the table's own column behind each one that is a rename, in any case."""
    return {column.casefold() for name in names for column in (name, _stored(name, derived))}


def _route_text(model: str, entity: str, way: EntityWay) -> str:
    return route_line(model, entity, (tuple(h.name for h in way.hops[:-1]), None))


def route_line(model: str, entity: str, way: tuple[tuple[str, ...], str | None]) -> str:
    through, role = way
    value = " ".join(
        part
        for part in (
            f"through {'.'.join(through)}" if through else "",
            f"as {role}" if role else "",
        )
        if part
    )
    return f"{model} -> {entity}: {value}"


def route_ways(
    package: LoadedPackage, model: str, entity: str
) -> list[tuple[tuple[str, ...], str | None]]:
    """Every way a routes line may name from a model to an entity, as (through, as_role): the plain
    ways, a way that starts from one of the model's role keys, and a way whose last step lands on
    the entity by a role key. Never an any() reading."""
    defn = package.models.get(model)
    if defn is None:
        return []
    found: dict[tuple[tuple[str, ...], str | None], None] = {}
    held = {k.entity for k in defn.keys if k.role is None}
    for key in defn.keys:
        if key.entity == entity and key.role is not None:
            found.setdefault(((), key.role))
    starts = [(k.role or k.entity, k.entity) for k in defn.keys]
    for name, start in starts:
        stack: list[tuple[str, tuple[str, ...], frozenset[str]]] = [
            (start, (name,), frozenset({start}))
        ]
        while stack:
            at, names, passed = stack.pop()
            if at == entity:
                found.setdefault((names[:-1], None))
                continue
            for owner in package.models.values():
                if owner.name == model:
                    continue  # the model's own role keys are the readings found above
                for key in owner.keys:
                    if (
                        key.role is not None
                        and key.entity == entity
                        and any(
                            k.entity == at and k.kind in ("primary", "unique") and k.role is None
                            for k in owner.keys
                        )
                    ):
                        found.setdefault((names, key.role))
            for link in package.graph.links:
                if link.arrow != "->":
                    continue
                if link.source == at:
                    nxt = link.target
                elif link.target == at and link.cardinality == "one_to_one":
                    nxt = link.source
                else:
                    continue
                if nxt in passed or (nxt in held and nxt != entity):
                    continue
                stack.append((nxt, (*names, nxt), passed | {nxt}))
    return sorted(found, key=lambda way: (way[0], way[1] or ""))


def _plain_unique(key: KeyLine) -> bool:
    """A side table's own key line: a lookup lands on it."""
    return key.kind == "unique" and key.role is None


def _meet(one: KeyLine, other: KeyLine) -> bool:
    """Two lines of one entity that a call can join: one of them is a side table's own line,
    which the other is looked up in."""
    return _plain_unique(one) or _plain_unique(other)


class _RouteChecks(_LoadState):
    # ------------------------------------------------------------ routes
    def check_routes(self, package: LoadedPackage) -> None:
        graph = self.graph
        if graph is None or self.graph_text is None:
            return
        listed = self.entity_names()
        self.refused_routes(package, listed)
        seen: set[tuple[str, str]] = set()
        for raw, value in graph.routes.items():
            line = self.graph_text.lines.line(("routes", raw))
            key = parse(raw, "route_key")
            way = parse(value, "route_value")
            assert isinstance(key, RouteKey) and isinstance(way, RouteValue)
            if key.model not in self.models:
                self.add(
                    "route_left_not_model",
                    "graph.yml",
                    line,
                    f"The route starts from {key.model}, which is not a model; a route is keyed by a model "
                    "and an entity.",
                    "write a model on the left, such as "
                    + "; or ".join(
                        f"{m} -> {key.entity}" for m in self.models_of(key.model, key.entity)
                    ),
                )
                continue
            self.routes_written.add((key.model, key.entity))
            model = package.models.get(key.model)
            if model is None or key.entity not in listed:
                if key.entity not in listed:
                    self.add(
                        "unknown_entity",
                        "graph.yml",
                        line,
                        f"The route names the entity {key.entity}, which graph.yml does not list.",
                        f"name one of the entities graph.yml lists: {', '.join(listed)}",
                    )
                continue
            own = [k for k in model.keys if k.entity == key.entity and k.role is None]
            if own:
                self.add(
                    "route_over_own_key",
                    "graph.yml",
                    line,
                    f"{key.model} holds a plain key of {key.entity}, so it reaches it by its own key and no "
                    "route can change that.",
                    f"give the copied key a role in {model.file}: {' + '.join(own[0].columns)}: "
                    f"{own[0].kind} {key.entity} as <role>, and remove this line",
                )
                continue
            candidates = route_ways(package, key.model, key.entity)
            matches = [c for c in candidates if c == (way.through, way.as_role)]
            if len(matches) != 1:
                if not matches and self.links_dropped:
                    continue  # the way may be over a link whose model's own findings say why
                written = [route_line(key.model, key.entity, c) for c in candidates]
                self.add(
                    "route_not_one_way",
                    "graph.yml",
                    line,
                    f"The route matches {'no' if not matches else 'more than one'} way from {key.model} to "
                    f"{key.entity}.",
                    "write one of: " + "; ".join(written)
                    if written
                    else f"{key.model} has no way to {key.entity}; add a key line or a link that gives one",
                )
                continue
            if (key.model, key.entity) in seen:
                continue
            seen.add((key.model, key.entity))
            self.routes.append(RouteDef(key.model, key.entity, way.through, way.as_role, line))

    def refused_routes(self, package: LoadedPackage, listed: list[str]) -> None:
        """A routes line the grammar refused still says which pair the author meant to settle;
        a route_names_any finding on it names that pair's plain ways."""
        assert self.graph_text is not None
        for raw in self.bad_routes:
            try:
                key = parse(raw, "route_key")
            except GrammarError:
                # a key the grammar refuses, such as users => account, still names its pair when it
                # holds two names, so the census adds no second finding for it
                names = re.findall(r"[A-Za-z_]\w*", raw)
                if len(names) == 2:
                    self.routes_written.add((names[0], names[1]))
                continue
            assert isinstance(key, RouteKey)
            self.routes_written.add((key.model, key.entity))
            if key.model not in package.models or key.entity not in listed:
                continue
            ways = plain_ways(package, key.model, key.entity)
            if not ways:
                continue
            line = self.graph_text.lines.line(("routes", raw))
            fix = "write one plain way: " + "; or ".join(
                _route_text(key.model, key.entity, way) for way in ways
            )
            self.findings = [
                f.model_copy(update={"fix": fix})
                if f.code == "route_names_any" and f.file == "graph.yml" and f.line == line
                else f
                for f in self.findings
            ]

    def models_of(self, written: str, entity: str) -> list[str]:
        """The models a route's left side may mean when it names `written`, which is no model: the
        models that hold it as primary, else unique, else plainly; with none, every model. A model
        that holds a plain key of the route's entity is left out: its route would be
        route_over_own_key."""
        open_models = [
            m for m in self.defs() if not any(k.entity == entity and k.role is None for k in m.keys)
        ]
        for kinds in (("primary",), ("unique",), ("primary", "unique", "foreign")):
            held = sorted(
                m.name
                for m in open_models
                if any(k.entity == written and k.role is None and k.kind in kinds for k in m.keys)
            )
            if held:
                return held
        return sorted(m.name for m in open_models)[:3] or ["<model>"]

    def route_for(self, model: str, entity: str) -> RouteDef | None:
        return next((r for r in self.routes if r.model == model and r.entity == entity), None)

    # ------------------------------------------------------------ borrowed clocks
    def check_clocks(self, package: LoadedPackage) -> None:
        if not self.graph_ok:
            return
        for model in self.models.values():
            m = model.defn
            if m is None:
                continue
            for index, clock in enumerate(m.clocks):
                if clock.borrowed is None:
                    continue
                line = model.text.lines.line(("clocks", index))
                chain = tuple(step.name for step in clock.borrowed.steps[:-1])
                column = clock.borrowed.steps[-1].name
                self.borrowed_clock(package, m, line, chain, column)

    def borrowed_clock(
        self,
        package: LoadedPackage,
        model: ModelDef,
        line: int,
        chain: tuple[str, ...],
        column: str,
    ) -> None:
        written = ".".join((*chain, column))
        entity = chain[-1]
        if entity not in package.graph.entities:
            self.add(
                "borrowed_clock_no_way",
                model.file,
                line,
                f"The clock {written} names {entity}, which graph.yml does not list.",
                f"name an entity graph.yml lists: {', '.join(package.graph.entities)}",
            )
            return
        ways = plain_ways(package, model.name, entity)
        if len(chain) > 1:
            ways = tuple(w for w in ways if tuple(h.name for h in w.hops) == chain)
        if not ways:
            self.add(
                "borrowed_clock_no_way",
                model.file,
                line,
                f"{model.name} reaches {entity} by no plain way, so it cannot borrow the clock {written}.",
                f"add a key line of {chain[0]} to {model.file}, or a link in graph.yml that gives "
                f"{model.name} a plain way to {entity}",
            )
            return
        if len(ways) > 1 and len(chain) == 1 and self.route_for(model.name, entity) is None:
            each = [f"{'.'.join(h.name for h in way.hops)}.{column}" for way in ways]
            self.add(
                "borrowed_clock_several_ways",
                model.file,
                line,
                f"{model.name} reaches {entity} by more than one plain way, so {written} could be any of them.",
                "write the clock with its way: " + ", or ".join(each),
            )
            return
        owner = package.graph.entities[entity].primary_model
        table = package.models.get(owner) if owner else None
        if table is None:
            self.add(
                "borrowed_clock_not_listed",
                model.file,
                line,
                f"{entity} has no primary table, so no table lists the clock {column} for it.",
                f"borrow a clock of a table that holds {entity} as primary",
            )
            return
        own = [c.name for c in table.clocks if c.borrowed is None]
        if column in own:
            return
        borrowed = [
            c.name for c in table.clocks if c.borrowed is not None and c.name.endswith("." + column)
        ]
        if borrowed:
            self.add(
                "borrowed_clock_borrowed",
                model.file,
                line,
                f"{table.name} lists {column} only as a clock it borrows ({borrowed[0]}); a borrowed clock is "
                "never borrowed again.",
                f"write the chain through to the table that owns it: {'.'.join(chain)}.{borrowed[0]}",
            )
            return
        self.add(
            "borrowed_clock_not_listed",
            model.file,
            line,
            f"{table.name}, the table of {entity}, does not list {column} under clocks.",
            f"borrow one of {table.name}'s clocks: "
            + (
                ", ".join(f"{'.'.join(chain)}.{c}" for c in own)
                if own
                else "none; it lists no clock"
            )
            + (f" ({', '.join(own)})" if own else ""),
        )

    # ------------------------------------------------------------ the census
    def census(self, package: LoadedPackage) -> None:
        if not self.graph_ok:
            return
        listed = set(package.graph.entities)
        for name, measure in self.measures.items():
            for entity in _bare_entities(measure.tree, listed):
                ways = plain_ways(package, measure.model, entity)
                if self.chosen(package, measure.model, entity) or len(ways) <= 1:
                    continue
                self.warn(
                    "route_needed",
                    measure.file,
                    measure.line,
                    f"{name} counts {entity}, which {measure.model} reaches by more than one plain way, and "
                    "no routes line says which one the business means; a call that asks for it is refused.",
                    "add one line under routes: in graph.yml: "
                    + "; or ".join(_route_text(measure.model, entity, w) for w in ways),
                )
        faults = {(f.file, f.line) for f in self.findings if f.severity == "error"}
        for metric in self.metrics.values():
            if metric.name in self.reads_cycle or (metric.file, metric.line) in faults:
                continue
            found = len(self.findings)
            for model, entity in self.metric_needs(metric, package):
                self.metric_way(metric, package, model, entity)
            faults.update((f.file, f.line) for f in self.findings[found:])

    # ------------------------------------------------------------ dimensions no entity offers
    def stranded_siblings(self, package: LoadedPackage) -> None:
        """A model with no `primary` or `unique` key whose table another model keys, and that lists
        dimensions the keyed model does not: no other table's rows can be grouped by them. The
        files cannot tell an attribute of the entity from a value that changes by row, so it is
        information, and only for a package that loads."""
        if any(f.severity == "error" for f in self.findings):
            return
        by_table: dict[tuple[str, ...], list[ModelDef]] = {}
        for model in package.models.values():
            place = physical_table(package.warehouse, package.schema, model.table)
            by_table.setdefault(place, []).append(model)
        for models in by_table.values():
            keyed = {m.name: entity for m in models if (entity := _row_entity(m)) is not None}
            if not keyed:
                continue
            for model in models:
                if all(key.kind == "foreign" for key in model.keys):
                    self.stranded_sibling(package, model, keyed)

    def stranded_sibling(
        self, package: LoadedPackage, model: ModelDef, keyed: Mapping[str, str]
    ) -> None:
        """`stranded_sibling_dimensions` for one model; `keyed` holds the models that key its
        table, each with its entity."""
        offered = _columns(model.unique, model.derived)  # they tell the rows apart
        for defn in (model, *(package.models[name] for name in keyed)):
            offered |= _columns((c for key in defn.keys for c in key.columns), defn.derived)
            if defn is not model:
                offered |= _columns(defn.dimensions, defn.derived)
        left = [d for d in model.dimensions if not _columns([d], model.derived) & offered]
        if not left:
            return
        # An attribute of that name on another table that these rows reach by a key or a link.
        own = {key.entity for key in model.keys}
        for entity, held in package.graph.entities.items():
            if any(d in held.attributes for d in left) and (
                entity in own
                or any(plain_ways(package, name, entity) for name in (model.name, *keyed))
            ):
                left = [d for d in left if d not in held.attributes]
        if not left:
            return
        lines = self.models[model.name].text.lines
        named = ", ".join(left[:_NAMED]) + (
            f" and {len(left) - _NAMED} more" if len(left) > _NAMED else ""
        )
        targets = " or ".join(
            f"per {entity} to {package.models[name].file}" for name, entity in keyed.items()
        )
        holders = " and ".join(f"{package.models[name].file} ({e})" for name, e in keyed.items())
        distinct = any(package.models[name].distinct for name in keyed)
        self.findings.append(
            Finding(
                code="stranded_sibling_dimensions",
                severity="info",
                file=model.file,
                line=lines.line(("dimensions", model.dimensions.index(left[0]))),
                problem=f"{model.name} lists {named}, and has no primary or unique key, so rows of "
                f"other tables cannot be grouped by them. The same table has such a key in {holders}.",
                fix=f"move each dimension with one value {targets}"
                + (", and list its column under distinct: there" if distinct else "")
                + f"; keep in {model.file} the measures, and each dimension that changes by row",
            )
        )

    def chosen(self, package: LoadedPackage, model: str, entity: str) -> bool:
        defn = package.models.get(model)
        if defn is None:
            return True
        if any(k.entity == entity and k.role is None for k in defn.keys):
            return True
        return (model, entity) in self.routes_written

    def metric_needs(self, metric: _Metric, package: LoadedPackage) -> list[tuple[str, str]]:
        """Each (model, entity) the metric's reading must reach by one way."""
        assert self.reads is not None
        reads = self.reads
        listed = set(package.graph.entities)
        needs: dict[tuple[str, str], None] = {}
        whole = reads.measures_of(metric.line_tree.formula)
        for name in whole:
            for entity in _bare_entities(self.measures[name].tree, listed):
                needs.setdefault((self.measures[name].model, entity))
        for name, entity in reads.scoped(metric.line_tree.formula, listed):
            needs.setdefault((self.measures[name].model, entity))
        for entry in metric.for_:
            if entry.entity not in listed:
                continue
            for name in whole:
                needs.setdefault((self.measures[name].model, entry.entity))
            if entry.measure in self.reads_cycle:
                continue  # metric_cycle says why
            for name in (
                [entry.measure]
                if entry.measure in self.measures
                else reads.measures_of(NameRef(entry.measure))
            ):
                needs.setdefault((self.measures[name].model, entry.entity))
        return list(needs)

    def metric_way(self, metric: _Metric, package: LoadedPackage, model: str, entity: str) -> None:
        if self.chosen(package, model, entity):
            return
        ways = plain_ways(package, model, entity)
        if len(ways) == 1:
            return
        if ways:
            self.add(
                "route_needed",
                metric.file,
                metric.line,
                f"{metric.name} reads {model} by {entity}, which {model} reaches by more than one plain way, "
                "and no routes line says which one the business means.",
                "add one line under routes: in graph.yml: "
                + "; or ".join(_route_text(model, entity, w) for w in ways),
            )
            return
        readings = [c for c in route_ways(package, model, entity) if c[1] is not None]
        self.add(
            "no_way",
            metric.file,
            metric.line,
            f"{metric.name} reads {model} by {entity}, which {model} reaches by no way.",
            "add one line under routes: in graph.yml: "
            + "; or ".join(route_line(model, entity, c) for c in readings)
            if readings
            else f"add a key line of {entity} to {model}, or a link in graph.yml that gives {model} a way "
            f"to {entity}",
        )
