"""The exception type the engine raises inside itself, :class:`SemanticLayerError`."""

from __future__ import annotations

from typing import Any


class SemanticLayerError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details: dict[str, Any] = dict(details or {})


def query_execution_error(details: dict[str, Any]) -> SemanticLayerError:
    """Translate driver failures without serializing driver text or credentials.

    Callers supply only structural metadata and retain the original exception
    as ``__cause__`` for in-process diagnostics. Raw driver messages can include
    SQL, rows, connection strings, and secrets; truncating them is not redaction.
    """
    return SemanticLayerError(
        "QUERY_EXECUTION_ERROR",
        "Warehouse query execution failed. Check warehouse query history and operator diagnostics.",
        details=details,
    )
