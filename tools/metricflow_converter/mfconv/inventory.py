"""Counts the constructs of a semantic manifest, without knowing anything about the translation.

`convert.py` compares this list with what the translation accounted for, and fails when they differ.
Nothing here is imported by the translation, and nothing of the translation is imported here.

A construct is every named object (semantic model, entity, dimension, measure, metric, input of a
metric, filter, saved query, time spine, …) and every property that is written and not empty. An
object's `name`, `type`, `expr` and `agg` belong to the object and are not counted apart. Skipped on
purpose: `metadata` (the file and line dbt read it from), and `input_measures`, which dbt fills in
itself by copying what the metric already says.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

IDENTITY = {"name", "type", "expr", "agg"}
SKIPPED = {"metadata", "input_measures"}
EMPTY: tuple[Any, ...] = (None, "", [], {}, False)


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


class Inventory:
    def __init__(self, manifest: dict[str, Any]) -> None:
        self.found: Counter[str] = Counter()
        for key, value in manifest.items():
            if key == "semantic_models":
                for model in value or []:
                    self.model(model)
            elif key == "metrics":
                for metric in value or []:
                    self.metric(metric)
            elif key == "saved_queries":
                for query in value or []:
                    self.saved_query(query)
            elif key == "project_configuration":
                self.project(value or {})
            elif value not in EMPTY:
                self.found[f"manifest/{key}"] += 1

    def add(self, path: str) -> None:
        self.found[path] += 1

    def rest(self, at: str, item: dict[str, Any], handled: set[str]) -> None:
        """Every written property that has no rule of its own is a construct by its key."""
        for key, value in item.items():
            if key in IDENTITY | SKIPPED | handled or value in EMPTY:
                continue
            if key == "config":
                for name, inner in value.items():
                    if inner not in EMPTY:
                        self.add(f"{at}/config.{name}")
            else:
                self.add(f"{at}/{key}")

    def filters(self, at: str, value: Any) -> None:
        """A filter is written as text, as {where_sql_template} or as {where_filters: [...]}."""
        if value in EMPTY:
            return
        if isinstance(value, dict) and "where_filters" in value:
            items = value["where_filters"]
        else:
            items = value if isinstance(value, list) else [value]
        texts = sorted(i if isinstance(i, str) else i["where_sql_template"] for i in items)
        for index, _ in enumerate(texts):
            self.add(f"{at}/filter[{index}]")

    # ---------------------------------------------------------------- semantic models
    def model(self, model: dict[str, Any]) -> None:
        at = f"semantic_model:{model['name'].lower()}"
        self.add(at)
        self.rest(at, model, {"entities", "dimensions", "measures", "defaults", "node_relation"})
        for key, value in (model.get("defaults") or {}).items():
            if value not in EMPTY:
                self.add(f"{at}/defaults.{key}")
        for entity in model.get("entities") or []:
            here = f"{at}/entity:{entity['name'].lower()}"
            self.add(here)
            self.rest(here, entity, set())
        for dimension in model.get("dimensions") or []:
            here = f"{at}/dimension:{dimension['name'].lower()}"
            self.add(here)
            self.rest(here, dimension, {"type_params"})
            for key, value in (dimension.get("type_params") or {}).items():
                if value not in EMPTY and key != "time_granularity":
                    self.add(f"{here}/{key}")
        for measure in model.get("measures") or []:
            here = f"{at}/measure:{measure['name'].lower()}"
            self.add(here)
            self.rest(here, measure, {"agg_params"})
            self.agg_params(here, measure.get("agg_params"))

    def agg_params(self, at: str, params: dict[str, Any] | None) -> None:
        for key, value in (params or {}).items():
            if value not in EMPTY:
                self.add(f"{at}/agg_params.{key}")

    # ---------------------------------------------------------------- metrics
    def metric(self, metric: dict[str, Any]) -> None:
        at = f"metric:{metric['name'].lower()}"
        self.add(at)
        self.rest(at, metric, {"type_params", "filter"})
        self.filters(at, metric.get("filter"))
        params = metric.get("type_params") or {}
        for key, value in params.items():
            if key in SKIPPED | {"expr"} or (
                value in EMPTY
                and not (key == "fill_nulls_with" and value == 0 and value is not False)
            ):
                continue
            if key in ("measure", "numerator", "denominator"):
                self.input(f"{at}/{key}", value)
            elif key == "metrics":
                self.inputs(at, value)
            elif key == "metric_aggregation_params":
                self.aggregation(at, value)
            elif key == "cumulative_type_params":
                for name, inner in value.items():
                    if name == "metric" and inner not in EMPTY:
                        self.input(f"{at}/cumulative.metric", inner)
                    elif inner not in EMPTY:
                        self.add(f"{at}/cumulative.{name}")
            elif key == "conversion_type_params":
                self.conversion(at, value)
            else:
                self.add(f"{at}/{key}")

    def input(self, at: str, value: Any) -> None:
        value = {"name": value} if isinstance(value, str) else value
        self.add(at)
        for key, inner in value.items():
            if key == "name":
                continue
            if key == "filter":
                self.filters(at, inner)
            elif inner not in EMPTY or (
                key == "fill_nulls_with" and inner == 0 and inner is not False
            ):
                self.add(f"{at}/{key}")

    def inputs(self, at: str, values: list[Any]) -> None:
        ordered = sorted(({"name": v} if isinstance(v, str) else v for v in values), key=_key)
        for index, value in enumerate(ordered):
            self.input(f"{at}/input[{index}]", value)

    def aggregation(self, at: str, params: dict[str, Any]) -> None:
        self.add(f"{at}/aggregation")
        for key, value in params.items():
            if key == "agg_params":
                self.agg_params(f"{at}/aggregation", value)
            elif key not in ("semantic_model", "agg") and value not in EMPTY:
                self.add(f"{at}/aggregation/{key}")

    def conversion(self, at: str, params: dict[str, Any]) -> None:
        for key, value in params.items():
            if value in EMPTY:
                continue
            if key in ("base_measure", "conversion_measure", "base_metric", "conversion_metric"):
                self.input(f"{at}/conversion.{key}", value)
            elif key == "constant_properties":
                for index, _ in enumerate(value):
                    self.add(f"{at}/conversion.constant_property[{index}]")
            else:
                self.add(f"{at}/conversion.{key}")

    # ---------------------------------------------------------------- the rest
    def project(self, config: dict[str, Any]) -> None:
        for key, value in config.items():
            if key in SKIPPED | {"dsi_package_version"} or value in EMPTY:
                continue
            if key == "time_spines":
                for spine in value:
                    at = f"time_spine:{spine['node_relation']['relation_name']}:{spine['primary_column']['name']}"
                    self.add(at)
                    for grain in spine.get("custom_granularities") or []:
                        self.add(f"{at}/custom_granularity:{grain['name'].lower()}")
            elif key == "time_spine_table_configurations":
                for spine in value:
                    self.add(
                        f"legacy_time_spine:{spine['location']}:{spine['column_name']}:{spine['grain']}"
                    )
            else:
                self.add(f"project/{key}")

    def saved_query(self, query: dict[str, Any]) -> None:
        at = f"saved_query:{query['name'].lower()}"
        self.add(at)
        self.rest(at, query, {"query_params", "exports"})
        params = query.get("query_params") or {}
        self.filters(at, params.get("where"))
        for key in ("metrics", "group_by", "order_by"):
            for item in params.get(key) or []:
                self.add(f"{at}/{key}:{item}")
        for key, value in params.items():
            if key not in ("where", "metrics", "group_by", "order_by") and value not in EMPTY:
                self.add(f"{at}/{key}")
        for export in query.get("exports") or []:
            self.add(f"{at}/export:{export['name']}")
