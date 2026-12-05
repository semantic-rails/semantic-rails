"""Package authoring health checks — backs ``parse-config`` and ``check``.

Loads a package, runs schema checks, and probes warehouse reachability
where requested. :func:`parse_config_report` is the CLI's
``parse-config`` entry; :func:`validate_config_report` extends it with
the runtime compile-time verifier so authoring CI can fail on the same
errors production would raise.
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

from . import operators
from .ast import NormalizedQuery
from .compiler import (
    NonAdditiveRefusal,
    _collect_conversion_exprs,
    _conversion_sources,
    _requires_query_time,
    compile_query,
)
from .compiler_parts.sql_lowering import _stock_clock_key_gap, _stock_snapshot_refusal
from .compiler_parts.temporal import _expr_leaf_temporal_role_sets
from .config import (
    SEED_KIND_EXTERNAL,
    get_package_path,
    load_package_config,
    package_root_for_source,
)
from .config_parts.shape_checks import _VALID_COMPILED_DIMENSION_KINDS, add_error
from .diagnostics import (
    filter_value_miss,
    object_id_suggestions,
    recovery_hints_for_error,
    semantic_issue,
)
from .dialects import (
    connection_option_errors,
    snowflake_adbc_connect_errors,
    snowflake_native_direct_connect_errors,
    supported_warehouses,
    warehouse_connector,
)
from .errors import SemanticLayerError
from .expressions import (
    AggregateExpr,
    ConversionExpr,
    MetricPredicateExpr,
    _opaque_expression_data,
    expr_to_dict,
    parse_semantic_expression,
    resolve_filter_dimension,
)
from .lookalike_models import lookalike_warnings
from .meta_contract import validate_meta_payload
from .metadata import _default_time_spec_for_metric
from .metadata_parts.valid_values import max_valid_values_limit, valid_values_payload
from .package_snapshot import LoadedPackageSnapshot, capture_package_source, load_package_snapshot
from .registry import Registry
from .route_census import package_queries, route_census
from .runtime import Runtime, runtime_request_scope
from .segments import build_segment_query, normalize_segment
from .semantic_collisions import semantic_collision_warnings
from .untimed_measures import untimed_warnings
from .yaml_loader import YamlAliasError
from .yaml_loader import safe_load as yaml_safe_load

ProgressFn = Callable[[str], None]


def _connection_options_from_mapping(
    connection: dict[str, Any], path: str, errors: list[str]
) -> dict[str, Any]:
    options: dict[str, Any] = {}
    raw_options = connection.get("options", {}) or {}
    if raw_options:
        option_mapping = expect_mapping(raw_options, f"{path}.options", errors)
        if option_mapping is not None:
            options.update(option_mapping)
    for key, value in connection.items():
        if key not in {"kind", "name", "options"}:
            options.setdefault(str(key), value)
    return options


@dataclass(frozen=True)
class PackageReference:
    source_path: str
    package_id: str = ""

    @property
    def package_root(self) -> str:
        return package_root_for_source(self.source_path)

    @property
    def display_name(self) -> str:
        return self.package_id or self.source_path


def resolve_package_reference(*, package_id: str = "", path: str = "") -> PackageReference:
    package_id = str(package_id or "").strip()
    path = str(path or "").strip()
    if bool(package_id) == bool(path):
        raise SemanticLayerError("INVALID_CONFIG", "Provide exactly one of --package or --path")
    if package_id:
        return PackageReference(source_path=get_package_path(package_id), package_id=package_id)
    source_path = os.path.abspath(path)
    if not os.path.exists(source_path):
        raise SemanticLayerError("INVALID_CONFIG", f"Config path '{path}' does not exist")
    return PackageReference(source_path=source_path)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load_yaml(path: Path) -> Any:
    return yaml_safe_load(read_text(path), path=path)


def expect_mapping(value: Any, path: str, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        add_error(errors, f"{path} must be a mapping")
        return None
    return value


def expect_list(value: Any, path: str, errors: list[str]) -> list[Any] | None:
    if not isinstance(value, list):
        add_error(errors, f"{path} must be a list")
        return None
    return value


def _load_yaml_safe(path: Path, errors: list[str]) -> Any:
    try:
        return load_yaml(path)
    except yaml.YAMLError as exc:
        add_error(errors, f"{path}: invalid YAML: {exc}")
    except OSError as exc:
        add_error(errors, f"{path}: could not read file: {exc}")
    return None


def _load_model_file(path: Path, errors: list[str]) -> tuple[list[dict[str, Any]], Any]:
    raw = _load_yaml_safe(path, errors)
    root = expect_mapping(raw, path.as_posix(), errors)
    if root is None:
        return [], raw
    if "models" in root:
        models = expect_mapping(root.get("models"), f"{path}.models", errors)
        if models is None:
            return [], raw
        out: list[dict[str, Any]] = []
        for model_id, model_raw in models.items():
            model = expect_mapping(model_raw, f"{path}.models.{model_id}", errors)
            if model is not None:
                out.append(model)
        return out, raw
    model = expect_mapping(root.get("model", root), f"{path}.model", errors)
    return ([model] if model is not None else []), raw


def _load_relation_file(path: Path, errors: list[str]) -> tuple[dict[str, dict[str, Any]], Any]:
    raw = _load_yaml_safe(path, errors)
    root = expect_mapping(raw, path.as_posix(), errors)
    if root is None:
        return {}, raw
    if "relations" in root:
        relations = expect_mapping(root.get("relations"), f"{path}.relations", errors)
        return (
            {str(key): dict(value or {}) for key, value in dict(relations or {}).items()}
            if relations is not None
            else {},
            raw,
        )
    relation = expect_mapping(root.get("relation", root), f"{path}.relation", errors)
    if relation is None:
        return {}, raw
    relation_id = str(relation.get("id", path.stem))
    return {relation_id: relation}, raw


def _candidate_package_id(source_path: Path) -> str:
    return source_path.name if source_path.is_dir() else source_path.stem


def validate_runtime_package(path: Path) -> list[str]:
    errors: list[str] = []
    source_path = Path(path)
    if not source_path.exists():
        add_error(errors, f"missing runtime package: {source_path}")
        return errors

    if source_path.is_dir():
        return _validate_runtime_package_dir(source_path)
    return _validate_runtime_package_file(source_path)


def _validate_runtime_package_file(source_path: Path) -> list[str]:
    errors: list[str] = []
    raw = _load_yaml_safe(source_path, errors)
    if expect_mapping(raw, source_path.as_posix(), errors) is None:
        return errors
    try:
        config = load_package_config(str(source_path))
    except Exception as exc:
        return _load_failure(errors, source_path, exc)
    errors.extend(_compiled_package_errors(config, source_path))
    return errors


def _load_failure(errors: list[str], path: Path, exc: Exception) -> list[str]:
    """The authoring errors loading refused the package for, one per line, or the failure."""
    if isinstance(exc, YamlAliasError):
        raise exc
    if isinstance(exc, SemanticLayerError) and exc.details.get("errors"):
        errors.extend(exc.details["errors"])
    else:
        add_error(errors, f"{path}: failed to load package config: {exc}")
    return errors


def _schema_version(package_root: dict[str, Any]) -> Any:
    """schema_version as the loader reads it, which also accepts "1"."""
    try:
        return int(package_root.get("schema_version", 0))
    except (TypeError, ValueError, OverflowError):
        return package_root.get("schema_version")


def _validate_runtime_package_dir(path: Path) -> list[str]:
    errors: list[str] = []
    package_yml = path / "package.yml"
    if not package_yml.exists():
        add_error(errors, f"{package_yml} is missing")
        return errors

    package_root = expect_mapping(
        _load_yaml_safe(package_yml, errors), package_yml.as_posix(), errors
    )
    if package_root is None:
        return errors
    schema_version = _schema_version(package_root)
    if schema_version == 1:
        graph_yml = path / "graph.yml"
        models_dir = path / "models"
        if not graph_yml.exists():
            # A directory holding only package.yml is usually a single-file
            # package (e.g. `semantic-rails init` output) loaded with the
            # directory form by mistake — point at the single-file form.
            add_error(
                errors,
                f"{graph_yml} is missing — found a single-file {package_yml}; "
                f"pass --path {package_yml} to load it",
            )
            return errors
        if not models_dir.is_dir():
            add_error(errors, f"{models_dir} is missing")
            return errors
        errors.extend(_validate_split_package(path, package_root, graph_yml, models_dir))

    try:
        config = load_package_config(str(path))
    except Exception as exc:
        return _load_failure(errors, path, exc)

    if schema_version == 1 and config.package.package_id != path.name:
        add_error(
            errors,
            f"{path}: compiled package ID {config.package.package_id!r} does not match {path.name!r}",
        )
    errors.extend(_compiled_package_errors(config, path))
    return errors


def _validate_split_package(
    path: Path, package_root: dict[str, Any], graph_yml: Path, models_dir: Path
) -> list[str]:
    errors: list[str] = []
    if _schema_version(package_root) != 1:
        add_error(errors, f"{path / 'package.yml'}: schema_version must be 1")
    package = expect_mapping(package_root.get("package"), f"{path / 'package.yml'}.package", errors)
    if package is None:
        return errors
    if package.get("id") != path.name:
        add_error(
            errors, f"{path / 'package.yml'}: package.id must equal directory name {path.name!r}"
        )
    warehouse = str(package.get("warehouse", "duckdb") or "duckdb").strip().lower()
    connector = warehouse_connector(warehouse)
    if connector is None:
        add_error(
            errors,
            f"{path / 'package.yml'}: package.warehouse must be one of {', '.join(supported_warehouses())}",
        )
        connector = warehouse_connector("duckdb")
    if (
        connector
        and connector.requires_default_db
        and not str(package.get("default_db", "")).strip()
    ):
        add_error(
            errors, f"{path / 'package.yml'}: duckdb packages must declare package.default_db"
        )
    if connector and connector.requires_seed:
        seed = expect_mapping(package.get("seed"), f"{path / 'package.yml'}.package.seed", errors)
        if seed is not None:
            seed_kind = str(seed.get("kind", "")).strip()
            if not seed_kind:
                add_error(
                    errors,
                    f"{path / 'package.yml'}: duckdb packages must declare package.seed.kind",
                )
            if seed_kind == SEED_KIND_EXTERNAL:
                if str(seed.get("source", "")).strip() or str(seed.get("post_sql", "")).strip():
                    add_error(
                        errors,
                        f"{path / 'package.yml'}: package.seed.kind 'external' takes no "
                        "source or post_sql",
                    )
            elif not str(seed.get("source", "")).strip():
                add_error(
                    errors,
                    f"{path / 'package.yml'}: duckdb packages must declare package.seed.source",
                )
    if connector and connector.connection_kinds:
        connection = expect_mapping(
            package.get("connection"), f"{path / 'package.yml'}.package.connection", errors
        )
        if connection is not None:
            connection_kind = str(connection.get("kind", "")).strip()
            if connection_kind not in connector.connection_kinds:
                add_error(
                    errors,
                    f"{path / 'package.yml'}: {warehouse} packages must declare package.connection.kind in [{', '.join(connector.connection_kinds)}]",
                )
            connection_options = _connection_options_from_mapping(
                connection, f"{path / 'package.yml'}.package.connection", errors
            )
            for option_error in connection_option_errors(
                warehouse, connection_kind, connection_options
            ):
                add_error(
                    errors,
                    f"{path / 'package.yml'}: {warehouse} package.connection has invalid options: {option_error}",
                )
            connection_name = str(connection.get("name", "")).strip()
            if (
                warehouse == "snowflake"
                and connection_kind == "snowflake_cli"
                and not connection_name
            ):
                add_error(
                    errors,
                    f"{path / 'package.yml'}: snowflake_cli packages must declare package.connection.name",
                )
            elif (
                warehouse == "snowflake"
                and connection_kind == "snowflake_native"
                and not connection_name
            ):
                for direct_error in snowflake_native_direct_connect_errors(connection_options):
                    add_error(
                        errors,
                        f"{path / 'package.yml'}: {warehouse} package.connection has invalid options: {direct_error}",
                    )
            elif warehouse == "snowflake" and connection_kind == "snowflake_adbc":
                if connection_name:
                    add_error(
                        errors,
                        f"{path / 'package.yml'}: snowflake_adbc does not support package.connection.name",
                    )
                for adbc_error in snowflake_adbc_connect_errors(connection_options):
                    add_error(
                        errors,
                        f"{path / 'package.yml'}: {warehouse} package.connection has invalid options: {adbc_error}",
                    )
            elif connector.requires_connection_name and not connection_name:
                add_error(
                    errors,
                    f"{path / 'package.yml'}: {warehouse} packages must declare package.connection.name",
                )
    elif connector:
        connection = package.get("connection")
        if isinstance(connection, dict) and str(connection.get("kind", "")).strip():
            add_error(
                errors,
                f"{path / 'package.yml'}: {warehouse} packages do not support package.connection.kind '{connection.get('kind')}'",
            )
        elif isinstance(connection, dict) and _connection_options_from_mapping(
            connection, f"{path / 'package.yml'}.package.connection", errors
        ):
            add_error(
                errors,
                f"{path / 'package.yml'}: {warehouse} packages do not support package.connection options",
            )

    graph_root = expect_mapping(_load_yaml_safe(graph_yml, errors), graph_yml.as_posix(), errors)
    if graph_root is None:
        return errors
    graph = expect_mapping(graph_root.get("graph"), f"{graph_yml}.graph", errors)
    if graph is None:
        return errors
    entities = expect_mapping(graph.get("entities"), f"{graph_yml}.graph.entities", errors)
    if entities is None or not entities:
        add_error(errors, f"{graph_yml}.graph.entities must not be empty")
        return errors

    model_files = sorted([*models_dir.rglob("*.yml"), *models_dir.rglob("*.yaml")])
    if not model_files:
        add_error(errors, f"{models_dir} must contain model files")
        return errors

    models: dict[str, dict[str, Any]] = {}
    relations: dict[str, dict[str, Any]] = {}
    alias_docs: list[dict[str, Any]] = [package_root, graph_root]
    package_relations = package_root.get("relations")
    if isinstance(package_relations, dict):
        relations.update({str(key): dict(value or {}) for key, value in package_relations.items()})
    relations_yml = path / "relations.yml"
    if relations_yml.exists():
        raw_relations = _load_yaml_safe(relations_yml, errors)
        relation_root = expect_mapping(raw_relations, relations_yml.as_posix(), errors)
        if relation_root is not None:
            relation_rows = expect_mapping(
                relation_root.get("relations", relation_root), f"{relations_yml}.relations", errors
            )
            if relation_rows is not None:
                relations.update(
                    {str(key): dict(value or {}) for key, value in relation_rows.items()}
                )
    relations_dir = path / "relations"
    if relations_dir.is_dir():
        for relation_file in sorted(
            [*relations_dir.rglob("*.yml"), *relations_dir.rglob("*.yaml")]
        ):
            relation_entries, raw = _load_relation_file(relation_file, errors)
            if isinstance(raw, dict):
                alias_docs.append(raw)
            relations.update(relation_entries)
    relation_refs = set(relations)
    for key, relation in relations.items():
        relation_id = str(relation.get("id", key))
        relation_refs.add(relation_id)
        if relation_id.startswith("relation."):
            relation_refs.add(relation_id)
    for model_file in model_files:
        model_entries, raw = _load_model_file(model_file, errors)
        if isinstance(raw, dict):
            alias_docs.append(raw)
        for model in model_entries:
            model_id = str(model.get("id", "")).strip()
            model_path = (
                f"{model_file}.models.{model_id}"
                if isinstance(raw, dict) and "models" in raw
                else f"{model_file}.model"
            )
            if not model_id:
                add_error(errors, f"{model_file}: model.id is required")
                continue
            models[model_id] = model
            relation_ref = str(model.get("relation", "") or "").strip()
            if not relation_ref:
                add_error(
                    errors,
                    f"{model_path}.relation must be declared",
                )
            elif relation_ref.startswith("relation.") or relation_ref in relation_refs:
                relation_refs.add(relation_ref)
            # A model lists its entities under `entities:`, and the loader derives its keys
            # from them.
            if "entities" not in model:
                add_error(errors, f"{model_path} must list its entities under entities:")

    for entity_id, entity in entities.items():
        entity_path = f"{graph_yml}.graph.entities.{entity_id}"
        mapping = expect_mapping(entity, entity_path, errors)
        if mapping is None:
            continue
        entity_key = expect_list(mapping.get("key"), f"{entity_path}.key", errors)
        if entity_key is not None and not entity_key:
            add_error(errors, f"{entity_path}.key must not be empty")
        model_id = str(mapping.get("model", "")).strip()
        if model_id not in models:
            add_error(
                errors, f"{entity_path}.model {model_id!r} does not resolve to a declared model"
            )

    if any("aliases" in doc for doc in alias_docs if isinstance(doc, dict)):
        add_error(errors, f"{path}: package authoring should not use a top-level aliases registry")

    return errors


def _no_metrics_message(config) -> str:
    """The refusal of a package with no metrics, with the shortest entry that adds one."""
    message = (
        "the package declares no metrics, and needs at least one: add an entry under metrics: "
        "(a file in metrics/)"
    )
    if not config.measures:
        return message
    measure = config.measures[0]
    entry = {
        "kind": "aggregate",
        "measure": measure.id,
        "value_type": measure.value_type or "number",
        "description": measure.label or measure.id,
    }
    key = measure.id.rpartition(".")[2]
    shortest = yaml.safe_dump({key: entry}, default_flow_style=True, sort_keys=False, width=1000)
    return f"{message}, for example `metrics: {shortest.strip()}`"


def _compiled_package_errors(config, source_path: Path) -> list[str]:
    errors: list[str] = []
    if not config.entities:
        add_error(errors, f"{source_path}: compiled package must declare entities")
    if not config.measures:
        add_error(errors, f"{source_path}: compiled package must declare measures")
    if not config.metric_recipes:
        add_error(errors, f"{source_path}: {_no_metrics_message(config)}")

    for measure in config.measures:
        prefix = f"{source_path}: public measure {measure.id}"
        if not str(measure.description or "").strip():
            add_error(errors, f"{prefix} must declare a description")
        if not list(measure.topics or []):
            add_error(errors, f"{prefix} must declare topics")

    measure_metric_ids = {
        f"metric.{(measure.name or measure.id.split('measure.', 1)[-1])}"
        for measure in config.measures
    }
    for recipe in config.metric_recipes:
        if recipe.id in measure_metric_ids and recipe.kind in {"aggregate", "semi_additive"}:
            continue
        prefix = f"{source_path}: curated metric {recipe.id}"
        if not str(recipe.description or "").strip():
            add_error(errors, f"{prefix} must declare a description")
        if not list(recipe.topics or []):
            add_error(errors, f"{prefix} must declare topics")

    # Enum check on compiled dimensions: catches monolithic packages and
    # any path that bypasses the raw-YAML split-package walk above.
    # `_map_dimension_kind` falls back to "string" for unknown values, so
    # without this check `kind: catagorical` would silently be stored as
    # `semantic_kind="catagorical"`, `data_type="string"`. `id` is the
    # auto-key kind and not user-authored under v1.
    valid_dim_kinds = _VALID_COMPILED_DIMENSION_KINDS | {"id"}
    entity_kind_by_id = {row.id: row.kind for row in config.entities}
    for dimension in config.dimensions:
        semantic_kind = str(dimension.semantic_kind or "").strip().lower()
        if not semantic_kind:
            continue
        if semantic_kind not in valid_dim_kinds:
            add_error(
                errors,
                f"{source_path}: dimension {dimension.id} has unknown kind "
                f"{dimension.semantic_kind!r}. Valid kinds: "
                f"{', '.join(sorted(_VALID_COMPILED_DIMENSION_KINDS))}.",
            )
            continue
        # Date/timestamp dimensions are reserved for calendar entities
        # (kind: time). On any other entity they're an authoring error:
        # user-facing models should declare time columns under `times:`.
        # The auto-generated paired DimensionConfig from a `times:` block
        # is skipped via the temporal-role lookup.
        if semantic_kind in {"date", "timestamp", "datetime", "time"}:
            owner_kind = entity_kind_by_id.get(dimension.entity, "")
            is_temporal_paired = any(
                role.dimension == dimension.id for role in config.temporal_roles
            )
            if owner_kind != "time" and not is_temporal_paired:
                add_error(
                    errors,
                    f"{source_path}: dimension {dimension.id} has temporal kind "
                    f"{dimension.semantic_kind!r} on a non-time entity. "
                    f"Declare date/timestamp columns under `times:` (not "
                    f"`dimensions:`) so they get a temporal role with grain "
                    f"support and timezone handling.",
                )

    _check_disallowed_names(config, source_path, errors)

    return [*errors, *_reference_errors(config, source_path)]


def _check_disallowed_names(config, source_path: Path, errors: list[str]) -> None:
    """Reject dimensions/measures whose name or column matches an entity's
    `disallowed_names:` list. The escape hatch is to use `expr:` to derive
    the column under a non-disallowed name.
    """
    disallowed_by_entity: dict[str, set[str]] = {}
    for entity in config.entities:
        names = {
            str(name).strip().lower()
            for name in (entity.disallowed_names or [])
            if str(name).strip()
        }
        if names:
            disallowed_by_entity[entity.id] = names

    if not disallowed_by_entity:
        return

    def _check(entity_id: str, name: str, column: str, kind: str, obj_id: str) -> None:
        banned = disallowed_by_entity.get(entity_id)
        if not banned:
            return
        offenders: list[str] = []
        if str(name or "").strip().lower() in banned:
            offenders.append(f"name {name!r}")
        if str(column or "").strip().lower() in banned:
            offenders.append(f"column {column!r}")
        if offenders:
            add_error(
                errors,
                f"{source_path}: {kind} {obj_id} on entity {entity_id} uses disallowed "
                f"{', '.join(offenders)} (entity disallows {sorted(banned)}). "
                f"Rename or use `expr:` to alias the underlying column.",
            )

    for dim in config.dimensions:
        _check(dim.entity, dim.name, dim.column, "dimension", dim.id)
    for measure in config.measures:
        # A measure's "column" surface is its expr when the expression is a bare
        # column reference; otherwise only the name is checked.
        column = ""
        expr = getattr(measure, "expr", None)
        if expr is not None and type(expr).__name__ == "ColumnRefExpr":
            column = str(getattr(expr, "column", "") or "")
        _check(measure.entity, measure.name, column, "measure", measure.id)


def _reference_errors(config, source_path: Path) -> list[str]:
    """References that don't resolve, or can't be served as written: segments and metrics."""
    return [
        *_segment_reference_errors(config, source_path),
        *_metric_reference_errors(config, source_path),
        *_metric_time_role_errors(config, source_path),
        *_conversion_window_errors(config, source_path),
    ]


def _metric_reference_errors(config, source_path: Path) -> list[str]:
    """Metrics that name a measure or metric the package doesn't define.

    The loader keeps a reference it can't resolve as written, so such a package
    parsed and every query of the metric failed with ``Unknown measure``.
    """
    known = {
        "measure": {row.id for row in config.measures},
        "metric": {row.id for row in config.metric_recipes},
    }
    errors: dict[str, None] = {}  # A reference repeated in one metric is reported once.

    def visit(node: Any, metric_id: str) -> None:
        if isinstance(node, list):
            for child in node:
                visit(child, metric_id)
        if not isinstance(node, dict):
            return
        for key, child in node.items():
            if _opaque_expression_data(node, key):
                continue
            # An empty reference names nothing; a scoped predicate then reads its `input`.
            if (
                key in known
                and isinstance(child, str)
                and child.strip()
                and child not in known[key]
            ):
                hints = [row for row in object_id_suggestions(config, child) if row in known[key]]
                message = f"{source_path}: metric {metric_id} references unknown {key} {child!r}"
                errors[message + (f"; did you mean {hints[0]!r}?" if hints else "")] = None
            else:
                visit(child, metric_id)

    for recipe in config.metric_recipes:
        visit(expr_to_dict(recipe.expression), recipe.id)
    return list(errors)


def _metric_time_role_errors(config, source_path: Path) -> list[str]:
    """Metrics whose temporal_role isn't the clock of any of their measures.

    Such a metric still answers: every leaf falls back to its own clock
    (``REWRITE_APPLIED``, ``metric_time_alignment``), but the result is labeled with
    the declared role. A metric that mixes clocks is fine as long as one of its
    measures has the declared one; the planner aligns a measure with a single clock
    on purpose, but refuses one with several clocks, none of them the declared one. A
    conversion is timed by its base operand, as at query time.
    """
    errors: list[str] = []
    # An unknown role is a different mistake: the probes reject it (INVALID_TEMPORAL_ROLE).
    known = {row.id for row in config.temporal_roles}
    query = NormalizedQuery(version=1, select=[])
    for recipe in config.metric_recipes:
        role = str(recipe.temporal_role or "")
        if role not in known:
            continue
        expression = recipe.expression
        if isinstance(expression, ConversionExpr):
            expression = expression.base
        try:
            leaves = _expr_leaf_temporal_role_sets(expression, config, query)
        except SemanticLayerError as exc:
            if exc.details.get("metric_recipe_cycle"):
                add_error(errors, f"{source_path}: metric {recipe.id}: {exc}")
            continue  # Other unresolved expressions fail the compile probes.
        clocks = set().union(*leaves)
        if clocks and role not in clocks:
            add_error(
                errors,
                f"{source_path}: metric {recipe.id} has temporal_role {role!r}, but its "
                f"measures are timed by {', '.join(sorted(clocks))}: queries bucket them by that "
                f"clock and label the result {role!r}. Set temporal_role to one of those.",
            )
            continue
        conversions: list[ConversionExpr] = []
        _collect_conversion_exprs(recipe.expression, config, conversions)
        if conversions:
            continue  # Conversion operands keep their own clock rules.
        for leaf in dict.fromkeys(frozenset(leaf) for leaf in leaves):
            if len(leaf) > 1 and role not in leaf:
                add_error(
                    errors,
                    f"{source_path}: metric {recipe.id} has temporal_role {role!r}, but one of "
                    f"its measures is timed by {', '.join(sorted(leaf))} instead, so queries on "
                    f"{role!r} are refused. Give that measure the clock {role!r}.",
                )
    return errors


def _conversion_window_errors(config, source_path: Path) -> list[str]:
    """Conversion metrics whose window can never apply, which queries refuse.

    Other operand problems depend on the query and are left to the compile probes.
    """
    errors: list[str] = []
    query = NormalizedQuery(version=1, select=[])
    for recipe in config.metric_recipes:
        expression = recipe.expression
        if not isinstance(expression, ConversionExpr):
            continue
        try:
            for operand in (expression.base, expression.converted):
                _expr_leaf_temporal_role_sets(operand, config, query)  # A recipe cycle raises.
            _conversion_sources(expression, config, query)
        except SemanticLayerError as exc:
            if exc.details.get("conversion_single_event"):
                add_error(errors, f"{source_path}: metric {recipe.id}: {exc}")
    return errors


def _segment_reference_errors(config, source_path: Path) -> list[str]:
    """Reject segments that the catalog and segment surfaces cannot serve.

    The loader keeps an unresolved segment ``entity`` as written, so a typo
    such as ``entity.jaffle.customer`` (for ``entity.jaffle_customer``) still
    loads. Catalog, inspect and segment-validate/explain/preview then fail on
    every request. Each segment must name known entities, pass the
    ``normalize_segment`` check that catalog runs, and compile the query that
    ``segment-validate`` derives from it.
    """
    errors: list[str] = []
    if not config.segments:
        return errors
    from difflib import get_close_matches

    entity_ids = {entity.id for entity in config.entities}
    # Ways an author may spell an entity, each mapped to the id to suggest,
    # weakest first so a stronger spelling wins a collision. A label that
    # several entities share is left out.
    label_counts = Counter(entity.label.lower() for entity in config.entities)
    candidates = [
        *((e.label, e.id) for e in config.entities if label_counts[e.label.lower()] == 1),
        *((e.name, e.id) for e in config.entities),
        *((e.id.removeprefix("entity."), e.id) for e in config.entities),
        *((e.id, e.id) for e in config.entities),
    ]
    spellings = {spelling.lower(): entity_id for spelling, entity_id in candidates if spelling}

    def _unknown_entity(ref: str) -> str:
        hints = get_close_matches(ref.lower(), sorted(spellings), n=1, cutoff=0.6)
        return f"unknown entity {ref!r}" + (
            f"; did you mean {spellings[hints[0]]!r}?" if hints else ""
        )

    registry = Registry(config)
    for segment in config.segments:
        prefix = f"{source_path}: segment {segment.id}"
        # The loader maps the segment's own entity key or name to an id;
        # membership predicates are compiled as written, so they need ids.
        unknown: list[str] = []
        if not segment.entity:
            unknown.append("must declare an entity")
        elif segment.entity not in entity_ids:
            unknown.append(f"targets {_unknown_entity(segment.entity)}")
        for ref in dict.fromkeys(_metric_predicate_entities(segment.metric_filters)):
            if ref not in entity_ids:
                unknown.append(f"membership references {_unknown_entity(ref)}")
        for message in unknown:
            add_error(errors, f"{prefix} {message}")
        if unknown:
            continue
        # Report, never raise: the expression parser still raises plain
        # ValueError/TypeError for some malformed values (a non-numeric window).
        try:
            normalized = normalize_segment(config, segment.id)
            query = build_segment_query(normalized, include_preview_dimensions=True)
        except Exception as exc:
            failure = _describe_segment_failure(exc, with_details=True)
            add_error(errors, f"{prefix} is invalid {failure}")
            continue
        try:
            compile_query(config, registry, query)
        except Exception as exc:
            add_error(errors, f"{prefix} query does not compile {_describe_segment_failure(exc)}")
    return errors


def _describe_segment_failure(exc: Exception, *, with_details: bool = False) -> str:
    """``(CODE): message``, optionally with the scalar details the message doesn't name.

    ``normalize_segment``'s messages omit the offending object and its details
    carry it (for example the preview dimension and the entity it belongs to);
    compiler messages name it, and their details are guidance for API callers.
    """
    if not isinstance(exc, SemanticLayerError):
        return f"({type(exc).__name__}): {exc}"
    message = str(exc)
    details = ", ".join(
        f"{key}={value}"
        for key, value in sorted(exc.details.items())
        if with_details
        and key != "segment_id"
        and isinstance(value, str | int | float | bool)
        and str(value) not in message
    )
    return f"({exc.code}): {message}" + (f" [{details}]" if details else "")


def _metric_predicate_entities(metric_filters: list[Any]) -> list[str]:
    """Entity refs of the ``metric_predicate`` nodes in segment membership filters.

    Each filter is parsed as the compiler parses it, so literal payloads stay
    data; a filter that doesn't parse is left for the compile check to report.
    """
    refs: list[str] = []
    for item in metric_filters:
        try:
            expression = parse_semantic_expression(item.get("expression") or {}, context="query")
        except Exception:
            continue
        refs.extend(
            node.entity
            for node in _expression_nodes(expression)
            if isinstance(node, MetricPredicateExpr) and node.entity
        )
    return refs


def _expression_nodes(node: Any) -> Iterator[Any]:
    """Every node of a parsed expression tree, depth first."""
    if is_dataclass(node) and not isinstance(node, type):
        yield node
        for node_field in fields(node):
            yield from _expression_nodes(getattr(node, node_field.name))
    elif isinstance(node, list | tuple):
        for item in node:
            yield from _expression_nodes(item)


REVIEW_METADATA_FIELDS = ("owner_team", "review_priority", "change_risk")


def review_metadata_advisories(config) -> list[dict[str, Any]]:
    """One ``REVIEW_METADATA_MISSING`` advisory per public measure or curated metric that
    lacks review metadata (``meta.owner_team``, ``meta.review_priority``, ``meta.change_risk``).

    Review metadata matters when a package is promoted, so only the promotion check reports
    it; parse and validate leave it out so day-one warnings name what changes answers.
    """
    advisories: list[dict[str, Any]] = []
    measure_metric_ids = {
        f"metric.{(measure.name or measure.id.split('measure.', 1)[-1])}"
        for measure in config.measures
    }
    objects = [("public measure", measure) for measure in config.measures] + [
        ("curated metric", recipe)
        for recipe in config.metric_recipes
        if not (recipe.id in measure_metric_ids and recipe.kind in {"aggregate", "semi_additive"})
    ]
    for kind, obj in objects:
        meta = dict(getattr(obj, "meta", {}) or {})
        missing = [
            f"meta.{name}"
            for name in REVIEW_METADATA_FIELDS
            if not str(meta.get(name, "") or "").strip()
        ]
        if missing:
            advisories.append(
                _error_payload(
                    "REVIEW_METADATA_MISSING",
                    f"{kind} {obj.id} should declare {', '.join(missing)}",
                    details={"object_id": obj.id, "missing": missing},
                )
            )
    return advisories


def _package_relative(message: str, source_path: str) -> str:
    """``message`` with the package directory it starts with written from where the user
    stands: relative to the current directory when the package lies under it
    (``semantic_rails/jaffle/models/x.yml: text`` from a dbt root, where ``models/`` is
    dbt's own folder), else relative to the package (``<package>: text`` becomes ``text`` and
    ``<package>/models/x.yml: text`` becomes ``models/x.yml: text``). Paths later in the
    message (a command to run, say) stay as written."""
    root = str(source_path or "").rstrip("/\\")
    if not root:
        return message
    if os.path.isfile(root):
        root = os.path.dirname(root)
    try:
        cwd = os.path.realpath(os.getcwd())
        # A client may start a server in the filesystem root: that is no place a user stands.
        shown = os.path.relpath(os.path.realpath(root), cwd) if os.path.dirname(cwd) != cwd else ""
    except (OSError, ValueError):  # no current directory, or another drive
        shown = ""
    under_cwd = shown not in {"", os.curdir} and shown.split(os.sep)[0] != os.pardir
    for base in dict.fromkeys((root, os.path.abspath(root), os.path.realpath(root))):
        if message.startswith(f"{base}: "):
            rest = message[len(base) + 2 :]
            return f"{shown}: {rest}" if under_cwd else rest
        for separator in dict.fromkeys((os.sep, "/")):
            if message.startswith(f"{base}{separator}"):
                rest = message[len(base) + 1 :]
                return f"{shown}{os.sep}{rest}" if under_cwd else rest
    return message


def _compiled_package_warnings(
    config, source_path: Path, *, census: dict[str, list[dict[str, Any]]]
) -> list[str | dict[str, Any]]:
    warnings: list[str | dict[str, Any]] = []
    if not list(config.package.environments or []):
        warnings.append(f"{source_path}: package does not declare package.environments")
    first_by_definition: dict[str, str] = {}
    for measure in config.measures:
        prefix = f"{source_path}: public measure {measure.id}"
        # Same rows and value on the same default clock; other clocks may differ.
        definition = json.dumps(
            [
                measure.entity,
                measure.measure_class,
                measure.default_aggregation,
                measure.default_temporal_role or [*measure.compatible_temporal_roles, ""][0],
                expr_to_dict(measure.expr),
                sorted(
                    policy.id
                    for policy in config.semantic_policies
                    if policy.kind == "metric_constraint" and measure.id in policy.object_ids
                ),
            ],
            sort_keys=True,
            default=str,
        )
        twin = first_by_definition.setdefault(definition, measure.id)
        if twin != measure.id:
            warnings.append(
                f"{prefix} duplicates {twin} (same entity, expression, aggregation and default "
                "clock). Keep one, give it every clock the other has, and point anything that "
                "reads the other at it."
            )
        for warning in list(getattr(measure, "authoring_warnings", []) or []):
            warnings.append(f"{prefix}: {warning}")
        if stock_warning := _stock_key_warning(prefix, measure, config):
            warnings.append(stock_warning)
        if not str(getattr(measure, "default_temporal_role", "") or "").strip() and list(
            measure.compatible_temporal_roles or []
        ):
            warnings.append(f"{prefix} should declare default_temporal_role explicitly")
    contract = getattr(config, "meta_contract", {}) or {}
    if contract:
        for measure in config.measures:
            warnings.extend(
                validate_meta_payload(
                    contract,
                    "measure",
                    dict(getattr(measure, "meta", {}) or {}),
                    path=f"{source_path}: measure {measure.id}",
                )
            )
        for recipe in config.metric_recipes:
            warnings.extend(
                validate_meta_payload(
                    contract,
                    "metric",
                    dict(getattr(recipe, "meta", {}) or {}),
                    path=f"{source_path}: metric {recipe.id}",
                )
            )
        for relation in getattr(config, "relations", []) or []:
            warnings.extend(
                validate_meta_payload(
                    contract,
                    "relation",
                    dict(getattr(relation, "meta", {}) or {}),
                    path=f"{source_path}: relation {relation.id}",
                )
            )
    warnings.extend(semantic_collision_warnings(config, source_path))
    warnings.extend(lookalike_warnings(config, source_path))
    warnings.extend(untimed_warnings(config, source_path))
    warnings.extend(
        _error_payload(
            "ROW_FILTER_SCOPED_BY_ROLE",
            f"{source_path}: row filter {policy.id} applies only to requests with one of the "
            f"roles {list(policy.roles)}, so every other request reads all of its relation's "
            "rows. Drop roles: to filter every request, and list the roles that may read every "
            "row in unless_roles.",
            details={"policy_id": policy.id, "roles": list(policy.roles)},
        )
        for policy in config.semantic_policies
        if policy.kind == "row_filter" and policy.roles
    )
    from .row_filter_visibility import coverage_report

    warnings.extend(
        _error_payload(
            "ROW_FILTER_COVERAGE",
            f"{source_path}: row filter {row['policy_id']} filters {row['filtered']} and "
            f"reaches {row['covered']} through their owners. Under it, "
            + (
                f"{row['uncovered']} are held (no filter reaches them; list one in shared: "
                "to let every filtered caller read all of its rows); "
                if row["uncovered"]
                else ""
            )
            + (
                f"{sorted(row['unsupported'])} are refused (decide their route with a "
                "graph.path_preferences row, or give them one owner)."
                if row["unsupported"]
                else "every other model is answered."
            ),
            details=row,
        )
        for row in coverage_report(config)
        if row["uncovered"] or row["unsupported"]
    )
    if undecided := _undecided_routes_warning(census, source_path):
        warnings.append(undecided)
    warnings.extend(
        semantic_issue(
            code="ROUTE_PASS_THROUGH",
            message=row["message"],
            severity="warning",
            stage="planning",
            details=row["details"],
            object_ids=[row["source_entity"], row["target_entity"]],
        )
        for row in census["pass_through"]
        # A route no query of the package walks is disclosed in the answer that reads it.
        if row["needed_by"]
    )
    return warnings


def _undecided_routes_warning(
    census: dict[str, list[dict[str, Any]]], source_path: Path
) -> dict[str, Any] | None:
    """One warning for the undecided pairs the package's own queries walk (``needed_by``):
    those queries are refused until a route is recorded. A pair none of them walks needs
    nothing now: a question that needs it asks which route it means."""
    needed = [row for row in census["undecided"] if row["needed_by"]]
    if not needed:
        return None
    pairs = [
        {key: row[key] for key in ("source_entity", "target_entity", "needed_by")} for row in needed
    ]
    named = [
        f"{pair['source_entity']} -> {pair['target_entity']} for {pair['needed_by'][0]}"
        for pair in pairs[:5]
    ]
    if len(pairs) > len(named):
        named.append(f"{len(pairs) - len(named)} more")
    unwalked = len(census["undecided"]) - len(needed)
    first = needed[0]["details"].get("clarification", {}).get("options", [])
    return _error_payload(
        "ROUTES_UNDECIDED",
        f"{source_path}: {len(pairs)} of the entity pairs that the package's own metrics, "
        f"examples or tests walk {'has' if len(pairs) == 1 else 'have'} two or more routes and "
        f"no recorded route ({', '.join(named)}), so those queries are refused as "
        "AMBIGUOUS_PATH. Record the route each pair means as a graph.path_preferences row: the "
        "decision of one of its options in route_census.undecided[*].details.clarification."
        + (
            f" The {unwalked} other undecided pairs need nothing now: a question that needs one "
            "is asked which route it means."
            if unwalked
            else ""
        ),
        details={
            "count": len(pairs),
            "pairs": pairs,
            # The rows that would decide the first pair, one per route: an author writes one.
            "first_pair_rows": [option["decision"] for option in first if "decision" in option],
            "unwalked": unwalked,
        },
    )


def _stock_key_warning(prefix: str, measure, config) -> dict[str, Any] | None:
    """One warning per stock whose key can't tell its snapshots apart; refusals win."""
    clocks = list(dict.fromkeys(measure.compatible_temporal_roles or []))
    refusals = [row for role in clocks if (row := _stock_snapshot_refusal(measure, role, config))]
    gap = next((row for role in clocks if (row := _stock_clock_key_gap(measure, role, config))), {})
    row = refusals[0] if refusals else gap
    if not row:
        return None
    if row.get("reason") == "series_holds_as_of_clock":
        refused = [refusal["temporal_role"] for refusal in refusals]
        return _error_payload(
            "STOCK_SERIES_HOLDS_AS_OF_CLOCK",
            f"{prefix} is a stock whose key {row['row_key']} holds the as_of_time clock "
            f"{row['clock_column']!r}: ordered by another clock, its series still holds that "
            "column, so each snapshot counts as its own series and a coarser grain sums them. "
            f"{row['fix']} Its queries on {refused} are refused.",
            details={**row, "refused_temporal_roles": refused},
        )
    outcome = (
        "Its queries are refused."
        if refusals
        else "Ignore this only if the table holds one row per series (current state)."
    )
    return _error_payload(
        "STOCK_SNAPSHOT_KEY_MISSING_CLOCK",
        f"{prefix} is a stock on the {row['clock_class']} clock {row['clock_column']!r}, but "
        f"its key {row['row_key']} doesn't contain that column: each key value counts as its "
        "own series, so if the table keeps several snapshots of a series, a coarser grain sums "
        f"them. {row['fix']} {outcome}",
        details=row,
    )


def _error_payload(
    code: str, message: str, *, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {"code": code, "message": message, "details": dict(details or {})}


def _package_payload(ref: PackageReference, config=None) -> dict[str, Any]:
    package_id = (
        config.package.package_id
        if config is not None
        else ref.package_id or _candidate_package_id(Path(ref.source_path))
    )
    return {"id": package_id, "source_path": ref.source_path}


def parse_config_report(
    ref: PackageReference, *, progress: ProgressFn | None = None
) -> tuple[dict[str, Any], Any | None]:
    report, snapshot = parse_snapshot_report(ref, progress=progress)
    return report, snapshot.config if snapshot else None


def parse_snapshot_report(
    ref: PackageReference, *, progress: ProgressFn | None = None
) -> tuple[dict[str, Any], LoadedPackageSnapshot | None]:
    if progress is not None:
        progress(f"Parsing package: {ref.display_name}")
    snapshot = None
    try:
        source = capture_package_source(ref.source_path)
        messages = validate_runtime_package(Path(ref.source_path))
        if not messages:
            from .row_filter_visibility import check_shared

            loaded = load_package_snapshot(ref.source_path)
            check_shared(loaded.config)
            snapshot = loaded
            if snapshot.source_fingerprint != source.fingerprint:
                messages.append(
                    "Package sources changed during validation; retry after writes complete."
                )
                snapshot = None
    except YamlAliasError:
        raise
    except SemanticLayerError as exc:
        messages = [str(exc)]
    warnings: list[dict[str, Any]] = []
    errors = [_error_payload("INVALID_CONFIG", message) for message in messages]
    config = None
    census: dict[str, list[dict[str, Any]]] | None = None
    if not errors:
        assert snapshot is not None
        config = snapshot.config
        census = route_census(
            config,
            queries=package_queries(config, ref.source_path),
            package=snapshot.source_fingerprint,
        )
        for warning in _compiled_package_warnings(config, Path(ref.source_path), census=census):
            if isinstance(warning, dict):
                warnings.append(dict(warning))
            else:
                warnings.append(_error_payload("AUTHORING_PROFILE_WARNING", warning))
    for row in [*warnings, *errors]:
        if isinstance(row.get("message"), str):
            row["message"] = _package_relative(row["message"], ref.source_path)
    report = {
        "ok": not errors,
        "package": _package_payload(ref, config),
        "summary": {
            "entities": len(config.entities) if config is not None else 0,
            "temporal_roles": len(config.temporal_roles) if config is not None else 0,
            "measures": len(config.measures) if config is not None else 0,
            "metric_recipes": len(config.metric_recipes) if config is not None else 0,
            "warnings": len(warnings),
            "errors": len(errors),
        },
        "warnings": warnings,
        "errors": errors,
    }
    if census is not None:
        report["route_census"] = census
    if snapshot is not None:
        report["package_hash"] = snapshot.source_fingerprint
        report["semantic_fingerprint"] = snapshot.semantic_fingerprint
    return report, snapshot


def _probe_query_for_measure(measure) -> dict[str, Any]:
    return {
        "version": 1,
        "select": [
            {
                "expression": {"measure": measure.id, "aggregation": measure.default_aggregation},
                "as": "probe_value",
            }
        ],
        "limit": 0,
    }


def _probe_query_for_metric(recipe, runtime: Runtime) -> dict[str, Any]:
    query = {
        "version": 1,
        "select": [{"expression": {"metric": recipe.id}, "as": "probe_value"}],
        "limit": 0,
    }
    if _requires_query_time(recipe.expression, runtime._config):
        query["time"] = _default_time_spec_for_metric(recipe, runtime)
    return query


@runtime_request_scope
def _run_probe(
    runtime: Runtime, *, kind: str, object_id: str, query: dict[str, Any], repair: bool
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        # At most two repairs: required policy grouping and a non-additive stored grain.
        for attempt in range(3):
            try:
                runtime.query_internal(query)
                break
            except SemanticLayerError as exc:
                if not repair:
                    raise
                missing = exc.dimensions if isinstance(exc, NonAdditiveRefusal) else []
                effects = exc.details.get("policy_effects", [])
                violations = exc.details.get("policy_violations", [])
                if (
                    exc.code == "POLICY_DENIED"
                    and effects
                    and all(row.get("kind") == "metric_constraint" for row in effects)
                    and violations
                    and all(
                        row.get("kind") in {"missing_required_group_by", "missing_required_where"}
                        for row in violations
                    )
                ):
                    if any(row["kind"] == "missing_required_where" for row in violations):
                        return {
                            "object_id": object_id,
                            "kind": kind,
                            "ok": True,
                            "skipped": True,
                            "reason": "Constrained probe: required_where needs an authored filter.",
                            "policy_effects": effects,
                            "query": query,
                            "timing_ms": round((time.perf_counter() - started) * 1000, 3),
                        }
                    missing = [field for row in violations for field in row["missing"]]
                grouping = list(query.get("group_by", []))
                repaired = list(dict.fromkeys([*grouping, *missing]))
                if repaired == grouping or attempt == 2:
                    raise
                query = {**query, "group_by": repaired}
        return {
            "object_id": object_id,
            "kind": kind,
            "ok": True,
            "query": query,
            "timing_ms": round((time.perf_counter() - started) * 1000, 3),
        }
    except SemanticLayerError as exc:
        result = {
            "object_id": object_id,
            "kind": kind,
            "ok": False,
            "query": query,
            "timing_ms": round((time.perf_counter() - started) * 1000, 3),
            "error": _error_payload(exc.code, str(exc), details=exc.details),
        }
        if exc.code == "QUERY_EXECUTION_ERROR":
            # Package-owner diagnostics use the normal compile surface on the
            # same runtime generation. Never change process-wide debug-SQL
            # authorization or inject roles while other requests may be running.
            result["rendered_sql"] = runtime.compile_internal(query)["rendered_sql"]
        return result


def _probe_failure(probe: dict[str, Any]) -> dict[str, Any]:
    kind, object_id = probe["kind"], probe["object_id"]
    details = {
        **dict(probe["error"].get("details", {}) or {}),
        "object_id": object_id,
        "kind": kind,
    }
    if kind == "segment":
        details["segment_id"] = object_id
    failure = {"code": probe["error"]["code"], "message": probe["error"]["message"]}
    hints = recovery_hints_for_error(failure["code"], details)
    return {**failure, "details": details, **({"recovery_hints": hints} if hints else {})}


def _run_metric_probe(recipe, runtime: Runtime) -> dict[str, Any]:
    query = _probe_query_for_metric(recipe, runtime)
    result = _run_probe(runtime, kind="metric", object_id=recipe.id, query=query, repair=True)
    if result["ok"] or "time" in query:
        return result
    error_code = str(result.get("error", {}).get("code", "") or "")
    if error_code not in {"INVALID_QUERY", "INVALID_TEMPORAL_ROLE", "PREDICATE_GRAIN_UNSAFE"}:
        return result
    retry_query = dict(query)
    try:
        retry_query["time"] = _default_time_spec_for_metric(recipe, runtime)
    except SemanticLayerError as exc:
        return {
            "object_id": recipe.id,
            "kind": "metric",
            "ok": False,
            "query": query,
            "timing_ms": result["timing_ms"],
            "error": _error_payload(exc.code, str(exc), details=exc.details),
        }
    return _run_probe(runtime, kind="metric", object_id=recipe.id, query=retry_query, repair=True)


def _metric_filter_literals(config) -> Iterator[tuple[str, str, str]]:
    """(metric id, dimension id, literal) for each string a metric filter compares a column to."""
    string_dimensions = {row.id for row in config.dimensions if row.data_type == "string"}
    for recipe in config.metric_recipes:
        for node in _expression_nodes(recipe.expression):
            for clause in node.filter.get("all", []) if isinstance(node, AggregateExpr) else []:
                if "field" not in clause:
                    continue
                try:
                    word, value = operators.normalize_condition(
                        clause.get("op", "is"), clause.get("value"), path="filter", internal=True
                    )
                except SemanticLayerError:
                    continue
                # Only is / not compare a column to values the data must hold.
                if word not in {"is", "not"}:
                    continue
                try:
                    dimension_id = resolve_filter_dimension(str(clause["field"]), config)
                except SemanticLayerError:
                    continue  # the metric's probe reports the unknown field
                for literal in operators.values_of(word, value):
                    if dimension_id in string_dimensions and isinstance(literal, str):
                        yield recipe.id, dimension_id, literal


def _data_values(runtime: Runtime, dimension_id: str) -> list[str]:
    """Every value of a dimension in the data, or [] when they cannot all be read."""
    limit = max_valid_values_limit()
    try:
        # A query makes valid-values read the data even for a dimension with a
        # declared domain: the filter matches data rows, not the domain.
        payload = valid_values_payload(
            runtime,
            dimension_id=dimension_id,
            query={"version": 1},
            limit=limit,
            allow_live_query=True,
        )
    except SemanticLayerError:
        return []
    if payload["has_more"]:
        return []
    return [str(row["value"]) for row in payload["values"]]


def _filter_value_warnings(runtime: Runtime) -> list[dict[str, Any]]:
    """Warn when a metric filter compares a column to a value its data does not hold.

    ``status = 'Completed'`` over data holding ``completed`` runs, and the metric
    silently comes back empty. This is a warning, not an error: sample data can
    lack a value the production data holds.
    """
    data_values: dict[str, list[str]] = {}
    warnings: list[dict[str, Any]] = []
    for metric_id, dimension_id, literal in _metric_filter_literals(runtime._config):
        if dimension_id not in data_values:
            data_values[dimension_id] = _data_values(runtime, dimension_id)
        values = data_values[dimension_id]
        if not values or literal in values:
            continue
        message, suggestion = filter_value_miss(
            f"Metric {metric_id}", dimension_id, literal, values
        )
        warnings.append(
            {
                "code": "FILTER_VALUE_NOT_FOUND",
                "severity": "warning",
                "message": message,
                "details": {
                    "object_id": metric_id,
                    "dimension": dimension_id,
                    "value": literal,
                    "suggestion": suggestion,
                },
            }
        )
    return warnings


def validate_config_report(
    ref: PackageReference,
    *,
    progress: ProgressFn | None = None,
    parse_report: dict[str, Any] | None = None,
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    snapshot = runtime.snapshot if runtime is not None else None
    if parse_report is None:
        parse_report, snapshot = parse_snapshot_report(ref, progress=progress)
    warnings = list(parse_report["warnings"])
    if not parse_report["ok"]:
        return {
            "ok": False,
            "package": dict(parse_report["package"]),
            "parse": parse_report,
            "summary": {
                "measures_total": 0,
                "metric_recipes_total": 0,
                "probes_total": 0,
                "passed": 0,
                "failed": 0,
                "skipped": 0,
                "warnings": len(warnings),
                "errors": len(parse_report["errors"]),
            },
            "warnings": warnings,
            "errors": list(parse_report["errors"]),
            "probes": [],
        }

    should_close_runtime = runtime is None
    if runtime is None:
        snapshot = snapshot or load_package_snapshot(ref.source_path)
        if parse_report.get("package_hash") != snapshot.source_fingerprint:
            raise SemanticLayerError(
                "INVALID_CONFIG", "Package sources changed after parsing; retry validation."
            )
        runtime = Runtime.from_snapshot(snapshot, package_id=ref.package_id)
    try:
        probes: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        total_measures = len(runtime._config.measures)
        total_metrics = len(runtime._config.metric_recipes)

        for index, measure in enumerate(runtime._config.measures, start=1):
            if progress is not None:
                progress(f"Validating measure {index}/{total_measures}: {measure.id}")
            probe = _run_probe(
                runtime,
                kind="measure",
                object_id=measure.id,
                query=_probe_query_for_measure(measure),
                repair=True,
            )
            probes.append(probe)
            if not probe["ok"]:
                failures.append(_probe_failure(probe))
                if progress is not None:
                    progress(f"WARNING measure failed: {measure.id} ({probe['error']['code']})")

        for index, recipe in enumerate(runtime._config.metric_recipes, start=1):
            if progress is not None:
                progress(f"Validating metric {index}/{total_metrics}: {recipe.id}")
            probe = _run_metric_probe(recipe, runtime)
            probes.append(probe)
            if not probe["ok"]:
                failures.append(_probe_failure(probe))
                if progress is not None:
                    progress(f"WARNING metric failed: {recipe.id} ({probe['error']['code']})")

        for index, segment in enumerate(runtime._config.segments, start=1):
            if progress is not None:
                progress(
                    f"Validating segment {index}/{len(runtime._config.segments)}: {segment.id}"
                )
            # Preview's query: a membership value its column can't hold fails only in the warehouse.
            query = build_segment_query(
                normalize_segment(runtime._config, segment.id),
                include_preview_dimensions=True,
                limit=1,
            )
            probe = _run_probe(
                runtime, kind="segment", object_id=segment.id, query=query, repair=False
            )
            probes.append(probe)
            if not probe["ok"]:
                failures.append(_probe_failure(probe))
                if progress is not None:
                    progress(f"WARNING segment failed: {segment.id} ({probe['error']['code']})")

        warnings.extend(_filter_value_warnings(runtime))
        skipped = sum(1 for probe in probes if probe.get("skipped"))
        failed = sum(1 for probe in probes if not probe["ok"])
        passed = len(probes) - failed - skipped
        warnings.extend(runtime._seed_warnings)
        return {
            "ok": failed == 0,
            "package": _package_payload(ref, runtime._config),
            "parse": parse_report,
            "summary": {
                "measures_total": total_measures,
                "metric_recipes_total": total_metrics,
                "probes_total": len(probes),
                "passed": passed,
                "failed": failed,
                "skipped": skipped,
                "warnings": len(warnings),
                "errors": len(failures),
            },
            "warnings": warnings,
            "errors": failures,
            "probes": probes,
        }
    finally:
        if should_close_runtime:
            runtime.close()
