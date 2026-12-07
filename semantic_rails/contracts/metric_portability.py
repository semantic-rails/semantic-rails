"""The contract repositories' door to the metric document.

``export_metric_portability(path)`` is the JSON dump of
``semantic_rails.export_contract(path, format="metrics")``: the metric document of a 0.4.0 package,
version 2, as a plain dict. The 0.3.8 document (version 1), its ``namespace=`` and
``import_provenance=`` arguments and ``compare_metric_portability`` are not rebuilt.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from semantic_rails.contracts.model import MetricCatalog
    from semantic_rails.package_model import Package


def export_metric_portability(path: str | Path | Package) -> dict[str, Any]:
    """The metric document of a 0.4.0 package, as the plain dict the contract repos read.

    A path that does not load raises ``PackageInvalid``, as ``load_package`` does. No
    warehouse is read.
    """
    from semantic_rails.api import export_contract

    document = cast("MetricCatalog", export_contract(path, format="metrics"))
    return document.model_dump(mode="json")
