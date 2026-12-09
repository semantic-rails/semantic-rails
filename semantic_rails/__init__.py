"""Semantic Rails — governed semantic-layer runtime.

This module exports the functions of ``semantic_rails.api``,
``__version__``, the public types, ``ArgumentInvalid`` and ``SqlExecutor``,
so ``from semantic_rails import query`` works. The
``semantic-rails`` command line and the two MCP servers are the other public interfaces. Every
other module is internal and can change in any release. The names are loaded when first asked
for, so importing the package alone loads neither pydantic nor the engine.
"""

from __future__ import annotations

from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

try:
    __version__ = version("semantic-rails")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"

if TYPE_CHECKING:  # what a type checker reads; at run time each name is loaded when first asked for
    from semantic_rails._render_text import render_text
    from semantic_rails.api import (
        SqlExecutor,
        catalog,
        check_package,
        export,
        export_contract,
        load_package,
        profile,
        query,
        values,
    )
    from semantic_rails.caller_view import CallerView, RowCondition
    from semantic_rails.findings import ArgumentInvalid, Finding
    from semantic_rails.package_model import Package
    from semantic_rails.reports import (
        Catalog,
        CheckItem,
        CheckReport,
        ExportReport,
        PackageInvalid,
        Profile,
        Values,
    )
    from semantic_rails.result import QueryResult

# Each public name, and the module that defines it.
_EXPORTS = {
    "load_package": "semantic_rails.api",
    "check_package": "semantic_rails.api",
    "catalog": "semantic_rails.api",
    "values": "semantic_rails.api",
    "query": "semantic_rails.api",
    "render_text": "semantic_rails._render_text",
    "export": "semantic_rails.api",
    "ExportReport": "semantic_rails.reports",
    "export_contract": "semantic_rails.api",
    "profile": "semantic_rails.api",
    "Package": "semantic_rails.package_model",
    "PackageInvalid": "semantic_rails.reports",
    "Finding": "semantic_rails.findings",
    "CheckReport": "semantic_rails.reports",
    "CheckItem": "semantic_rails.reports",
    "Catalog": "semantic_rails.reports",
    "Values": "semantic_rails.reports",
    "Profile": "semantic_rails.reports",
    "QueryResult": "semantic_rails.result",
    "CallerView": "semantic_rails.caller_view",
    "RowCondition": "semantic_rails.caller_view",
    "ArgumentInvalid": "semantic_rails.findings",
    "SqlExecutor": "semantic_rails.api",
}

__all__ = [
    "load_package",
    "check_package",
    "catalog",
    "values",
    "query",
    "render_text",
    "export",
    "export_contract",
    "profile",
    "__version__",
    "Package",
    "PackageInvalid",
    "Finding",
    "CheckReport",
    "ExportReport",
    "CheckItem",
    "Catalog",
    "Values",
    "Profile",
    "QueryResult",
    "CallerView",
    "RowCondition",
    "ArgumentInvalid",
    "SqlExecutor",
]


def __getattr__(name: str) -> Any:
    """A public name, from its module, the first time it is asked for (PEP 562)."""
    if name not in _EXPORTS:
        raise AttributeError(f"module 'semantic_rails' has no attribute {name!r}")
    value = getattr(import_module(_EXPORTS[name]), name)
    globals()[name] = value
    return value
