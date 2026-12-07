"""What `create_project(from_dbt=...)` reads from a dbt project's `manifest.json`.

Implements `create_project`'s reading of a dbt project: the reply lists, for each dbt model, its
table name, its columns, and its uniqueness, not-null and relationship tests, as a list the agent
turns into package files with `write_files`; nothing here writes a model file.

This is a new, small reader of dbt's own JSON, written for the Architect's package. The 0.3.8
reader drafted 0.3.8 model files from 0.3.8 Architect code, which the surfaces may not import; it
left with 0.3.8 and was not copied. Seeds and snapshots are listed beside models, since dbt builds
them as tables too. Relations are listed in the manifest's order; `catalog.json` beside the
manifest, when present, gives every column in table order. A test with
a `where` filter holds for part of the rows only, so it is left out and counted, as 0.3.8 did. A
`relationships` test of an older manifest, with no `attached_node`, is placed by its `model`.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_BUILT = ("model", "seed", "snapshot")
_REF = re.compile(r"""ref\(\s*['"]([^'"]+)['"](?:\s*,\s*['"]([^'"]+)['"])?""")
_TESTS = ("unique", "not_null", "relationships", "unique_combination_of_columns")
# dbt's adapter names that are one of the nine warehouses.
_WAREHOUSES = {
    "duckdb": "duckdb",
    "postgres": "postgres",
    "snowflake": "snowflake",
    "bigquery": "bigquery",
    "databricks": "databricks",
    "athena": "athena",
    "clickhouse": "clickhouse",
}


class DbtUnreadable(ValueError):
    """The manifest cannot be found or read; the message says what to do."""


@dataclass
class DbtModel:
    kind: str
    name: str
    table: str
    columns: list[str] = field(default_factory=list)
    unique: list[str] = field(default_factory=list)
    not_null: list[str] = field(default_factory=list)
    relationships: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DbtProject:
    name: str
    warehouse: str | None
    schema: str | None
    models: list[DbtModel]
    filtered: int = 0  # tests left out because a where filter narrows them


def manifest_file(path: Path) -> Path:
    """The manifest: the file named, or `manifest.json` or `target/manifest.json` in a folder."""
    if path.is_dir():
        for candidate in (path / "manifest.json", path / "target" / "manifest.json"):
            if candidate.is_file():
                return candidate
        raise DbtUnreadable(
            f"{path} holds no manifest.json; run dbt build or dbt parse, then name target/manifest.json."
        )
    if not path.is_file():
        raise DbtUnreadable(f"{path} is not a file; name the dbt project's target/manifest.json.")
    return path


def read_dbt(path: Path) -> DbtProject:
    """The built relations of a dbt manifest, with their columns and tests."""
    manifest = _json(manifest_file(path))
    nodes = manifest.get("nodes")
    if not isinstance(nodes, dict):
        raise DbtUnreadable(f"{path} is not a dbt manifest: it has no nodes.")
    catalog_path = manifest_file(path).with_name("catalog.json")
    catalog = _json(catalog_path).get("nodes", {}) if catalog_path.is_file() else {}
    built = {
        key: node
        for key, node in nodes.items()
        if isinstance(node, dict) and node.get("resource_type") in _BUILT
    }
    models_only = [n for n in built.values() if n.get("resource_type") == "model"] or list(
        built.values()
    )
    schema = _most_common(str(n.get("schema") or "") for n in models_only)
    database = _most_common(str(n.get("database") or "") for n in models_only)
    models: dict[str, DbtModel] = {}
    for key, node in built.items():  # the manifest's order
        models[key] = DbtModel(
            kind=str(node.get("resource_type")),
            name=_line(node.get("name")),
            table=_table(node, schema, database),
            columns=_columns(node, catalog.get(key) if isinstance(catalog, dict) else None),
        )
    filtered = 0
    for node in nodes.values():
        if isinstance(node, dict) and node.get("resource_type") == "test":
            if _dict(node.get("config")).get("where"):
                filtered += 1
            else:
                _apply_test(node, models)
    metadata = _dict(manifest.get("metadata"))
    adapter = str(metadata.get("adapter_type") or "")
    return DbtProject(
        name=_line(metadata.get("project_name")),
        warehouse=_WAREHOUSES.get(adapter),
        schema=schema or None,
        models=list(models.values()),
        filtered=filtered,
    )


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise DbtUnreadable(f"{path} is not readable JSON.") from None
    if not isinstance(data, dict):
        raise DbtUnreadable(f"{path} is not a JSON object.")
    return data


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _line(value: Any) -> str:
    """A name from the manifest on one line: a line break or tab in it is printed as a space."""
    return " ".join(str(value or "").split())


def _index(spec: dict[str, Any]) -> int:
    index = spec.get("index")
    return index if isinstance(index, int) and not isinstance(index, bool) else 0


def _most_common(values: Any) -> str:
    counts = Counter(value for value in values if value)
    return counts.most_common(1)[0][0] if counts else ""


def _table(node: dict[str, Any], schema: str, database: str) -> str:
    """The table as a model file's `table:` writes it: bare in the package's schema, with its
    schema otherwise, and with its database when that differs too."""
    alias = str(node.get("alias") or node.get("name") or "")
    own_schema = str(node.get("schema") or "")
    own_database = str(node.get("database") or "")
    if own_database and own_database != database:
        return ".".join(part for part in (own_database, own_schema, alias) if part)
    if own_schema and own_schema != schema:
        return f"{own_schema}.{alias}"
    return alias


def _columns(node: dict[str, Any], catalog_node: Any) -> list[str]:
    if isinstance(catalog_node, dict) and isinstance(catalog_node.get("columns"), dict):
        listed = sorted(
            (spec for spec in catalog_node["columns"].values() if isinstance(spec, dict)),
            key=_index,
        )
        names = [_line(spec.get("name")) for spec in listed if spec.get("name")]
        if names:
            return names
    columns = node.get("columns")
    if isinstance(columns, dict):
        return [
            _line(spec.get("name") or name) if isinstance(spec, dict) else _line(name)
            for name, spec in columns.items()
        ]
    return []


def _apply_test(node: dict[str, Any], models: dict[str, DbtModel]) -> None:
    metadata = node.get("test_metadata")
    if not isinstance(metadata, dict) or metadata.get("name") not in _TESTS:
        return
    kwargs = _dict(metadata.get("kwargs"))
    attached = node.get("attached_node")
    if not isinstance(attached, str):
        found = [n for n in (_dict(node.get("depends_on")).get("nodes") or []) if n in models]
        tested = _ref_name(str(kwargs.get("model") or ""))
        by_model = [n for n in found if models[n].name == tested]
        attached = by_model[0] if by_model else found[0] if len(found) == 1 else None
    model = models.get(attached) if isinstance(attached, str) else None
    if model is None:
        return
    test = metadata["name"]
    column = _line(node.get("column_name") or kwargs.get("column_name"))
    if test == "unique" and column:
        model.unique.append(column)
    elif test == "not_null" and column:
        model.not_null.append(column)
    elif test == "unique_combination_of_columns":
        combination = kwargs.get("combination_of_columns") or []
        if isinstance(combination, list) and combination:
            model.unique.append(" + ".join(_line(name) for name in combination))
    elif test == "relationships" and column:
        target = _line(_ref_name(str(kwargs.get("to") or "")))
        model.relationships.append(f"{column} -> {target}.{_line(kwargs.get('field') or column)}")


def _ref_name(to: str) -> str:
    """The model a relationships test points at: ref('stg_orders') and ref('pkg', 'stg_orders')
    give stg_orders; anything else is shown as dbt wrote it."""
    found = _REF.search(to)
    if found is None:
        return to
    return found.group(2) or found.group(1)


def model_line(model: DbtModel) -> str:
    """One built relation of the reply, whole: its table, columns and tests."""
    parts = [f"{model.name} ({model.kind}): table {model.table}"]
    parts.append("columns " + (", ".join(model.columns) or "none listed"))
    if model.unique:
        parts.append("unique " + ", ".join(model.unique))
    if model.not_null:
        parts.append("not null " + ", ".join(model.not_null))
    if model.relationships:
        parts.append("relationships " + ", ".join(model.relationships))
    return "; ".join(parts)
