"""Reads a semantic manifest into plain objects, and registers every construct it reads.

The registrations are the translation's side of the reconciliation: each construct gets one status in
the ledger, and `convert.py` compares the ledger's paths with `inventory.py`'s own count.
"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .sqlexpr import Node, Untranslatable, parse_sql

EXACT, ASSUMED, UNSUPPORTED = "exact", "assumed", "unsupported"
_RANK = {EXACT: 0, ASSUMED: 1, UNSUPPORTED: 2}


class ManifestError(Exception):
    pass


@dataclass
class Entry:
    path: str
    kind: str
    source: str = ""
    status: str | None = None
    target: str = ""
    notes: list[str] = field(default_factory=list)
    action: str = ""


def _one_table(model: str, relation: dict[str, Any]) -> None:
    """MetricFlow reads `relation_name`, the package the three parts beside it. dbt writes both from one model."""
    whole = relation.get("relation_name")
    if not whole:
        return
    names = [
        (quoted or plain).replace('""', '"')
        for quoted, plain in re.findall(r'[`"\[]((?:[^`"\]]|"")+)[`"\]]|([^.`"\[\]]+)', str(whole))
    ]
    parts = [
        str(p)
        for p in (relation.get("database"), relation.get("schema_name"), relation["alias"])
        if p
    ]
    if [n.lower() for n in names[-len(parts) :]] != [p.lower() for p in parts[-len(names) :]]:
        raise ManifestError(
            f"the semantic model {model} names two tables: relation_name is {whole}, and the parts beside it are {'.'.join(parts)}"
        )


class Ledger:
    """One entry for each construct read. Setting a status twice keeps the worse one, with both notes."""

    def __init__(self) -> None:
        self.entries: dict[str, Entry] = {}

    def register(self, path: str, kind: str, source: str = "") -> str:
        if path in self.entries:
            raise ManifestError(f"the manifest defines {path} twice")
        self.entries[path] = Entry(path, kind, source)
        return path

    def set(
        self, path: str, status: str, note: str = "", target: str = "", action: str = ""
    ) -> None:
        entry = self.entries[path]
        if entry.status is None or _RANK[status] > _RANK[entry.status]:
            entry.status = status
        if note and note not in entry.notes:
            entry.notes.append(note)
        entry.target = target or entry.target
        entry.action = action or entry.action

    def settle(self) -> None:
        """A part with no status of its own shares the fate of the object it belongs to."""
        for path in sorted(self.entries, key=len):
            entry = self.entries[path]
            if entry.status is not None:
                continue
            parent = path
            while "/" in parent:
                parent = parent.rsplit("/", 1)[0]
                if parent in self.entries and self.entries[parent].status is not None:
                    owner = self.entries[parent]
                    entry.status = owner.status
                    if owner.status != EXACT:
                        entry.notes.append(f"as {parent}")
                    entry.target = owner.target
                    break
            else:
                raise ManifestError(f"the translation left {path} without a status")

    def under(self, path: str) -> list[Entry]:
        return [e for p, e in sorted(self.entries.items()) if p == path or p.startswith(path + "/")]


@dataclass
class Entity:
    name: str
    type: str
    expr: str | None
    path: str


@dataclass
class Dimension:
    name: str
    type: str
    expr: str | None
    grain: str | None
    is_start: bool
    is_end: bool
    partition: bool
    path: str


@dataclass
class Aggregation:
    """What a measure, or a simple metric that aggregates by itself, computes."""

    model: str
    name: str  # the measure's name, or the metric's
    agg: str
    expr: str
    percentile: float | None
    discrete: bool
    approximate: bool
    clock: str | None
    semi_additive: tuple[str, str, tuple[str, ...]] | None  # (time dimension, min | max, groupings)
    path: str


@dataclass
class Filter:
    text: str
    path: str


@dataclass
class Input:
    name: str
    alias: str | None
    filters: list[Filter]
    fill: int | None
    spine: bool
    offset_window: tuple[int, str] | None
    offset_to_grain: str | None
    path: str


@dataclass
class Metric:
    name: str
    type: str
    label: str | None
    description: str | None
    expr: str | None
    filters: list[Filter]
    path: str
    measure: Input | None = None
    aggregation: Aggregation | None = None
    fill: int | None = None
    spine: bool = False
    inputs: list[Input] = field(default_factory=list)
    window: tuple[int, str] | None = None
    grain_to_date: str | None = None
    period_agg: str = "first"
    base: Input | None = None
    base_is_metric: bool = False
    converted: Input | None = None
    converted_is_metric: bool = False
    entity: str | None = None
    calculation: str = "conversion_rate"
    constant_properties: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class SemanticModel:
    name: str
    alias: str
    schema: str
    database: str | None
    description: str | None
    primary_entity: str | None
    clock: str | None
    entities: list[Entity]
    dimensions: list[Dimension]
    measures: list[Aggregation]
    created: set[str]  # measures with create_metric: true
    texts: dict[str, tuple[str | None, str | None]]  # measure -> (label, description)
    path: str

    def entity(self, name: str) -> Entity | None:
        return next((e for e in self.entities if e.name == name), None)

    def dimension(self, name: str) -> Dimension | None:
        return next((d for d in self.dimensions if d.name == name), None)


@dataclass
class SavedQuery:
    name: str
    description: str | None
    metrics: list[str]
    group_by: list[str]
    order_by: list[str]
    limit: int | None
    filters: list[Filter]
    path: str


_KNOWN_MODEL = {
    "name",
    "defaults",
    "description",
    "node_relation",
    "primary_entity",
    "entities",
    "measures",
    "dimensions",
    "label",
    "metadata",
    "config",
}


def _lower(value: str | None) -> str | None:
    return value.lower() if value else None


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _window(value: Any) -> tuple[int, str] | None:
    if not value:
        return None
    if isinstance(value, str):
        count, unit = value.split()
    else:
        count, unit = value["count"], value["granularity"]
    unit = unit.lower()
    return int(count), unit[:-1] if unit.endswith("s") else unit


class Manifest:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.ledger = Ledger()
        self._names_are_plain(raw)
        for key, value in raw.items():
            if (
                key not in ("semantic_models", "metrics", "saved_queries", "project_configuration")
                and value
            ):
                self._unknown(f"manifest/{key}")
        self.models = {
            m.name: m for m in map(self._model, sorted(raw.get("semantic_models") or [], key=_key))
        }
        self.models = dict(sorted(self.models.items()))
        self.measures = {m.name: m for model in self.models.values() for m in model.measures}
        self.metrics = {
            m.name: m for m in map(self._metric, sorted(raw.get("metrics") or [], key=_key))
        }
        self.metrics = dict(sorted(self.metrics.items()))
        self.saved = [
            self._saved(q) for q in sorted(raw.get("saved_queries") or [], key=lambda q: q["name"])
        ]
        self.custom_grains: set[str] = set()
        self._project(raw.get("project_configuration") or {})

    @staticmethod
    def _names_are_plain(raw: dict[str, Any]) -> None:
        """Names become file names, keys and text of the package, so only MetricFlow's own form of a name
        is accepted. dbt refuses any other, but this input is a file that anybody can write."""
        found: list[tuple[str, Any]] = []
        for model in raw.get("semantic_models") or []:
            found.append(("semantic model", model.get("name")))
            found += [
                (kind[:-1], item.get("name"))
                for kind in ("measures", "dimensions")
                for item in model.get(kind) or []
            ]
            found += [("entity", item.get("name")) for item in model.get("entities") or []]
            if model.get("primary_entity"):
                found.append(("primary entity", model["primary_entity"]))
        found += [("metric", item.get("name")) for item in raw.get("metrics") or []]
        bad = [
            f"{kind} {name!r}"
            for kind, name in found
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name.lower())
        ]
        if bad:
            raise ManifestError(
                f"names MetricFlow does not allow (a letter, then letters, digits and _): {', '.join(bad[:10])[:1000]}"
            )
        measures = Counter(name.lower() for kind, name in found if kind == "measure")
        twice = sorted(name for name, count in measures.items() if count > 1)
        if twice:
            raise ManifestError(
                f"measures defined twice, which MetricFlow refuses: {', '.join(twice[:10])}"
            )

    # ------------------------------------------------------------------------ registering
    def _unknown(self, path: str) -> None:
        self.ledger.register(path, "unknown")
        self.ledger.set(
            path,
            UNSUPPORTED,
            "a key this converter does not know, so its meaning is not translated",
            action="ask what it does before relying on the package",
        )

    def _part(self, path: str, value: Any, kind: str = "property") -> str | None:
        return (
            self.ledger.register(path, kind, value if isinstance(value, str) else _key(value))
            if value
            else None
        )

    def _texts(self, at: str, item: dict[str, Any], place: bool, known: set[str]) -> None:
        """Labels, descriptions and meta, and every key nothing here knows."""
        for key, value in item.items():
            if key in ("name", "type", "expr", "agg", "metadata", "input_measures") or key in known:
                continue
            if value in (None, "", [], {}, False):
                continue
            if key == "config":
                for name, inner in value.items():
                    if inner in (None, "", [], {}, False):
                        continue
                    path = self.ledger.register(f"{at}/config.{name}", "metadata", _key(inner))
                    self.ledger.set(
                        path,
                        UNSUPPORTED,
                        "the engine's package has no free-form metadata; no number depends on it",
                        action="keep it in dbt, or use tags or an owner where one fits",
                    )
            elif key in ("label", "description"):
                path = self.ledger.register(f"{at}/{key}", "documentation", str(value))
                if not place:
                    self.ledger.set(
                        path,
                        UNSUPPORTED,
                        f"the engine's package has no place for a {key} here; no number depends on it",
                        action="keep it in dbt",
                    )
            elif key == "datatype":
                path = self.ledger.register(f"{at}/{key}", "property", str(value))
                self.ledger.set(
                    path,
                    ASSUMED,
                    "the declared type is not carried over: the engine reads the column's own type",
                )
            else:
                self._unknown(f"{at}/{key}")

    def _filters(self, at: str, value: Any) -> list[Filter]:
        if not value:
            return []
        if isinstance(value, dict) and "where_filters" in value:
            items = value["where_filters"]
        else:
            items = value if isinstance(value, list) else [value]
        texts = sorted(i if isinstance(i, str) else i["where_sql_template"] for i in items)
        return [
            Filter(t, self.ledger.register(f"{at}/filter[{i}]", "filter", t))
            for i, t in enumerate(texts)
        ]

    # ------------------------------------------------------------------------ models
    def _model(self, raw: dict[str, Any]) -> SemanticModel:
        name = raw["name"].lower()
        at = self.ledger.register(f"semantic_model:{name}", "semantic model")
        self._texts(
            at,
            {k: v for k, v in raw.items() if k != "description"},
            False,
            _KNOWN_MODEL - {"label", "config"},
        )
        self._part(f"{at}/description", raw.get("description"), "documentation")
        self._part(f"{at}/primary_entity", raw.get("primary_entity"))
        defaults = raw.get("defaults") or {}
        for key, value in defaults.items():
            if key == "agg_time_dimension":
                self._part(f"{at}/defaults.{key}", value)
            elif value:
                self._unknown(f"{at}/defaults.{key}")
        clock = _lower(defaults.get("agg_time_dimension"))
        relation = raw["node_relation"]
        _one_table(name, relation)
        entities, dimensions, measures, created, texts = [], [], [], set(), {}
        for item in sorted(raw.get("entities") or [], key=lambda i: i["name"]):
            here = self.ledger.register(
                f"{at}/entity:{item['name'].lower()}", "entity", item.get("expr") or ""
            )
            self._texts(here, item, False, {"role"})
            if item.get("role"):
                path = self.ledger.register(f"{here}/role", "property", item["role"])
                self.ledger.set(
                    path, UNSUPPORTED, "MetricFlow reads `role` nowhere; it is not carried over"
                )
            entities.append(Entity(item["name"].lower(), item["type"], item.get("expr"), here))
        for item in sorted(raw.get("dimensions") or [], key=lambda i: i["name"]):
            here = self.ledger.register(
                f"{at}/dimension:{item['name'].lower()}", "dimension", item.get("expr") or ""
            )
            self._texts(here, item, False, {"type_params", "is_partition"})
            self._part(f"{here}/is_partition", item.get("is_partition"))
            params = item.get("type_params") or {}
            validity = params.get("validity_params") or {}
            self._part(f"{here}/validity_params", validity)
            for key, value in params.items():
                if key not in ("time_granularity", "validity_params") and value:
                    self._unknown(f"{here}/{key}")
            grain = params.get("time_granularity")
            dimensions.append(
                Dimension(
                    item["name"].lower(),
                    item["type"],
                    item.get("expr"),
                    grain,
                    bool(validity.get("is_start")),
                    bool(validity.get("is_end")),
                    bool(item.get("is_partition")),
                    here,
                )
            )
        for item in sorted(raw.get("measures") or [], key=lambda i: i["name"]):
            measure = item["name"].lower()
            here = self.ledger.register(
                f"{at}/measure:{measure}", "measure", item.get("expr") or ""
            )
            self._texts(
                here,
                item,
                True,
                {"create_metric", "agg_params", "non_additive_dimension", "agg_time_dimension"},
            )
            self._part(f"{here}/create_metric", item.get("create_metric"))
            measures.append(self._aggregation(here, item, name, measure, item.get("expr"), clock))
            texts[measure] = (item.get("label"), item.get("description"))
            if item.get("create_metric"):
                created.add(measure)
        return SemanticModel(
            name,
            relation["alias"],
            relation["schema_name"],
            relation.get("database"),
            raw.get("description"),
            _lower(raw.get("primary_entity")),
            clock,
            entities,
            dimensions,
            measures,
            created,
            texts,
            at,
        )

    def _aggregation(
        self,
        at: str,
        item: dict[str, Any],
        model: str,
        name: str,
        expr: str | None,
        default_clock: str | None,
    ) -> Aggregation:
        params = item.get("agg_params") or {}
        for key, value in params.items():
            if key in ("percentile", "use_discrete_percentile", "use_approximate_percentile"):
                self._part(f"{at}/agg_params.{key}", value)
            elif value:
                self._unknown(f"{at}/agg_params.{key}")
        self._part(f"{at}/agg_time_dimension", item.get("agg_time_dimension"))
        semi = item.get("non_additive_dimension")
        self._part(f"{at}/non_additive_dimension", semi)
        spec = None
        if semi:
            spec = (
                semi["name"].lower(),
                semi.get("window_choice") or "min",
                tuple(sorted(g.lower() for g in semi.get("window_groupings") or [])),
            )
        return Aggregation(
            model,
            name,
            item["agg"],
            str(expr) if expr not in (None, "") else name,
            params.get("percentile"),
            bool(params.get("use_discrete_percentile")),
            bool(params.get("use_approximate_percentile")),
            _lower(item.get("agg_time_dimension")) or default_clock,
            spec,
            at,
        )

    # ------------------------------------------------------------------------ metrics
    def _input(self, at: str, raw: Any, kind: str) -> Input:
        raw = {"name": raw} if isinstance(raw, str) else raw
        self.ledger.register(at, kind, raw["name"])
        for key in ("alias", "join_to_timespine", "offset_window", "offset_to_grain"):
            self._part(f"{at}/{key}", raw.get(key))
        if raw.get("fill_nulls_with") is not None:
            self.ledger.register(f"{at}/fill_nulls_with", "property", str(raw["fill_nulls_with"]))
        for key, value in raw.items():
            if value and key not in (
                "name",
                "alias",
                "filter",
                "join_to_timespine",
                "fill_nulls_with",
                "offset_window",
                "offset_to_grain",
            ):
                self._unknown(f"{at}/{key}")
        return Input(
            raw["name"].lower(),
            raw.get("alias"),
            self._filters(at, raw.get("filter")),
            raw.get("fill_nulls_with"),
            bool(raw.get("join_to_timespine")),
            _window(raw.get("offset_window")),
            _lower(raw.get("offset_to_grain")),
            at,
        )

    def _metric(self, raw: dict[str, Any]) -> Metric:
        name = raw["name"].lower()
        at = self.ledger.register(f"metric:{name}", f"{raw['type']} metric")
        self._texts(at, raw, True, {"type_params", "filter", "time_granularity"})
        self._part(f"{at}/time_granularity", raw.get("time_granularity"))
        params = raw.get("type_params") or {}
        metric = Metric(
            name,
            raw["type"],
            raw.get("label"),
            raw.get("description"),
            params.get("expr"),
            self._filters(at, raw.get("filter")),
            at,
        )
        if params.get("measure"):
            metric.measure = self._input(f"{at}/measure", params["measure"], "measure input")
        if params.get("metric_aggregation_params"):
            own = params["metric_aggregation_params"]
            here = self.ledger.register(f"{at}/aggregation", "aggregation")
            for key, value in own.items():
                if value and key not in (
                    "semantic_model",
                    "agg",
                    "agg_params",
                    "agg_time_dimension",
                    "non_additive_dimension",
                ):
                    self._unknown(f"{here}/{key}")
            model = own["semantic_model"].lower()
            if model not in self.models:
                raise ManifestError(
                    f"{at} aggregates the semantic model {model}, which is not in the manifest"
                )
            metric.aggregation = self._aggregation(
                here, own, model, name, params.get("expr"), self.models[model].clock
            )
        if params.get("fill_nulls_with") is not None:
            self.ledger.register(
                f"{at}/fill_nulls_with", "property", str(params["fill_nulls_with"])
            )
            metric.fill = params["fill_nulls_with"]
        metric.spine = bool(self._part(f"{at}/join_to_timespine", params.get("join_to_timespine")))
        if params.get("is_private"):
            self.ledger.register(f"{at}/is_private", "property")
        for key in ("numerator", "denominator"):
            if params.get(key):
                metric.inputs.append(self._input(f"{at}/{key}", params[key], "metric input"))
        ordered = sorted(
            ({"name": v} if isinstance(v, str) else v for v in params.get("metrics") or []),
            key=_key,
        )
        metric.inputs += [
            self._input(f"{at}/input[{i}]", v, "metric input") for i, v in enumerate(ordered)
        ]
        self._part(f"{at}/window", params.get("window"))
        self._part(f"{at}/grain_to_date", params.get("grain_to_date"))
        cumulative = params.get("cumulative_type_params") or {}
        for key, value in cumulative.items():
            if key == "metric" and value:
                metric.base, metric.base_is_metric = (
                    self._input(f"{at}/cumulative.metric", value, "metric input"),
                    True,
                )
            elif key in ("window", "grain_to_date", "period_agg"):
                self._part(f"{at}/cumulative.{key}", value)
            elif value:
                self._unknown(f"{at}/cumulative.{key}")
        metric.window = _window(cumulative.get("window") or params.get("window"))
        metric.grain_to_date = _lower(
            cumulative.get("grain_to_date") or params.get("grain_to_date")
        )
        metric.period_agg = cumulative.get("period_agg") or "first"
        self._conversion(at, metric, params.get("conversion_type_params") or {})
        known = {
            "measure",
            "metric_aggregation_params",
            "fill_nulls_with",
            "join_to_timespine",
            "is_private",
            "numerator",
            "denominator",
            "metrics",
            "window",
            "grain_to_date",
            "cumulative_type_params",
            "conversion_type_params",
            "expr",
            "input_measures",
        }
        for key, value in params.items():
            if value and key not in known:
                self._unknown(f"{at}/{key}")
        return metric

    def _conversion(self, at: str, metric: Metric, params: dict[str, Any]) -> None:
        for key, value in params.items():
            if not value:
                continue
            if key in ("base_measure", "base_metric"):
                metric.base = self._input(f"{at}/conversion.{key}", value, "conversion input")
                metric.base_is_metric = key == "base_metric"
            elif key in ("conversion_measure", "conversion_metric"):
                metric.converted = self._input(f"{at}/conversion.{key}", value, "conversion input")
                metric.converted_is_metric = key == "conversion_metric"
            elif key == "constant_properties":
                for index, pair in enumerate(value):
                    self.ledger.register(
                        f"{at}/conversion.constant_property[{index}]", "property", _key(pair)
                    )
                    metric.constant_properties.append(
                        (pair["base_property"].lower(), pair["conversion_property"].lower())
                    )
            elif key in ("entity", "calculation", "window"):
                self._part(f"{at}/conversion.{key}", value)
            else:
                self._unknown(f"{at}/conversion.{key}")
        if params:
            metric.entity = _lower(params.get("entity"))
            metric.calculation = params.get("calculation") or "conversion_rate"
            metric.window = _window(params.get("window"))

    # ------------------------------------------------------------------------ the rest
    def _saved(self, raw: dict[str, Any]) -> SavedQuery:
        name = raw["name"].lower()
        at = self.ledger.register(f"saved_query:{name}", "saved query")
        self._texts(at, raw, True, {"query_params", "exports", "tags"})
        if raw.get("tags"):
            path = self.ledger.register(f"{at}/tags", "metadata", _key(raw["tags"]))
            self.ledger.set(
                path,
                UNSUPPORTED,
                "a query call carries no tags; no number depends on them",
                action="keep them in dbt",
            )
        params = raw["query_params"]
        for key in ("metrics", "group_by", "order_by"):
            for item in params.get(key) or []:
                self.ledger.register(f"{at}/{key}:{item}", "query part", item)
        self._part(f"{at}/limit", params.get("limit"))
        for key, value in params.items():
            if value and key not in ("metrics", "group_by", "order_by", "limit", "where"):
                self._unknown(f"{at}/{key}")
        for export in raw.get("exports") or []:
            path = self.ledger.register(f"{at}/export:{export['name']}", "export")
            self.ledger.set(
                path,
                UNSUPPORTED,
                "an export writes a table or view on a schedule; a package holds definitions only",
                action="schedule the converted call with your own tool, or keep a dbt model",
            )
        return SavedQuery(
            name,
            raw.get("description"),
            list(params.get("metrics") or []),
            list(params.get("group_by") or []),
            list(params.get("order_by") or []),
            params.get("limit"),
            self._filters(at, params.get("where")),
            at,
        )

    def _project(self, raw: dict[str, Any]) -> None:
        spine_note = (
            "the engine needs no time spine table: `fill: zero` lists the periods from the first row (or the "
            "window's start) to the last day with data, not to the end of the spine"
        )
        for key, value in raw.items():
            if key in ("metadata", "dsi_package_version") or not value:
                continue
            if key == "time_spines":
                for spine in value:
                    at = f"time_spine:{spine['node_relation']['relation_name']}:{spine['primary_column']['name']}"
                    self.ledger.register(
                        at, "time spine", spine["primary_column"]["time_granularity"]
                    )
                    self.ledger.set(at, ASSUMED, spine_note)
                    for grain in spine.get("custom_granularities") or []:
                        path = self.ledger.register(
                            f"{at}/custom_granularity:{grain['name'].lower()}", "custom granularity"
                        )
                        self.ledger.set(
                            path,
                            UNSUPPORTED,
                            "the engine's grains are day, week, month, quarter and year",
                            action="add the period as a column in dbt and group by it as a dimension",
                        )
                        self.custom_grains.add(grain["name"].lower())
            elif key == "time_spine_table_configurations":
                for spine in value:
                    at = f"legacy_time_spine:{spine['location']}:{spine['column_name']}:{spine['grain']}"
                    self.ledger.register(at, "time spine", spine["grain"])
                    self.ledger.set(at, ASSUMED, spine_note)
            else:
                self._unknown(f"project/{key}")


# ------------------------------------------------------------------------ filters with Jinja objects
@dataclass(frozen=True)
class Ref:
    """One Dimension, TimeDimension, Entity or Metric of a filter, or one item of a group-by."""

    kind: str  # dimension | entity | metric
    links: tuple[str, ...]
    name: str
    grain: str | None = None
    group_by: tuple[str, ...] = ()

    @property
    def written(self) -> str:
        return "__".join((*self.links, self.name, *((self.grain,) if self.grain else ())))


ALL_GRAINS = (
    "nanosecond",
    "microsecond",
    "millisecond",
    "second",
    "minute",
    "hour",
    "day",
    "week",
    "month",
    "quarter",
    "year",
)


def _dundered(
    kind: str, text: str, path: tuple[str, ...], grain: str | None, custom: set[str]
) -> Ref:
    parts = text.lower().split("__")
    if len(parts) > 1 and (parts[-1] in ALL_GRAINS or parts[-1] in custom) and kind == "dimension":
        if grain and grain != parts[-1]:
            raise Untranslatable(f"{text} names two grains")
        grain = parts.pop()
    if len(parts) > 1 and parts[-1].startswith("extract_"):
        raise Untranslatable(
            f"the date part {parts[-1][8:]} of {text}: the engine has no date parts"
        )
    return Ref(kind, path + tuple(parts[:-1]), parts[-1], grain)


def _strings(node: ast.expr) -> tuple[str, ...]:
    value = ast.literal_eval(node)
    return (value,) if isinstance(value, str) else tuple(value)


def _jinja(text: str, custom: set[str]) -> Ref:
    """One `{{ ... }}`: a call such as Dimension('order__status').grain('month'), read by Python's parser."""
    try:
        tree = ast.parse(text.strip(), mode="eval").body
        grain = None
        while isinstance(tree, ast.Call) and isinstance(tree.func, ast.Attribute):
            if tree.func.attr != "grain":
                raise Untranslatable(f"the filter method .{tree.func.attr}(...)")
            grain = str(ast.literal_eval(tree.args[0])).lower()
            tree = tree.func.value
        if not (isinstance(tree, ast.Call) and isinstance(tree.func, ast.Name)):
            raise Untranslatable(f"the template {text.strip()!r}")
        kind = tree.func.id
        args = list(tree.args)
        named = {k.arg: k.value for k in tree.keywords}
        name = str(ast.literal_eval(args.pop(0) if args else named.pop("name")))
        if kind == "Metric":
            group = args.pop(0) if args else named.pop("group_by")
            if args or named:
                raise Untranslatable(f"the arguments of {text.strip()!r}")
            return Ref("metric", (), name.lower(), None, tuple(g.lower() for g in _strings(group)))
        if kind not in ("Dimension", "TimeDimension", "Entity"):
            raise Untranslatable(f"the template {text.strip()!r}")
        if kind == "TimeDimension" and args:
            grain = str(ast.literal_eval(args.pop(0))).lower()
        if "time_granularity_name" in named:
            grain = str(ast.literal_eval(named.pop("time_granularity_name"))).lower()
        path_node = args.pop(0) if args else named.pop("entity_path", None)
        path = tuple(p.lower() for p in _strings(path_node)) if path_node is not None else ()
        if args or named:
            raise Untranslatable(f"the arguments of {text.strip()!r}")
    except Untranslatable:
        raise
    except (SyntaxError, ValueError, KeyError, TypeError, IndexError) as error:
        raise Untranslatable(f"the template {text.strip()!r}") from error
    return _dundered("entity" if kind == "Entity" else "dimension", name, path, grain, custom)


def parse_filter(text: str, custom: set[str]) -> Node:
    """A filter's SQL as a tree whose references are Node('ref', (Ref,))."""
    refs: list[Ref] = []

    def swap(match: re.Match[str]) -> str:
        refs.append(_jinja(match.group(1), custom))
        return f" zz_mf_ref_{len(refs) - 1} "

    if "zz_mf_ref_" in text or "{%" in text or "{#" in text:
        raise Untranslatable("Jinja other than Dimension, TimeDimension, Entity and Metric")
    tree = parse_sql(re.sub(r"\{\{(.*?)\}\}", swap, text, flags=re.S))

    def put_back(node: Any) -> Any:
        if isinstance(node, Node):
            if node.kind == "col":
                found = re.fullmatch(r"zz_mf_ref_(\d+)", node[0])
                if not found:
                    raise Untranslatable(
                        f"the raw column {node[0]} in a filter: only Dimension, TimeDimension, Entity and Metric are read"
                    )
                return Node("ref", (refs[int(found[1])],))
            return Node(node.kind, tuple(put_back(a) for a in node.args))
        return tuple(put_back(n) for n in node) if isinstance(node, tuple) else node

    return put_back(tree)


def group_by_item(text: str, custom: set[str]) -> Ref:
    """A request's group-by item: `customer__country`, or the call form a saved query may use."""
    if "(" in text:
        return _jinja(text, custom)
    return _dundered("dimension", text, (), None, custom)
