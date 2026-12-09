"""Type compatibility of two column operands, using known declarations or catalog types."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from semantic_rails._grammar.classification import row_family
from semantic_rails._profiler import _family, _unwrapped_type
from semantic_rails.grammar import Comparison, Reference, _walk
from semantic_rails.package_model import ModelDef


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


def probe_problem(rows: tuple[tuple[Any, ...], ...]) -> str | None:
    if len(rows) != 1 or not rows[0] or len(rows[0]) % 2:
        raise ValueError("The warehouse returned an unreadable column type check.")
    types = [family(str(raw)) for raw in rows[0]]
    for left, right in zip(types[::2], types[1::2], strict=True):
        if problem := mismatch(left, right):
            return problem
    return None
