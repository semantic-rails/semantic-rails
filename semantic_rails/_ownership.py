"""Model dependencies and role inheritance for definitions with multiple sources."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from types import MappingProxyType

from semantic_rails._hidden import reached
from semantic_rails.grammar import names_in
from semantic_rails.package_model import LoadedPackage
from semantic_rails.seam import own_table


def agreed_owner(values: Iterable[str | None], default: str | None) -> str | None:
    """Use the owners' common value, or the package default when none is established."""
    distinct = set(values)
    if len(distinct) == 1:
        return distinct.pop() or default
    return default


def metric_models(package: LoadedPackage) -> dict[str, frozenset[str]]:
    """For each metric, the tables of the measures it reads at any depth, its `for:` entries
    included, and the member table each `for:` entry counts: the tables its value counts. Every
    metric at once, each read once, inner metrics first with no recursion."""
    edges: dict[str, list[str]] = {}
    own: dict[str, frozenset[str]] = {}
    for name, defn in package.metrics.items():
        read = [*names_in(defn.tree), *(entry.measure for entry in defn.for_)]
        edges[name] = [n for n in read if n in package.metrics]
        # the member table a `for:` entry's own statement counts
        members = [own_table(package, entry.entity) for entry in defn.for_]
        own[name] = frozenset(
            [package.measures[n].model for n in read if n in package.measures]
            + [m for m in members if m is not None]
        )
    return reached(edges, own)


def with_metric_owners(package: LoadedPackage) -> LoadedPackage:
    """Inherit each missing role from the models a metric reads, including nested definitions."""
    if not package.metrics or not (
        package.business_owner
        or package.technical_owner
        or any(m.business_owner or m.technical_owner for m in package.models.values())
    ):
        return package
    sources = metric_models(package)
    resolved = {}
    for name, definition in package.metrics.items():
        models = [package.models[m] for m in sources[name]]
        resolved[name] = replace(
            definition,
            business_owner=definition.business_owner
            or agreed_owner((m.business_owner for m in models), package.business_owner),
            technical_owner=definition.technical_owner
            or agreed_owner((m.technical_owner for m in models), package.technical_owner),
        )
    return replace(package, metrics=MappingProxyType(resolved))
