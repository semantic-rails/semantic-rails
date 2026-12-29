"""Builds the engine package from a manifest read by `reading.py`.

The rule everywhere: write a definition only when it means the same thing, or when the assumption
under which it does can be stated; otherwise leave it out and say why.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .reading import (
    ASSUMED,
    EXACT,
    UNSUPPORTED,
    Aggregation,
    Dimension,
    Filter,
    Input,
    Manifest,
    Metric,
    Ref,
    SemanticModel,
    parse_filter,
)
from .sqlexpr import (
    GRAINS,
    RESERVED,
    Cond,
    Conditions,
    N,
    Node,
    RowValues,
    Untranslatable,
    atom,
    column_text,
    columns,
    cond_text,
    describe,
    join,
    never_zero,
    number_text,
    outcomes,
    parse_sql,
    quote_text,
    to_sql,
    walk,
)

RANK = {g: i for i, g in enumerate(GRAINS)}
_MONTHS = {"month": 1, "quarter": 3, "year": 12}
SUMMING = ("sum", "count", "sum_boolean")
MOST_ROLLING = 1000  # the engine refuses a longer rolling window; a test compares the two


MOVING_VERSIONS = (
    "MetricFlow reads the version of the day shown, the engine the version of each row's own day"
)


def whole_periods(unit: str, count: int, grain: str) -> int | None:
    """How many whole periods of `grain` a window of `count` units spans; the engine's own rule."""
    if unit == grain:
        return count
    if grain == "day" and unit == "week":
        return 7 * count
    if grain in _MONTHS and unit in _MONTHS and _MONTHS[unit] % _MONTHS[grain] == 0:
        return count * _MONTHS[unit] // _MONTHS[grain]
    return None


@dataclass
class EngineModel:
    name: str
    source: SemanticModel
    table: str
    keys: dict[str, str] = field(default_factory=dict)  # column -> "<kind> <entity>"
    key_of: dict[str, str] = field(default_factory=dict)  # MetricFlow entity -> column
    kind_of: dict[str, str] = field(default_factory=dict)
    derived: dict[str, str] = field(default_factory=dict)
    clocks: set[str] = field(default_factory=set)
    dimensions: set[str] = field(default_factory=set)
    measures: dict[str, dict[str, Any]] = field(default_factory=dict)
    snapshot: dict[str, str] | None = None
    valid: list[str] | None = None
    description: str | None = None
    helpers: dict[str, str] = field(default_factory=dict)  # text -> name


@dataclass(frozen=True)
class Target:
    """Where a reference lands: the entities on the way, the owner, and the name it has there."""

    path: tuple[str, ...]  # MetricFlow entity names, () for the metric's own table
    owner: EngineModel
    name: str  # the engine's name of the attribute or of the entity
    column: str  # what a line in the owner's own file writes
    sql: Node  # the raw SQL, over the owner's columns
    dimension: Dimension | None
    grain: str | None
    local_entity: str | None = None  # the entity through which its own table may also be reached


@dataclass
class Result:
    """A converted metric, and what a call needs to know about it."""

    name: str
    status: str = EXACT
    notes: list[tuple[str, str]] = field(default_factory=list)
    leaves: list[tuple[Aggregation, EngineModel]] = field(default_factory=list)
    time: list[tuple[Any, ...]] = field(default_factory=list)
    spine: bool = False
    additive: bool = False
    zero_where_empty: bool = False
    lists_zero: bool = False  # some part of it reads 0 where it has no row
    phantom_zero: bool = False  # and MetricFlow a blank: a distinct count
    computed: bool = False  # a formula over parts, not one part as it is
    versioned: bool = False  # a filter reads an attribute that changes over time
    formula: str = ""
    behaviour: list[str] = field(default_factory=list)
    # balances read on a closing day, each with the filters its metric puts on the rows
    balances: list[tuple[Aggregation, EngineModel, tuple[Node, ...]]] = field(default_factory=list)

    def note(self, status: str, text: str) -> None:
        if (status, text) not in self.notes:
            self.notes.append((status, text))
        if status == ASSUMED and self.status == EXACT:
            self.status = ASSUMED

    def absorb(self, other: Result) -> None:
        for status, text in other.notes:
            self.note(status, text)
        for leaf in other.leaves:
            if leaf not in self.leaves:
                self.leaves.append(leaf)
        self.balances += [b for b in other.balances if b not in self.balances]
        for item in other.time:
            if item not in self.time:
                self.time.append(item)
        self.spine = self.spine or other.spine
        self.versioned = self.versioned or other.versioned
        self.lists_zero = self.lists_zero or other.lists_zero
        self.phantom_zero = self.phantom_zero or other.phantom_zero
        self.computed = self.computed or other.computed


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class Evidence:
    """What the dbt manifest's tests say about columns: not_null, unique, relationships."""

    def __init__(self, dbt: dict[str, Any] | None) -> None:
        self.tests: dict[tuple[str, str, str], set[str]] = {}
        self.parents: dict[
            tuple[str, str, str], set[tuple[str, str]]
        ] = {}  # what a relationships test points at
        nodes = (dbt or {}).get("nodes") or {}
        for node in nodes.values():
            meta = node.get("test_metadata") or {}
            column = node.get("column_name") or (meta.get("kwargs") or {}).get("column_name")
            owner = nodes.get(node.get("attached_node") or "")
            if node.get("resource_type") != "test" or not column or owner is None:
                continue
            if (node.get("config") or {}).get("where"):
                continue
            key = (
                owner["schema"].lower(),
                (owner.get("alias") or owner["name"]).lower(),
                column.lower(),
            )
            self.tests.setdefault(key, set()).add(meta.get("name") or "")
            if meta.get("name") == "relationships":
                for name in (node.get("depends_on") or {}).get("nodes") or []:
                    parent = nodes.get(name)
                    if parent and name != node.get("attached_node"):
                        self.parents.setdefault(key, set()).add(
                            (
                                parent["schema"].lower(),
                                (parent.get("alias") or parent["name"]).lower(),
                            )
                        )

    def has(self, model: SemanticModel, column: str, *names: str) -> bool:
        return set(names) <= self.tests.get(
            (model.schema.lower(), model.alias.lower(), column.lower()), set()
        )

    def always_found(self, model: SemanticModel, column: str, owner: EngineModel) -> bool:
        """Every row's key is set and is a key of `owner`'s own table. For a table of versions no test
        says that a version is valid on the row's day."""
        parents = self.parents.get(
            (model.schema.lower(), model.alias.lower(), column.lower()), set()
        )
        there = (owner.source.schema.lower(), owner.source.alias.lower())
        return owner.valid is None and self.has(model, column, "not_null") and there in parents


class Builder:
    def __init__(
        self, manifest: Manifest, dbt: dict[str, Any] | None = None, warehouse: str = "duckdb"
    ) -> None:
        self.manifest = manifest
        self.ledger = manifest.ledger
        self.warehouse = warehouse
        self.evidence = Evidence(dbt)
        self.renames: list[dict[str, str]] = []
        self.failed: dict[str, str] = {}  # metric -> why it is left out
        self.results: dict[str, Result] = {}
        self.metric_lines: dict[str, dict[str, Any]] = {}
        self.links: dict[str, str] = {}
        self.engine: dict[str, EngineModel] = {}
        self.clones: dict[tuple[str, Any], EngineModel] = {}
        self.dim_sql: dict[tuple[str, str], Node | Untranslatable] = {}
        self.dim_names: dict[tuple[str, str], str] = {}
        self.bases: dict[tuple[str, int | None], str] = {}
        self._busy: list[str] = []
        self.schema = self._common_schema()
        self.metrics = dict(manifest.metrics)
        self._created_metrics()
        self._names()
        self._partitions()
        for model in manifest.models.values():
            self._model(model)
        self._graph()
        self._unfiltered = self._plain_metrics()
        for name in sorted(self.metrics):
            self.convert(name)
        self._idle_measures()

    # ------------------------------------------------------------------------ names
    def _common_schema(self) -> str:
        counts = Counter(m.schema for m in self.manifest.models.values())
        return sorted(counts, key=lambda s: (-counts[s], s))[0] if counts else "main"

    def _created_metrics(self) -> None:
        """`create_metric: true` gives a measure a metric of its own name, unless one exists."""
        for model in self.manifest.models.values():
            for measure in model.measures:
                if measure.name not in model.created:
                    continue
                path = f"{measure.path}/create_metric"
                if measure.name in self.metrics:
                    self.ledger.set(
                        path, EXACT, "a metric of this name is defined, so MetricFlow adds none"
                    )
                    continue
                label, description = model.texts[measure.name]
                self.metrics[measure.name] = Metric(
                    measure.name,
                    "simple",
                    label,
                    description,
                    None,
                    [],
                    path,
                    measure=Input(measure.name, None, [], None, False, None, None, path),
                )

    def _rename(
        self, kind: str, name: str, suffix: str, taken: Iterable[str], why: str, where: str = ""
    ) -> str:
        taken = set(taken)
        new = f"{name}_{suffix}"
        count = 2
        while new in taken or new in RESERVED:
            new, count = f"{name}_{suffix}_{count}", count + 1
        self.renames.append({"kind": kind, "where": where, "from": name, "to": new, "why": why})
        return new

    def _names(self) -> None:
        models = self.manifest.models.values()
        self.metric_names: dict[str, str] = {}
        every = set(self.metrics)
        for name in sorted(self.metrics):
            if name in RESERVED:
                self.metric_names[name] = self._rename(
                    "metric", name, "metric", every, "a word of the engine's grammar"
                )
            else:
                self.metric_names[name] = name
        public = set(self.metric_names.values())
        entities = sorted({e.name for m in models for e in m.entities})
        self.entity_names: dict[str, str] = {}
        for name in entities:
            why = (
                "a word of the engine's grammar"
                if name in RESERVED
                else "a metric has this name"
                if name in public
                else ""
            )
            self.entity_names[name] = (
                self._rename("entity", name, "entity", public | set(entities), why) if why else name
            )
        taken = public | set(self.entity_names.values())
        for model in models:
            raw = self._raw_columns(model)
            own = {d.name for d in model.dimensions}
            for dim in model.dimensions:
                node = self._dimension_sql(model, dim)
                plain = isinstance(node, Node) and node.kind == "col" and node[0] == dim.name
                why = ""
                if dim.name in RESERVED:
                    why = "a word of the engine's grammar"
                elif dim.name in taken:
                    why = "a metric or an entity has this name, and the engine gives each name one meaning"
                elif not plain and dim.name in raw:
                    why = "its SQL differs from the column of the same name, which other lines of the model read"
                name = (
                    self._rename("dimension", dim.name, "dim", taken | own | raw, why, model.name)
                    if why
                    else dim.name
                )
                self.dim_names[model.name, dim.name] = name
        self._one_attribute_each()

    def _one_attribute_each(self) -> None:
        """An attribute has one name per entity: where two tables of an entity both list a dimension of
        the same name, the later table's gets its model's name behind it."""
        for entity in sorted(self.entity_names):
            holders = [
                m
                for m in self.manifest.models.values()
                if (e := m.entity(entity)) and e.type != "foreign"
            ]
            holders.sort(
                key=lambda m: (
                    self._validity(m) is not None,
                    m.entity(entity).type != "primary",  # type: ignore[union-attr]
                    m.name,
                )
            )
            seen: set[str] = set()
            for model in holders:
                for dim in model.dimensions:
                    name = self.dim_names[model.name, dim.name]
                    if name in seen:
                        name = self._rename(
                            "dimension",
                            name,
                            model.name,
                            seen,
                            f"another table of the entity {entity} lists the same name",
                            model.name,
                        )
                        self.dim_names[model.name, dim.name] = name
                    seen.add(name)

    def _raw_columns(self, model: SemanticModel) -> set[str]:
        """Every column the model's SQL reads."""
        texts = [e.expr or e.name for e in model.entities] + [
            d.expr or d.name for d in model.dimensions
        ]
        texts += [a.expr for a in self._aggregations(model)]
        found: set[str] = set()
        for text in texts:
            try:
                found |= set(columns(parse_sql(text)))
            except Untranslatable:
                found |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
        return found

    def _aggregations(self, model: SemanticModel) -> list[Aggregation]:
        own = [
            m.aggregation
            for m in self.manifest.metrics.values()
            if m.aggregation and m.aggregation.model == model.name
        ]
        return model.measures + own

    def _dimension_sql(self, model: SemanticModel, dim: Dimension) -> Node | Untranslatable:
        key = (model.name, dim.name)
        if key not in self.dim_sql:
            try:
                self.dim_sql[key] = parse_sql(dim.expr) if dim.expr else N("col", dim.name)
            except Untranslatable as error:
                self.dim_sql[key] = error
        return self.dim_sql[key]

    # ------------------------------------------------------------------------ models
    def _partitions(self) -> None:
        """MetricFlow also joins on partition columns two models share; the engine joins on keys only."""
        holders: dict[str, list[SemanticModel]] = {}
        for model in self.manifest.models.values():
            for dim in model.dimensions:
                if dim.partition:
                    holders.setdefault(dim.name, []).append(model)
        self.partitioned = {
            m.name for shared in holders.values() if len(shared) > 1 for m in shared
        }
        for name, shared in holders.items():
            for model in shared:
                path = f"{model.dimension(name).path}/is_partition"  # type: ignore[union-attr]
                if len(shared) > 1:
                    self.ledger.set(
                        path,
                        UNSUPPORTED,
                        "MetricFlow adds this column to every join between these models; the engine joins on keys only, "
                        "so no other table looks this model up",
                        action="make the partition part of the key",
                    )
                else:
                    self.ledger.set(
                        path,
                        EXACT,
                        "only a join between two partitioned models uses it, and no other model has it",
                    )

    def _validity(self, model: SemanticModel) -> tuple[Dimension | None, Dimension | None] | None:
        start = next((d for d in model.dimensions if d.is_start), None)
        end = next((d for d in model.dimensions if d.is_end), None)
        return (start, end) if start or end else None

    def _table(self, model: SemanticModel) -> str:
        databases = {m.database for m in self.manifest.models.values()}
        if "." in model.alias or "." in model.schema:
            raise Untranslatable("a table or schema name with a dot in it")
        if len(databases) > 1 and model.database:
            return f"{model.database}.{model.schema}.{model.alias}"
        return model.alias if model.schema == self.schema else f"{model.schema}.{model.alias}"

    def _model(self, model: SemanticModel) -> None:
        engine = EngineModel(
            model.name, model, self._table(model), description=self._text(model.description)
        )
        self.engine[model.name] = engine
        self.ledger.set(model.path, EXACT, target=f"models/{model.name}.yml")
        self._description_note(f"{model.path}/description", model.description)
        validity = self._validity(model)
        dated = False
        if validity:
            dated = self._valid(model, engine, validity)
        self._keys(model, engine, validity is not None, dated)
        self._dimensions(model, engine)
        if model.primary_entity:
            path = f"{model.path}/primary_entity"
            if model.entity(model.primary_entity):
                self.ledger.set(path, EXACT)
            else:
                self.ledger.set(
                    path,
                    ASSUMED,
                    f"{model.primary_entity} has no column, so it is no entity of the package: the model's dimensions "
                    "are asked for by their own names",
                )
        if model.clock and f"{model.path}/defaults.agg_time_dimension" in self.ledger.entries:
            self.ledger.set(
                f"{model.path}/defaults.agg_time_dimension",
                EXACT,
                "written as `by <clock>` on each measure",
            )

    def _valid(self, model: SemanticModel, engine: EngineModel, validity: tuple[Any, Any]) -> bool:
        reason = ""
        names = []
        for dim in validity:
            node = self._dimension_sql(model, dim) if dim else None
            if not isinstance(node, Node) or node.kind != "col":
                reason = "the start and the end of a version must each be a plain column"
            else:
                names.append(node[0])
        for dim in validity:
            if dim is None:
                continue
            path = f"{dim.path}/validity_params"
            if reason:
                self.ledger.set(
                    path,
                    UNSUPPORTED,
                    reason + "; no other table looks this model up",
                    action="add the two columns to the dbt model",
                )
            else:
                self.ledger.set(
                    path,
                    ASSUMED,
                    "both read the version with start <= the row's time < end, and a blank end as still valid; the engine also "
                    "reads a blank start as valid since the beginning, where MetricFlow finds no version. The time compared is "
                    "the metric's own clock, which MetricFlow first cuts to its grain",
                    target=f"valid: [{', '.join(names)}]",
                )
        if reason:
            return False
        engine.valid = names
        return True

    def _keys(self, model: SemanticModel, engine: EngineModel, versions: bool, dated: bool) -> None:
        raw = self._raw_columns(model)
        primary_of = self._primary_models()
        for entity in model.entities:
            name = self.entity_names[entity.name]
            kind = {
                "primary": "primary",
                "unique": "unique",
                "foreign": "foreign",
                "natural": "unique",
            }[entity.type]
            notes: list[tuple[str, str]] = []
            try:
                if kind != "foreign" and model.name in self.partitioned:
                    raise Untranslatable(
                        "the model shares a partition column with another, and the engine joins on keys only"
                    )
                if kind != "foreign" and versions and (not dated or entity.type != "natural"):
                    raise Untranslatable(
                        "a table of versions is looked up by its natural entity only, at one moment"
                    )
                if entity.type == "natural" and not versions:
                    raise Untranslatable(
                        "a natural entity needs the start and the end of each version"
                    )
                node = parse_sql(entity.expr) if entity.expr else N("col", entity.name)
                values = RowValues(self._raw_conditions("a key's SQL"))
                text = values.text(node)
                notes += [(ASSUMED, note) for note in values.notes]
                plain = node.kind == "col" and column_text(node[0]) == node[0]
                if plain and node[0] not in engine.keys and node[0] not in engine.derived:
                    column = node[0]
                else:
                    column, count = f"{entity.name}_key", 2
                    while column in raw or column in engine.derived or column in engine.keys:
                        column, count = f"{entity.name}_key_{count}", count + 1
                    engine.derived[column] = text
                if kind == "primary" and primary_of.get(entity.name) != model.name:
                    kind = "unique"
                    notes.append(
                        (
                            EXACT,
                            f"{primary_of[entity.name]} is the entity's primary table in the package; this one is a side table",
                        )
                    )
                engine.keys[column] = f"{kind} {name}"
                engine.key_of[entity.name] = column
                engine.kind_of[entity.name] = kind
                self.ledger.set(
                    entity.path, EXACT, target=f"{engine.name}: {column}: {kind} {name}"
                )
                for status, note in notes:
                    self.ledger.set(entity.path, status, note)
            except Untranslatable as error:
                self.ledger.set(
                    entity.path,
                    UNSUPPORTED,
                    f"{error}. The key is left out: nothing joins through it",
                    action="add the key as a column of the dbt model",
                )

    def _primary_models(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for model in self.manifest.models.values():
            if self._validity(model) or model.name in self.partitioned:
                continue
            for entity in model.entities:
                if entity.type == "primary":
                    found.setdefault(entity.name, model.name)
        return found

    def _raw_conditions(self, what: str) -> Conditions:
        def name(node: Node) -> str:
            if node.kind == "col":
                return column_text(node[0])
            raise Untranslatable(
                f"{what} compares {describe(node)}, and the engine's grammar compares columns only"
            )

        return Conditions(name)

    def _dimensions(self, model: SemanticModel, engine: EngineModel) -> None:
        for dim in model.dimensions:
            name = self.dim_names[model.name, dim.name]
            try:
                self._dimension(model, engine, dim, name)
            except Untranslatable as error:
                self.ledger.set(
                    dim.path,
                    UNSUPPORTED,
                    f"its SQL has no exact form in the engine's grammar: {error}",
                    action="add the expression as a column of the dbt model and name the column here",
                )

    def _dimension(
        self, model: SemanticModel, engine: EngineModel, dim: Dimension, name: str
    ) -> None:
        node = self._dimension_sql(model, dim)
        if isinstance(node, Untranslatable):
            raise node
        values = RowValues(self._raw_conditions("the dimension's SQL"))
        text = values.text(node)
        if dim.type == "time":
            grain = dim.grain or "day"
            grains = [g for g in GRAINS if grain not in RANK or RANK[g] >= RANK[grain]]
            for g in grains:
                engine.derived[f"{name}__{g}"] = (
                    f"date_trunc('{g}', {self._moment(model, dim, text)})"
                )
                engine.dimensions.add(f"{name}__{g}")
            self.ledger.set(
                dim.path,
                EXACT,
                target=f"{engine.name}: {name}__{grains[0]} … {name}__{grains[-1]}"
                if len(grains) > 1
                else f"{engine.name}: {name}__{grains[0]}",
            )
            if grain not in RANK:
                self.ledger.set(
                    dim.path,
                    ASSUMED,
                    f"its grain is {grain}; the engine's finest grain is a day, so ask by day or coarser",
                )
        else:
            if text != name:
                engine.derived[name] = text
            engine.dimensions.add(name)
            self.ledger.set(dim.path, EXACT, target=f"{engine.name}: {name}")
        for note in values.notes:
            self.ledger.set(dim.path, ASSUMED, note)

    def _moment(self, model: SemanticModel, dim: Dimension, text: str) -> str:
        """A time dimension's column without the cut to a day that the grain makes anyway."""
        column = self._clock_column(model, dim)
        return column_text(column) if column else text

    def _clock_column(self, model: SemanticModel, dim: Dimension) -> str | None:
        """The plain column behind a time dimension: MetricFlow cuts a time dimension to its grain, so
        `cast(x as date)` or `date_trunc(<its grain or finer>, x)` reads the same as x."""
        node = self._dimension_sql(model, dim)
        if isinstance(node, Untranslatable):
            return None
        grain = dim.grain or "day"
        while node.kind != "col":
            if node.kind == "cast" and node[1] == "date" and grain in RANK:
                node = node[0]
            elif (
                node.kind == "call"
                and node[0] == "date_trunc"
                and len(node[1]) == 2
                and node[1][0].kind == "str"
                and (
                    grain in RANK
                    and node[1][0][0].lower() in RANK
                    and self._rolls_up(node[1][0][0].lower(), grain)
                )
            ):
                node = node[1][1]
            else:
                return None
        return node[0]

    @staticmethod
    def _rolls_up(fine: str, coarse: str) -> bool:
        return (
            fine == coarse
            or fine == "day"
            or fine != "week"
            and coarse != "week"
            and RANK[fine] <= RANK[coarse]
        )

    def _clock(self, host: EngineModel, name: str | None) -> str:
        """Lists a time dimension as a clock of the model, and gives the clock's name."""
        model = host.source
        dim = model.dimension(name) if name else None
        if dim is None:
            raise Untranslatable("no time dimension dates it (agg_time_dimension)")
        column = self._clock_column(model, dim)
        if column is None:
            raise Untranslatable(
                f"its time dimension {dim.name} is an expression, and an engine clock is a column"
            )
        clock = self.dim_names[model.name, dim.name]
        if column != clock:
            host.derived[clock] = column_text(column)
        host.clocks.add(clock)
        return clock

    # ------------------------------------------------------------------------ the graph
    def _graph(self) -> None:
        taken: dict[frozenset[str], str] = {}
        for engine in self.engine.values():
            sources = sorted(e for e, k in engine.kind_of.items() if k in ("primary", "unique"))
            for source in sources:
                for target in sorted(engine.kind_of):
                    kind = engine.kind_of[target]
                    if (
                        target == source
                        or (kind == "unique" and engine.kind_of[source] != "primary")
                        or kind == "primary"
                    ):
                        continue
                    pair = (
                        frozenset((source, target))
                        if kind == "unique"
                        else frozenset((source, "->" + target))
                    )
                    if pair in taken:
                        path = engine.source.entity(target).path  # type: ignore[union-attr]
                        self.ledger.set(
                            path,
                            EXACT,
                            f"{source} -> {target} is read from {taken[pair]}, one table for each link",
                        )
                        continue
                    taken[pair] = engine.name
                    self.links[f"{self.entity_names[source]} ->? {self.entity_names[target]}"] = (
                        engine.name
                    )
        self.link_model = {tuple(k.split(" ->? ")): v for k, v in self.links.items()}

    # ------------------------------------------------------------------------ resolving references
    def _linkable(self, model: SemanticModel, entity: str) -> bool:
        found = model.entity(entity)
        return found is not None and found.type != "foreign"

    def resolve(self, ref: Ref, host: EngineModel, clock: str | None) -> Target:
        model = host.source
        links = list(ref.links)
        name, grain = ref.name, ref.grain
        if ref.grain and ref.grain in self.manifest.custom_grains:
            raise Untranslatable(f"the custom granularity {ref.grain}")
        if name == "metric_time" and not links and ref.kind == "dimension":
            if clock is None:
                raise Untranslatable("metric_time of a metric with no single time dimension")
            return self._own(host, model.dimension(clock), grain, None)
        while links:  # an entity of the table itself is no step
            if not (links[0] == model.primary_entity or self._linkable(model, links[0])):
                break
            rest = links[1:]
            if rest and model.entity(rest[0]):
                links = rest
                continue
            if not rest:
                dim = model.dimension(name)
                if dim is not None:
                    return self._own(host, dim, grain, links[0])
                if model.entity(name):
                    return self._own_entity(host, name, links[0])
            break
        if not links:
            if model.entity(name) and not grain:
                return self._own_entity(host, name)
            raise Untranslatable(f"{ref.written}, which names no entity on the way to it")
        if len(links) > 2:
            raise Untranslatable(f"{ref.written}: MetricFlow follows at most two links")
        return self._remote(ref, model, links, name, grain)

    def _own(
        self, host: EngineModel, dim: Dimension | None, grain: str | None, entity: str | None
    ) -> Target:
        if dim is None:
            raise Untranslatable("a time dimension the model does not list")
        name, sql, grain = self._attribute(host.source, host, dim, grain)
        return Target((), host, name, name, sql, dim, grain, entity)

    def _own_entity(self, host: EngineModel, name: str, through: str | None = None) -> Target:
        if name not in host.key_of:
            raise Untranslatable(f"the entity {name}, whose key could not be translated")
        column = host.key_of[name]
        entity = host.source.entity(name)
        sql = parse_sql(entity.expr) if entity and entity.expr else N("col", name)
        return Target(
            (),
            host,
            self.entity_names[name],
            column,
            sql,
            None,
            None,
            through if through != name else None,
        )

    def _attribute(
        self, model: SemanticModel, engine: EngineModel, dim: Dimension, grain: str | None
    ) -> tuple[str, Node, str | None]:
        name = self.dim_names[model.name, dim.name]
        sql = self._dimension_sql(model, dim)
        if isinstance(sql, Untranslatable):
            raise Untranslatable(
                f"the dimension {dim.name} of {model.name}, which could not be translated: {sql}"
            )
        if dim.type == "time":
            grain = grain or dim.grain or "day"
            if grain not in RANK:
                raise Untranslatable(f"the grain {grain}: the engine's grains are day to year")
            name = f"{name}__{grain}"
            sql = N("call", "date_trunc", (N("str", grain), sql))
        elif grain:
            raise Untranslatable(f"a grain on {dim.name}, which is not a time dimension")
        if name not in engine.dimensions:
            raise Untranslatable(
                f"the dimension {name} of {model.name}, which could not be translated"
            )
        return name, sql, grain

    def _remote(
        self, ref: Ref, model: SemanticModel, links: list[str], name: str, grain: str | None
    ) -> Target:
        first = links[0]
        if model.entity(first) is None:
            raise Untranslatable(f"{ref.written}: {model.name} has no entity {first}")
        others = [m for m in self.manifest.models.values() if m.name != model.name]

        def holds(m: SemanticModel) -> bool:
            return m.dimension(name) is not None or (
                m.entity(name) is not None and name != links[-1]
            )

        ways: list[tuple[SemanticModel, ...]]
        if len(links) == 1:
            ways = [(m,) for m in others if self._linkable(m, first) and holds(m)]
        else:
            second = links[1]
            ways = [
                (a, b)
                for a in others
                if self._linkable(a, first) and a.entity(second)
                for b in self.manifest.models.values()
                if b.name != a.name and self._linkable(b, second) and holds(b)
            ]
        if not ways:
            raise Untranslatable(f"{ref.written}: no model reaches it from {model.name}")
        if len(ways) > 1:
            each = ", ".join(" then ".join(m.name for m in way) for way in ways)
            raise Untranslatable(
                f"{ref.written} is reached more than one way ({each}); MetricFlow picks one, and the converter does not guess which"
            )
        right = ways[0][-1]
        engine = self.engine[right.name]
        if first not in self.engine[model.name].key_of or engine.kind_of.get(links[-1]) not in (
            "primary",
            "unique",
        ):
            raise Untranslatable(f"{ref.written}: a key on the way could not be translated")
        if len(links) == 2:
            pair = (self.entity_names[first], self.entity_names[links[1]])
            if self.link_model.get(pair) != ways[0][0].name:
                raise Untranslatable(
                    f"{ref.written}: the package reads the link {pair[0]} -> {pair[1]} from another table"
                )
        if engine.valid and self.engine[model.name].kind_of.get(first) in ("primary", "unique"):
            raise Untranslatable(
                f"{ref.written} changes over time, and {model.name} is the table of {first} itself: MetricFlow reads the version valid on each row's own "
                "date, the engine the version of today, or of each period's last day"
            )
        dim = right.dimension(name)
        if dim is None:
            own = self._own_entity(engine, name)
            return Target(tuple(links), engine, own.name, own.column, own.sql, None, None)
        text, sql, grain = self._attribute(right, engine, dim, grain)
        return Target(tuple(links), engine, text, text, sql, dim, grain)

    # ------------------------------------------------------------------------ filters
    def ways(self, target: Target) -> list[str]:
        """Every way a formula or a call may write a target: `region`, and on the table of customers
        itself also `customer.region`, which the engine reads from the row's own key."""
        prefix = [self.entity_names[p] for p in target.path]
        found = [".".join((*prefix, target.name))]
        entity = target.local_entity
        if entity and target.owner.kind_of.get(entity) == "primary":
            found.append(f"{self.entity_names[entity]}.{target.name}")
        return found

    def shared_names(
        self, tree: Node, places: list[tuple[Aggregation, EngineModel]]
    ) -> dict[Ref, str]:
        """One name for each reference that means the same for every table of a metric or request."""
        names: dict[Ref, str] = {}
        for ref in {p[0] for p in walk(tree) if p.kind == "ref" and p[0].kind != "metric"}:
            ways = [self.ways(self.resolve(ref, host, agg.clock)) for agg, host in places]
            common = [way for way in ways[0] if all(way in other for other in ways[1:])]
            if common:
                names[ref] = common[0]
        return names

    def condition(
        self,
        tree: Node,
        host: EngineModel,
        clock: str | None,
        style: str,
        result: Result,
        names: dict[Ref, str] | None = None,
    ) -> Cond:
        """A filter as an engine condition, in one of three styles: `measure` (a measure line, this
        table's columns only), `metric` (a formula) and `call` (a query call, where no helper column
        can be added)."""
        targets: dict[Ref, Target] = {}
        for part in walk(tree):
            if part.kind == "ref":
                if part[0].kind == "metric":
                    raise Untranslatable(
                        "a Metric(...) that is not a comparison with a number, joined by AND"
                    )
                targets[part[0]] = self.resolve(part[0], host, clock)
        self._lookups_that_miss(tree, targets, host, result)
        result.versioned = result.versioned or any(
            t.path and t.owner.valid for t in targets.values()
        )

        def written(ref: Ref) -> str:
            target = targets[ref]
            if style == "measure":
                if target.path:
                    raise Untranslatable("a filter on another table in a measure line")
                return column_text(target.column)
            return (names or {}).get(ref) or self.ways(target)[0]

        def inline(node: Any) -> Any:
            if isinstance(node, Node):
                return (
                    targets[node[0]].sql
                    if node.kind == "ref"
                    else Node(node.kind, tuple(inline(a) for a in node.args))
                )
            return tuple(inline(n) for n in node) if isinstance(node, tuple) else node

        def name(node: Node) -> str:
            if node.kind == "ref":
                return written(node[0])
            inside = {part[0]: targets[part[0]] for part in walk(node) if part.kind == "ref"}
            places = {(t.path, t.owner.name) for t in inside.values()}
            if len(places) != 1:
                raise Untranslatable(
                    f"a comparison of {describe(node)} that reads {'several tables' if places else 'no dimension'}"
                )
            if style == "call":
                raise Untranslatable(
                    f"a comparison of {describe(node)}: a call compares names only"
                )
            target = next(iter(inside.values()))
            values = RowValues(self._raw_conditions("the filter"))
            text = values.text(inline(node))
            for note in values.notes:
                result.note(ASSUMED, note)
            helper = self._helper(target.owner, text, target.name, listed=True)
            return ".".join((*(self.entity_names[p] for p in target.path), helper))

        return Conditions(name).true(tree)

    def _helper(self, engine: EngineModel, text: str, hint: str, listed: bool) -> str:
        """A derived column for an expression the grammar can compute but not compare in place."""
        if text not in engine.helpers:
            count = len(engine.helpers) + 1
            engine.helpers[text] = f"{hint}__sql_{count}"
            engine.derived[engine.helpers[text]] = text
        if listed:
            engine.dimensions.add(engine.helpers[text])
        return engine.helpers[text]

    def _lookups_that_miss(
        self, tree: Node, targets: dict[Ref, Target], host: EngineModel, result: Result
    ) -> None:
        """MetricFlow joins with LEFT JOIN and then filters, so a row with no match can still pass a
        test for NULL or the other side of an OR. The engine leaves such a row out of every filter
        that reads the lookup. Translated only where the row fails in SQL too, or where dbt tests say
        there is no such row."""
        paths = sorted({t.path for t in targets.values() if t.path})
        for path in [*paths, *([None] if len(paths) > 1 else [])]:

            def blank(node: Node, path: Any = path) -> bool:
                own = targets[node[0]].path
                return bool(own) and (path is None or own[: len(path)] == path)

            if "T" not in outcomes(tree, blank):
                continue
            names = [".".join(p) for p in ([path] if path else paths)]
            key = host.key_of.get(path[0]) if path and len(path) == 1 else None
            owners = {t.owner.name: t.owner for t in targets.values() if t.path == path}
            if key and all(
                self.evidence.always_found(host.source, key, o) for o in owners.values()
            ):
                result.note(
                    ASSUMED,
                    f"every row of {host.source.name} has its {names[0]}: dbt's not_null and relationships tests on "
                    f"{key} say so. A row without one would pass this filter in MetricFlow and be left out by the engine",
                )
                continue
            raise Untranslatable(
                f"a row with no matching {' or '.join(names)} can pass this filter in MetricFlow (LEFT JOIN, then WHERE); "
                "the engine leaves out every row whose lookup finds nothing"
            )

    def closing_day_check(
        self,
        agg: Aggregation,
        host: EngineModel,
        trees: Iterable[Node],
        grain: str | None,
        window: tuple[str, str] | None = None,
    ) -> str:
        """A query that returns the periods whose closing (or opening) day has no row that passes the
        filter: there MetricFlow reads an earlier day than the engine. No rows: the two agree."""
        joins: list[str] = []
        aliases: dict[tuple[str, ...], str] = {(): "t"}
        table = f"{quoted(host.source.schema)}.{quoted(host.source.alias)}"

        def alias(path: tuple[str, ...], owner: EngineModel) -> str:
            if path in aliases:
                return aliases[path]
            left = host if len(path) == 1 else self._holder(host, path)
            left_alias = "t" if len(path) == 1 else alias(path[:1], left)
            name = aliases[path] = f"j{len(joins) + 1}"
            on = f"{self._key_sql(left, path[-1], left_alias)} = {self._key_sql(owner, path[-1], name)}"
            if owner.valid:
                start, end = (f"{name}.{quoted(c)}" for c in owner.valid)
                on += f" and {moment} >= {start} and ({moment} < {end} or {end} is null)"
            joins.append(
                f"left join {quoted(owner.source.schema)}.{quoted(owner.source.alias)} {name} on {on}"
            )
            return name

        dim = host.source.dimension(agg.clock) if agg.clock else None
        column = self._clock_column(host.source, dim) if dim else None
        if column is None:
            raise Untranslatable("a balance with no plain date column")
        moment = f"cast(t.{quoted(column)} as date)"

        def put(node: Any) -> Any:
            if isinstance(node, Node):
                if node.kind == "ref":
                    target = self.resolve(node[0], host, agg.clock)
                    table = alias(target.path, target.owner)
                    return N("col", to_sql(target.sql, lambda c: f"{table}.{quoted(c)}"))
                return Node(node.kind, tuple(put(a) for a in node.args))
            return tuple(put(n) for n in node) if isinstance(node, tuple) else node

        keep = " and ".join(to_sql(put(tree), lambda text: text) for tree in trees)
        pick = "min" if agg.semi_additive and agg.semi_additive[1] == "min" else "max"
        period = f"date_trunc('{grain}', d)" if grain else "'all'"
        within = (
            f" where d between {quote_text(window[0])} and {quote_text(window[1])}"
            if window
            else ""
        )
        return (
            f"select {period} as period, {pick}(d) as day_of_the_table, {pick}(d) filter (where keep) as day_that_passes "
            f"from (select {moment} as d, {keep} as keep from {table} t{''.join(' ' + j for j in joins)}){within} "
            f"group by 1 having {pick}(d) <> {pick}(d) filter (where keep) order by 1"
        )

    def _holder(self, host: EngineModel, path: tuple[str, ...]) -> EngineModel:
        """The table in the middle of a path of two links."""
        return self.engine[self.link_model[self.entity_names[path[0]], self.entity_names[path[1]]]]

    def _key_sql(self, engine: EngineModel, entity: str, alias: str) -> str:
        found = engine.source.entity(entity)
        assert found is not None
        return to_sql(
            parse_sql(found.expr) if found.expr else N("col", entity),
            lambda c: f"{alias}.{quoted(c)}",
        )

    def split(
        self, filters: list[Filter]
    ) -> tuple[list[tuple[Node, Filter]], list[tuple[Node, Filter]]]:
        """The filters as (tests on rows, tests on a Metric), each entry of an AND apart."""
        rows: list[tuple[Node, Filter]] = []
        cohorts: list[tuple[Node, Filter]] = []
        for item in filters:
            tree = parse_filter(item.text, self.manifest.custom_grains)
            for part in tree.args if tree.kind == "and" else (tree,):
                has_metric = any(p.kind == "ref" and p[0].kind == "metric" for p in walk(part))
                (cohorts if has_metric else rows).append((part, item))
        return rows, cohorts

    def cohort(self, tree: Node, hosts: list[EngineModel], result: Result) -> str:
        """`Metric('m', group_by=['customer']) > 5` as a `for` entry."""
        ok = tree.kind == "cmp" and {tree[1].kind, tree[2].kind} == {"ref", "num"}
        if not ok:
            raise Untranslatable("a Metric(...) test other than one comparison with a number")
        op, left, right = tree.args
        if left.kind == "num":
            left, right, op = right, left, {"<": ">", ">": "<", "<=": ">=", ">=": "<="}.get(op, op)
        ref: Ref = left[0]
        if len(ref.group_by) != 1 or "__" in ref.group_by[0]:
            raise Untranslatable("a Metric(...) grouped by anything but one entity")
        entity = ref.group_by[0]
        if ref.name not in self.metrics:
            raise Untranslatable(f"Metric({ref.name!r}), which is not defined")
        inner = self.convert(ref.name)
        if inner is None:
            raise Untranslatable(f"the metric {ref.name}, which is left out")
        if inner.time or inner.spine:
            raise Untranslatable(f"the metric {ref.name} over time inside a filter")
        number = number_text(right[0])
        passes_zero = {
            "=": float(number) == 0,
            "!=": float(number) != 0,
            "<": float(number) > 0,
            "<=": float(number) >= 0,
            ">": float(number) < 0,
            ">=": float(number) <= 0,
        }[op]
        if op == "!=":
            raise Untranslatable("a Metric(...) test with <>")
        if passes_zero and inner.zero_where_empty:
            raise Untranslatable(
                f"{ref.name} reads 0 in the engine for a member with no rows, which passes this test; MetricFlow reads NULL and leaves the member out"
            )
        for host in hosts:
            if entity not in host.key_of:
                raise Untranslatable(
                    f"a Metric(...) by {entity}, whose key {host.source.name} does not hold"
                )
        for _, host in inner.leaves:
            if entity not in host.key_of:
                raise Untranslatable(
                    f"a Metric(...) by {entity}, whose key {host.source.name} does not hold"
                )
        result.note(
            ASSUMED,
            f"the test on {ref.name} by {entity} counts all time in both tools, whatever period a call asks for",
        )
        return f"{self.entity_names[entity]} with {inner.name} {op} {number} over all time"

    # ------------------------------------------------------------------------ measures
    def host(self, agg: Aggregation) -> EngineModel:
        """The model file a measure goes to. A table with a `snapshot:` holds closing balances only, so
        semi-additive measures get a second model over the same table when the first has other ones."""
        main = self.engine[agg.model]
        if agg.semi_additive is None:
            return main
        dim, _, groupings = agg.semi_additive
        spec = (dim, groupings)
        if (agg.model, spec) in self.clones:
            return self.clones[agg.model, spec]
        specs = {
            (a.semi_additive[0], a.semi_additive[2]) if a.semi_additive else None
            for a in self._aggregations(main.source)
        }
        if specs == {spec} and main.valid is None:
            engine = main
        else:
            taken = set(self.engine)
            name, count = f"{agg.model}_snapshot", 2
            while name in taken:
                name, count = f"{agg.model}_snapshot_{count}", count + 1
            engine = EngineModel(name, main.source, main.table, description=main.description)
            for column, line in main.keys.items():
                engine.keys[column] = "foreign " + line.split(" ", 1)[1]
            engine.key_of = dict(main.key_of)
            engine.kind_of = {e: "foreign" for e in main.kind_of}
            engine.derived = {
                k: v
                for k, v in main.derived.items()
                if k not in main.clocks and k not in main.helpers.values()
            }
            engine.dimensions = {d for d in main.dimensions if d not in main.helpers.values()}
            self.engine[name] = engine
        self.clones[agg.model, spec] = engine
        return engine

    def _snapshot(self, agg: Aggregation, host: EngineModel) -> str:
        """Checks a semi-additive measure and gives the model its `snapshot:`; returns last or first."""
        assert agg.semi_additive is not None
        dim_name, choice, groupings = agg.semi_additive
        dim = host.source.dimension(dim_name)
        if dim is None or dim_name != agg.clock:
            raise Untranslatable("non_additive_dimension is not the measure's own time dimension")
        if dim.grain != "day":
            raise Untranslatable(
                f"a non-additive time dimension with the grain {dim.grain}; the engine reads a closing day"
            )
        if choice not in ("min", "max"):
            raise Untranslatable(f"window_choice {choice}")
        if len(groupings) > 1:
            raise Untranslatable(
                "window_groupings with more than one entity: an engine snapshot has one member entity"
            )
        clock = self._clock(host, dim_name)
        snapshot = {"every": clock, "gaps": "none"}
        if groupings:
            if groupings[0] not in host.key_of:
                raise Untranslatable(
                    f"window_groupings names {groupings[0]}, whose key could not be translated"
                )
            snapshot = {
                "of": self.entity_names[groupings[0]],
                "every": clock,
                "gaps": "carry_forward",
            }
        host.snapshot = snapshot
        return "last" if choice == "max" else "first"

    def _value(self, host: EngineModel, text: str, result: Result) -> tuple[Node, RowValues]:
        """The SQL of a measure, and a writer that may add helper columns to its model."""

        def name(node: Node) -> str:
            if node.kind == "col":
                return column_text(node[0])
            inner = RowValues(self._raw_conditions("the measure's SQL"))
            helper = self._helper(host, inner.text(node), "value", listed=False)
            for note in inner.notes:
                result.note(ASSUMED, note)
            return helper

        return parse_sql(text), RowValues(Conditions(name))

    def aggregate(
        self, agg: Aggregation, fill: int | None, where: Cond | None, result: Result
    ) -> dict[str, Any]:
        """The measure line for an aggregation, and `empty:`, so that it reads what MetricFlow's does."""
        if fill not in (None, 0):
            raise Untranslatable(
                f"fill_nulls_with: {fill}: the engine fills with 0 or leaves a blank"
            )
        host = self.host(agg)
        result.leaves.append((agg, host))
        kind = agg.agg
        line: dict[str, Any] = {}
        snapshot = self._snapshot(agg, host) if agg.semi_additive else None
        clock = self._clock(host, agg.clock)
        node, values = self._value(host, agg.expr, result)
        if kind == "count_distinct":
            head = f"count_distinct({self._counted(host, node, values, agg)})"
            result.zero_where_empty = result.lists_zero = True
            if fill is None:
                result.phantom_zero = True
                result.note(
                    ASSUMED,
                    "where another metric lists a group or period with no row of this one, the engine reads 0 and MetricFlow a blank",
                )
            if snapshot == "first":
                raise Untranslatable("a distinct count on the opening day")
        elif kind in SUMMING:
            constant = node.kind == "num" and kind != "sum_boolean"
            if kind == "sum":
                text = values.text(node)
            elif kind == "sum_boolean":
                text = f"if({cond_text(values.conditions.true(node))}, 1, 0)"
            elif constant:
                text = "1"
            else:
                text = f"if({cond_text(self._not_null(node, values, host))}, 1, 0)"
            if fill == 0 and kind == "sum" and node.kind != "num":
                text = f"coalesce({text}, 0)"
            if snapshot:
                if node.kind != "col" or text != values.column(node[0]):
                    text = self._helper(host, text, agg.name, listed=False)
                head = f"{snapshot}({text})"
            else:
                head = f"sum({text})"
            line["empty"] = "zero" if fill == 0 else "blank"
            result.zero_where_empty = fill == 0
            result.lists_zero = result.lists_zero or fill == 0
        else:
            if fill is not None:
                raise Untranslatable(
                    f"fill_nulls_with on {kind}: the engine always reads a blank for a statistic of no rows"
                )
            if snapshot:
                raise Untranslatable(
                    f"a semi-additive {kind}: an engine snapshot adds up, or counts distinct values"
                )
            text = values.text(node)
            if kind == "percentile":
                if agg.discrete:
                    raise Untranslatable(
                        "use_discrete_percentile: the engine's percentile interpolates between two values"
                    )
                if agg.percentile is None:
                    raise Untranslatable("a percentile with no percentile set")
                head = f"percentile({text}, {number_text(repr(float(agg.percentile)))})"
            elif kind in ("average", "min", "max", "median"):
                head = f"{'avg' if kind == 'average' else kind}({text})"
            else:
                raise Untranslatable(f"the aggregation {kind}")
            if kind in ("median", "percentile") and not (
                node.kind == "cast" and node[1] in ("double", "float8")
            ):
                result.note(
                    ASSUMED,
                    "over a DECIMAL column DuckDB cuts a percentile to the column's own decimals (32.925 becomes 32.92), so MetricFlow does "
                    "too; the engine does not. Over a column of type DOUBLE they are the same",
                )
            if agg.approximate:
                result.note(
                    ASSUMED,
                    "MetricFlow is told to approximate this percentile; the engine computes the exact one",
                )
        for note in values.notes:
            result.note(ASSUMED, note)
        if snapshot and agg.semi_additive and agg.semi_additive[2]:
            # MetricFlow joins each row to its member's last day, and a blank member joins nothing.
            member = host.key_of[agg.semi_additive[2][0]]
            if not self.evidence.has(host.source, member, "not_null"):
                known = atom(f"{member} is not null")
                where = join("and", [where, known]) if where else known
        result.additive = kind in SUMMING and snapshot is None
        line["is"] = head + (f" where {cond_text(where)}" if where else "") + f" by {clock}"
        if snapshot:
            how = (
                "each member's own last row of the period"
                if host.snapshot and "of" in host.snapshot
                else "the last day with any row"
            )
            how = how.replace("last", snapshot)
            result.behaviour.append(f"semi-additive: read on {how}, in both tools")
        return {"is": line["is"], **({"empty": line["empty"]} if "empty" in line else {})}

    def _not_null(self, node: Node, values: RowValues, host: EngineModel) -> Cond:
        """Where the SQL value is not NULL; a CASE over constants and columns needs no helper column."""
        conditions = values.conditions
        if node.kind == "case" and node[1].kind == "null":
            parts: list[Cond] = []
            before: list[Cond] = []
            for test, value in node[0]:
                own = [conditions.true(test), *before]
                if value.kind != "null":
                    if value.kind not in ("num", "str", "bool"):
                        own.append(self._not_null(value, values, host))
                    parts.append(join("and", own))
                before.append(Cond("not", (conditions.true(test),)))
            if parts:
                return join("or", parts)
        return conditions.false(N("isnull", node))

    def _counted(self, host: EngineModel, node: Node, values: RowValues, agg: Aggregation) -> str:
        """What count_distinct counts: an entity by its key, or a listed dimension."""
        text = values.text(node)
        for entity, column in sorted(host.key_of.items()):
            if text == column or host.derived.get(column) == text:
                if self.entity_names[entity] == column:
                    # The engine (0.4.3) takes the entity's name for the key column's and refuses the package.
                    return self._helper(host, text, agg.name, listed=True)
                return self.entity_names[entity]
        for name in sorted(host.dimensions):
            if text == name or host.derived.get(name) == text:
                return name
        if (
            node.kind == "col"
            and re.fullmatch(r"[a-z][a-z0-9_]*", text)
            and text not in self._taken()
        ):
            host.dimensions.add(text)
            return text
        return self._helper(host, text, agg.name, listed=True)

    def _taken(self) -> set[str]:
        names = (
            set(self.metric_names.values())
            | set(self.entity_names.values())
            | set(self.dim_names.values())
        )
        for engine in self.engine.values():
            names |= (
                set(engine.measures)
                | set(engine.dimensions)
                | set(engine.clocks)
                | set(engine.derived)
            )
        return names | set(self.metric_lines)

    def _internal_name(self, wanted: str) -> str:
        taken = self._taken() | RESERVED
        name, count = wanted, 2
        if name in taken:
            name = f"{wanted}_measure"
        while name in taken:
            name, count = f"{wanted}_measure_{count}", count + 1
        return name

    def _plain_metrics(self) -> dict[tuple[str, int | None], str]:
        """Simple metrics with no filter: what a measure used elsewhere is called."""
        found: dict[tuple[str, int | None], str] = {}
        for name in sorted(self.metrics):
            metric = self.metrics[name]
            if (
                metric.type != "simple"
                or metric.filters
                or (metric.measure and metric.measure.filters)
            ):
                continue
            agg = self._aggregation_of(metric)
            if agg:
                found.setdefault((agg.path, self._fill(metric)), name)
        return found

    def _aggregation_of(self, metric: Metric) -> Aggregation | None:
        if metric.aggregation:
            return metric.aggregation
        return self.manifest.measures.get(metric.measure.name) if metric.measure else None

    @staticmethod
    def _fill(metric: Metric) -> int | None:
        if metric.fill is not None or metric.aggregation or not metric.measure:
            return metric.fill
        return metric.measure.fill

    def base(self, agg: Aggregation, fill: int | None, result: Result) -> str:
        """The name of the measure with no filter: a simple metric that is just it, or an internal one."""
        key = (agg.path, fill)
        plain = self._unfiltered.get(key)
        if plain and plain not in self._busy:
            found = self.convert(plain)
            if found:
                result.absorb(found)
                result.additive, result.zero_where_empty = found.additive, found.zero_where_empty
                return found.name
        probe = Result("")
        line = self.aggregate(agg, fill, None, probe)
        if key not in self.bases:
            name = self._internal_name(agg.name if fill is None else f"{agg.name}_or_zero")
            self.bases[key] = name
            self.host(agg).measures[name] = {**line, "internal": True}
            if agg.path.startswith("semantic_model:"):
                self.ledger.set(agg.path, EXACT, target=f"{self.host(agg).name}: {name} (internal)")
        result.absorb(probe)
        result.additive, result.zero_where_empty = probe.additive, probe.zero_where_empty
        result.behaviour += [b for b in probe.behaviour if b not in result.behaviour]
        return self.bases[key]

    def _idle_measures(self) -> None:
        for model in self.manifest.models.values():
            for measure in model.measures:
                if self.ledger.entries[measure.path].status is not None:
                    self._measure_parts(measure)
                    continue
                probe = Result("")
                try:
                    name = self.base(measure, None, probe)
                    self.ledger.set(
                        measure.path,
                        probe.status,
                        "no converted metric reads it, so it is internal: a call cannot ask for it",
                        target=f"{self.host(measure).name}: {name} (internal)",
                    )
                    for status, note in probe.notes:
                        self.ledger.set(measure.path, status, note)
                except Untranslatable as error:
                    self.ledger.set(
                        measure.path,
                        UNSUPPORTED,
                        str(error),
                        action="add the value as a column of the dbt model",
                    )
                self._measure_parts(measure)

    def _measure_parts(self, measure: Aggregation) -> None:
        entry = self.ledger.entries[measure.path]
        for key in ("label", "description"):
            path = f"{measure.path}/{key}"
            if path in self.ledger.entries and self.ledger.entries[path].status is None:
                used = measure.name in self.metrics and self.metrics[measure.name].path.startswith(
                    measure.path
                )
                if entry.status == UNSUPPORTED:
                    continue
                self.ledger.set(
                    path,
                    EXACT if used else UNSUPPORTED,
                    ""
                    if used
                    else "the package describes the metric; the measure behind it is not listed for callers, so its own text is not carried over",
                )

    # ------------------------------------------------------------------------ metrics
    def convert(self, name: str) -> Result | None:
        """The converted metric, or None when it is left out (the reason is in `failed`)."""
        if name in self.results:
            return self.results[name]
        if name in self.failed:
            return None
        if name in self._busy:
            raise Untranslatable(f"the metric {name} is defined through itself")
        metric = self.metrics[name]
        result = Result(self.metric_names[name])
        self._busy.append(name)
        try:
            getattr(self, f"_{metric.type}", self._other)(metric, result)
            self._documents(metric, result)
            self.results[name] = result
            self.ledger.set(metric.path, result.status, target=result.name)
            for status, note in result.notes:
                self.ledger.set(metric.path, status, note)
            return result
        except Untranslatable as error:
            self.failed[name] = str(error)
            self.metric_lines.pop(result.name, None)
            for engine in self.engine.values():
                engine.measures.pop(result.name, None)
            self.ledger.set(
                metric.path, UNSUPPORTED, str(error), action=self._advice(metric, str(error))
            )
            for part in self.ledger.under(metric.path):
                if part.path != metric.path:  # one may have been set before the reason was found
                    self.ledger.set(part.path, UNSUPPORTED, f"as {metric.path}")
            return None
        finally:
            self._busy.pop()

    def _advice(self, metric: Metric, reason: str) -> str:
        if metric.type == "conversion":
            return (
                "decide which count the business means. The engine's own form counts base events with at least one conversion: "
                "`conversion(<base>, <converted> per <entity>, within <window>)`, over two count() measures"
            )
        if "which is left out" in reason or "could not be translated" in reason:
            return "settle the definition it depends on first"
        if metric.type == "cumulative":
            return "write the window as a dbt model with one row per day, or ask the engine for a window of whole periods"
        return "move the logic to a column of the dbt model, or write the definition by hand and check it against MetricFlow"

    def _other(self, metric: Metric, result: Result) -> None:
        raise Untranslatable(f"the metric type {metric.type}")

    def _text(self, value: str | None, limit: int = 500) -> str | None:
        """One line, as the package format wants it."""
        text = " ".join((value or "").split())
        return (text if len(text) <= limit else text[: limit - 1].rstrip() + "…") or None

    def _description_note(self, path: str, value: str | None, limit: int = 500) -> None:
        if path not in self.ledger.entries:
            return
        if len(" ".join((value or "").split())) > limit:
            self.ledger.set(
                path,
                ASSUMED,
                f"cut to {limit} characters, the engine's limit for a {path.rsplit('/', 1)[-1]}",
            )
        else:
            self.ledger.set(path, EXACT)

    def _documents(self, metric: Metric, result: Result) -> None:
        self._versions_note(result)
        entry = self.metric_lines.get(result.name)
        if entry is None:
            entry = next(
                e.measures[result.name] for e in self.engine.values() if result.name in e.measures
            )
        for key, value, limit in (
            ("label", metric.label, 200),
            ("description", metric.description, 500),
        ):
            text = self._text(value, limit)
            if text:
                entry[key] = text
            path = f"{metric.path}/{key}"
            if path in self.ledger.entries:
                self._description_note(path, value, limit)
        if f"{metric.path}/time_granularity" in self.ledger.entries:
            self.ledger.set(
                f"{metric.path}/time_granularity",
                ASSUMED,
                "the default grain of a query is not part of a package: a call names its grain",
            )
        if f"{metric.path}/is_private" in self.ledger.entries:
            entry["internal"] = True
        result.formula = entry["is"]

    def _versions_note(self, result: Result) -> None:
        """What a caller of the package must know about attributes that change over time."""
        changing = {e: m.name for m in self.engine.values() if m.valid for e in m.key_of}
        for _, host in result.leaves:
            if host.valid:
                continue
            for entity in sorted(set(changing) & set(host.kind_of)):
                if host.kind_of[entity] in ("primary", "unique"):
                    result.note(
                        ASSUMED,
                        f"split or filtered by an attribute of {changing[entity]}, MetricFlow reads the version valid on each row's own date, the engine "
                        f"the version of today, or of each period's last day, because {host.source.name} is the table of {entity} itself. The request converter declines it",
                    )
                elif not any(t[0] != "share" for t in result.time):
                    result.note(
                        ASSUMED,
                        f"split or filtered by an attribute of {changing[entity]}: MetricFlow cuts the row's time to its day before it looks the version up, "
                        "the engine uses the exact time. They differ on the day of a change, if the column holds a time of day",
                    )
                else:
                    result.note(
                        ASSUMED,
                        f"split or filtered by an attribute of {changing[entity]}, {MOVING_VERSIONS}. The request converter declines it",
                    )

    def _apply(
        self,
        filters: list[Filter],
        leaves: list[tuple[Aggregation, EngineModel]],
        style: str,
        result: Result,
    ) -> tuple[Cond | None, list[str]]:
        """Filters over a metric's own tables: one condition, and the `for` entries."""
        rows, cohorts = self.split(filters)
        texts: dict[str, Cond | None] = {}
        names = [self.shared_names(tree, leaves) for tree, _ in rows]
        for agg, host in leaves:
            conds = [
                self.condition(tree, host, agg.clock, style, result, n)
                for (tree, _), n in zip(rows, names, strict=True)
            ]
            cond = join("and", conds) if conds else None
            texts[cond_text(cond) if cond else ""] = cond
        if len(texts) > 1:
            raise Untranslatable(
                "a filter whose names mean different columns in the metric's tables: "
                + " / ".join(sorted(texts))
            )
        hosts = [host for _, host in leaves]
        entries = [self.cohort(tree, hosts, result) for tree, _ in cohorts]
        for item in filters:
            self.ledger.set(item.path, EXACT)
        return next(iter(texts.values()), None), entries

    def _simple(self, metric: Metric, result: Result) -> None:
        agg = self._aggregation_of(metric)
        if agg is None:
            raise Untranslatable(
                f"the measure {metric.measure.name if metric.measure else '?'} is not in the manifest"
            )
        fill = self._fill(metric)
        spine = metric.spine or bool(metric.measure and metric.measure.spine)
        filters = (metric.measure.filters if metric.measure else []) + metric.filters
        host = self.host(agg)
        rows, cohorts = self.split(filters)
        targets = [
            self.resolve(p[0], host, agg.clock)
            for tree, _ in rows
            for p in walk(tree)
            if p.kind == "ref"
        ]
        if agg.semi_additive and filters:
            if agg.semi_additive[2]:
                raise Untranslatable(
                    "a filter on a balance read per member: MetricFlow filters first and reads each member's last row that passes, "
                    "the engine reads the last row and then filters it"
                )
            if cohorts:
                raise Untranslatable("a Metric(...) filter on a balance read on a closing day")
            # declines a balance whose day no query can read, as the check beside a call must
            self.closing_day_check(agg, host, [tree for tree, _ in rows], None)
            result.note(
                ASSUMED,
                "MetricFlow filters first and then finds the closing day; the engine finds the closing day of the whole table. "
                "The two agree in a period whose closing day has a row that passes the filter. Which day closes depends on the periods a call asks for, "
                "so no one query settles it: give your requests to --requests and run the query under `check` beside each call",
            )
        if cohorts or any(t.path for t in targets):
            base = self.base(agg, fill, result)
            cond, entries = self._apply(filters, [(agg, host)], "metric", result)
            line: dict[str, Any] = {"is": f"{base} where {cond_text(cond)}" if cond else base}
            if entries:
                line["for"] = entries
            self.metric_lines[result.name] = line
            if any(t.path for t in targets):
                result.behaviour.append(
                    "filter on a joined dimension: a row whose lookup finds nothing is left out in both tools"
                )
        else:
            cond, _ = self._apply(filters, [(agg, host)], "measure", result)
            host.measures[result.name] = self.aggregate(agg, fill, cond, result)
        if agg.semi_additive:
            result.balances = [(agg, host, tuple(tree for tree, _ in rows))]
            if not agg.semi_additive[2]:
                result.note(
                    ASSUMED,
                    "a filter in a call or a request can move the day MetricFlow reads and never the day the engine reads; the request converter puts "
                    "a query beside such a call that shows whether the two differ",
                )
        if metric.measure:
            measure = self.manifest.measures[metric.measure.name]
            note = f"as the metric {metric.name}" if result.status == ASSUMED else ""
            self.ledger.set(measure.path, result.status, note, target=f"{host.name}: {result.name}")
        if spine:
            result.spine = True
            result.note(
                ASSUMED,
                "join_to_timespine lists every period of the time spine; a call asks for the same with `fill: zero`, which ends at the last "
                "day with data",
            )

    def _factor(self, item: Input, result: Result) -> tuple[str, Result]:
        """One input of a metric as a factor of a formula, with its filter and its offset."""
        if item.name not in self.metrics:
            raise Untranslatable(f"the metric {item.name}, which is not defined")
        inner = self.convert(item.name)
        if inner is None:
            raise Untranslatable(
                f"the metric {item.name}, which is left out: {self.failed[item.name]}"
            )
        result.absorb(inner)
        text = inner.name
        if item.filters:
            text = self._filtered(inner, item.filters, result, item.name)
        if item.offset_to_grain:
            raise Untranslatable(
                f"offset_to_grain: {item.offset_to_grain}: MetricFlow reads the value of the first day of the {item.offset_to_grain}; "
                "the engine has no such reading"
            )
        if item.offset_window:
            count, unit = item.offset_window
            if unit not in GRAINS:
                raise Untranslatable(
                    f"an offset of {count} {unit}: the engine steps by day, week, month, quarter or year"
                )
            if result.versioned:
                raise Untranslatable(
                    f"an offset of a metric filtered by an attribute that changes over time: {MOVING_VERSIONS}"
                )
            if (
                any(t[0] in ("previous", "share") for t in inner.time)
                or len(inner.time) > 1
                or (inner.time and " " in inner.formula.split("(")[0])
            ):
                raise Untranslatable("an offset of a metric that already has an offset")
            text = f"previous({text}, {count} {unit}{'' if count == 1 else 's'})"
            result.time.append(("previous", count, unit))
            result.note(
                ASSUMED,
                f"the value {count} {unit}{'' if count == 1 else 's'} earlier is asked at a grain the offset is a whole number of; the engine refuses "
                "another grain, where MetricFlow shifts day by day. A period after the last one with rows is listed by MetricFlow only",
            )
        for entry in self.ledger.under(item.path):
            if entry.status is None:
                self.ledger.set(entry.path, EXACT)
        return text, inner

    def _filtered(self, inner: Result, filters: list[Filter], result: Result, name: str) -> str:
        if inner.time and any(t[0] == "share" for t in inner.time):
            raise Untranslatable("a filter on a share")
        for agg, _ in inner.leaves:
            if agg.semi_additive:
                raise Untranslatable(
                    f"a filter on {name}, which reads a balance on its closing day: MetricFlow filters before it finds the day"
                )
        cond, entries = self._apply(filters, inner.leaves, "metric", result)
        text = f"({inner.name} where {cond_text(cond)})" if cond else inner.name
        if entries:
            helper = self._internal_name(f"{result.name}_{name}_cohort")
            self.metric_lines[helper] = {
                "is": _bare(text),
                "for": entries,
                "internal": True,
            }
            text = helper
        return text

    def _over_all(self, metric: Metric, text: str, inner: Result, result: Result) -> str:
        """A ratio's or derived metric's own filter reaches each input."""
        return self._filtered(inner, metric.filters, result, inner.name) if metric.filters else text

    def _with_metric_filter(self, metric: Metric, item: Input) -> Input:
        return Input(
            item.name,
            item.alias,
            item.filters + metric.filters,
            item.fill,
            item.spine,
            item.offset_window,
            item.offset_to_grain,
            item.path,
        )

    def _ratio(self, metric: Metric, result: Result) -> None:
        top, _ = self._factor(self._with_metric_filter(metric, metric.inputs[0]), result)
        bottom, _ = self._factor(self._with_metric_filter(metric, metric.inputs[1]), result)
        first, second = metric.inputs
        if first.name == second.name and first.alias == second.alias and top != bottom:
            result.note(
                ASSUMED,
                f"the numbers will change: both sides read {first.name} and neither has an alias of its own, and MetricFlow 0.213 then divides one "
                "of them by itself, which gives 1. The package divides the two as they are written. With an alias on one side MetricFlow does too",
            )
        self.metric_lines[result.name] = {"is": f"{top} / {bottom}"}
        result.computed = True
        result.behaviour.append("division: a zero or blank denominator gives a blank in both tools")

    def _derived(self, metric: Metric, result: Result) -> None:
        if not metric.expr:
            raise Untranslatable("a derived metric with no expr")
        factors: dict[str, str] = {}
        inputs: dict[str, tuple[Input, Result]] = {}
        for item in metric.inputs:
            item = self._with_metric_filter(metric, item)
            text, inner = self._factor(item, result)
            alias = (item.alias or item.name).lower()
            if factors.get(alias, text) != text:
                raise Untranslatable(f"two inputs named {alias}")
            factors[alias] = text
            inputs[alias] = (item, inner)
        tree = parse_sql(metric.expr)
        writer = _Formula(self, factors, inputs, result)
        text = writer.text(tree)
        if not any(p.kind == "col" for p in walk(tree)):
            raise Untranslatable("a derived metric that reads no metric")
        self.metric_lines[result.name] = {"is": text}
        result.computed = result.computed or tree.kind != "col"

    def _cumulative(self, metric: Metric, result: Result) -> None:
        item = metric.base if metric.base_is_metric else metric.measure
        if item is None:
            raise Untranslatable("a cumulative metric with no input")
        filters = item.filters + metric.filters
        if item.filters:
            result.note(
                ASSUMED,
                f"the numbers will change: MetricFlow 0.213 ignores the filter written on {item.name} inside a cumulative metric; the package "
                "applies it. A filter on the cumulative metric itself is applied by both",
            )
        if metric.base_is_metric:
            inner = self.convert(item.name) if item.name in self.metrics else None
            if inner is None:
                raise Untranslatable(f"the metric {item.name}, which is left out")
            result.absorb(inner)
            result.additive = inner.additive
            name = inner.name
        else:
            agg = self.manifest.measures.get(item.name)
            if agg is None:
                raise Untranslatable(f"the measure {item.name}, which is not in the manifest")
            name = self.base(agg, item.fill if item.fill is not None else metric.fill, result)
        if not result.additive:
            kinds = ", ".join(sorted({agg.agg for agg, _ in result.leaves}))
            raise Untranslatable(
                f"a window over {kinds}: MetricFlow computes it anew over all rows of the window; the engine's running and "
                "rolling totals add up periods, which only a sum or a count allows"
            )
        result.spine = False
        agg, host = result.leaves[0]
        grain = host.source.dimension(agg.clock).grain or "day"  # type: ignore[union-attr, arg-type]
        if grain not in RANK:
            raise Untranslatable(f"a window on a clock with the grain {grain}")
        if result.versioned:
            raise Untranslatable(
                f"a window over rows filtered by an attribute that changes over time: {MOVING_VERSIONS}"
            )
        inside = name
        if filters:
            cond, entries = self._apply(filters, result.leaves, "metric", result)
            if entries:
                raise Untranslatable("a window over a metric filtered by a Metric(...)")
            inside = f"{name} where {cond_text(cond)}" if cond else name
            if result.versioned:
                raise Untranslatable(
                    f"a window over rows filtered by an attribute that changes over time: {MOVING_VERSIONS}"
                )
        if metric.window and metric.grain_to_date:
            raise Untranslatable("a window and a grain_to_date together")
        if metric.window:
            count, unit = metric.window
            periods = whole_periods(unit, count, grain) if unit in GRAINS else None
            if periods is None:
                raise Untranslatable(
                    f"a window of {count} {unit} on a clock by {grain}: MetricFlow counts back {count} {unit} from each {grain}, "
                    "and the engine's rolling window is a whole number of the call's periods"
                )
            if periods > MOST_ROLLING:
                raise Untranslatable(
                    f"a window of {periods} periods: the engine adds up at most {MOST_ROLLING}"
                )
            text = f"rolling({inside}, {count} {unit}{'' if count == 1 else 's'})"
            result.time.append(("rolling", count, unit, grain, metric.period_agg))
            edge = f"the window is the {grain} asked for and the {periods - 1} before it, in both tools"
        elif metric.grain_to_date:
            function = {"year": "ytd", "quarter": "qtd", "month": "mtd"}.get(metric.grain_to_date)
            if function is None:
                raise Untranslatable(
                    f"grain_to_date: {metric.grain_to_date}: the engine has year, quarter and month to date"
                )
            text = f"{function}({inside})"
            result.time.append(("to_date", metric.grain_to_date, grain, metric.period_agg))
            edge = (
                f"the window starts on the first day of the {metric.grain_to_date}, in both tools"
            )
        else:
            text = f"running({inside} over all time)"
            result.time.append(("running", grain, metric.period_agg))
            edge = "the window starts with the first row of the table, whatever period a call asks for, in both tools"
        result.behaviour.append(edge)
        result.note(
            ASSUMED,
            "by day MetricFlow lists every day of the time spine that the window reaches, also days with no row; at a coarser grain it leaves some empty "
            "periods out. Ask with `fill: zero` for the days, up to the last one with data; the periods without a value differ",
        )
        if metric.period_agg == "last":
            result.behaviour.append("at a coarser grain both read the period's last value")
        else:
            result.note(
                ASSUMED,
                f"ask it by {grain}: at a coarser grain MetricFlow shows the {'average of the' if metric.period_agg == 'average' else 'first'} value"
                f"{'s' if metric.period_agg == 'average' else ''} of the period (period_agg: {metric.period_agg}) and the engine the last one",
            )
        self.metric_lines[result.name] = {"is": text}

    def _conversion(self, metric: Metric, result: Result) -> None:
        window = f"{metric.window[0]} {metric.window[1]}" if metric.window else "no window"
        raise Untranslatable(
            f"the two tools count conversions differently. MetricFlow counts converted events ({metric.converted.name if metric.converted else '?'}), each "
            f"credited once to the latest {metric.base.name if metric.base else '?'} of the same {metric.entity} in the window ({window}), so one base event can count several times. "
            "The engine counts base events that have at least one converted event, so the two agree only where each base event "
            "has at most one conversion and each conversion one base event"
        )


def _bare(factor: str) -> str:
    """A factor without the brackets around a filtered one. A bracket of the filter itself stays."""
    return factor[1:-1] if factor.startswith("(") else factor


class _Formula:
    """Writes a derived metric's SQL as a formula over its inputs."""

    def __init__(
        self,
        builder: Builder,
        factors: dict[str, str],
        inputs: dict[str, tuple[Input, Result]],
        result: Result,
    ) -> None:
        self.builder, self.factors, self.inputs, self.result = builder, factors, inputs, result

    def text(self, node: Node) -> str:
        return self._text(node)[0]

    def _within(self, node: Node, level: int) -> str:
        text, own = self._text(node)
        return text if own >= level else f"({text})"

    def _alias(self, node: Node) -> str:
        if node[0].lower() not in self.factors:
            raise Untranslatable(f"{node[0]} in the formula, which is no input of the metric")
        return node[0].lower()

    def _text(self, node: Node) -> tuple[str, int]:
        kind = node.kind
        if kind == "col":
            return self.factors[self._alias(node)], 3
        if kind == "num":
            text = number_text(node[0])
            return text, 1 if text.startswith("-") else 3
        if kind == "neg":
            return f"-{self._within(node[0], 3)}", 1
        if kind == "cast" and node[1] in ("double", "float8"):
            return self._text(node[0])
        if kind == "bin" and node[0] in "+-*":
            level = 1 if node[0] in "+-" else 2
            return (
                f"{self._within(node[1], level)} {node[0]} {self._within(node[2], level + 1)}",
                level,
            )
        if kind == "bin" and node[0] == "/":
            return self._division(node)
        if kind == "call" and node[0] in ("coalesce", "ifnull") and len(node[1]) == 2:
            return self._or_zero(node), 3
        raise Untranslatable(
            f"{describe(node)} in a derived metric's formula, which adds, subtracts, multiplies and divides only"
        )

    def _division(self, node: Node) -> tuple[str, int]:
        top, bottom = node[1], node[2]
        while bottom.kind == "cast" and bottom[1] in ("double", "float8"):
            bottom = bottom[0]
        if bottom.kind == "over":
            return self._share(top, bottom), 3
        if bottom.kind == "call" and bottom[0] == "nullif" and never_zero(bottom):
            bottom = bottom[1][0]
        elif not never_zero(bottom):
            self.result.note(
                ASSUMED,
                "the formula divides with no guard against zero: the engine gives a blank where the warehouse gives infinity, a blank or an error",
            )
        return f"{self._within(top, 2)} / {self._within(bottom, 3)}", 2

    def _share(self, top: Node, over: Node) -> str:
        """`m / sum(m) over (...)`: the part of a total over the rows of the answer."""
        call, partition = over.args
        alike = top.kind == "col" and call[0] == "sum" and call[1] == (top,)
        found = [
            re.fullmatch(r"metric_time__(day|week|month|quarter|year)", p[0].lower())
            if p.kind == "col"
            else None
            for p in partition
        ]
        if not alike or len(partition) > 1 or not all(found):
            raise Untranslatable(
                "a window function other than a metric over its own total, for all rows or by metric_time"
            )
        alias = self._alias(top)
        item, inner = self.inputs[alias]
        if not inner.additive or inner.time or item.offset_window:
            raise Untranslatable("a share of a metric that does not add up")
        grain = found[0][1] if found and found[0] else None
        self.result.time.append(("share", grain))
        self.result.note(
            ASSUMED,
            (
                f"the total is that of each {grain}: ask it with the grain {grain}"
                if grain
                else "the total is that of the whole answer: ask it with no time grain, since the engine takes the total of each period"
            ),
        )
        return f"share({_bare(self.factors[alias])})"

    def _or_zero(self, node: Node) -> str:
        """coalesce(m, 0) over a plain sum or count is the same measure that reads 0 where it is blank."""
        inner, default = node[1]
        if not (inner.kind == "col" and default.kind == "num" and float(default[0]) == 0):
            raise Untranslatable("coalesce(...) other than coalesce(<metric>, 0)")
        item, found = self.inputs[self._alias(inner)]
        metric = self.builder.metrics[item.name]
        agg = self.builder._aggregation_of(metric)
        if (
            metric.type != "simple"
            or agg is None
            or item.offset_window
            or item.filters
            or metric.filters
            or (metric.measure and metric.measure.filters)
        ):
            raise Untranslatable(
                "coalesce(<metric>, 0) over anything but a plain simple metric: the engine's formulas have no coalesce"
            )
        if agg.agg not in (*SUMMING, "count_distinct"):
            raise Untranslatable(f"coalesce(<metric>, 0) over a {agg.agg}")
        return self.builder.base(agg, 0, self.result)


def package_files(builder: Builder, name: str) -> dict[str, Any]:
    """The package as data: relative path -> content. Every list and map is in one fixed order."""
    entities = sorted(
        {line.split(" ", 1)[1] for e in builder.engine.values() for line in e.keys.values()}
    )
    files: dict[str, Any] = {
        "package.yml": {
            "package": name,
            "warehouse": builder.warehouse,
            "schema": builder.schema,
            "timezone": "UTC",
            "week_start": "monday",
        },
        "graph.yml": {"entities": entities},
    }
    if builder.links:
        files["graph.yml"]["links"] = dict(sorted(builder.links.items()))
    for engine in builder.engine.values():
        body: dict[str, Any] = {"table": engine.table}
        if engine.description:
            body["description"] = engine.description
        parts: list[tuple[str, Any]] = [
            ("derived", dict(sorted(engine.derived.items()))),
            ("keys", dict(sorted(engine.keys.items()))),
            ("clocks", sorted(engine.clocks)),
            ("snapshot", engine.snapshot),
            ("valid", engine.valid),
            ("dimensions", sorted(engine.dimensions)),
            ("measures", dict(sorted(engine.measures.items()))),
        ]
        body.update({key: value for key, value in parts if value})
        files[f"models/{engine.name}.yml"] = body
    if builder.metric_lines:
        files["metrics/metrics.yml"] = dict(sorted(builder.metric_lines.items()))
    return files
