"""semantic_rails._connection: the one place a warehouse connection is opened, configured, used and
closed. Private to the engine.

The connection rules:

- **Which connection.** The `connection=` argument when given, whole; otherwise the `connection:`
  map of `package.yml`, each `*_env` name read from the environment when the call opens it;
  otherwise none, and the caller answers "no connection" its own way (`NO_CONNECTION`). A malformed
  argument raises `ArgumentInvalid`; a map that is not one the loader would accept, a literal secret
  in `package.yml` above all, is refused the same way it is at load (`unknown_key`, whose fix names
  `<key>_env`). No message holds a value.
- **One call, one connection**, opened read-only where the adapter can, every statement of the
  call run on it, closed when the call ends, whatever happened (`opened`). A server's calls that
  overlap on one DuckDB file open it once and share it (`_connection_adapters.SharedFiles`).
- **`timeout_s`** bounds the call's warehouse time, every statement together: each statement is
  given the time left through the adapter's own statement timeout, and when the bound is reached
  the statement fails with kind `timeout`. A statement may be given a lower limit of its own
  (`limit_s` of `run`) through the same timeout; stopped there it is `StatementLimited`, and the
  call goes on. Nothing stops a statement inside an executor, whose embedder holds its limit.
- **`query_tag`** is the warehouse's own tag on ClickHouse and Snowflake and a leading comment
  `/* semantic-rails: <tag> */` on every statement elsewhere, never part of the reply's `sql`.
- **The mark.** Every statement ends with a comment that says what it is for
  (`/* semantic-rails: unmatched */`), never part of the reply's `sql` either. An executor is sent
  the text unmarked, exactly as the reply holds it.
- **Binding.** A statement's values are sent apart from its text, one per placeholder, on a
  warehouse whose adapter binds (every one but Athena's). A statement with placeholders is never
  sent to one that does not. The engine writes no value into SQL text, an error or a log.
- **An executor**: a `connection=` that is no mapping and has a callable `execute` is used through
  the same door (`_connection_executor.ExecutorAdapter`): no driver is opened, every statement goes
  to `execute` in order, nothing is closed, and its rows are read by the statement's own column
  names. `timeout_s` and `query_tag` with an executor are `ArgumentInvalid` here: the embedder sets
  them in its executor.
- **A connection that could not be opened** is `ConnectionFailed`, kind `connection_failed`,
  nothing sent; a DuckDB `path` is opened only when it names a regular file that exists.

`opened_connection` yields the bare adapter for the profiler's statements, which run on the same
one read-only connection, or on the executor.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from semantic_rails._arguments import (
    QUERY_TAG_FIX,
    TIMEOUT_FIX,
    adapter_keys,
    argument_keys,
    connection_faults,
    package_keys,
    query_tag_fault,
    timeout_fault,
)
from semantic_rails._connection_adapters import (
    binds_parameters,
    connection_kind,
    holds_connection,
    open_adapter,
)
from semantic_rails._connection_deadline import (
    ConnectionWorker,
    DeadlineExpired,
    active_deadline,
    deadline_scope,
    managed_connections,
    memory_bytes,
)
from semantic_rails._connection_executor import ExecutorAdapter, ExecutorFailed, is_executor
from semantic_rails._warehouse_errors import (
    ConnectionFailed,
    StatementFailed,
    StatementLimited,
    driver_kind,
    warehouse_code,
    warehouse_error,
    warehouse_text,
)
from semantic_rails.findings import ArgumentInvalid, Finding
from semantic_rails.package_model import Package
from semantic_rails.result import WarehouseError
from semantic_rails.sql_identifiers import HOLDS_A_VARIABLE, holds_a_variable

if TYPE_CHECKING:
    from semantic_rails._connection_adapters import SharedFiles
    from semantic_rails.db_parts.base import WarehouseAdapter
    from semantic_rails.sql_preparation import (
        ParameterSlot,
        ParameterValue,
        PreparedQuery,
        Purpose,
    )

__all__ = [
    "NO_CONNECTION",
    "ConnectionFailed",
    "ConnectionPlan",
    "StatementFailed",
    "StatementLimited",
    "StatementRows",
    "WarehouseConnection",
    "binds_parameters",
    "is_executor",
    "no_connection_error",
    "opened",
    "opened_connection",
    "resolve",
]

# The message names the `connection=` argument and `package.yml`'s map, in
# words true on every surface: an agent on an MCP server and a person on the command line pass
# no argument, so it says what is missing, not who should pass what.
NO_CONNECTION = (
    "No warehouse connection: package.yml has no connection: map, and no connection= was "
    "given to the engine."
)


def no_connection_error() -> WarehouseError:
    """The `warehouse_error` of a call that found no connection: kind `warehouse_error`, code
    null."""
    return WarehouseError(kind="warehouse_error", message=NO_CONNECTION, code=None)


class PackageConnection(Protocol):
    """What the connection module reads of a package: a `LoadedPackage`, or the profiler's facts
    of a `package.yml` alone."""

    @property
    def warehouse(self) -> str: ...
    @property
    def schema(self) -> str: ...
    @property
    def root(self) -> str: ...
    @property
    def connection(self) -> Mapping[str, str | int | bool] | None: ...


class RenderedStatement(Protocol):
    """`sql_ast.RenderedStatement`: one statement's text for one warehouse
    and its placeholders in order, one `ParameterSlot` each."""

    @property
    def sql(self) -> str: ...
    @property
    def parameters(self) -> tuple[ParameterSlot, ...]: ...
    @property
    def column_mapping(self) -> tuple[tuple[str, str], ...]: ...


def native_refuses_row_conditions(package: PackageConnection, connection: object) -> bool:
    """Check the native adapter selected by this call without opening it.

    An injected executor's capability is checked against the rendered statements: a filter
    such as IS NULL uses no parameters, and a statement with parameters requires explicit support.
    """
    if is_executor(connection):
        return False
    options = connection if isinstance(connection, Mapping) else package.connection
    return not binds_parameters(package.warehouse, options)


# ---------------------------------------------------------------- which connection


@dataclass(frozen=True)
class ConnectionPlan:
    """A connection found for a call, not yet opened. The literal secrets are kept apart from the
    other options and out of its `repr`."""

    warehouse: str
    kind: str  # the adapter's connection kind (Snowflake's depends on the keys)
    options: Mapping[str, str]  # every option but the literal secrets, as text
    secrets: Mapping[str, str] = field(repr=False)  # `password`, `token`, ... from the argument
    base: Path | None  # the folder a relative DuckDB path is read from; None: the working folder
    # The catalog a dotted `schema:` (catalog.schema) names, which a DuckDB file is attached
    # under so the statements' names read it; None otherwise.
    catalog: str | None = None
    # A server's DuckDB files, each opened once for the calls that overlap; None: opened alone.
    files: SharedFiles | None = field(default=None, repr=False)

    @property
    def binds_parameters(self) -> bool:
        return binds_parameters(self.warehouse, {**self.options, **self.secrets})


def resolve(
    package: PackageConnection | Package, connection: Mapping[str, Any] | None
) -> ConnectionPlan | None:
    """The connection a call uses: the argument whole, else `package.yml`'s map, else None.

    Raises `ArgumentInvalid` for a malformed argument and for a map no
    load would have accepted. Reads no environment variable: the adapter reads each `*_env`
    name when the call opens the connection.
    """
    if isinstance(package, Package):
        from semantic_rails._profiler import package_facts

        package = package_facts(package)  # the LoadedPackage's facts, or its package.yml's
    warehouse = package.warehouse
    if connection is not None:
        faults = connection_faults(warehouse, connection)
        if faults:
            raise ArgumentInvalid([_finding(f.code, f.problem, f.fix) for f in faults])
        given: Mapping[str, Any] = connection
        base = None
    elif package.connection is not None:
        given = package.connection
        _check_package_map(warehouse, given)
        base = Path(package.root) if package.root else None
    else:
        return None
    literal = set(argument_keys(warehouse)) - set(package_keys(warehouse))
    options = {key: _text(value) for key, value in given.items() if key not in literal}
    managed = managed_connections.get()
    if warehouse == "duckdb" and managed is not None:
        ceiling = managed.duckdb_limit
        if "memory_limit" in options:
            ceiling = min(ceiling, memory_bytes(options["memory_limit"]))
        options["memory_limit"] = f"{ceiling}B"
    secrets = {key: _text(value) for key, value in given.items() if key in literal}
    if package.schema and "." not in package.schema and "schema" in adapter_keys(warehouse):
        # The top-level schema:, where the adapter reads it as the session's default. A
        # dotted one (catalog.schema) is no adapter's single schema; the statements name it.
        options["schema"] = package.schema
    dotted = package.schema.split(".") if package.schema else []
    return ConnectionPlan(
        warehouse=warehouse,
        kind=connection_kind(warehouse, {**options, **secrets}),
        options=options,
        secrets=secrets,
        base=base,
        catalog=dotted[0] if len(dotted) == 2 and dotted[0] else None,
        files=None if managed is None else managed.files,
    )


def _check_package_map(warehouse: str, given: Mapping[str, Any]) -> None:
    """The load already refused any other key, a secret written as a value among them; a map that
    reaches here some other way is refused the same way, never used."""
    accepted = package_keys(warehouse)
    faults = [
        _finding(
            "unknown_key",
            f"package.yml connection.{key} is not a connection option of {warehouse}.",
            f"write a secret as the name of an environment variable, {key}_env"
            if f"{key}_env" in accepted
            else f"use the options {warehouse} takes: {', '.join(accepted)}",
        )
        for key in given
        if key not in accepted
    ]
    if faults:
        raise ArgumentInvalid(faults)


def _finding(code: str, problem: str, fix: str) -> Finding:
    return Finding(code=code, severity="error", file=None, line=None, problem=problem, fix=fix)


def _text(value: object) -> str:
    """The adapters read every option as text."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# ---------------------------------------------------------------- one open connection


@dataclass(frozen=True)
class StatementRows:
    """What one statement returned: its columns by name, in the warehouse's order, and its rows
    as tuples in that order. With no row, the columns are not known and `columns` is empty."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool  # `max_rows` stopped the read
    seconds: float


class WarehouseConnection:
    """One call's open connection. Every statement of the call runs through `run`."""

    def __init__(
        self,
        plan: ConnectionPlan,
        adapter: WarehouseAdapter,
        *,
        timeout_s: float | None,
        query_tag: str | None,
        time_zone: str | None,
        hidden: tuple[str, ...],
    ) -> None:
        self.warehouse = plan.warehouse
        self.adapter = adapter
        self._kind = plan.kind
        # As a float: a whole number too large for one is no bound at all (infinite), so the
        # arithmetic of the time left can never overflow.
        self._timeout_s = (
            None
            if timeout_s is None
            else math.inf
            if timeout_s > sys.float_info.max
            else float(timeout_s)
        )
        self._time_zone = time_zone
        self._comment = (
            f"/* semantic-rails: {query_tag} */\n"
            if query_tag and plan.warehouse not in ("clickhouse", "snowflake")
            else ""
        )
        self._hidden = hidden  # the connection's secret values, kept out of every message
        self._spent = 0.0
        self._closed = False
        # A statement still running after the call stopped waiting for it: the thread that runs it
        # closes the adapter when it ends.
        self._lock = threading.Lock()
        self._running: threading.Event | None = None
        self._managed: ConnectionWorker | None = None
        self._left_running = False  # the call stopped waiting for a statement that did not stop
        self.sent = False  # whether a statement of the call was handed to the warehouse
        # The texts to bind as numbers, set once the types of their columns are read.
        self.numbers: Mapping[ParameterSlot, ParameterSlot] = {}

    @property
    def binds_parameters(self) -> bool:
        return getattr(self.adapter, "supports_parameters", False) is True

    @property
    def is_executor(self) -> bool:
        """Whether the connection is an embedder's executor, whose rows are its own reading of
        what the warehouse returned."""
        return isinstance(self.adapter, ExecutorAdapter)

    @property
    def file_state(self) -> tuple[Any, ...] | None:
        """The state of the DuckDB file when the engine opened it (`_kept_checks.py`); None for
        every other connection, an embedder's executor among them."""
        state = getattr(self.adapter, "file_state", None) if self.warehouse == "duckdb" else None
        return state if isinstance(state, tuple) else None

    @property
    def seconds(self) -> float:
        """The warehouse time the call's statements have taken so far."""
        return round(self._spent, 3)

    @property
    def usable(self) -> bool:
        """Whether another statement can be sent: not once a statement was left running, and not
        once the adapter dropped its connection after an error."""
        return not (self._closed or self._left_running) and holds_connection(self.adapter)

    @property
    def time_left(self) -> float:
        """The warehouse time the call has left, in seconds; infinite with no bound."""
        if self._timeout_s is None:
            return math.inf
        left = self._timeout_s - self._spent
        return left if self._managed is None else min(left, self._managed.deadline.remaining)

    def run(
        self,
        statement: RenderedStatement,
        values: Sequence[ParameterValue] = (),
        *,
        purpose: Purpose,
        max_rows: int | None = None,
        column_count: int | None = None,
        columns: Sequence[str] | None = None,
        export_sink: object | None = None,
        limit_s: float | None = None,
    ) -> StatementRows:
        """Send one rendered statement, its values apart from its text, one per placeholder in
        order, with the time the call has left; return its rows, or raise `StatementFailed`.

        `purpose` is the word its mark says to the warehouse's query history.
        `max_rows` (0 or more) stops the read after that many rows. `column_count`, when given,
        is the number of output columns the statement names: rows that come back with another
        number fail, since the adapters key a row by column name and two columns of one
        name (on PostgreSQL, of one first 63 bytes) would come back as one. `columns`, when
        given, are those names in order: an executor's rows are read by them, and a row that
        lacks one fails. `limit_s`, when given, is the most time this statement may take, below
        what the call has left; rows that come back after it all the same are returned."""
        from semantic_rails._comparison_types import as_bound

        if max_rows is not None and max_rows < 0:
            raise ValueError("max_rows is a number of rows, 0 or more")
        statement, values = as_bound(statement, values, self.numbers, purpose)
        hidden = (*self._hidden, *_value_texts(values))
        if self._closed:
            raise StatementFailed(
                warehouse_error("warehouse_error", "The call's connection is closed.")
            )
        prepared, bound = self._prepared(statement, values, hidden, purpose)
        hidden = (*hidden, *_value_texts(bound))  # a UUID is bound as its canonical text
        limits: dict[str, Any] = {} if export_sink is None else {"export_sink": export_sink}
        if max_rows is not None:
            limits["max_rows"] = max(max_rows, 1)  # an adapter reads a cap of 0 as no cap
        if self._time_zone:
            limits["time_zone"] = self._time_zone  # the adapter's session time-zone step
        left = self.time_left
        if left <= 0:
            raise StatementFailed(
                warehouse_error(
                    "timeout",
                    f"The call's warehouse time reached timeout_s ({self._timeout_s:g} s) "
                    "before this statement was sent.",
                )
            )
        if limit_s is not None and (limit_s >= left or isinstance(self.adapter, ExecutorAdapter)):
            limit_s = None  # the call's own bound comes first, or nothing can stop the statement
        if limit_s is not None or self._timeout_s is not None:
            left = min(left, limit_s or left)
            # Rounded up, so the adapter never stops a statement before the time left ends;
            # at most what every adapter takes, so a bound beyond it (or infinite) runs.
            limits["statement_timeout_ms"] = max(1, math.ceil(min(left, _LONGEST_S) * 1000))
        started = time.monotonic()
        self.sent = True
        try:
            # A streaming writer owns its cursor and file until it returns. Use the
            # adapter's native timeout and join before publishing or removing the file.
            if self._managed is not None:
                found = self._managed.call(
                    lambda: self._send(prepared, bound, limits),
                    streaming=export_sink is not None,
                    seconds=None if limit_s is None else limit_s + _GRACE_S,
                )
            else:
                send = self._send_within if export_sink is None else self._send
                found = send(prepared, bound, limits)
        except DeadlineExpired:
            self._spent += time.monotonic() - started
            self._left_running = True
            if limit_s is not None and self.time_left > 0:
                raise StatementLimited(_limited(limit_s)) from None
            raise StatementFailed(
                warehouse_error("timeout", "The warehouse call deadline expired.")
            ) from None
        except _Overran:
            self._spent += time.monotonic() - started
            self._left_running = True
            if limit_s is not None:
                raise StatementLimited(_limited(limit_s)) from None
            raise StatementFailed(self._overran(hidden)) from None
        except Exception as fault:
            took = time.monotonic() - started
            self._spent += took
            error = self._failure(fault, hidden)
            if limit_s is not None and took >= limit_s and error.kind == "warehouse_error":
                raise StatementLimited(_limited(limit_s)) from None
            raise StatementFailed(error) from None
        took = time.monotonic() - started
        self._spent += took
        if self._timeout_s is not None and self._spent > self._timeout_s:
            raise StatementFailed(self._late(hidden))
        truncated = bool(getattr(found, "truncated", False))
        if columns is not None and isinstance(self.adapter, ExecutorAdapter):
            found = _by_name(found, columns)
        elif column_count is not None and found and len(found[0]) != column_count:
            raise StatementFailed(
                warehouse_error(
                    "warehouse_error",
                    f"The statement names {column_count} output columns and its rows came back "
                    f"with {len(found[0])}: two output columns share one name.",
                )
            )
        if max_rows == 0:
            found, truncated = [], bool(found)
        return StatementRows(
            columns=tuple(found[0]) if found else (),
            rows=tuple(tuple(row.values()) for row in found),
            truncated=truncated,
            seconds=round(took, 3),
        )

    def close(self) -> None:
        """Close the connection; a second close does nothing. A driver that fails to close is
        not the call's outcome: the call already has its rows or its typed failure."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._running is not None and not self._running.is_set():
                return  # the statement's own thread closes it when the statement ends
        with suppress(Exception):
            self.adapter.close()

    # ------------------------------------------------------------ inside run

    def _prepared(
        self,
        statement: RenderedStatement,
        values: Sequence[Any],
        hidden: tuple[str, ...],
        purpose: Purpose,
    ) -> tuple[PreparedQuery, tuple[ParameterValue, ...]]:
        """The statement as sent (the tag's comment first, the mark last) and its values as
        bound."""
        from semantic_rails.sql_preparation import (
            PreparedQuery,
            checked_bound_values,
            finalize_parameters,
            marked,
            postgres_parameter_tokens,
        )

        text = self._comment + statement.sql
        if not isinstance(self.adapter, ExecutorAdapter):
            text = marked(text, purpose)
        if holds_a_variable(text, self.warehouse):
            raise StatementFailed(warehouse_error("warehouse_error", HOLDS_A_VARIABLE))
        prepared = PreparedQuery(text, statement.column_mapping, statement.parameters)
        if prepared.parameters and not self.binds_parameters:
            raise StatementFailed(
                warehouse_error(
                    "warehouse_error",
                    f"{self.warehouse} cannot bind parameters, so a statement with placeholders "
                    "is never sent to it; a row condition needs a warehouse that binds them.",
                )
            )
        try:
            bound = checked_bound_values(prepared, values)
            if self._kind == "postgres_native" and any(
                token[0] == "?" for token in postgres_parameter_tokens(prepared.sql)
            ):
                prepared = finalize_parameters(prepared, self._kind)  # `?` to `$1`, `$2`, ...
        except Exception as fault:
            raise StatementFailed(
                warehouse_error("warehouse_error", warehouse_text(fault), hidden=hidden)
            ) from None
        return prepared, bound

    def _send_within(
        self, prepared: PreparedQuery, values: Sequence[Any], limits: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """`_send`, waited for at most the call's time left and a grace of `_GRACE_S` (the cut-off
        lands within a second or two of the bound, on every statement). The adapter's own timeout
        stops the statement at the bound; a statement the warehouse does not stop is left to its
        thread, which closes the connection when it ends, and the call is `timeout` now. With no
        bound the statement runs here."""
        wait = limits.get("statement_timeout_ms")
        if wait is None:
            return self._send(prepared, values, limits)
        outcome: dict[str, Any] = {}
        ended = threading.Event()

        def work() -> None:
            try:
                outcome["rows"] = self._send(prepared, values, limits)
            except BaseException as fault:  # noqa: BLE001 - handed to the caller's thread
                outcome["fault"] = fault
            finally:
                with self._lock:
                    ended.set()
                    left_open = self._closed
                if left_open:  # the call ended while this statement ran
                    with suppress(Exception):
                        self.adapter.close()

        self._running = ended
        try:
            threading.Thread(target=work, name="semantic-rails-statement", daemon=True).start()
        except RuntimeError:
            ended.set()
            raise
        if not ended.wait(wait / 1000 + _GRACE_S):
            raise _Overran
        if "fault" in outcome:
            raise outcome["fault"]
        rows: list[dict[str, Any]] = outcome["rows"]
        return rows

    def _overran(self, hidden: tuple[str, ...]) -> WarehouseError:
        """A statement still running after the call's bound and its grace: the message says
        whether the adapter could ask it to stop."""
        why = (
            "statement did not stop when asked"
            if getattr(self.adapter, "supports_statement_timeout", False)
            else "adapter cannot cancel a running statement"
        )
        return warehouse_error(
            "timeout",
            f"The call's warehouse time reached timeout_s ({self._timeout_s:g} s) and the "
            f"{self.warehouse} {why}; the call stopped waiting for it, and the warehouse may "
            "still finish it.",
            hidden=hidden,
        )

    def _send(
        self, prepared: PreparedQuery, values: Sequence[Any], limits: dict[str, Any]
    ) -> list[dict[str, Any]]:
        if values:
            # Only an adapter that binds takes values (checked above); `parameters` is its own
            # keyword, which the base class's signature lacks.
            send: Any = self.adapter.query_prepared
            rows: list[dict[str, Any]] = send(
                prepared, limits=limits or None, parameters=tuple(values)
            )
            return rows
        return self.adapter.query_prepared(prepared, limits=limits or None)

    def _failure(self, fault: BaseException, hidden: tuple[str, ...]) -> WarehouseError:
        """Kind `timeout` only when the call's warehouse time reached its `timeout_s`: a cancel by
        anyone else, or a lower limit of the warehouse's own, is the warehouse's error. Every stop
        at the bound qualifies, since the time handed to the adapter is the time left, rounded up.
        Through an executor: `timeout` for a `TimeoutError` out of `execute`, and its own text."""
        if isinstance(fault, ExecutorFailed):
            return warehouse_error(
                "timeout" if fault.timed_out else "warehouse_error", fault.message, hidden=hidden
            )
        timed_out = self._timeout_s is not None and self._spent >= self._timeout_s
        return warehouse_error(
            driver_kind(fault, self.warehouse, "timeout" if timed_out else "warehouse_error"),
            warehouse_text(fault),
            code=warehouse_code(fault, self.warehouse),
            hidden=hidden,
        )

    def _late(self, hidden: tuple[str, ...]) -> WarehouseError:
        """A statement that came back after the call's bound: the rows are not used, and the
        message says whether the adapter could have stopped it."""
        if getattr(self.adapter, "supports_statement_timeout", False):
            text = (
                "The statement finished after the call's warehouse time reached timeout_s "
                f"({self._timeout_s:g} s); its rows are not used."
            )
        else:
            text = (
                f"The call's warehouse time passed timeout_s ({self._timeout_s:g} s), and the "
                f"{self.warehouse} adapter cannot cancel a running statement, so it ran to its "
                "end; its rows are not used."
            )
        return warehouse_error("timeout", text, hidden=hidden)


@contextmanager
def opened(
    package: PackageConnection | Package,
    connection: object,
    *,
    timeout_s: float | None = None,
    query_tag: str | None = None,
    time_zone: str | None = None,
) -> Iterator[WarehouseConnection | None]:
    """One connection for one call, closed when the block ends, whatever happened in it.

    Yields None when no connection is found. Raises `ArgumentInvalid` for a malformed
    `connection=`, `timeout_s` or `query_tag`, and `ConnectionFailed` when the connection
    cannot be opened. `time_zone` is the zone the call's statements run their session in
    (the adapters' session time-zone step), the package's `timezone`. A dry run, and a call
    refused before SQL is built, never enter this block.

    Given an executor, it is the connection: nothing is opened or closed.
    """
    if is_executor(connection):
        if timeout_s is not None or query_tag is not None:
            raise ArgumentInvalid(executor_argument_faults(timeout_s, query_tag))
        with deadline_scope(None):
            yield executor_connection(package, connection)
        return
    faults = [
        _finding("bad_value", problem, fix)
        for problem, fix in (
            (timeout_fault(timeout_s), TIMEOUT_FIX),
            (query_tag_fault(query_tag), QUERY_TAG_FIX),
        )
        if problem
    ]
    if faults:  # the tag is written into the statement's text, so it is checked here too
        raise ArgumentInvalid(faults)
    plan = resolve(package, connection)  # type: ignore[arg-type]  # a map, or raises
    if plan is None:
        yield None
        return
    deadline = active_deadline.get()

    def dial() -> WarehouseConnection:
        return _open(plan, timeout_s=timeout_s, query_tag=query_tag, time_zone=time_zone)

    if deadline is None:
        with closing(dial()) as conn:
            yield conn
        return
    if timeout_s is not None and timeout_s < deadline.remaining:
        deadline = replace(deadline, end=time.monotonic() + timeout_s)
    with deadline.opened(dial, WarehouseConnection.close) as (conn, worker):
        conn._managed = worker
        conn._timeout_s = deadline.remaining
        yield conn


@contextmanager
def opened_connection(
    package: PackageConnection | Package, connection: object, *, time_zone: str | None = None
) -> Iterator[WarehouseAdapter | None]:
    """The bare adapter of `opened`, for statements that call it themselves (the profiler's).
    Same rules: one per call, read-only where the adapter can, always closed; an executor is
    handed to them as an adapter that sends each statement to `execute`. Each statement still
    names its own zone in its limits; `time_zone` is the one most of them name."""
    with opened(package, connection, time_zone=time_zone) as one:
        yield None if one is None else one.adapter


def executor_connection(
    package: PackageConnection | Package, executor: object
) -> WarehouseConnection:
    """The call's connection over an embedder's executor: the package's
    warehouse renders the statements, placeholders included, as its own adapter is sent them."""
    if isinstance(package, Package):
        from semantic_rails._profiler import package_facts

        package = package_facts(package)
    warehouse = package.warehouse
    plan = ConnectionPlan(
        warehouse=warehouse,
        kind=connection_kind(warehouse, {}),
        options={},
        secrets={},
        base=None,
    )
    adapter = ExecutorAdapter(executor, warehouse, package.schema)
    return WarehouseConnection(
        plan, adapter, timeout_s=None, query_tag=None, time_zone=None, hidden=()
    )


def executor_argument_faults(timeout_s: object, query_tag: object) -> list[Finding]:
    """`timeout_s` or `query_tag` given beside an executor, one finding each: the embedder sets
    both in its executor, and neither is accepted and ignored."""
    return [
        _finding(
            "bad_value",
            f"{name} is given together with an executor as connection, which the engine "
            "cannot pass it to.",
            EXECUTOR_FIX,
        )
        for name, value in (("timeout_s", timeout_s), ("query_tag", query_tag))
        if value is not None
    ]


EXECUTOR_FIX = "set it in your executor"


def _by_name(found: Sequence[Mapping[str, Any]], columns: Sequence[str]) -> list[dict[str, Any]]:
    """An executor's rows, each in the statement's own column order; a row that lacks a column
    the statement names fails the statement."""
    rows: list[dict[str, Any]] = []
    for row in found:
        if any(name not in row for name in columns):
            raise StatementFailed(
                warehouse_error(
                    "warehouse_error",
                    "A row the executor returned lacks a column the statement names: each row "
                    "maps every one of the statement's own column names to its value.",
                )
            )
        rows.append({name: row[name] for name in columns})
    return rows


def _open(
    plan: ConnectionPlan, *, timeout_s: float | None, query_tag: str | None, time_zone: str | None
) -> WarehouseConnection:
    hidden = _secret_values(plan)
    try:
        adapter = open_adapter(
            plan.warehouse,
            plan.options,
            plan.secrets,
            base=plan.base,
            query_tag=query_tag,
            catalog=plan.catalog,
            time_zone=time_zone,
            files=plan.files,
        )
    except Exception as fault:
        raise ConnectionFailed(
            warehouse_error(
                driver_kind(fault, plan.warehouse, "connection_failed"),
                warehouse_text(fault),
                code=warehouse_code(fault, plan.warehouse),
                hidden=hidden,
            )
        ) from None
    return WarehouseConnection(
        plan,
        adapter,
        timeout_s=timeout_s,
        query_tag=query_tag,
        time_zone=time_zone,
        hidden=hidden,
    )


def _secret_values(plan: ConnectionPlan) -> tuple[str, ...]:
    """Every value a message must not show: the literal secrets, and the values of the
    environment variables the map names for a secret, read now, as the adapter reads them."""
    literal = set(plan.secrets)
    named = [
        os.environ.get(name, "")
        for key, name in plan.options.items()
        if key.endswith("_env") and key.removesuffix("_env") in literal | _SECRET_NAMES
    ]
    return tuple(value for value in (*plan.secrets.values(), *named) if value)


# The secrets the adapters' option lists name by `<name>_env`
# (`FORBIDDEN_LITERAL_SECRET_KEYS`, and Snowflake's).
_SECRET_NAMES = frozenset(
    {"password", "token", "private_key", "private_key_passphrase", "secret", "api_key"}
)


class _Overran(Exception):
    """A statement ran past its bound and its grace, and was not stopped."""


def _limited(limit_s: float) -> WarehouseError:
    return warehouse_error("timeout", f"The statement reached its own limit ({limit_s:g} s).")


# How long past a statement's bound the engine waits for a statement the adapter was asked to stop.
_GRACE_S = 1.0


# The longest statement time handed to an adapter: PostgreSQL's `statement_timeout` takes at
# most 2,147,483,647 ms, and every adapter's own timer takes this many seconds.
_LONGEST_S = 2_147_483


def _value_texts(values: Sequence[object]) -> tuple[str, ...]:
    """Each value as a warehouse may write it in a message: its text, and true or false in
    lower case for a boolean."""
    texts: list[str] = []
    for value in values:
        texts.append(str(value))
        if isinstance(value, bool):
            texts.append(str(value).lower())
    return tuple(texts)
