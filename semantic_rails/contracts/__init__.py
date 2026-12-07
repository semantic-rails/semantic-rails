"""Versioned public contracts owned by the Semantic Rails engine.

The JSON artifacts beside this module are the canonical wire contracts for
the public engine.  They are package data, so consumers can inspect them with
``importlib.resources`` after installing the wheel instead of depending on a
source checkout.

The semantic validation contract deliberately stops at the framework-neutral
``semantic`` section.  dbt, SQLMesh, and future integrations own their
``binding`` sections and compose their schemas with
``semantic_contract.v1.json``.

The names the dbt and SQLMesh contract repos import stay here. ``export_semantic_contract`` is
the door to ``semantic_rails.export_contract``: it reads a 0.4.0 package and returns the
contract's JSON dump, a plain dict. ``export_metric_portability`` is the same door to
``export_contract(format="metrics")``: the metric document of version 2.
``compare_metric_portability`` is not rebuilt.
"""

from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path
from typing import Any

from .drift import diff_semantic_contract
from .metric_portability import export_metric_portability
from .producer import CONTRACT_FORMAT_VERSION, export_semantic_contract

__all__ = [
    "CONTRACT_FORMAT_VERSION",
    "CONTRACT_NAMES",
    "contract_path",
    "diff_semantic_contract",
    "export_metric_portability",
    "load_contract_fixture",
    "export_semantic_contract",
    "load_contract",
]


CONTRACT_NAMES = (
    "semantic_contract.v1.json",
    "validation_report.v1.json",
)


def contract_path(name: str) -> Path:
    """Return a filesystem path for a packaged contract artifact.

    ``importlib.resources`` may return a non-``Path`` traversable for zipped
    imports. Semantic Rails wheels are installed unpacked by supported Python
    installers, so converting here gives CLI/build tooling a convenient stable
    path while :func:`load_contract` remains the portable read API.
    """

    if name not in CONTRACT_NAMES:
        raise ValueError(f"Unknown Semantic Rails contract {name!r}")
    return Path(str(files(__package__).joinpath(name)))


def load_contract(name: str) -> dict[str, Any]:
    """Load one canonical contract artifact from the installed distribution."""

    if name not in CONTRACT_NAMES:
        raise ValueError(f"Unknown Semantic Rails contract {name!r}")
    resource = files(__package__).joinpath(name)
    return dict(json.loads(resource.read_text(encoding="utf-8")))


def load_contract_fixture(name: str) -> dict[str, Any]:
    """Load the versioned, engine-owned consumer conformance corpus."""
    if name != "metric_portability.v1.json":
        raise ValueError(f"Unknown Semantic Rails contract fixture {name!r}")
    return dict(
        json.loads(files(__package__).joinpath("fixtures", name).read_text(encoding="utf-8"))
    )
