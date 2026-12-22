"""What `create_project(from_dbt=...)` reads from a dbt project's `manifest.json`.

Implements `create_project`'s reading of a dbt project: the reply lists, for each dbt model, its
table name, its columns, and its uniqueness, not-null and relationship tests, as a list the agent
turns into package files with `write_files`; nothing here writes a model file.

This is a small reader of dbt's own JSON, written for the Architect's package; it imports
nothing of dbt. Seeds and snapshots are listed beside models, since dbt builds
them as tables too. A dbt project often builds into several schemas: the tables of the package's
own `schema` come first, under their bare names, and any other follows with its schema, each part
in the manifest's order. `catalog.json` beside the manifest, when present, gives every column in
table order. A test with
a `where` filter holds for part of the rows only, so it is left out and counted. A
`relationships` test of an older manifest, with no `attached_node`, is placed by its `model`.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace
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


# The connection option that names the database `schema:` is in. DuckDB's is its file, and
# ClickHouse and Athena call the schema itself a database.
_DATABASE_OPTIONS = {
    "postgres": "database",
    "snowflake": "database",
    "motherduck": "database",
    "bigquery": "project",
    "databricks": "catalog",
}


@dataclass(frozen=True)
class Home:
    """Where the package reads a `table:` with no dots."""

    schema: str
    database: str = ""  # empty when the package does not say
    ignore_case: bool = True

    def same(self, one: object, other: str) -> bool:
        if self.ignore_case:
            return str(one or "").lower() == other.lower()
        return str(one or "") == other


def package_home(warehouse: str, schema: str, connection: dict[str, Any]) -> Home:
    """The schema and database of a package: `schema:` may be `catalog.schema`, and otherwise a
    connection option may name the database."""
    catalog, _, name = schema.rpartition(".")
    option = connection.get(_DATABASE_OPTIONS.get(warehouse, ""))
    return Home(
        schema=name,
        database=catalog or str(option or ""),
        ignore_case=warehouse != "clickhouse",
    )


@dataclass
class DbtModel:
    kind: str
    name: str
    table: str
    in_schema: bool = True  # the table is in the package's own schema
    columns: list[str] = field(default_factory=list)
    unique: list[str] = field(default_factory=list)
    not_null: list[str] = field(default_factory=list)
    relationships: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DbtProject:
    name: str
    warehouse: str | None
    schema: str | None  # what the manifest names, when none of its tables is in the package's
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


def read_dbt(path: Path, home: Home) -> DbtProject:
    """The built relations of a dbt manifest, with their columns and tests, those of the package's
    own schema (`home`) first."""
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
    if not home.database:  # the package names none: the one dbt builds the schema's tables in
        in_schema = [n for n in built.values() if home.same(n.get("schema"), home.schema)]
        home = replace(home, database=_most_common(in_schema or models_only, "database"))
    models: dict[str, DbtModel] = {}
    for key, node in built.items():
        table, own = _table(node, home)
        models[key] = DbtModel(
            kind=str(node.get("resource_type")),
            name=_line(node.get("name")),
            table=table,
            in_schema=own,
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
        schema=None
        if any(model.in_schema for model in models.values())
        else _named_schema(models_only, home),
        models=sorted(models.values(), key=lambda model: not model.in_schema),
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


def _most_common(nodes: list[dict[str, Any]], key: str) -> str:
    counts = Counter(str(node[key]) for node in nodes if node.get(key))
    return counts.most_common(1)[0][0] if counts else ""


def _named_schema(nodes: list[dict[str, Any]], home: Home) -> str | None:
    """The schema most of dbt's models are built in, with its database when only that tells it
    from the package's own."""
    schema = _most_common(nodes, "schema")
    if home.same(schema, home.schema):
        schema = f"{_most_common(nodes, 'database')}.{schema}"
    return _line(schema) or None


def _table(node: dict[str, Any], home: Home) -> tuple[str, bool]:
    """The table as a model file's `table:` writes it, and whether it is in the package's own
    schema: bare there, with its schema otherwise, and with its database when that differs too."""
    alias = str(node.get("alias") or node.get("name") or "")
    schema, database = str(node.get("schema") or ""), str(node.get("database") or "")
    if database and home.database and not home.same(database, home.database):
        return ".".join(part for part in (database, schema, alias) if part), False
    if schema and not home.same(schema, home.schema):
        return f"{schema}.{alias}", False
    return alias, True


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
