"""Package artifact builder — backs the ``build-package`` CLI command.

Produces a signed tarball (``semantic-rails-manifest.json`` + YAML
files + checksums) suitable for distribution as a versioned semantic
package. Used by host integrations that want immutable, hash-pinned
package deliverables instead of pointing at a working tree. Excludes
build cruft (``.git``, ``__pycache__``, DuckDB files) by default.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import subprocess
import tarfile
import tempfile
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import fields
from decimal import Context, Decimal
from pathlib import Path, PurePosixPath
from typing import Any

from .ast import PERIOD_PARTIAL
from .cache import package_fingerprint
from .config import load_package_config, package_root_for_source, resolve_repo_path
from .config_parts.one_per_key import one_per_key_source
from .config_validation import (
    PackageReference,
    _package_payload,
    parse_config_report,
    parse_snapshot_report,
    review_metadata_advisories,
    validate_config_report,
)
from .errors import SemanticLayerError
from .expressions import CaseWhenExpr, ColumnRefExpr, LiteralExpr, SemanticExpr, expr_to_dict
from .package_snapshot import PACKAGE_SOURCE_DIRS, LoadedPackageSnapshot, load_package_snapshot
from .policies import package_release_labels
from .renderer import _quote_ident
from .result_values import result_rows
from .route_census import defer_census_questions, route_change_lines, route_changes
from .runtime import Runtime, _time_zone
from .runtime_parts.joined_call import joined_output_columns
from .runtime_parts.responses import output_columns
from .untimed_measures import MEASURE_WITHOUT_TIME_ROLE
from .yaml_loader import (
    YamlAliasError,
    first_yaml_alias_line,
    load_named_entries,
    reject_yaml_aliases,
)

ARTIFACT_MANIFEST_NAME = "semantic-rails-manifest.json"
ARTIFACT_SCHEMA_VERSION = 1
_ARTIFACT_EXCLUDED_DIRS = {
    ".git",
    ".pytest_cache",
    ".uv-cache",
    "__pycache__",
    "node_modules",
    "dist",
}
_ARTIFACT_EXCLUDED_SUFFIXES = {".duckdb", ".db", ".sqlite", ".sqlite3", ".pyc"}


def _semantic_rails_version() -> str:
    try:
        from importlib.metadata import version

        return version("semantic-rails")
    except Exception:  # pragma: no cover - local editable checkouts may not be installed as a dist
        return "0.0.0+local"


def _walk_artifact_dir(directory: Path, arc_prefix: str) -> list[tuple[Path, str]]:
    """Recursively collect files under ``directory`` with artifact arcnames.

    Applies the same exclusion rules as directory-layout packages so a
    single-file package never ships build cruft either.
    """
    rows: list[tuple[Path, str]] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if any(part in _ARTIFACT_EXCLUDED_DIRS for part in relative.parts):
            continue
        if path.suffix.lower() in _ARTIFACT_EXCLUDED_SUFFIXES:
            continue
        arcname = f"{arc_prefix}/{relative.as_posix()}" if arc_prefix else relative.as_posix()
        rows.append((path, arcname))
    return rows


def _resolve_companion_asset(root: Path, declared: str) -> tuple[Path | None, str]:
    """Resolve an asset path declared in package.yml (seed.source / post_sql).

    Returns ``(resolved_path, arcname)``. Mirrors the runtime's asset
    resolution: relative paths resolve against the package root first,
    then the repo root. Absolute declarations and paths with ``..``
    segments return ``(None, "")`` — they cannot be re-rooted portably
    inside an artifact, and a ``..`` arcname would let the artifact
    write outside its extraction root.
    """
    text = str(declared or "").strip()
    if not text:
        return None, ""
    declared_path = Path(text)
    if declared_path.is_absolute() or ".." in declared_path.parts:
        return None, ""
    arcname = declared_path.as_posix()
    package_candidate = root / declared_path
    if package_candidate.exists():
        return package_candidate, arcname
    repo_candidate = Path(resolve_repo_path(text))
    if repo_candidate.exists():
        return repo_candidate, arcname
    # Missing — return the package-root candidate so callers can name
    # the path they expected in a structured error.
    return package_candidate, arcname


def _single_file_companion_assets(
    source: Path, config: Any
) -> tuple[list[tuple[Path, str]], list[dict[str, Any]]]:
    """Companion files a single-file package needs to hydrate itself.

    Returns ``(rows, missing)``. ``rows`` are ``(path, arcname)`` pairs
    for the seed SQL / post_sql assets referenced by ``package.seed``
    plus the sibling ``examples/`` and ``tests/`` directories — the same
    roots ``run-examples`` and ``test-package`` read. ``missing`` lists
    declared seed assets that do not exist on disk.
    """
    root = source.parent
    rows: list[tuple[Path, str]] = []
    missing: list[dict[str, Any]] = []
    seed = getattr(getattr(config, "package", None), "seed", None)
    declared_assets: list[tuple[str, str]] = []
    if seed is not None:
        declared_assets.append(("package.seed.source", str(seed.source or "")))
        declared_assets.append(("package.seed.post_sql", str(seed.post_sql or "")))
    for field, declared in declared_assets:
        resolved, arcname = _resolve_companion_asset(root, declared)
        if resolved is None:
            continue
        if not resolved.exists():
            missing.append({"field": field, "declared": declared, "resolved_path": str(resolved)})
            continue
        if resolved.is_dir():
            rows.extend(_walk_artifact_dir(resolved, arcname))
        elif resolved.suffix.lower() not in _ARTIFACT_EXCLUDED_SUFFIXES:
            rows.append((resolved, arcname))
    for sibling in ("examples", "tests"):
        directory = root / sibling
        if directory.is_dir():
            rows.extend(_walk_artifact_dir(directory, sibling))
    return rows, missing


def _artifact_file_rows(source_path: str, *, config: Any | None = None) -> list[tuple[Path, str]]:
    source = Path(source_path)
    if source.is_file():
        if source.suffix.lower() in _ARTIFACT_EXCLUDED_SUFFIXES:
            return []
        config = config or load_package_config(source_path)
        rows: dict[str, Path] = {source.name: source}
        companion_rows, _ = _single_file_companion_assets(source, config)
        for path, arcname in companion_rows:
            rows.setdefault(arcname, path)
        return [(rows[arcname], arcname) for arcname in sorted(rows)]

    root = Path(package_root_for_source(source_path))
    return _walk_artifact_dir(root, "")


def package_manifest(
    ref: PackageReference,
    *,
    checks: dict[str, Any] | None = None,
    snapshot: LoadedPackageSnapshot | None = None,
) -> dict[str, Any]:
    snapshot = snapshot or load_package_snapshot(ref.source_path)
    config = snapshot.config
    return {
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "artifact_kind": "semantic_rails_package",
        "package": {
            "id": config.package.package_id,
            "name": config.package.name,
            "warehouse": config.package.warehouse,
            "environments": list(config.package.environments or []),
            "release_labels": package_release_labels(config),
        },
        "semantic_rails": {
            "distribution": "semantic-rails",
            "python_package": "semantic_rails",
            "cli": "semantic-rails",
            "project": "semantic-rails",
            "version": _semantic_rails_version(),
        },
        "package_hash": snapshot.source_fingerprint,
        "semantic_fingerprint": snapshot.semantic_fingerprint,
        "source_provenance": dict(snapshot.provenance),
        "source": {
            "layout": "directory" if Path(ref.source_path).is_dir() else "file",
            "files": [
                arcname for _, arcname in _artifact_file_rows(ref.source_path, config=config)
            ],
        },
        "summary": {
            "entities": len(config.entities),
            "dimensions": len(config.dimensions),
            "temporal_roles": len(config.temporal_roles),
            "measures": len(config.measures),
            "metrics": len(config.metric_recipes),
            "semantic_policies": len(config.semantic_policies),
            "semantic_caveats": len(config.semantic_caveats),
            "segments": len(config.segments),
        },
        "checks": dict(checks or {}),
    }


def _require_companion_assets(ref: PackageReference, config: Any) -> None:
    """Fail artifact builds whose declared seed assets are missing on disk.

    Without this guard a single-file package whose warehouse happens to
    be hydrated already (cached ``.duckdb``) passes every check, yet the
    artifact ships without the seed SQL it needs to hydrate elsewhere.
    """
    source = Path(ref.source_path)
    if not source.is_file():
        return
    _, missing = _single_file_companion_assets(source, config)
    if not missing:
        return
    names = ", ".join(f"{row['field']}={row['declared']!r}" for row in missing)
    raise SemanticLayerError(
        "INVALID_CONFIG",
        f"Cannot build package artifact: declared seed asset(s) not found on disk ({names})",
        details={
            "missing_assets": missing,
            "source_path": ref.source_path,
            "recovery_hints": [
                {
                    "code": "RESTORE_SEED_ASSET",
                    "message": (
                        "Each path in package.seed (source / post_sql) must exist relative to "
                        "the directory containing the package file so the artifact can hydrate "
                        "its own warehouse. Restore the file at the resolved path, or update "
                        "package.seed to point at the file's actual location."
                    ),
                }
            ],
        },
    )


def _capture_artifact_files(ref: PackageReference, config: Any) -> list[tuple[Path, str, bytes]]:
    _require_companion_assets(ref, config)
    file_rows = _artifact_file_rows(ref.source_path, config=config)
    for _, arcname in file_rows:
        member = PurePosixPath(arcname)
        if member.is_absolute() or ".." in member.parts:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                f"Refusing to write artifact member outside the package root: {arcname!r}",
                details={"arcname": arcname},
            )
    return [(source_file, arcname, source_file.read_bytes()) for source_file, arcname in file_rows]


def _write_package_artifact(
    ref: PackageReference,
    *,
    output_path: str,
    manifest: dict[str, Any],
    config: Any | None = None,
    captured: list[tuple[Path, str, bytes]] | None = None,
) -> dict[str, Any]:
    if captured is None:
        captured = _capture_artifact_files(ref, config or load_package_config(ref.source_path))
    if package_fingerprint(ref.source_path) != manifest["package_hash"]:
        raise SemanticLayerError(
            "INVALID_CONFIG", "Package sources changed after validation; retry the package check."
        )
    import hashlib

    provenance = manifest.get("source_provenance", {})
    for _, arcname, data in captured:
        if arcname in provenance and hashlib.sha256(data).hexdigest() != provenance[arcname]:
            raise SemanticLayerError(
                "INVALID_CONFIG", "Package sources changed while building the artifact."
            )
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True, default=str).encode("utf-8")
    with tarfile.open(target, "w:gz") as archive:
        info = tarfile.TarInfo(ARTIFACT_MANIFEST_NAME)
        info.size = len(manifest_bytes)
        archive.addfile(info, fileobj=io.BytesIO(manifest_bytes))
        for source_file, arcname, data in captured:
            member_info = archive.gettarinfo(str(source_file), arcname=f"package/{arcname}")
            member_info.size = len(data)
            archive.addfile(member_info, fileobj=io.BytesIO(data))
    return {
        "path": str(target),
        "manifest_path": ARTIFACT_MANIFEST_NAME,
        "package_hash": manifest["package_hash"],
        "file_count": len(manifest.get("source", {}).get("files", [])),
    }


def run_examples_report(
    ref: PackageReference,
    *,
    parse_report: dict[str, Any] | None = None,
    config: Any | None = None,
    runtime: Runtime | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Run the package's examples. An entry's ``now`` (or its file's) wins over ``now``."""
    return _run_entries_report(
        ref, "example", _run_example, parse_report, config=config, runtime=runtime, now=now
    )


def run_package_tests_report(
    ref: PackageReference,
    *,
    parse_report: dict[str, Any] | None = None,
    config: Any | None = None,
    runtime: Runtime | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Run the package's tests. An entry's ``now`` (or its file's) wins over ``now``."""
    return _run_entries_report(
        ref, "test", _run_test, parse_report, config=config, runtime=runtime, now=now
    )


def _run_entries_report(
    ref: PackageReference,
    kind: str,
    run: Callable[[Runtime, str, Any, Any], dict[str, Any]],
    report: dict[str, Any] | None,
    *,
    config: Any | None,
    runtime: Runtime | None,
    now: Any,
) -> dict[str, Any]:
    """Run each ``kind`` entry (example or test) of the package and summarize the results."""
    plural = f"{kind}s"
    if report is None or config is None:
        with defer_census_questions():
            report, config = parse_config_report(ref)
    if not report["ok"] or config is None:
        return {
            "ok": False,
            "package": dict(report["package"]),
            "summary": {f"{plural}_total": 0, "passed": 0, "failed": 0},
            plural: [],
            "errors": list(report["errors"]),
        }

    should_close_runtime = runtime is None
    if runtime is None:
        runtime = Runtime(ref.package_id) if ref.package_id else Runtime.from_path(ref.source_path)
    try:
        entries = load_named_entries(
            Path(package_root_for_source(ref.source_path)) / plural,
            plural_key=plural,
            singular_key=kind,
            defaults=("now",),
        )
        results: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        for entry_id, spec in entries:
            try:
                result = run(runtime, entry_id, spec, now)
            except SemanticLayerError as exc:
                # A refused query fails its own entry; every other entry still runs.
                result = {
                    "id": entry_id,
                    "ok": False,
                    "error": {"code": exc.code, "message": str(exc), "details": exc.details},
                    "query": spec.get("query"),
                }
            results.append(result)
            if not result["ok"]:
                failures.append(
                    {
                        "code": result["error"]["code"],
                        "message": result["error"]["message"],
                        "details": {
                            f"{kind}_id": entry_id,
                            **dict(result["error"].get("details", {}) or {}),
                        },
                    }
                )
        return {
            "ok": not failures,
            "package": {"id": config.package.package_id, "source_path": ref.source_path},
            "summary": {
                f"{plural}_total": len(results),
                "passed": sum(1 for row in results if row["ok"]),
                "failed": len(failures),
            },
            plural: results,
            "errors": failures,
        }
    finally:
        if should_close_runtime:
            runtime.close()


def _collect_column_refs(expr: Any, *, out: list[str]) -> None:
    """Walk a SemanticExpr AST and append every ColumnRefExpr.column.

    Used by the warehouse reachability check to catch measure
    expressions that reference columns the warehouse table doesn't have.
    Conservative: ignores literals and table-qualified refs we can't
    attribute to a specific entity from the AST alone.
    """
    # Only AST nodes have traversable children. Literal values are opaque data,
    # even when they expose attributes also used by expressions (int.numerator).
    if not isinstance(expr, (SemanticExpr, CaseWhenExpr)) or isinstance(expr, LiteralExpr):
        return
    if isinstance(expr, ColumnRefExpr):
        if expr.column:
            out.append(expr.column)
        return
    for field in fields(expr):
        child = getattr(expr, field.name)
        if isinstance(child, (list, tuple)):
            for item in child:
                _collect_column_refs(item, out=out)
        else:
            _collect_column_refs(child, out=out)


# Authored table identifiers come from package YAML. The check pipeline
# probes them via DESCRIBE / information_schema lookups, so we have to be
# defensive: validate each dotted part as a plain SQL identifier before
# interpolating, and reject anything else with a structured error rather
# than letting it mutate the probe SQL.
_PROBE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _split_probe_identifier(raw: str) -> tuple[list[str], str]:
    """Split a dotted identifier and validate each part.

    Returns ``(parts, error)``. ``error`` is empty on success. Each part
    is returned with any wrapping double-quotes stripped — callers that
    need a quoted form should call ``_quote_ident``.
    """
    text = (raw or "").strip()
    if not text:
        return [], "table identifier is empty"
    parts: list[str] = []
    for piece in text.split("."):
        unquoted = piece.strip().strip('"')
        if not unquoted or not _PROBE_IDENT_RE.match(unquoted):
            return [], (
                f"refusing to probe table {raw!r}: identifier part "
                f"{piece!r} is not a plain SQL identifier"
            )
        parts.append(unquoted)
    return parts, ""


def _describe_table_columns(adapter: Any, *, warehouse: str, table: str) -> tuple[set[str], str]:
    """Return (column_set, error_message). Empty error means success."""
    warehouse = (warehouse or "").lower()
    parts, ident_error = _split_probe_identifier(table)
    if ident_error:
        return set(), ident_error
    try:
        if warehouse == "duckdb":
            quoted = ".".join(_quote_ident(part) for part in parts)
            rows = adapter.query(f"DESCRIBE {quoted}")
            cols = {str(row.get("column_name") or row.get("name") or "").lower() for row in rows}
            cols.discard("")
            return cols, ""
        if warehouse == "snowflake":
            # Snowflake table identifiers may be DB.SCHEMA.TABLE. We pass
            # the table/schema names as bound parameters so even a
            # validated-but-creatively-named identifier (e.g. one with
            # only legal characters) cannot mutate the probe SQL.
            table_name = parts[-1].upper()
            schema_name = parts[-2].upper() if len(parts) >= 2 else ""
            params: list[str] = [table_name]
            schema_filter = ""
            if schema_name:
                schema_filter = " and upper(table_schema) = ?"
                params.append(schema_name)
            sql = (
                "select column_name from information_schema.columns "
                f"where upper(table_name) = ?{schema_filter}"
            )
            rows = _query_with_params(adapter, sql, tuple(params))
            cols = {
                str(row.get("COLUMN_NAME") or row.get("column_name") or "").lower() for row in rows
            }
            cols.discard("")
            return cols, ""
        return set(), f"unsupported warehouse {warehouse!r} for column reachability"
    except Exception as exc:
        return set(), f"could not describe table {table!r}: {exc}"


def _query_with_params(adapter: Any, sql: str, params: tuple[str, ...]) -> list[dict[str, Any]]:
    """Run a parameterised probe query.

    Adapters that accept positional binds run the parameterised form;
    otherwise we fall back to inlining (after the strict identifier
    validation in ``_split_probe_identifier``, so the values are safe to
    inline as quoted SQL literals).
    """
    try:
        return list(adapter.query(sql, params))
    except TypeError:
        inlined = sql
        for value in params:
            inlined = inlined.replace("?", "'" + value.replace("'", "''") + "'", 1)
        return list(adapter.query(inlined))


def check_warehouse_column_reachability_report(
    ref: PackageReference,
    *,
    parse_report: dict[str, Any] | None = None,
    config: Any | None = None,
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    """Probe the warehouse for each authored table and flag dimension /
    measure references to columns that don't exist there.

    Pre-fix behavior: a typo in `dimension.<x>.column:` or a measure
    `expr:` that references a nonexistent column compiled and validated
    cleanly. The failure surfaced only at query time as a DuckDB binder
    error, well after the author had moved on.

    Currently implemented for DuckDB (via `DESCRIBE`) and Snowflake (via
    `information_schema.columns`). Other warehouses return ok=True with
    a warning rather than blocking the check pipeline.
    """
    report = parse_report
    if report is None or config is None:
        with defer_census_questions():
            report, config = parse_config_report(ref)
    if not report["ok"] or config is None:
        return {
            "ok": False,
            "package": dict(report["package"]),
            "summary": {"tables_probed": 0, "missing_columns": 0},
            "errors": list(report["errors"]),
        }

    should_close_runtime = runtime is None
    if runtime is None:
        runtime = Runtime(ref.package_id) if ref.package_id else Runtime.from_path(ref.source_path)
    try:
        warehouse = (runtime.warehouse_engine or "").lower()
        if warehouse not in {"duckdb", "snowflake"}:
            # Unknown warehouse: skip gracefully, surface a warning so
            # the author knows the check didn't run.
            return {
                "ok": True,
                "package": {"id": config.package.package_id, "source_path": ref.source_path},
                "summary": {"tables_probed": 0, "missing_columns": 0},
                "errors": [],
                "warnings": [
                    {
                        "code": "COLUMN_REACHABILITY_SKIPPED",
                        "message": f"Column reachability not implemented for warehouse {warehouse!r}; skipping",
                    }
                ],
            }

        adapter = runtime._get_adapter()  # noqa: SLF001 — package-private helper

        # Build entity → table map. Skip entities that bind to non-physical
        # relations (date spines, computed pipelines): those won't probe
        # cleanly via DESCRIBE.
        relation_ids = {rel.id for rel in config.relations}
        outputs = {rel.output_name for rel in config.relations}
        entity_table: dict[str, str] = {}
        for entity in config.entities:
            # A one-per-key model reads its columns from the relation it names.
            source = one_per_key_source(config, entity)
            if source and source not in outputs:
                entity_table[entity.id] = source
                continue
            if not entity.table or entity.relation_id in relation_ids:
                # Skip relations — pipelines may not exist as plain tables.
                continue
            entity_table[entity.id] = entity.table

        table_columns: dict[str, set[str]] = {}
        probe_errors: list[dict[str, Any]] = []
        for table in sorted(set(entity_table.values())):
            cols, err = _describe_table_columns(adapter, warehouse=warehouse, table=table)
            if err:
                probe_errors.append(
                    {
                        "code": "WAREHOUSE_TABLE_NOT_FOUND",
                        "message": err,
                        "details": {"table": table},
                    }
                )
                continue
            table_columns[table] = cols

        # Check entity key columns against the entity's table. The graph
        # `key:` is the join anchor — a typo'd key column otherwise
        # surfaces only as a join failure at query time.
        errors: list[dict[str, Any]] = list(probe_errors)
        for entity in config.entities:
            table = entity_table.get(entity.id, "")
            if not table or table not in table_columns:
                continue
            for column in entity.key_columns:
                if str(column).lower() not in table_columns[table]:
                    errors.append(
                        {
                            "code": "WAREHOUSE_COLUMN_NOT_FOUND",
                            "message": (
                                f"entity {entity.id} declares key column {column!r} which is "
                                f"not present in table {table!r}"
                            ),
                            "details": {
                                "entity_id": entity.id,
                                "column": str(column),
                                "table": table,
                                "available_columns": sorted(table_columns[table]),
                            },
                        }
                    )

        # Check dimension.column against the dimension's entity table.
        for dim in config.dimensions:
            table = entity_table.get(dim.entity, "")
            if not table or table not in table_columns:
                continue
            column = str(dim.column or "").lower()
            if not column:
                continue
            if column not in table_columns[table]:
                errors.append(
                    {
                        "code": "WAREHOUSE_COLUMN_NOT_FOUND",
                        "message": (
                            f"dimension {dim.id} references column {dim.column!r} which is not "
                            f"present in table {table!r}"
                        ),
                        "details": {
                            "dimension_id": dim.id,
                            "column": dim.column,
                            "table": table,
                            "available_columns": sorted(table_columns[table]),
                        },
                    }
                )

        # Check measure expr column refs against the measure's table.
        for measure in config.measures:
            table = entity_table.get(measure.entity, "")
            if not table or table not in table_columns:
                continue
            referenced: list[str] = []
            _collect_column_refs(measure.expr, out=referenced)
            for column in referenced:
                if column.lower() not in table_columns[table]:
                    errors.append(
                        {
                            "code": "WAREHOUSE_COLUMN_NOT_FOUND",
                            "message": (
                                f"measure {measure.id} references column {column!r} in expr which is "
                                f"not present in table {table!r}"
                            ),
                            "details": {
                                "measure_id": measure.id,
                                "column": column,
                                "table": table,
                                "available_columns": sorted(table_columns[table]),
                            },
                        }
                    )

        return {
            "ok": not errors,
            "package": {"id": config.package.package_id, "source_path": ref.source_path},
            "summary": {
                "tables_probed": len(table_columns),
                "missing_columns": len(
                    [e for e in errors if e["code"] == "WAREHOUSE_COLUMN_NOT_FOUND"]
                ),
            },
            "errors": errors,
        }
    finally:
        if should_close_runtime:
            runtime.close()


def _upload_yaml_files(source_path: str) -> Iterator[tuple[str, bytes]]:
    source = Path(source_path)
    if source.is_dir():
        root = source
        files = {file for file, _ in _walk_artifact_dir(source, "")}
        source_dirs = PACKAGE_SOURCE_DIRS
    else:
        root = source.parent
        files = {source}
        source_dirs = frozenset({"examples", "tests"})
    # The package loader can read YAML in source folders that an artifact omits.
    for name in source_dirs:
        files.update(file for file in (root / name).rglob("*") if file.is_file())
    for file in sorted(files):
        if file.suffix.lower() in {".yml", ".yaml"}:
            yield file.relative_to(root).as_posix(), file.read_bytes()


def _upload_yaml_errors(files: Iterable[tuple[str, bytes]]) -> list[YamlAliasError]:
    return [
        YamlAliasError(path, line)
        for path, content in files
        if path.lower().endswith((".yml", ".yaml")) and (line := first_yaml_alias_line(content))
    ]


def _upload_failure_report(ref: PackageReference, errors: list[YamlAliasError]) -> dict[str, Any]:
    report = {
        "ok": False,
        "package": _package_payload(ref),
        "package_hash": package_fingerprint(ref.source_path),
        "checks": {
            "upload": {
                "ok": False,
                "errors": [
                    {"code": error.code, "message": str(error), "details": error.details}
                    for error in errors
                ],
            }
        },
        "summary": {"upload": {"ok": False, "errors": len(errors)}},
        "manifest": {},
        "artifact": {},
    }
    return {**report, "blockers": _check_errors(report)}


def check_package_report(
    ref: PackageReference,
    *,
    compare_path: str = "",
    base_ref: str = "",
    artifact_path: str = "",
    now: Any = None,
    strict: bool = False,
) -> dict[str, Any]:
    if strict and (errors := _upload_yaml_errors(_upload_yaml_files(ref.source_path))):
        return _upload_failure_report(ref, errors)

    strict_root = ref.package_root if strict else None
    try:
        with reject_yaml_aliases(strict_root):
            parse_report, snapshot = parse_snapshot_report(ref)
    except YamlAliasError as exc:
        return _upload_failure_report(ref, [exc])
    config = snapshot.config if snapshot else None
    if config is None:
        blockers = [{"check": "parse", **dict(error)} for error in list(parse_report["errors"])]
        return {
            "ok": False,
            "package": dict(parse_report["package"]),
            "package_hash": package_fingerprint(ref.source_path)
            if Path(ref.source_path).exists()
            else "",
            "checks": {
                "parse": parse_report,
                "validate": {"ok": False, "errors": list(parse_report["errors"])},
                "examples": {"ok": False, "errors": list(parse_report["errors"])},
                "tests": {"ok": False, "errors": list(parse_report["errors"])},
            },
            "manifest": {},
            "artifact": {},
            "blockers": blockers,
        }

    assert snapshot is not None
    runtime = Runtime.from_snapshot(snapshot, package_id=ref.package_id)
    try:
        with reject_yaml_aliases(strict_root):
            validate_report = validate_config_report(
                ref, parse_report=parse_report, runtime=runtime
            )
            reachability_report = check_warehouse_column_reachability_report(
                ref, parse_report=parse_report, config=config, runtime=runtime
            )
            example_report = run_examples_report(
                ref, parse_report=parse_report, config=config, runtime=runtime, now=now
            )
            test_report = run_package_tests_report(
                ref, parse_report=parse_report, config=config, runtime=runtime, now=now
            )
    except YamlAliasError as exc:
        return _upload_failure_report(ref, [exc])
    finally:
        runtime.close()
    impact = (
        impact_report(ref, compare_path=compare_path, base_ref=base_ref, snapshot=snapshot)
        if (compare_path or base_ref) and parse_report["ok"]
        else {
            "changes": [],
            "route_changes": [],
            "impact": {
                "impacted_metrics": [],
                "reviewer_teams": [],
                "risk": "low",
                "changed_behavior_count": 0,
            },
            "markdown_summary": "No comparison baseline provided.",
            "comparison": {"label": "", "source_path": ""},
        }
    )
    checks = {
        "parse": {
            "ok": parse_report["ok"],
            "warnings": parse_report["summary"]["warnings"],
            "errors": parse_report["summary"]["errors"],
        },
        "validate": {
            "ok": validate_report["ok"],
            "probes_total": validate_report["summary"]["probes_total"],
            "passed": validate_report["summary"]["passed"],
            "failed": validate_report["summary"]["failed"],
            "skipped": validate_report["summary"]["skipped"],
        },
        "column_reachability": {
            "ok": reachability_report["ok"],
            "tables_probed": reachability_report["summary"]["tables_probed"],
            "missing_columns": reachability_report["summary"]["missing_columns"],
        },
        "examples": {"ok": example_report["ok"], **example_report["summary"]},
        "tests": {"ok": test_report["ok"], **test_report["summary"]},
    }
    reports = {
        "parse": parse_report,
        "validate": validate_report,
        "column_reachability": reachability_report,
        "examples": example_report,
        "tests": test_report,
    }
    ok = all(report["ok"] for report in reports.values())
    if package_fingerprint(ref.source_path) != snapshot.source_fingerprint:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            "Package sources changed during the package check; retry after writes complete.",
        )
    manifest = package_manifest(ref, snapshot=snapshot, checks=checks)
    artifact: dict[str, Any] = {}
    if artifact_path and ok:
        captured = _capture_artifact_files(ref, config) if strict else None
        if captured and (
            errors := _upload_yaml_errors((path, content) for _, path, content in captured)
        ):
            return _upload_failure_report(
                PackageReference(ref.source_path, config.package.package_id), errors
            )
        artifact = _write_package_artifact(
            ref, output_path=artifact_path, manifest=manifest, config=config, captured=captured
        )
    blockers = _check_errors({"checks": reports})
    return {
        "ok": ok,
        "package": {"id": config.package.package_id, "source_path": ref.source_path},
        "package_hash": manifest["package_hash"],
        "checks": {**reports, "impact": impact},
        "summary": checks,
        "manifest": manifest,
        "artifact": artifact,
        "blockers": blockers,
    }


def build_package_artifact_report(
    ref: PackageReference,
    *,
    output_path: str,
    compare_path: str = "",
    base_ref: str = "",
) -> dict[str, Any]:
    report = check_package_report(
        ref, compare_path=compare_path, base_ref=base_ref, artifact_path=output_path
    )
    if not report["ok"]:
        return {
            "ok": False,
            "package": dict(report["package"]),
            "package_hash": report.get("package_hash", ""),
            "artifact": {},
            "checks": report["checks"],
            "errors": _check_errors(report),
            "blockers": list(report.get("blockers", []) or _check_errors(report)),
        }
    return {
        "ok": True,
        "package": dict(report["package"]),
        "package_hash": report["package_hash"],
        "artifact": dict(report["artifact"]),
        "manifest": dict(report["manifest"]),
        "checks": report["summary"],
        "blockers": [],
    }


def diff_package_report(
    ref: PackageReference,
    *,
    compare_path: str = "",
    base_ref: str = "",
    snapshot: LoadedPackageSnapshot | None = None,
) -> dict[str, Any]:
    return _diff_against_baseline(
        ref, compare_path=compare_path, base_ref=base_ref, snapshot=snapshot
    )[0]


def _diff_against_baseline(
    ref: PackageReference,
    *,
    compare_path: str,
    base_ref: str,
    snapshot: LoadedPackageSnapshot | None,
) -> tuple[dict[str, Any], LoadedPackageSnapshot]:
    """The diff report, and the baseline package it compares against."""
    snapshot = snapshot or load_package_snapshot(ref.source_path)
    current_config = snapshot.config
    current_snapshot = _package_snapshot(snapshot)
    with _comparison_source(ref.source_path, compare_path=compare_path, base_ref=base_ref) as (
        other_path,
        compare_label,
        origin,
    ):
        previous = load_package_snapshot(other_path)
        previous_snapshot = _package_snapshot(previous)
    diff = _diff_snapshots(previous_snapshot, current_snapshot)
    report = {
        "ok": True,
        "package": {"id": current_config.package.package_id, "source_path": ref.source_path},
        "comparison": {
            "label": compare_label,
            "source_path": origin,
            "semantic_fingerprint": previous.semantic_fingerprint,
        },
        "semantic_fingerprint": snapshot.semantic_fingerprint,
        "package_hash": snapshot.source_fingerprint,
        **diff,
    }
    return report, previous


def impact_report(
    ref: PackageReference,
    *,
    compare_path: str = "",
    base_ref: str = "",
    snapshot: LoadedPackageSnapshot | None = None,
) -> dict[str, Any]:
    """The diff plus its review impact. ``route_changes`` lists every entity pair a question
    can need (``route_census``) that the package change resolves differently, ignoring query
    overrides and suggesting no recovery rows; any entry makes the risk high."""
    snapshot = snapshot or load_package_snapshot(ref.source_path)
    diff, previous = _diff_against_baseline(
        ref, compare_path=compare_path, base_ref=base_ref, snapshot=snapshot
    )
    current_config = snapshot.config
    routes = route_changes(previous.config, current_config)
    impacted_metrics = _impacted_metric_ids(current_config, diff["changes"])
    reviewer_teams = sorted(
        {
            str(meta.get("owner_team", "") or "").strip()
            for meta in [
                *(dict(getattr(obj, "meta", {}) or {}) for obj in current_config.measures),
                *(dict(getattr(obj, "meta", {}) or {}) for obj in current_config.metric_recipes),
            ]
            if str(meta.get("owner_team", "") or "").strip()
        }
    )
    behavior_changes = sum(1 for change in diff["changes"] if change["behavior_change"])
    risk = "high" if behavior_changes or routes else "low"
    return {
        **diff,
        "route_changes": routes,
        "impact": {
            "impacted_metrics": impacted_metrics,
            "reviewer_teams": reviewer_teams,
            "risk": risk,
            "changed_behavior_count": behavior_changes + len(routes),
        },
        "markdown_summary": _impact_markdown(
            diff["changes"],
            impacted_metrics,
            reviewer_teams,
            risk,
            route_change_lines(previous.config, current_config, routes),
        ),
    }


def promote_package_report(
    ref: PackageReference,
    *,
    environment: str,
    compare_path: str = "",
    base_ref: str = "",
    now: Any = None,
) -> dict[str, Any]:
    config = load_package_config(ref.source_path)
    allowed_environments = list(config.package.environments or [])
    if allowed_environments and environment not in allowed_environments:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"Environment '{environment}' is not declared for package '{config.package.package_id}'",
            details={"allowed_environments": allowed_environments},
        )
    parse_report, _ = parse_config_report(ref)
    validate_report = validate_config_report(ref)
    example_report = run_examples_report(ref, now=now)
    test_report = run_package_tests_report(ref, now=now)
    impact = (
        impact_report(ref, compare_path=compare_path, base_ref=base_ref)
        if (compare_path or base_ref)
        else {
            "changes": [],
            "route_changes": [],
            "impact": {
                "impacted_metrics": [],
                "reviewer_teams": [],
                "risk": "low",
                "changed_behavior_count": 0,
            },
            "markdown_summary": "No comparison baseline provided.",
            "comparison": {"label": "", "source_path": ""},
        }
    )
    checks = {
        "parse": parse_report["ok"],
        "validate": validate_report["ok"],
        "examples": example_report["ok"],
        "tests": test_report["ok"],
    }
    blockers = [
        {
            "check": name,
            "code": "PROMOTION_CHECK_FAILED",
            "message": f"{name} check must pass before promotion",
            "details": {"environment": environment},
        }
        for name, passed in checks.items()
        if not passed
    ]
    ok = not blockers
    return {
        "ok": ok,
        "package": {"id": config.package.package_id, "source_path": ref.source_path},
        "environment": environment,
        "release_labels": package_release_labels(config),
        "promotion_checks": checks,
        "blockers": blockers,
        # Never a blocker: an undecided route refuses only the queries that need it, and
        # review metadata (owner, priority, risk) informs the reviewer of a promotion.
        "advisories": [
            *(
                dict(warning)
                for warning in parse_report["warnings"]
                if warning.get("code") in {"ROUTES_UNDECIDED", MEASURE_WITHOUT_TIME_ROLE}
            ),
            *review_metadata_advisories(config),
        ],
        "artifacts": {
            "parse": parse_report,
            "validate": validate_report,
            "examples": example_report,
            "tests": test_report,
            "impact": impact,
        },
    }


def _call_arguments(spec: dict[str, Any], now: Any = None) -> dict[str, Any]:
    """An entry's ``now`` (or the run's) and its ``context``, the arguments beside its query."""
    return {"now": spec.get("now", now), "context": spec.get("context")}


def _run_example(
    runtime: Runtime, example_id: str, spec: dict[str, Any], now: Any = None
) -> dict[str, Any]:
    query = dict(spec.get("query", {}) or {})
    if not query:
        return {
            "id": example_id,
            "ok": False,
            "error": {
                "code": "INVALID_CONFIG",
                "message": "example query is required",
                "details": {},
            },
        }
    result = runtime.query(query, verbosity="compact", **_call_arguments(spec, now))
    shape = dict(spec.get("expected_shape", {}) or {})
    columns = list(shape.get("columns", []) or [])
    actual_columns = _shown_columns([c["field"] for c in result["output_columns"]], columns)
    if columns and actual_columns[: len(columns)] != columns:
        return {
            "id": example_id,
            "ok": False,
            "error": {
                "code": "EXAMPLE_SHAPE_MISMATCH",
                "message": "example columns do not match expected shape",
                "details": {"expected": columns, "actual": actual_columns},
            },
            "query": query,
        }
    row_count = int(result["row_count"])
    min_rows = shape.get("min_rows")
    max_rows = shape.get("max_rows")
    if min_rows is not None and row_count < int(min_rows):
        return {
            "id": example_id,
            "ok": False,
            "error": {
                "code": "EXAMPLE_ROW_COUNT_MISMATCH",
                "message": "example row count is below expected minimum",
                "details": {"min_rows": min_rows, "row_count": row_count},
            },
            "query": query,
        }
    if max_rows is not None and row_count > int(max_rows):
        return {
            "id": example_id,
            "ok": False,
            "error": {
                "code": "EXAMPLE_ROW_COUNT_MISMATCH",
                "message": "example row count is above expected maximum",
                "details": {"max_rows": max_rows, "row_count": row_count},
            },
            "query": query,
        }
    return {
        "id": example_id,
        "ok": True,
        "query": query,
        "row_count": row_count,
        "columns": actual_columns,
    }


def _shown_columns(actual: list[str], expected: list[str]) -> list[str]:
    """A series' period_partial flag is compared only when the expectation names it."""
    return actual if PERIOD_PARTIAL in expected else [c for c in actual if c != PERIOD_PARTIAL]


def _run_test(
    runtime: Runtime, test_id: str, spec: dict[str, Any], now: Any = None
) -> dict[str, Any]:
    kind = str(spec.get("kind", "") or "").strip()
    query = dict(spec.get("query", {}) or {})
    call = _call_arguments(spec, now)
    if kind == "query_returns_columns":
        result = runtime.query(query, **call)
        expected = list(spec.get("columns", []) or [])
        actual = _shown_columns(list(result["rows"][0]) if result["rows"] else [], expected)
        ok = actual[: len(expected)] == expected
        return _test_result(
            test_id,
            ok,
            "QUERY_COLUMNS_MISMATCH",
            "query result columns differ from expectation",
            {"expected": expected, "actual": actual},
        )
    if kind == "query_row_count_bounds":
        result = runtime.query(query, **call)
        row_count = int(result["row_count"])
        min_rows = spec.get("min_rows")
        max_rows = spec.get("max_rows")
        ok = (min_rows is None or row_count >= int(min_rows)) and (
            max_rows is None or row_count <= int(max_rows)
        )
        return _test_result(
            test_id,
            ok,
            "QUERY_ROW_COUNT_MISMATCH",
            "query row count is outside the expected bounds",
            {"row_count": row_count, "min_rows": min_rows, "max_rows": max_rows},
        )
    if kind == "validate_fails_with_code":
        result = runtime.validate(query, **call)
        code = str(spec.get("code", "") or "")
        actual_code = str((result.get("errors") or [{}])[0].get("code", "") or "")
        ok = (not result["ok"]) and actual_code == code
        return _test_result(
            test_id,
            ok,
            "VALIDATION_CODE_MISMATCH",
            "validation error code did not match expectation",
            {"expected": code, "actual": actual_code},
        )
    if kind == "explain_contains":
        result = runtime.compile(query, **call)
        needle = str(spec.get("text", "") or "")
        blob = json.dumps(result, sort_keys=True, default=str)
        ok = needle in blob
        return _test_result(
            test_id,
            ok,
            "EXPLAIN_TEXT_MISMATCH",
            "explain output did not contain expected text",
            {"needle": needle},
        )
    if kind == "query_matches_snapshot":
        result = runtime.query(query, **call)
        expected_rows = list(spec.get("expected_rows", []) or [])
        payload = runtime.engine_payload(query, **call)
        if "parts" in payload:
            columns, zone = joined_output_columns(runtime, payload)
        else:
            compiled = runtime._compile(payload, policy_context={})
            columns = output_columns(runtime._config, compiled)
            zone = _time_zone(runtime._config, compiled)
        encoded_expected = result_rows(expected_rows, output_columns=columns, zone=zone)
        # A snapshot that leaves out a series' period_partial flag is compared without it.
        if not any(PERIOD_PARTIAL in row for row in expected_rows):
            shown = [
                {k: v for k, v in row.items() if k != PERIOD_PARTIAL} for row in result["rows"]
            ]
            result = {**result, "rows": shown}
        actual_rows = _typed_rows(result)
        ok = actual_rows == _typed_rows(encoded_expected)
        return _test_result(
            test_id,
            ok,
            "SNAPSHOT_MISMATCH",
            "query rows do not match the expected snapshot",
            {"expected_rows": expected_rows, "actual_rows": actual_rows},
        )
    if kind == "metric_equals_query":
        metric_query = dict(spec.get("metric_query", query) or {})
        expected_query = dict(spec.get("expected_query", {}) or {})
        metric_rows = _typed_rows(runtime.query(metric_query, **call))
        expected_rows = _typed_rows(runtime.query(expected_query, **call))
        ok = metric_rows == expected_rows
        return _test_result(
            test_id,
            ok,
            "METRIC_QUERY_MISMATCH",
            "metric query and expected query returned different results",
            {"metric_rows": metric_rows, "expected_rows": expected_rows},
        )
    if kind == "caveat_applies":
        return _caveat_applies_test(runtime, test_id, spec, query, call)
    return _test_result(
        test_id, False, "INVALID_CONFIG", "unknown package test kind", {"kind": kind}
    )


def _caveat_applies_test(
    runtime: Runtime,
    test_id: str,
    spec: dict[str, Any],
    query: dict[str, Any],
    call: dict[str, Any],
) -> dict[str, Any]:
    """Whether validating ``query`` states caveat ``spec['caveat']`` (``applies: false``: it
    must not). A refused query fails the test with its own error, whichever form it takes."""
    caveat_id = spec.get("caveat")
    expected = spec.get("applies", True)
    if not isinstance(caveat_id, str) or not caveat_id.strip():
        return _test_result(
            test_id,
            False,
            "INVALID_CONFIG",
            "a caveat_applies test must name the caveat it checks in caveat",
            {"kind": "caveat_applies", "field": "caveat"},
        )
    caveat_id = caveat_id.strip()
    known = sorted(row.id for row in runtime.package_config.semantic_caveats)
    if caveat_id not in known:
        return _test_result(
            test_id,
            False,
            "INVALID_CONFIG",
            f"caveat_applies names caveat {caveat_id!r}, which the package does not declare",
            {"caveat": caveat_id, "known_caveats": known},
        )
    if not isinstance(expected, bool):
        return _test_result(
            test_id,
            False,
            "INVALID_CONFIG",
            "a caveat_applies test's applies must be true or false",
            {"kind": "caveat_applies", "field": "applies", "value": expected},
        )
    result = runtime.validate(query, verbosity="compact", **call)
    if not result["ok"]:
        error = dict((result.get("errors") or [{}])[0])
        return _test_result(
            test_id,
            False,
            str(error.get("code", "") or "INVALID_QUERY"),
            str(error.get("message", "") or "the test's query was refused"),
            {"caveat": caveat_id, **dict(error.get("details", {}) or {})},
        )
    applied = [
        str(row.get("details", {}).get("caveat_id", ""))
        for row in result.get("warnings") or []
        if row.get("code") == "SEMANTIC_CAVEAT_APPLIED"
    ]
    applies = caveat_id in applied
    message = (
        f"caveat {caveat_id!r} did not apply to the query"
        if expected
        else f"caveat {caveat_id!r} applied to the query, which the test says it must not"
    )
    return _test_result(
        test_id,
        applies == expected,
        "CAVEAT_APPLIES_MISMATCH",
        message,
        {"caveat": caveat_id, "expected_applies": expected, "applied_caveats": applied},
    )


def _test_result(
    test_id: str, ok: bool, code: str, message: str, details: dict[str, Any]
) -> dict[str, Any]:
    result = {"id": test_id, "ok": ok}
    if not ok:
        result["error"] = {"code": code, "message": message, "details": details}
    return result


def _check_errors(report: dict[str, Any]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for name, check in dict(report.get("checks", {}) or {}).items():
        if name == "impact" or not isinstance(check, dict):
            continue
        for error in list(check.get("errors", []) or []):
            errors.append({"check": name, **dict(error)})
    return errors


def _package_snapshot(snapshot: LoadedPackageSnapshot) -> dict[str, Any]:
    """Review the complete canonical semantics, without a second field allowlist."""
    names = {
        "metric_recipes": "metrics",
        "semantic_policies": "policies",
        "semantic_caveats": "caveats",
    }
    sections = {}
    for name, value in snapshot.semantic.items():
        if isinstance(value, list) and all(isinstance(row, dict) and "id" in row for row in value):
            rows = {row["id"]: dict(row) for row in value}
            if name == "measures":
                for row in rows.values():
                    row["expression"] = row.pop("expr")
        else:
            rows = {name: value if isinstance(value, dict) else {"value": value}}
        sections[names.get(name, name)] = rows
    return sections


def _diff_snapshots(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    changes: list[dict[str, Any]] = []
    for section in sorted(set(before) | set(after)):
        before_rows = dict(before.get(section, {}) or {})
        after_rows = dict(after.get(section, {}) or {})
        # Caveats are advisory by contract: they never alter SQL, rows, or
        # policy, so their edits count as metadata-only in review summaries.
        advisory = section == "caveats"
        ids = sorted(set(before_rows) | set(after_rows))
        for object_id in ids:
            if object_id not in before_rows:
                changes.append(
                    {
                        "object_id": object_id,
                        "kind": section,
                        "change_type": "added",
                        "behavior_change": not advisory,
                        "changed_fields": list(sorted(after_rows[object_id].keys())),
                    }
                )
                continue
            if object_id not in after_rows:
                changes.append(
                    {
                        "object_id": object_id,
                        "kind": section,
                        "change_type": "removed",
                        "behavior_change": not advisory,
                        "changed_fields": list(sorted(before_rows[object_id].keys())),
                    }
                )
                continue
            before_row = before_rows[object_id]
            after_row = after_rows[object_id]
            if before_row == after_row:
                continue
            changed_fields = sorted(
                {
                    key
                    for key in set(before_row) | set(after_row)
                    if before_row.get(key) != after_row.get(key)
                }
            )
            metadata_only = advisory or set(changed_fields).issubset({"meta"})
            changes.append(
                {
                    "object_id": object_id,
                    "kind": section,
                    "change_type": "changed",
                    "behavior_change": not metadata_only,
                    "changed_fields": changed_fields,
                }
            )
    return {
        "summary": {
            "changes_total": len(changes),
            "behavior_changes": sum(1 for change in changes if change["behavior_change"]),
            "metadata_only_changes": sum(1 for change in changes if not change["behavior_change"]),
        },
        "changes": changes,
    }


def _impacted_metric_ids(config, changes: list[dict[str, Any]]) -> list[str]:
    # Graph, policy, temporal and domain changes can affect dynamic plan choices;
    # without a selected query, conservatively review every metric.
    if any(
        row["behavior_change"] and row["kind"] not in {"measures", "metrics"} for row in changes
    ):
        return sorted(recipe.id for recipe in config.metric_recipes)
    affected = {row["object_id"] for row in changes}
    expressions = {
        recipe.id: json.dumps(expr_to_dict(recipe.expression), sort_keys=True, default=str)
        for recipe in config.metric_recipes
    }
    while True:
        discovered = {
            key
            for key, expression in expressions.items()
            if any(changed in expression for changed in affected)
        }
        if discovered.issubset(affected):
            return sorted(set(expressions) & affected)
        affected.update(discovered)


def _impact_markdown(
    changes: list[dict[str, Any]],
    impacted_metrics: list[str],
    reviewer_teams: list[str],
    risk: str,
    route_lines: list[str],
) -> str:
    lines = [
        "# Semantic Impact Report",
        "",
        f"- Risk: `{risk}`",
        f"- Changes: `{len(changes)}`",
        f"- Impacted metrics: `{len(impacted_metrics)}`",
    ]
    if reviewer_teams:
        lines.append(f"- Reviewer teams: `{', '.join(reviewer_teams)}`")
    lines.append("")
    for change in changes[:20]:
        lines.append(
            f"- `{change['change_type']}` `{change['kind']}` `{change['object_id']}` fields={', '.join(change['changed_fields'])}"
        )
    if route_lines:
        lines.extend(["", "## Route Changes", *route_lines])
    if impacted_metrics:
        lines.extend(["", "## Impacted Metrics"])
        lines.extend([f"- `{metric_id}`" for metric_id in impacted_metrics[:20]])
    return "\n".join(lines)


# Longer than any sane ref; bounds what reaches the git command line.
_MAX_GIT_REF = 256
_GIT_LOCATION_ENV = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR"}
)


@contextlib.contextmanager
def _comparison_source(
    source_path: str, *, compare_path: str, base_ref: str
) -> Iterator[tuple[str, str, str]]:
    """The package to compare against, as (path to load, label, where it came from).

    A ``base_ref`` package is extracted to a temporary directory that is
    removed when the comparison is done.
    """
    if compare_path:
        resolved = str(Path(compare_path).resolve())
        yield resolved, resolved, resolved
        return
    if base_ref:
        with tempfile.TemporaryDirectory(prefix="semantic-rails-package-") as temporary:
            extracted, origin = _extract_package_from_git(source_path, base_ref, Path(temporary))
            yield extracted, base_ref, origin
        return
    raise SemanticLayerError(
        "INVALID_CONFIG", "Provide either compare_path or base_ref for diff and impact reports"
    )


def _git(repo: Path, *args: str) -> bytes:
    # GIT_DIR and friends would point git at another repository than -C, and
    # a package directory named like pathspec magic must be taken literally.
    env = {key: value for key, value in os.environ.items() if key not in _GIT_LOCATION_ENV}
    return subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env=env,
        timeout=60,
    ).stdout


def _extract_package_from_git(
    source_path: str, base_ref: str, destination: Path
) -> tuple[str, str]:
    """Write the package as it was at ``base_ref`` under ``destination``.

    The ref resolves in the git repository that holds the package, which need
    not be the engine's. Only regular files with plain relative names are
    written, and only inside ``destination``. Unsupported entries, ambiguous
    names and read/write failures reject the entire comparison: skipping one
    could make a removed metric appear unchanged. Returns the
    extracted package directory and a ``<ref>@<commit>:<path>`` description
    of its origin.
    """
    package_root = Path(package_root_for_source(source_path)).resolve()
    ref = str(base_ref or "").strip()
    if (
        not ref
        or ref.startswith("-")
        or len(ref) > _MAX_GIT_REF
        or any(ord(character) < 32 or character == "\x7f" for character in ref)
    ):
        raise SemanticLayerError(
            "INVALID_CONFIG", f"base_ref {str(base_ref)[:80]!r} is not a git revision"
        )
    try:
        repo = Path(
            os.fsdecode(_git(package_root, "rev-parse", "--show-toplevel").removesuffix(b"\n"))
        )
        # Where git sees the package, which a case-insensitive file system can
        # spell differently from package_root.
        prefix = os.fsdecode(_git(package_root, "rev-parse", "--show-prefix").removesuffix(b"\n"))
        prefix = prefix.removesuffix("/")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"Package path '{package_root}' is not inside a git repository; use compare_path",
        ) from exc
    try:
        commit = (
            _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
            .decode("ascii")
            .strip()
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SemanticLayerError(
            "OBJECT_NOT_FOUND", f"git ref {ref!r} does not name a commit in '{repo}'"
        ) from exc
    try:
        listing = _git(
            repo, "ls-tree", "-r", "-z", "--full-tree", commit, *(["--", prefix] if prefix else [])
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _baseline_error(ref, "could not list package files") from exc
    target_root = destination / package_root.name
    entries: list[tuple[str, tuple[str, ...], str]] = []
    seen_names: dict[tuple[str, ...], tuple[str, ...]] = {}
    file_names: set[tuple[str, ...]] = set()
    for entry in filter(None, listing.split(b"\0")):
        try:
            meta, separator, raw_name = entry.partition(b"\t")
            mode, kind, obj = meta.decode("ascii").split()
            if not separator:
                raise ValueError("missing tree entry separator")
            name = os.fsdecode(raw_name)
        except (UnicodeError, ValueError) as exc:
            raise _baseline_error(ref, "malformed package tree entry") from exc
        parts = _package_file_parts(name, prefix)
        if kind != "blob" or mode not in {"100644", "100755"} or parts is None:
            raise _baseline_error(ref, f"unsupported package tree entry {name[:120]!r}")
        for depth in range(1, len(parts) + 1):
            canonical = tuple(
                unicodedata.normalize("NFC", part).casefold() for part in parts[:depth]
            )
            original = parts[:depth]
            prior = seen_names.setdefault(canonical, original)
            if prior != original or canonical in file_names:
                raise _baseline_error(ref, f"ambiguous package tree name {name[:120]!r}")
        file_names.add(canonical)
        entries.append((name, parts, obj))
    if not entries:
        raise SemanticLayerError(
            "OBJECT_NOT_FOUND", f"No package files found for '{prefix or '.'}' at git ref '{ref}'"
        )
    try:
        if target_root.exists() or target_root.is_symlink():
            raise _baseline_error(ref, "extraction destination is not empty")
    except OSError as exc:
        raise _baseline_error(ref, "could not inspect extraction destination") from exc
    for name, parts, obj in entries:
        target = target_root.joinpath(*parts)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                raise _baseline_error(ref, f"ambiguous package tree name {name[:120]!r}")
            data = _git(repo, "cat-file", "blob", obj)
            if target.write_bytes(data) != len(data) or target.read_bytes() != data:
                raise _baseline_error(ref, f"could not verify package file {name[:120]!r}")
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise _baseline_error(
                ref, f"could not materialize package file {name[:120]!r}"
            ) from exc
    return str(target_root), f"{ref}@{commit[:12]}:{prefix or '.'}"


def _baseline_error(ref: str, reason: str) -> SemanticLayerError:
    return SemanticLayerError(
        "INVALID_CONFIG", f"Git baseline {ref!r} cannot be compared: {reason}"
    )


def _package_file_parts(name: str, prefix: str) -> tuple[str, ...] | None:
    """A tree entry's path inside the package, or None when it is not a plain one."""
    parts = name.split("/")
    leading = prefix.split("/") if prefix else []
    if any(part in {"", ".", ".."} for part in parts) or parts[: len(leading)] != leading:
        return None
    inside = tuple(parts[len(leading) :])
    # A drive or a backslash would let a Windows path leave the destination.
    if not inside or any("\\" in part or ":" in part for part in inside):
        return None
    return inside


def _typed_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Compare numbers by value while keeping encoded decimal strings distinct from text."""
    return _normalize_rows(
        {
            key: _canonical_number(Decimal(str(value)))
            if value is not None
            and result["column_types"].get(key, {}).get("type") in {"decimal", "float", "integer"}
            else value
            for key, value in row.items()
        }
        for row in result["rows"]
    )


def _normalize_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = [{key: _canonical_number(value) for key, value in row.items()} for row in rows]
    return sorted(normalized, key=lambda row: json.dumps(row, sort_keys=True, default=str))


def _canonical_number(value: Any) -> Any:
    """One form per number, so a DECIMAL result matches the int or float YAML loads.

    Whole numbers become ints and others Decimals without trailing zeros. A float
    compares as its shortest repr; Decimals compare exactly, to the last digit.
    """
    if isinstance(value, bool) or not isinstance(value, (float, Decimal)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return value
        value = Decimal(repr(value))
    elif not value.is_finite():
        return value
    if value == value.to_integral_value():
        return int(value)
    # A bare normalize() rounds to the default 28 digits; a DECIMAL can hold 38.
    return value.normalize(Context(prec=len(value.as_tuple().digits)))
