"""Experimental Apache Ossie 0.3 core model interchange. See docs/OSSIE_03_DRAFT.md."""

from copy import deepcopy
from pathlib import Path

from semantic_rails import Package
from semantic_rails.loader import load_package_texts
from semantic_rails.package_model import LoadedPackage

from ._exchange import EXTENSIONS, VENDOR, Doc, Warning, declarations, package_files, validate
from ._export import project
from ._import import translate

__all__ = ["Warning", "export_ossie", "import_ossie"]


def _document(pkg: LoadedPackage, definitions: Doc) -> tuple[Doc, list[Warning]]:
    doc, warnings = project(pkg)
    governance = {}
    for name, measure in pkg.measures.items():
        rule = measure.governance
        governance[name] = {
            "class": rule.measure_class,
            "allows": sorted(rule.allows),
            "across_groups": rule.across_groups,
            "across_periods": rule.across_periods,
        }
    data = {
        "format": "0.4.2",
        "definitions": definitions,
        "sha256": pkg.sha256,
        "governance": governance,
    }
    doc[EXTENSIONS] = [{"vendor_name": VENDOR, "data": data}]
    return doc, warnings


def export_ossie(
    package: Package, *, schema_path: str | Path | None = None, original: Doc | None = None
) -> tuple[Doc, list[Warning]]:
    """Export loaded definitions. Pass the original foreign model to preserve opaque data."""
    pkg: LoadedPackage = package._loaded
    if not pkg:
        raise ValueError("Expected a loaded package")
    if original is not None:
        files, warnings = import_ossie(
            original, warehouse=pkg.warehouse, schema=pkg.schema, schema_path=schema_path
        )

        restored = load_package_texts(files).loaded
        if not restored or restored.sha256 != pkg.sha256:
            raise ValueError("Package differs from the original import")
        return deepcopy(original), warnings
    doc, warnings = _document(pkg, declarations(pkg))
    if pkg.connection is not None:
        warnings.append(Warning("excluded", "package.yml", "connection"))
    validate(doc, schema_path)
    return doc, warnings


def import_ossie(
    doc: Doc,
    *,
    warehouse: str = "duckdb",
    schema: str = "main",
    schema_path: str | Path | None = None,
) -> tuple[dict[str, str], list[Warning]]:
    """Return relative YAML file names and texts. Never write files or open a warehouse."""
    validate(doc, schema_path)
    for ext in doc.get(EXTENSIONS, []):
        if ext["vendor_name"] != VENDOR:
            continue
        data = ext["data"]
        files, pkg = package_files(data.get("definitions", {}))
        expected, warnings = _document(pkg, data["definitions"])
        if expected != doc:
            raise ValueError("Conflicting core model or Semantic Rails extension")
        return files, warnings
    definitions, warnings = translate(doc, warehouse, schema)
    files, _ = package_files(definitions)
    warnings.append(
        Warning(
            "retain_original",
            doc["name"],
            "Pass original=doc on export for ai_context, extensions and unmapped metadata",
        )
    )
    return files, warnings
