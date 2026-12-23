"""semantic_rails._internal_names: a call that writes the name of an `internal: true` definition.

Private to the engine, for api.py. Such a name is for the package's own formulas: the catalog
lists none, and no call may use one. A call that writes one is decided in the package as
`unwritten` leaves it, where the definition stands under a name no call can write. So the word
means there what any unused word means, in every place of a call, and a metric that reads the
definition still answers. A call that is answered there writes the word for something else, such
as a new column's name, and is answered from the package itself.

With no view the caller may be the package's author, who is told that the name is not one for a
call (`told`). Under a view the reply is an unused name's.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import fields, is_dataclass, replace
from typing import Any

from semantic_rails.grammar import Conversion, ForEntry, NameRef
from semantic_rails.package_model import LoadedPackage, Package
from semantic_rails.refusal import Refusal
from semantic_rails.result import QueryResult

# Stands before a name no call can write: a code point Unicode keeps for a program's own use. It
# is not `UNNAMED`, which marks a name that no reply may show
_MARK = "\ufdd1"


def written_internal(
    package: LoadedPackage, call: Mapping[str, Any] | None, hidden: Collection[str]
) -> frozenset[str]:
    """The internal definitions whose names stand anywhere in a call. One the view hides is left
    to the view."""
    internal = {name for name, measure in package.measures.items() if measure.internal}
    internal |= {name for name, metric in package.metrics.items() if metric.internal}
    internal -= set(hidden)
    if not internal:
        return frozenset()
    words: set[str] = set()
    parts: list[Any] = [call]
    while parts:
        part = parts.pop()
        if isinstance(part, str):
            words.update(re.findall(r"[A-Za-z0-9_]+", part))
        elif isinstance(part, Mapping):
            parts += [*part.keys(), *part.values()]
        elif isinstance(part, list | tuple):
            parts += part
    return frozenset(internal & words)


def unwritten(package: Package, names: Collection[str]) -> Package:
    """The package with each of these definitions under a name no call can write, here and in the
    metrics that read it."""
    loaded: LoadedPackage = package._loaded

    def named(name: str) -> str:
        return _MARK + name if name in names else name

    def read(node: Any) -> Any:
        if isinstance(node, tuple):
            return tuple(read(item) for item in node)
        if not is_dataclass(node) or isinstance(node, type):
            return node
        changes = {f.name: read(getattr(node, f.name)) for f in fields(node)}
        if isinstance(node, NameRef):
            changes["name"] = named(node.name)
        elif isinstance(node, Conversion):
            changes |= {"base": named(node.base), "converted": named(node.converted)}
        elif isinstance(node, ForEntry):
            changes["measure"] = named(node.measure)
        return replace(node, **changes)

    left = package.model_copy()
    left._loaded = replace(
        loaded,
        models={
            name: replace(model, measures=tuple(map(named, model.measures)))
            for name, model in loaded.models.items()
        },
        measures={named(n): replace(m, name=named(n)) for n, m in loaded.measures.items()},
        metrics={
            named(n): replace(m, name=named(n), tree=read(m.tree), for_=read(m.for_))
            for n, m in loaded.metrics.items()
        },
    )
    return left


def as_written(reply: QueryResult) -> QueryResult:
    """A refusal of the package `unwritten` left, with every name as the package writes it."""
    text = reply.model_dump_json(by_alias=True)
    return QueryResult.model_validate_json(text.replace(_MARK, "")) if _MARK in text else reply


def told(reply: QueryResult, names: Collection[str]) -> Refusal | None:
    """What a caller with no view is told when the call is refused for one of these names, read as
    a definition's. An `order` entry may name a definition the call does not ask for."""
    refused = [reply.subject] if reply.reason in ("not_defined", "raw_column") else []
    if reply.errors and all(error.at.startswith("order[") for error in reply.errors):
        refused = [error.problem.partition(" ")[0] for error in reply.errors]
    name = next((name for name in refused if name in names), None)
    if name is None:
        return None
    return Refusal("not_available", "not_defined", name, f"{name} is not defined for a call.")
