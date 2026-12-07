"""Semantic Rails — governed semantic-layer runtime.

The 0.4.0 boundary is re-exported here: the eight functions of ``semantic_rails.api``,
``__version__``, the eleven public types, ``ArgumentInvalid`` and ``SqlExecutor``,
so ``from semantic_rails import query`` works. The
``semantic-rails`` command line and the two MCP servers are the other public interfaces. Every
other module is internal and can change in any release. The names are loaded when first asked
for, so importing the package alone loads neither pydantic nor the engine.
"""

from __future__ import annotations

import sys
import types
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import Any

try:
    __version__ = version("semantic-rails")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"

# Each public name, and the module that defines it.
_EXPORTS = {
    "load_package": "semantic_rails.api",
    "check_package": "semantic_rails.api",
    "catalog": "semantic_rails.api",
    "values": "semantic_rails.api",
    "query": "semantic_rails.api",
    "render_text": "semantic_rails.render_text",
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
    "export_contract",
    "profile",
    "__version__",
    "Package",
    "PackageInvalid",
    "Finding",
    "CheckReport",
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


class _Package(types.ModuleType):
    """The package module. Importing the submodule ``semantic_rails.render_text`` sets the
    package's attribute of that name to the module; the public ``render_text`` is the
    function, so that one attribute is kept for the function.

    So any form that reaches the submodule through the package's attribute gets the function:
    ``import semantic_rails.render_text as rt`` and ``mock.patch("semantic_rails.render_text.x")``.
    Reach the module as ``sys.modules["semantic_rails.render_text"]`` or
    ``importlib.import_module("semantic_rails.render_text")``; ``from semantic_rails.render_text
    import render_text`` works as usual."""

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "render_text" and isinstance(value, types.ModuleType):
            return
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _Package
