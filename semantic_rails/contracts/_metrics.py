"""The metric document of a 0.4.0 package, version 2.

``metric_catalog`` builds ``MetricCatalog`` from the loaded package alone: no warehouse is read and
no module of the 0.3.8 engine is imported. One row for each measure and metric a call may name in
``metrics`` (an ``internal: true`` definition has none), sorted by name. What a row says a caller
can group it by and date it by, and a measure's class, the operations it allows and whether it may
be added up, are what ``catalog`` gives for the name with no caller view: the caller passes the
catalog's own entries in, so the catalog's rules are written once (``_catalog.py``, which this
module may not import).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from semantic_rails import __version__
from semantic_rails.contracts.model import MetricCatalog
from semantic_rails.contracts.producer import semantic_hash
from semantic_rails.grammar import MetricLine, names_in, print_tree
from semantic_rails.package_model import LoadedPackage

# Of a catalog entry, the keys a row carries: both kinds, then a measure's own three.
_FROM_CATALOG = ("clocks", "dimensions", "class", "allows", "may_be_added_up")


def metric_catalog(
    package: LoadedPackage, catalog: Mapping[str, Mapping[str, Any]]
) -> MetricCatalog:
    """The metric document of ``package``.

    ``catalog`` maps each measure's and metric's name to the JSON dump of its catalog entry with no
    caller view. A name the catalog does not list (an ``internal: true`` definition) has no row.
    """
    rows: list[dict[str, Any]] = []
    for name in sorted(set(package.measures) | set(package.metrics)):
        entry = catalog.get(name)
        if entry is None:
            continue
        measure = package.measures.get(name)
        if measure is not None:
            kind, formula, inputs = "measure", print_tree(measure.tree), []
            description = measure.description
        else:
            metric = package.metrics[name]
            kind, formula = "metric", print_tree(MetricLine(metric.tree, metric.unit))
            inputs, description = sorted(_measures_read(package, name)), metric.description
        row: dict[str, Any] = {
            "id": f"metric.{name}",
            "name": name,
            "kind": kind,
            "formula": formula,
            "call": {"metrics": [name]},
            "inputs": inputs,
            "description": description if description and description.strip() else None,
        }
        row.update({key: entry[key] for key in _FROM_CATALOG if key in entry})
        rows.append(row)
    return MetricCatalog.model_validate(
        {
            "producer": {"name": "semantic-rails", "version": __version__},
            "package": {
                "id": package.name,
                "namespace": package.name,
                "revision": package.revision,
                "semantic_hash": semantic_hash(package),
            },
            "metrics": rows,
        }
    )


def _measures_read(package: LoadedPackage, metric: str) -> set[str]:
    """The measures a metric reads, at any depth: through the metrics its formula names, and the
    measure (or metric) of each ``for:`` entry, which decides the rows it counts."""
    found: set[str] = set()
    seen: set[str] = set()
    todo = [metric]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        if name in package.measures:
            found.add(name)
            continue
        definition = package.metrics.get(name)
        if definition is None:
            continue
        todo += names_in(definition.tree)
        todo += [entry.measure for entry in definition.for_]
    return found
