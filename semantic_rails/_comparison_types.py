"""Type compatibility of two column operands, using known declarations or catalog types."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

from semantic_rails._grammar.classification import row_family
from semantic_rails._profiler import _family, _unwrapped_type
from semantic_rails.grammar import Comparison, Reference, _walk
from semantic_rails.package_model import ModelDef
from semantic_rails.refusal import Refusal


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
