"""Shared by the suite's tools: where things are, strict YAML reading, one fixed YAML form, datasets, values."""

from __future__ import annotations

import datetime as dt
import hashlib
import pathlib
import sys
import uuid
from decimal import Decimal
from typing import Any

import yaml

HERE = pathlib.Path(__file__).resolve().parent
HOME = HERE.parent
CASES = HOME / "bank"
PACKAGES = HOME / "packages"
DATASETS = HOME / "datasets"
DATASETS_YML = HOME / "datasets.yml"


# ---------------------------------------------------------------- strict YAML reading
class RepeatedKey(yaml.YAMLError):
    """A key written twice in one map. PyYAML alone keeps the last and says nothing."""


class _StrictLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: _StrictLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    loader.flatten_mapping(node)
    seen: dict[Any, int] = {}
    for key_node, _value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            hash(key)
        except TypeError as error:
            raise yaml.YAMLError(
                f"line {key_node.start_mark.line + 1}: a key that is a map or a list"
            ) from error
        if key in seen:
            raise RepeatedKey(
                f"line {key_node.start_mark.line + 1}: repeated key {key!r} "
                f"(first at line {seen[key]})"
            )
        seen[key] = key_node.start_mark.line + 1
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_yaml(text: str) -> Any:
    """Read YAML, refusing a repeated key. Raises yaml.YAMLError (RepeatedKey is one)."""
    return yaml.load(text, Loader=_StrictLoader)  # noqa: S506 (a SafeLoader subclass)


def read_yaml(path: pathlib.Path) -> Any:
    return load_yaml(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- one fixed YAML form
class Flow(list):
    """A list written on one line: [a, b, c]."""


class FlowMap(dict):
    """A map written on one line: {a: 1, b: 2}."""


class Exact(str):
    """A decimal amount written as a bare YAML number with every digit it has."""


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:  # never write &id001 anchors
        return True


def _represent_str(dumper: _Dumper, value: str) -> yaml.Node:
    if "\n" in value:
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", value)


_Dumper.add_representer(str, _represent_str)
_Dumper.add_representer(
    Flow, lambda d, v: d.represent_sequence("tag:yaml.org,2002:seq", list(v), flow_style=True)
)
_Dumper.add_representer(
    FlowMap, lambda d, v: d.represent_mapping("tag:yaml.org,2002:map", dict(v), flow_style=True)
)
_Dumper.add_representer(Exact, lambda d, v: d.represent_scalar("tag:yaml.org,2002:float", str(v)))


def dump_yaml(doc: Any) -> str:
    """The one form every tool writes: block maps in the order given, wide lines, | for text with line breaks."""
    return yaml.dump(
        doc,
        Dumper=_Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=1000,
        default_flow_style=False,
    )


# ---------------------------------------------------------------- values: database -> case file
SIX = Decimal("0.000001")
MAX_FLOAT_DIGITS = 15  # a YAML number read back as a float keeps this many digits


def plain_value(value: Any) -> Any:
    """One database value in the form a case file holds it.

    Integers and decimal amounts at full precision; rates and averages (floats, and decimals with
    more than 6 places) to 6 places; dates and timestamps as ISO text. A decimal amount with more
    digits than a YAML number keeps is written as text, digit for digit."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(
                "a NaN or an infinite value: change the SQL so it returns a number or NULL"
            )
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded
    if isinstance(value, Decimal):
        if value != value.to_integral_value() and -value.as_tuple().exponent > 6:
            value = value.quantize(SIX)
        value = value.normalize()
        if value == value.to_integral_value():
            return int(value)
        text = format(value, "f")
        if len(value.as_tuple().digits) > MAX_FLOAT_DIGITS:
            return text  # as text, so no digit is lost
        return Exact(text)
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.UTC).replace(tzinfo=None)
        return value.isoformat()
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    raise ValueError(
        f"a value of type {type(value).__name__} ({value!r}): change the SQL so each column "
        "is a number, text, a boolean, a date or a timestamp"
    )


def comparable(value: Any) -> Any:
    """One comparable form for a value read back from a case file and for a fresh plain_value()."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal, Exact)):
        return Decimal(str(value)).quantize(SIX)
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()  # an ISO date left without quotes in a hand-written file
    return value


def row_sort_key(row: list[Any]) -> tuple:
    """A fixed order for rows whose order the case does not fix: blanks last, text by code point."""
    key = []
    for value in row:
        value = comparable(value)
        if value is None:
            key.append((2, ""))
        elif isinstance(value, (bool, Decimal)):
            key.append((0, Decimal(int(value)) if isinstance(value, bool) else value))
        else:
            key.append((1, str(value)))
    return tuple(key)


# ---------------------------------------------------------------- marked values of a case file
UUID_MARK = "$uuid"


def unmark(value: Any) -> Any:
    """A value of a case file as the Python value the engine is given. Maps and lists are walked; every
    other value is returned as it is. Raises ValueError on text that is no UUID."""
    if isinstance(value, dict):
        if set(value) == {UUID_MARK}:
            return uuid.UUID(str(value[UUID_MARK]))
        return {key: unmark(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [unmark(inner) for inner in value]
    return value


# ---------------------------------------------------------------- datasets
def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_datasets() -> dict[str, dict]:
    """Each entry gains "path": the absolute path of its DuckDB file, and "home": the file that lists it."""
    out: dict[str, dict] = {}
    if DATASETS_YML.exists():
        doc = read_yaml(DATASETS_YML) or {}
        for name, entry in (doc.get("datasets") or {}).items():
            entry = dict(entry)
            entry["home"] = DATASETS_YML
            entry["path"] = (HOME / entry["file"]).resolve() if entry.get("file") else None
            out[name] = entry
    for own in sorted(DATASETS.glob("*/dataset.yml")):
        try:
            entry = dict(read_yaml(own) or {})
        except (yaml.YAMLError, TypeError, ValueError):
            print(f"note  skipped {own.relative_to(HOME)}: it does not read yet", file=sys.stderr)
            continue  # another author's file, half written
        name = entry.get("name") or own.parent.name
        if name in out:
            raise SystemExit(f"dataset {name} is listed twice: {out[name]['home']} and {own}")
        entry["home"] = own
        entry["path"] = (own.parent / entry["file"]).resolve() if entry.get("file") else None
        out[name] = entry
    return out


def connect(entry: dict):
    """A read-only DuckDB connection on a dataset, in UTC, with the dataset's schema as the search path."""
    import duckdb

    path = entry.get("path")
    if path is None or not pathlib.Path(path).exists():
        raise FileNotFoundError(f"dataset file not found: {path}")
    con = duckdb.connect(str(path), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    schema = entry.get("schema")
    if schema:
        con.execute(f"SET search_path = '{schema}'")
    return con


def case_files(args: list[str]) -> list[pathlib.Path]:
    """The case files named, or every cases/*.yml. A *.questions.yml file is never a case file."""
    if args:
        paths = [
            pathlib.Path(a) if pathlib.Path(a).is_absolute() else (pathlib.Path.cwd() / a)
            for a in args
        ]
        paths = [p if p.exists() else CASES / pathlib.Path(p).name for p in paths]
    else:
        paths = sorted(CASES.glob("*.yml"))
    return [p for p in paths if not p.name.endswith(".questions.yml")]
