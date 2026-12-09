"""The one door to the engine."""

from __future__ import annotations

import importlib
from typing import Any

FUNCTIONS = (
    "load_package",
    "check_package",
    "catalog",
    "values",
    "query",
    "export",
    "render_text",
    "export_contract",
    "profile",
)
TYPES = (
    "Package",
    "PackageInvalid",
    "Finding",
    "CheckReport",
    "CheckItem",
    "Catalog",
    "Values",
    "Profile",
    "QueryResult",
    "ExportReport",
    "CallerView",
    "RowCondition",
    "ArgumentInvalid",
    "SqlExecutor",
)
VERSION = "__version__"
PUBLIC = FUNCTIONS + (VERSION,) + TYPES  # The names of semantic_rails.__all__
DEFAULT_MODULE = "semantic_rails"


class EngineMissing(Exception):
    """The engine could not be imported, or lacks a public name. Every case then fails with this."""


class Engine:
    """The functions and the public types of one engine, and nothing else of it."""

    def __init__(self, module_name: str = DEFAULT_MODULE) -> None:
        self.module_name = module_name
        try:
            module = importlib.import_module(module_name)
        except Exception as error:  # noqa: BLE001  (whatever stops the import, every case fails with it)
            raise EngineMissing(
                f"the engine could not be imported as {module_name!r}: {type(error).__name__}: {error}. "
                "Run the tests in the project's environment (uv run pytest)."
            ) from error
        missing = [name for name in PUBLIC if not hasattr(module, name)]
        if missing:
            raise EngineMissing(
                f"the engine module {module_name!r} does not export {', '.join(missing)}. The public boundary "
                "includes the functions, __version__ and the types, with "
                "ArgumentInvalid and SqlExecutor."
            )
        for name in FUNCTIONS + TYPES:
            setattr(self, name, getattr(module, name))
        self.version = getattr(module, VERSION, None)

    # typed for readers; the values are set in __init__
    load_package: Any
    check_package: Any
    catalog: Any
    values: Any
    query: Any
    export: Any
    render_text: Any
    export_contract: Any
    profile: Any
    Package: Any
    PackageInvalid: Any
    Finding: Any
    CheckReport: Any
    CheckItem: Any
    Catalog: Any
    Values: Any
    Profile: Any
    QueryResult: Any
    ExportReport: Any
    CallerView: Any
    RowCondition: Any
    ArgumentInvalid: Any
    SqlExecutor: Any


def dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value
