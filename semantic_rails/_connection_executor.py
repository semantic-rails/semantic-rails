"""semantic_rails._connection_executor: an executor passed as `connection=`, behind the adapter's door.

Implements the executor for the connection module: on `query`, `values`, `check_package`,
`profile` and `export_contract`, `connection` may be an object with a method
`execute(sql, params=())` that returns a sequence of mappings, and an optional attribute
`supports_parameters`, read as false when absent. `ExecutorAdapter` gives it the shape of a
warehouse adapter, so every statement of every function goes through the one door the
engine's own connections use (`_connection.opened`, and the bare adapter the profiler and the live
checks are given), with no second code path:

- the engine opens no driver and no connection: each statement is handed to `execute`, as text
  and a tuple of its values in placeholder order, one after another, and nothing is closed;
- a value never enters the text: a statement with placeholders is sent only when the executor
  says it binds them (`supports_parameters` true);
- what comes back must be a sequence of mappings (not text, not one mapping); anything else, and
  an exception out of `execute`, is `ExecutorFailed`, which the caller turns into its typed
  failure (`failed`, or a profile or check item `failed`): kind `timeout` for a `TimeoutError`,
  the general kind otherwise, the exception's own text as the message. Never `connection_failed`:
  the engine opened nothing there.

The embedder owns what the engine cannot reach through `execute`: the session's read-only mode, its
time zone, a statement's time limit and the query tag.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from semantic_rails.db_parts.base import QueryRows, WarehouseAdapter
from semantic_rails.result import WarehouseError
from semantic_rails.sql_preparation import PreparedQuery

__all__ = [
    "UNREADABLE_ROWS",
    "ExecutorAdapter",
    "ExecutorFailed",
    "binds",
    "is_executor",
    "timed_out",
]


def is_executor(connection: object) -> bool:
    """A `connection=` that is no mapping and has a callable `execute`. A
    mapping is a map of options whatever keys it has, `execute` among them."""
    return not isinstance(connection, Mapping) and callable(getattr(connection, "execute", None))


def binds(executor: object) -> bool:
    """`supports_parameters`, read as false when absent and true only when it is `True`."""
    return getattr(executor, "supports_parameters", False) is True


class ExecutorFailed(Exception):
    """A statement the executor did not answer: it raised, or what it returned is no rows. The
    message is the exception's own text, or the engine's sentence for a return it cannot read."""

    def __init__(self, message: str, *, timed_out: bool) -> None:
        super().__init__(message)
        self.message = message
        self.timed_out = timed_out


class ExecutorAdapter(WarehouseAdapter):
    """A warehouse adapter over an embedder's executor: `query_prepared` and `query` hand the
    statement to `execute`. It holds no connection of its own, so `close` closes nothing."""

    supports_statement_timeout = False  # the embedder's executor holds the time limit

    def __init__(self, executor: Any, warehouse: str, schema: str = "") -> None:
        self.executor = executor
        self.engine = warehouse
        self.supports_parameters = binds(executor)
        # DuckDB only: a file opened as itself is a catalog of its own name, and when that name
        # is also the package's schema (pigeon.duckdb, schema pigeon), a statement's
        # `pigeon.accounts` is refused as ambiguous. The engine's own connection attaches the
        # file under another name; through an executor the statement is sent again with the
        # catalog written before the schema, and so is every later one.
        self._schema = schema if warehouse == "duckdb" and "." not in schema else ""
        self._qualified = False
        # the text of each `TimeoutError` out of `execute`, so the profiler's and the live
        # checks' error, which they read from the exception's text alone, is given kind
        # `timeout` (`timed_out`)
        self.timeouts: set[str] = set()

    def query_prepared(
        self,
        prepared: PreparedQuery,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        if prepared.parameters and not self.supports_parameters:
            raise ExecutorFailed(
                "The executor binds no parameters, so a statement with placeholders is never "
                "sent to it.",
                timed_out=False,
            )
        rows = self.query(prepared.sql, limits=limits, parameters=parameters)
        names = dict(prepared.column_mapping)
        if not names:
            return rows
        return QueryRows(
            [{names.get(key, key): value for key, value in row.items()} for row in rows],
            truncated=rows.truncated if isinstance(rows, QueryRows) else False,
        )

    def query(
        self,
        sql: str,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        """One statement through `execute`. A statement the engine writes for itself with its
        own text values in `?` placeholders (the contract's read of a DuckDB catalog, which
        names the package's tables) is sent with them written as literals to an executor that
        binds nothing; a caller's value never comes this way (`query_prepared` refuses it)."""
        if parameters and not self.supports_parameters:
            sql, parameters = _inlined(sql, parameters), ()
        if self._qualified:
            sql = qualified(sql, self._schema)
        try:
            returned = self._sent(sql, tuple(parameters))
        except _Ambiguous:
            self._qualified = True
            returned = self._sent(qualified(sql, self._schema), tuple(parameters))
        rows = _rows_of(returned)
        cap = (limits or {}).get("max_rows")
        if isinstance(cap, int) and not isinstance(cap, bool) and 0 < cap < len(rows):
            return QueryRows(rows[:cap], truncated=True)
        return QueryRows(rows)

    def _sent(self, sql: str, parameters: tuple[Any, ...]) -> object:
        try:
            return self.executor.execute(sql, parameters)
        except Exception as fault:  # the executor's own failure, whatever it is
            text = str(fault).strip() or type(fault).__name__
            if len(text) > _LONGEST_TEXT:  # the reply repeats it: an exception's text is bounded
                text = text[:_LONGEST_TEXT] + " ..."
            if self._schema and not self._qualified and _AMBIGUOUS in text:
                raise _Ambiguous from None
            if isinstance(fault, TimeoutError):
                self.timeouts.add(text)
            raise ExecutorFailed(text, timed_out=isinstance(fault, TimeoutError)) from None

    def close(self) -> None:
        """The executor is the embedder's: the engine closes nothing."""


def timed_out(error: WarehouseError | None, adapters: Sequence[object]) -> WarehouseError | None:
    """`error` with kind `timeout` when it is the text of a `TimeoutError` one of the call's
    executor adapters met (kind `timeout` for a `TimeoutError`, on every function); the
    profiler and the live checks write the general kind for every exception."""
    if error is None or error.kind != "warehouse_error" or error.message is None:
        return error
    if any(isinstance(a, ExecutorAdapter) and error.message in a.timeouts for a in adapters):
        return error.model_copy(update={"kind": "timeout"})
    return error


def _two_parts(sql: str, start: int) -> bool:
    """Whether the name that starts at `start` ends the qualified name: no `.` after it."""
    match = _NAME.match(sql, start)
    return match is not None and not sql.startswith(".", match.end())


_NAME = re.compile(r'"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*')


_LONGEST_TEXT = 4000


class _Ambiguous(Exception):
    """DuckDB read the schema's name as the catalog's too."""


_AMBIGUOUS = "Ambiguous reference to catalog or schema"


def qualified(sql: str, schema: str) -> str:
    """`sql` with each name qualified by `schema` alone (`pigeon.accounts`, or quoted) written
    with the catalog of the same name before it (`pigeon.pigeon.accounts`). Text in quotes,
    quoted names other than the schema's, comments and a name already qualified are left as
    they are."""
    out: list[str] = []
    index, size = 0, len(sql)
    plain = schema.isidentifier()
    spellings = [f'"{schema}"', *([schema] if plain else [])]
    previous = ""  # the last character written outside text and comments
    while index < size:
        char = sql[index]
        if char == "'":  # text in quotes, '' inside it
            end = index + 1
            while end < size and not (sql[end] == "'" and sql[end + 1 : end + 2] != "'"):
                end += 2 if sql[end] == "'" else 1
            out.append(sql[index : end + 1])
            index, previous = end + 1, "'"
            continue
        if sql.startswith("--", index) or sql.startswith("/*", index):
            end = sql.find("\n" if char == "-" else "*/", index)
            end = size if end < 0 else end + (0 if char == "-" else 2)
            out.append(sql[index:end])
            index = end
            continue
        found = next(
            (
                word
                for word in spellings
                if sql.startswith(word + ".", index)
                and previous != "."
                and not (
                    word == schema
                    and index
                    and (sql[index - 1].isalnum() or sql[index - 1] in "_$")
                )
                and _two_parts(sql, index + len(word) + 1)
            ),
            None,
        )
        if found is not None:
            out.append(f"{found}.{found}.")
            index += len(found) + 1
            previous = "."
            continue
        if char == '"':  # another quoted name, "" inside it
            end = sql.find('"', index + 1)
            while end >= 0 and sql[end + 1 : end + 2] == '"':
                end = sql.find('"', end + 2)
            end = size - 1 if end < 0 else end
            out.append(sql[index : end + 1])
            index, previous = end + 1, '"'
            continue
        out.append(char)
        if not char.isspace():
            previous = char
        index += 1
    return "".join(out)


def _inlined(sql: str, parameters: Sequence[Any]) -> str:
    """`sql` with each `?` in turn replaced by its value as an SQL text literal (or NULL). Only
    text and NULL are written so; anything else is not sent."""
    parts = sql.split("?")
    if len(parts) != len(parameters) + 1 or not all(
        value is None or isinstance(value, str) for value in parameters
    ):
        raise ExecutorFailed(
            "The executor binds no parameters, so this statement is not sent to it.",
            timed_out=False,
        )
    out = parts[0]
    for value, rest in zip(parameters, parts[1:], strict=True):
        out += ("NULL" if value is None else "'" + value.replace("'", "''") + "'") + rest
    return out


def _rows_of(returned: object) -> list[dict[str, Any]]:
    """The rows an executor returned, each a plain dict, or `ExecutorFailed` when the return is
    not a sequence of mappings: never a crash and never a partial answer."""
    if isinstance(returned, str | bytes | bytearray | Mapping) or not isinstance(
        returned, Sequence
    ):
        raise ExecutorFailed(_NOT_ROWS, timed_out=False)
    rows: list[dict[str, Any]] = []
    for row in returned:
        # a statement names at least one column, and every row of it the same ones
        if (
            not isinstance(row, Mapping)
            or not row
            or not all(isinstance(key, str) for key in row)
            or (rows and set(row) != set(rows[0]))
        ):
            raise ExecutorFailed(_NOT_ROWS, timed_out=False)
        rows.append(dict(row))
    return rows


_NOT_ROWS = (
    "The executor returned something other than rows: execute must return a sequence of "
    "mappings, each from the statement's own column names to their values."
)


UNREADABLE_ROWS = (
    "A row the executor returned lacks a column the statement names: each row maps every one "
    "of the statement's own column names to its value."
)
