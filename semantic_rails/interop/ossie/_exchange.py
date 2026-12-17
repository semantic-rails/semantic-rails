"""Interchange boundary. No connection settings, arbitrary paths or executable SQL."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from semantic_rails.findings import read_yaml_text
from semantic_rails.loader import load_package_texts
from semantic_rails.package_model import LoadedPackage

UPSTREAM = "7cc85d154536725ca60d2760f281cf222e5b77de"
_SCHEMA_DIGEST = "b19c09a4f917130f0027e97904497cf72fd643e6c88d4d7631c7f36f0862e244"
EXTENSIONS = "nonportable_extensions"
VENDOR = "SEMANTIC_RAILS"
Doc = dict[str, Any]


@dataclass(frozen=True)
class Warning:
    code: str
    path: str
    detail: str


def validate(doc: Doc, schema_path: str | Path | None) -> None:
    # The mutable draft version alone does not identify a schema. Never fetch one at runtime.
    fixture = Path(__file__).resolve().parents[3] / "tests/interop/fixtures" / UPSTREAM
    path = Path(schema_path) if schema_path else fixture / "ossie-schema.json"
    if not path.is_file():
        raise ValueError(f"Supply schema_path for apache/ossie at {UPSTREAM}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _SCHEMA_DIGEST:
        raise ValueError("Wrong Ossie schema revision")
    try:
        normalized = json.loads(json.dumps(doc, allow_nan=False))
    except TypeError as fault:
        raise ValueError("Expected JSON values") from fault
    if normalized != doc:
        raise ValueError("Expected JSON values with string keys")
    error = next(Draft202012Validator(json.loads(raw)).iter_errors(doc), None)
    if error:
        raise ValueError(f"Invalid Ossie document at {error.json_path} ({error.validator})")


def package_files(definitions: Doc) -> tuple[dict[str, str], LoadedPackage]:
    if not isinstance(definitions, dict) or not isinstance(definitions.get("package.yml"), dict):
        raise ValueError("Expected package declarations")
    if "connection" in definitions["package.yml"]:
        raise ValueError("Connection settings cannot be imported")
    files = {}
    for name, data in definitions.items():
        if name not in {"package.yml", "graph.yml"} and not re.fullmatch(
            r"(?:models|metrics)/[^./\\\x00][^/\\\x00]*\.yml", name
        ):
            raise ValueError("Invalid package file name")
        files[name] = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    result = load_package_texts(files)
    if not result.loaded:
        raise ValueError("Invalid package: " + ", ".join(f.code for f in result.findings))
    return files, result.loaded


def declarations(package: LoadedPackage) -> Doc:
    # Keep declared (including inherited vs overridden) metadata. Do not copy source
    # text, comments, test files, local database files or connection options.
    root = Path(package.root)
    names = {
        "package.yml",
        *(m.file for m in package.models.values()),
        *(m.file for m in package.metrics.values()),
    }
    if (root / "graph.yml").is_file():
        names.add("graph.yml")
    data: Doc = {}
    for name in sorted(names):
        value = read_yaml_text((root / name).read_text(encoding="utf-8"), file=name)
        if value.findings or not isinstance(value.data, dict):
            raise ValueError("Reload the package before exporting")
        data[name] = value.data
        if isinstance(value.data.get("as_of"), date):
            value.data["as_of"] = value.data["as_of"].isoformat()
    data["package.yml"].pop("connection", None)
    if data["package.yml"].get("package") is None:
        data["package.yml"]["package"] = package.name
    _, checked = package_files(data)
    if checked.sha256 != package.sha256:
        raise ValueError("Package changed since load")
    return data
