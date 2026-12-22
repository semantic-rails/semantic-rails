"""Type compatibility of two column operands, using known declarations or catalog types."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any

from semantic_rails._grammar.classification import row_family
from semantic_rails._grammar.literals import _period, _show_number
from semantic_rails._profiler import _family, _unwrapped_type
from semantic_rails.grammar import Comparison, InList, Lit, Reference, _walk, print_tree
from semantic_rails.package_model import ModelDef
from semantic_rails.refusal import CallError, Refusal
from semantic_rails.result import WarehouseError


def column_pairs(value: Any) -> Iterator[tuple[Reference, Reference]]:
    for node in _walk(value):
        if isinstance(node, Comparison) and isinstance(node.value, Reference):
            yield node.name, node.value


def column_family(
    model: ModelDef, column: str, physical: Callable[[str], str | None]
) -> str | None:
    def resolve(name: str) -> str | None:
        raw = physical(name)
        if raw:
            return family(raw)
        return "time" if any(c.name == name for c in model.clocks) else None

    derived = model.derived.get(column)
    return resolve(column) if derived is None else row_family(derived.value, resolve)


def family(raw: str) -> str | None:
    name = _unwrapped_type(raw)
    if name.startswith("TIME") and not name.startswith("TIMESTAMP"):
        return "time-of-day"
    if name.startswith(("ENUM(", "ENUM8(", "ENUM16(")):
        return "text"
    return _family(raw)


def mismatch(left: str | None, right: str | None) -> str | None:
    if left and right and left != right:
        return f"Cannot compare {left} and {right} columns. Compare columns of compatible types."
    return None


# How a warehouse says that a column and a literal do not compare: DuckDB's own words, since its
# driver gives no code, PostgreSQL's SQLSTATE and ClickHouse's numbered code.
_DUCKDB_WORDS = ("Binder Error: Cannot compare values of type", "Conversion Error: ")
_TYPE_CODES = {
    "postgres": {"42883", "42804", "22P02", "22007", "22008"},
    "clickhouse": {"6", "27", "38", "41", "43", "53", "70", "72", "376", "386", "467"},
}


def refused_by_type(warehouse: str, error: WarehouseError) -> bool:
    if error.kind != "warehouse_error":
        return False
    if warehouse in ("duckdb", "motherduck", "ducklake"):
        return (error.message or "").startswith(_DUCKDB_WORDS)
    return error.code in _TYPE_CODES.get(warehouse, ())


# A column's family as a reply names it, and what a literal beside it has to be.
_KINDS = {
    "text": ("a text", "text"),
    "number": ("a number", "a number"),
    "boolean": ("a true or false", "true or false"),
    "time": ("a date or time", "a date"),
    "time-of-day": ("a time of day", "a time of day"),
    "uuid": ("a UUID", "a UUID"),
}


def literal_fault(
    at: str, node: Comparison | InList, kind: str | None, *, clock: bool = False
) -> CallError | None:
    """The fault of comparing a column of this family with a literal that is no value of it, with
    the comparison to write; None when every literal reads as one, or the family is not known.

    Some warehouses answer such a comparison (DuckDB casts the text of `code = 5`, ClickHouse
    compares a moment with a number), so this explains a refusal and never makes one."""
    if kind not in _KINDS:
        return None
    values = node.values if isinstance(node, InList) else (node.value,)
    period = clock and isinstance(node, Comparison)  # `ordered_at = 2026-01` is the whole month
    wrong = [v for v in values if isinstance(v, Lit) and not _reads_as(kind, v, period)]
    if not wrong:
        return None
    column, noun = _KINDS[kind]
    shown = print_tree(node.name)
    fixed = {id(v): _example(kind, v) for v in wrong}
    example = print_tree(
        replace(node, values=tuple(dict.fromkeys(fixed.get(id(v), v) for v in node.values)))
        if isinstance(node, InList)
        else replace(node, value=fixed[id(node.value)])
    )
    lead = "write" if kind == "text" else f"compare it with {noun}, such as"
    return CallError(
        at=at,
        problem=f"{shown} is {column} column, and {_written(wrong[0])} is not {noun}.",
        fix=f"{lead} {example}",
    )


def _reads_as(kind: str, value: Lit, period: bool) -> bool:
    if value.kind == "null" or value.kind == kind:
        return True
    if value.kind not in ("text", "period"):
        return False
    text = str(value.value)
    if kind == "text" or (period and _period(text) is not None):
        return True
    if kind == "boolean":
        return text.lower() in _BOOLEAN_TEXTS
    read: dict[str, Callable[[str], object]] = {
        "number": Decimal,
        "time": dt.datetime.fromisoformat,
        "time-of-day": dt.time.fromisoformat,
        "uuid": uuid.UUID,
    }
    try:
        read[kind](text.strip())
    except (ValueError, ArithmeticError):
        return False
    return True


_BOOLEAN_TEXTS = {"true", "false", "t", "f", "yes", "no", "y", "n", "on", "off", "1", "0"}


def _written(value: Lit) -> str:
    if value.kind == "number":
        return _show_number(value.value)  # type: ignore[arg-type]
    if value.kind == "boolean":
        return str(value.value).lower()
    text = str(value.value)
    return "'" + text.replace("'", "''") + "'" if value.kind == "text" else text


def _example(kind: str, value: Lit) -> Lit:
    """The literal to write: the call's own as text, else one of the right kind, near it for a
    date (the first day of a year or a period)."""
    if kind == "text":
        return Lit("text", _written(value))
    if kind == "time":
        period = _period(_written(value).strip("'"))
        return Lit("period", period.first_day.isoformat() if period else "2026-01-31")
    if kind == "number":
        return Lit("number", 10)
    if kind == "boolean":
        return Lit("boolean", True)
    return Lit("text", "10:30:00" if kind == "time-of-day" else str(uuid.UUID(int=0)))


# A conditional numeric operation requires a positive type match. A user-defined name
# beginning with "int", or an array of integers, does not establish a numeric input.
# DuckDB's BIGNUM is excluded because multiplication promotes it to floating point.
_NUMERIC_TYPE = re.compile(
    r"(?:U?(?:(?:TINY|SMALL|BIG|HUGE)INT|INT(?:EGER|8|16|32|64|128|256)?)"
    r"|FLOAT(?:32|64)?|DOUBLE(?: PRECISION)?|REAL|DECFLOAT(?:\(\d+\))?"
    r"|(?:DECIMAL(?:32|64|128|256)?|NUMBER|(?:BIG)?NUMERIC)(?:\(\d+(?:,\s*\d+)?\))?)"
    r"(?:\[(?:SB\d+|DOUBLE)\])?"
)


def scalar_type(raw: str | None) -> str | None:
    """A compact catalog label for a known physical type. Do not guess from a column's name."""
    if not raw:
        return None
    name = _unwrapped_type(raw)
    if _NUMERIC_TYPE.fullmatch(name):
        return "int" if "INT" in name else "decimal"
    return {"time": "datetime", "text": "text", "boolean": "bool"}.get(family(raw) or "")


def probe_problem(rows: tuple[tuple[Any, ...], ...], columns: tuple[str, ...]) -> Refusal | None:
    pairs = sum(name.startswith("t") for name in columns)
    if len(rows) != 1 or not columns or len(rows[0]) != len(columns) or pairs % 2:
        raise ValueError("The warehouse returned an unreadable type check.")
    types = [family(str(raw)) for raw in rows[0]]
    for left, right in zip(types[:pairs:2], types[1:pairs:2], strict=True):
        if problem := mismatch(left, right):
            return Refusal("not_available", "unsupported", None, problem)
    if any(not _NUMERIC_TYPE.fullmatch(_unwrapped_type(str(raw))) for raw in rows[0][pairs:]):
        return Refusal(
            "not_available",
            "forbidden_by_rule",
            None,
            "This operation requires a supported numeric min/max input.",
        )
    return None
