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
    if _unwrapped_type(raw).startswith(("ENUM8(", "ENUM16(")):
        return "text"
    return _family(raw)


def mismatch(left: str | None, right: str | None) -> str | None:
    if left and right and left != right:
        return f"Cannot compare {left} and {right} columns. Compare columns of compatible types."
    return None
