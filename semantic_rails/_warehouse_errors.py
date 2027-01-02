"""semantic_rails._warehouse_errors: a warehouse's failure as the typed `WarehouseError`, private.

Implements `warehouse_error` (`kind` `warehouse_error` or `timeout`, the warehouse's own text,
its own code where it gives one) for the connection module. The adapters wrap every driver
failure in a redacted `QUERY_EXECUTION_ERROR` and keep the driver's exception as its cause; the
warehouse's own text is that cause, read here. Every other refusal of an adapter speaks with its
own sentence.

The text is the warehouse's, with two things taken out before it leaves the engine (a secret
value never enters a log, and no value of a caller's condition is in a reply): the
value of each secret of the connection, and each value bound to a placeholder of the statement.
Nothing here logs.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable

from pydantic import ValidationError

from semantic_rails.errors import SemanticLayerError
from semantic_rails.result import WarehouseError, WarehouseErrorKind

# Shorter than this, a value is taken out only as a whole word, so a one-letter value does not
# blank every such letter of the warehouse's sentence.
_BARE_MIN = 4
_HIDDEN = "<value>"


def driver_fault(fault: BaseException) -> BaseException:
    """The exception whose text is the warehouse's: the driver's own under an adapter's redacted
    `QUERY_EXECUTION_ERROR` wrapper, and `fault` itself otherwise.

    Only that wrapper is opened. Every other `SemanticLayerError` an adapter raises
    (`INVALID_CONFIG`, `MISSING_DEPENDENCY`, ...) chains a raw Python error that the adapter keeps out
    of its own sentence on purpose, since it can quote a value of the connection (`int()` of a
    secret put under `port`, the path of a secret file); its own sentence is the text.
    """
    root = fault
    while (
        isinstance(root, SemanticLayerError)
        and root.code == "QUERY_EXECUTION_ERROR"
        and root.__cause__ is not None
    ):
        root = root.__cause__
    return root


def driver_kind(
    fault: BaseException, warehouse: str, default: WarehouseErrorKind
) -> WarehouseErrorKind:
    """Classify the native exception, never words from a driver message. A driver is not loaded
    for it: an exception of its own exists only where it was, and an executor may do without it.
    While another thread still imports it, the module is there and its exceptions are not."""
    out_of_memory = getattr(sys.modules.get("duckdb"), "OutOfMemoryException", None)
    if (
        warehouse == "duckdb"
        and out_of_memory is not None
        and isinstance(driver_fault(fault), out_of_memory)
    ):
        return "memory_limit_exceeded"
    return default


# DuckDB appends a fuzzy `Did you mean "<other>"?` line to missing-table CatalogExceptions.
# Table names come from package declarations, so suggesting an unrelated warehouse table misleads.
_DUCKDB_DID_YOU_MEAN = re.compile(r'\nDid you mean "[^"\n]*"\?')


def _duckdb_catalog_text(fault: BaseException, text: str) -> str:
    catalog_error = getattr(sys.modules.get("duckdb"), "CatalogException", None)
    if (
        catalog_error is not None
        and isinstance(fault, catalog_error)
        and "Table with name " in text
        and " does not exist!" in text
    ):
        return _DUCKDB_DID_YOU_MEAN.sub("", text)
    return text


def warehouse_text(fault: BaseException) -> str:
    """The warehouse's or the adapter's own text for `fault`, unchanged except that DuckDB's
    fuzzy `Did you mean "..."?` table suggestion is removed when a declared table is missing.

    A `SemanticLayerError` the adapter raised itself (a refused option, a missing variable, a
    driver that is not installed) carries no driver text; its own sentence, which the adapter writes
    without values, is the text.
    """
    root = driver_fault(fault)
    if isinstance(root, SemanticLayerError):
        missing = root.details.get("missing_env")
        if missing:
            names = ", ".join(
                str(name) if _ENV_NAME.fullmatch(str(name)) else "(a value that is no name)"
                for name in missing
            )
            return (
                f"The connection names environment variables that are not set: {names}. "
                "Set them, or pass connection= with the values."
            )
    if type(root).__module__ == "builtins" or isinstance(root, ValidationError):
        return _python_text(root)
    text = str(root).strip()
    return _duckdb_catalog_text(root, text) if text else type(root).__name__


def _python_text(fault: BaseException) -> str:
    """An error of Python's own (or a Pydantic one) that an adapter let through unwrapped: never
    the warehouse's text, and its arguments can quote a value of the connection (a file's path,
    a byte of a secret file, an option's value). An `OSError` gives its system reason without
    the file it names; anything else, only what kind of error it was."""
    name = type(fault).__name__
    if isinstance(fault, OSError):
        if fault.strerror:
            return f"{name}: {fault.strerror}."
        if fault.filename is None and fault.filename2 is None and len(fault.args) == 1:
            return str(fault).strip() or name  # a plain sentence, no file (a socket's timeout)
    return (
        f"The connection failed with Python's {name} before the warehouse answered; its text is "
        "not shown, since it can quote a value of the connection."
    )


# A variable's name; anything else in a `*_env` key may be a secret pasted there.
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# How ClickHouse's HTTP driver opens the text of a server error.
_CLICKHOUSE_CODE = re.compile(r"Received ClickHouse exception, code: (\d+),")


def warehouse_code(fault: BaseException, warehouse: str) -> str | None:
    """The warehouse's own error code, where its driver gives one: PostgreSQL's SQLSTATE through
    ADBC, ClickHouse's numbered code from its driver. DuckDB and an adapter's own refusals give none;
    no code is ever read out of the text of a message, which can quote a caller's value."""
    root = driver_fault(fault)
    if isinstance(root, SemanticLayerError):
        code = root.details.get("server_code")  # of an error the adapter keeps back
        return str(code) if isinstance(code, int) else None
    sqlstate = getattr(root, "sqlstate", None)
    if isinstance(sqlstate, str) and sqlstate:
        return sqlstate
    if warehouse == "clickhouse" and type(root).__module__.startswith("clickhouse_connect"):
        code = getattr(root, "code", None)
        if isinstance(code, int) and not isinstance(code, bool):
            return str(code)
        match = _CLICKHOUSE_CODE.match(str(root))
        return match[1] if match else None
    return None


def scrubbed(text: str, hidden: Iterable[object]) -> str:
    """`text` with each of `hidden` taken out: anywhere when it is at least four characters
    long, and as a whole word when shorter (so a value 7 leaves 17 alone).

    A help, not a guarantee: a warehouse that quotes a value escaped, cut short, re-cased or
    encoded passes, and a short value equal to a word of the warehouse's sentence takes that
    word out too. What keeps values out of SQL text is that they are bound apart from it."""
    for value in sorted(
        {str(v) for v in hidden if v is not None and str(v)}, key=len, reverse=True
    ):
        if len(value) >= _BARE_MIN:
            text = text.replace(value, _HIDDEN)
        else:
            text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", _HIDDEN, text)
    return text


def warehouse_error(
    kind: WarehouseErrorKind,
    message: str,
    *,
    code: str | None = None,
    hidden: Iterable[object] = (),
) -> WarehouseError:
    return WarehouseError(kind=kind, message=scrubbed(message, hidden), code=code)


class WarehouseFailure(Exception):
    """A statement the warehouse refused, ran past the call's time, or that could not be sent,
    or a connection that could not be opened. Carries the typed error; its own text is the
    error's message, which holds no secret and no bound value, and it keeps no cause."""

    def __init__(self, error: WarehouseError) -> None:
        super().__init__(error.message or "")
        self.error = error


class ConnectionFailed(WarehouseFailure):
    """The connection could not be opened, so nothing was sent: kind `connection_failed` (and
    `live.reason` `connection_failed`)."""


class StatementFailed(WarehouseFailure):
    """A statement of the call failed or the call's time ran out."""


class StatementLimited(StatementFailed):
    """A statement stopped at the limit it was given for itself (`limit_s`), with time left for
    the call."""
