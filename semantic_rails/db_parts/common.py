"""Shared warehouse-adapter helpers.

Every concrete adapter (Snowflake, Postgres, BigQuery, …) resolves
secrets, normalizes connection options, maps driver rows to dicts, and
redacts errors the same way. This module is the single home for that
logic so a new adapter never copy-pastes it.

Conventions enforced here (mirroring the original Snowflake adapter):

- Package YAML never carries literal credential text. Secret-bearing
  options use env-var indirection (``*_env``) or file paths
  (``*_file``); literal ``password`` / ``token`` / ``private_key`` /
  ``secret`` / ``api_key`` keys are rejected at normalization time.
- Adapter-level errors never leak raw SQL, option values, or result
  rows. Error details carry the engine, connection kind, option KEYS,
  and ``sql_redacted: True`` only; raw driver text is never public.
"""

from __future__ import annotations

import importlib
import os
import re
from abc import abstractmethod
from collections.abc import Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from typing import Any

from ..dialects import (
    connection_option_errors,
    dialect_for_warehouse,
    normalize_connection_option_name,
)
from ..errors import SemanticLayerError, query_execution_error
from ..sql_preparation import PreparedQuery
from .base import (
    QueryRows,
    WarehouseAdapter,
    _clip_rows,
    _limit_max_rows,
    _limit_timeout_seconds,
    reject_parameters,
    restore_column_names,
)

# Hard contract: package YAML must never carry literal credential text.
# See docs/PACKAGE_AUTHORING.md "Secrets". Anything resembling a literal
# secret key is rejected regardless of connection kind.
FORBIDDEN_LITERAL_SECRET_KEYS = frozenset(
    {"password", "token", "private_key", "secret", "api_key", "credentials"}
)
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10
DEFAULT_READ_TIMEOUT_SECONDS = 65


def client_wait_timeout(read_timeout: int, statement_timeout: int) -> int:
    """A client wait must accommodate the requested statement deadline plus five seconds."""
    return max(read_timeout, statement_timeout + 5) if statement_timeout > 0 else read_timeout


def env_value(name: str, missing_env: list[str] | None = None) -> str:
    """Resolve an env-var-indirected option (``*_env``) to its value.

    Empty/unset variables are recorded in ``missing_env`` (when given)
    so the caller can raise ONE error naming every missing variable
    instead of failing piecemeal.
    """
    env_name = str(name or "").strip()
    if not env_name:
        return ""
    if env_name not in os.environ or os.environ.get(env_name, "") == "":
        if missing_env is not None:
            missing_env.append(env_name)
        return ""
    return os.environ.get(env_name, "")


def option_or_env(options: dict[str, str], name: str, missing_env: list[str] | None = None) -> str:
    """Resolve the ``<name>`` / ``<name>_env`` connection-option pair.

    A nonblank environment value overrides the written default. Record the variable
    as missing only if the caller has neither a value nor a default.
    """
    variable = options.get(f"{name}_env", "").strip()
    override = os.environ.get(variable, "")
    if override.strip():
        return override
    default = options.get(name, "")
    if variable and not default and missing_env is not None:
        missing_env.append(variable)
    return default


def secret_value(
    option_name: str,
    env_name: str,
    file_name: str,
    missing_env: list[str] | None = None,
    *,
    engine: str = "",
    connection_kind: str = "",
    label: str = "",
    strip_file_whitespace: bool = True,
) -> str:
    """Resolve a secret from env-var indirection, falling back to a file.

    The error path never includes the secret itself — only the option
    name and engine metadata. With ``strip_file_whitespace=False``, only
    one trailing LF or CRLF is removed; all other whitespace is preserved.
    """
    value = env_value(env_name, missing_env)
    if value:
        return value
    if file_name:
        try:
            with open(
                file_name, encoding="utf-8", newline=None if strip_file_whitespace else ""
            ) as handle:
                value = handle.read()
            if strip_file_whitespace:
                return value.strip()
            return (
                value.removesuffix("\r\n") if value.endswith("\r\n") else value.removesuffix("\n")
            )
        except OSError as exc:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                f"Could not read {label or engine or 'warehouse'} secret file for option '{option_name}'",
                details={
                    "engine": engine,
                    "connection_kind": connection_kind,
                    "option": option_name,
                },
            ) from exc
    return ""


def normalize_connection_options(
    warehouse: str,
    kind: str,
    options: dict[str, Any],
    allowed: tuple[str, ...],
    *,
    label: str = "",
) -> dict[str, str]:
    """Validate and normalize a ``package.connection.options`` mapping.

    Rejects unknown options, non-string values, and literal secret keys,
    then returns the allowed subset with normalized key names and
    stripped string values. ``label`` is the human-facing connection
    name used in error messages (e.g. ``"Snowflake native"``).
    """
    display = label or f"{warehouse} {kind}".strip()
    errors = connection_option_errors(warehouse, kind, options)
    if errors:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"{display} connection has invalid options: {'; '.join(errors)}",
        )
    for raw_key in options or {}:
        normalized_key = normalize_connection_option_name(str(raw_key))
        if normalized_key in FORBIDDEN_LITERAL_SECRET_KEYS:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                f"{display} package.connection.options['{normalized_key}'] is not allowed; "
                f"use env-var indirection (e.g. '{normalized_key}_env: MY_ENV_VAR') or a file path. "
                "See docs/PACKAGE_AUTHORING.md#secrets.",
            )
    normalized: dict[str, str] = {}
    for raw_key, value in (options or {}).items():
        key = normalize_connection_option_name(str(raw_key))
        if key in allowed:
            normalized[key] = str(value).strip()
    return normalized


def require_missing_env(
    missing_env: list[str], *, engine: str, connection_kind: str, label: str = ""
) -> None:
    """Raise the canonical "missing env vars" error when any were recorded."""
    if not missing_env:
        return
    raise SemanticLayerError(
        "INVALID_CONFIG",
        f"{label or engine} connection is missing required environment values",
        details={
            "engine": engine,
            "connection_kind": connection_kind,
            "missing_env": sorted(set(missing_env)),
        },
    )


def int_option(
    options: dict[str, str],
    name: str,
    default: int,
    *,
    engine: str,
    connection_kind: str,
    label: str = "",
) -> int:
    """Parse an integer connection option, defaulting when unset.

    The error envelope carries the option KEY only — option VALUES
    never appear (they could be secrets routed to the wrong key).
    """
    raw = options.get(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"{label or engine} package.connection option '{name}' must be an integer",
            details={
                "engine": engine,
                "connection_kind": connection_kind,
                "option": name,
            },
        ) from exc


def timeout_option(
    options: dict[str, str],
    name: str,
    default: int,
    *,
    engine: str,
    connection_kind: str,
    label: str = "",
) -> int:
    """Return a positive timeout in seconds without exposing option values in errors."""
    value = int_option(
        options, name, default, engine=engine, connection_kind=connection_kind, label=label
    )
    if value <= 0:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"{label or engine} package.connection option '{name}' must be positive",
            details={"engine": engine, "connection_kind": connection_kind, "option": name},
        )
    return value


def redacted_error_details(
    engine: str, connection_kind: str, options: dict[str, str]
) -> dict[str, Any]:
    """The canonical redacted QUERY_EXECUTION_ERROR details payload.

    Engine, connection kind, option KEYS, and the ``sql_redacted``
    marker only — never option values, raw SQL, or result rows.
    """
    return {
        "engine": engine,
        "connection_kind": connection_kind,
        "option_keys": sorted(options),
        "sql_redacted": True,
    }


def import_driver(module_name: str, *, extra: str, engine: str, connection_kind: str) -> Any:
    """Import an optional warehouse driver, mapping ImportError to the
    canonical MISSING_DEPENDENCY envelope naming the pip extra."""
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise SemanticLayerError(
            "MISSING_DEPENDENCY",
            f"Install semantic-rails[{extra}] to use package.connection.kind {connection_kind}.",
            details={"engine": engine, "connection_kind": connection_kind},
        ) from exc


# Statements DuckDB labels SELECT that a capped subquery must not wrap.
_METADATA_KEYWORDS = frozenset({b"DESCRIBE", b"DESC", b"SHOW", b"SUMMARIZE"})


def materialized_duckdb_result(
    cursor: Any,
    sql: str,
    params: Iterable[Any] | None = None,
    *,
    max_rows: int | None = None,
) -> tuple[Any, list[Any]]:
    """Read a DuckDB relation without opening a streamed cursor result.

    Parameter-bound sql() materializes eagerly, so relation fetchall() avoids
    the streamed cursor fetch path that can hang on window queries.
    """
    values = list(params or [])
    is_select = False
    statement_sql = sql
    if values:
        import duckdb

        try:
            # DuckDB also labels DESCRIBE as SELECT. Parse its metadata probe
            # to distinguish describable SELECTs without executing that probe.
            statements = cursor.extract_statements("DESCRIBE " + sql)
        except duckdb.ParserException:
            pass
        else:
            is_select = len(statements) == 1 and statements[0].type == duckdb.StatementType.SELECT
        if is_select:
            # Tokens locate delimiters by UTF-8 byte offset. DuckDB 2.0 also returns comments.
            encoded = sql.encode()
            starts = [
                start for start, kind in duckdb.tokenize(sql) if kind != duckdb.token_type.comment
            ]
            # DuckDB 2.0 also parses DESCRIBE before DESCRIBE, SHOW or SUMMARIZE; 1.5 refused it.
            leading = re.match(rb"[A-Za-z_]*", encoded[starts[0] :]) if starts else None
            is_select = leading is not None and leading[0].upper() not in _METADATA_KEYWORDS
        if is_select and max_rows is not None:
            for token_start in reversed(starts):
                if encoded[token_start : token_start + 1] != b";":
                    break
                statement_sql = encoded[:token_start].decode()
            statement_sql = f"SELECT * FROM ({statement_sql}\n) AS q LIMIT {max_rows + 1}"
    relation = cursor.sql(statement_sql, params=values)
    if relation is None:
        return [], []
    # Read names before limit(): DuckDB 2.0's limited relation deduplicates them.
    description = relation.description
    if max_rows is not None and not is_select:
        relation = relation.limit(max_rows + 1)
    fetched = relation.fetchall()
    if is_select:
        # Parameter-bound relations deduplicate names; DESCRIBE retains the
        # original names (including duplicates), without executing the query.
        described = cursor.sql("DESCRIBE " + sql, params=values).fetchall()
        description = [
            (column[0], *metadata[1:])
            for column, metadata in zip(described, description, strict=True)
        ]
    return description, fetched


def rows_from_cursor(cursor: Any, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Map a DB-API cursor's fetched rows to a list of dicts."""
    if sink := (limits or {}).get("export_sink"):
        sink.cursor(cursor)
        return []
    columns = [str(col[0]) for col in list(cursor.description or [])]
    cap = _limit_max_rows(limits)
    if cap is not None and hasattr(cursor, "fetchmany"):
        fetched = cursor.fetchmany(cap + 1)
    else:
        fetched = cursor.fetchall()
    truncated = cap is not None and len(fetched) > cap
    if truncated:
        fetched = fetched[:cap]
    return QueryRows(
        [dict(zip(columns, row, strict=False)) for row in fetched],
        truncated=truncated,
    )


def session_time_zone(limits: Mapping[str, Any] | None) -> str:
    """The zone the runtime runs this query in (``limits["time_zone"]``), or ``""``.

    DuckDB and Postgres read a ``TIMESTAMP WITH TIME ZONE`` value's clock, and compare it
    with a plain timestamp, in the session's zone. The runtime passes the query's time-role
    zone so that zone-aware columns bucket and filter in it, whatever the server's default.
    """
    return str((limits or {}).get("time_zone") or "")


def set_duckdb_time_zone(cursor: Any, zone: str) -> None:
    """Run this DuckDB cursor's statements in ``zone``.

    A DuckDB cursor is a connection of its own, so the setting ends with the cursor and
    never reaches the connection it came from.
    """
    if zone:
        cursor.execute("SET TimeZone = '" + zone.replace("'", "''") + "'")


class DbApiAdapter(WarehouseAdapter):
    """Base class for adapters backed by a PEP 249 (DB-API 2.0) driver.

    Subclasses implement :meth:`_create_connection` (and usually set
    ``engine`` / ``connection_kind`` / ``supports_statement_timeout``).
    Everything else — lazy connect, cursor lifecycle, row mapping,
    ``limits`` enforcement, redacted error envelopes, close — is shared.

    Statement timeouts: subclasses that can enforce
    ``limits.statement_timeout_ms`` set ``supports_statement_timeout =
    True`` and override :meth:`_apply_statement_timeout` /
    :meth:`_reset_statement_timeout` with the warehouse-native mechanism
    (e.g. Postgres ``SET statement_timeout``).
    """

    engine = "dbapi"
    connection_kind = ""

    def __init__(self) -> None:
        self._conn: Any = None
        self._kept_timeout_s = 0  # the timeout a statement of `one_call` left; 0: the session's
        self.options: dict[str, str] = {}

    @abstractmethod
    def _create_connection(self) -> Any:
        """Return a new live driver connection (called lazily, once)."""
        raise NotImplementedError

    def _connection(self) -> Any:
        if self._conn is None:
            self._conn = self._create_connection()
        return self._conn

    @contextmanager
    def _query_connection(self, timeout_seconds: int) -> Iterator[Any]:
        yield self._connection()

    def _query_cursor(self, connection: Any, timeout_seconds: int) -> Any:
        return connection.cursor()

    def _apply_statement_timeout(self, cursor: Any, timeout_seconds: int) -> None:
        """Set a session/statement timeout before executing. No-op default."""

    def _reset_statement_timeout(self, cursor: Any) -> None:
        """Undo :meth:`_apply_statement_timeout`. No-op default."""

    def _time_zone_scope(self, cursor: Any, zone: str) -> AbstractContextManager[Any]:
        """Run the statement inside in ``zone`` (see :func:`session_time_zone`), never empty.

        No-op default: only warehouses whose zone-aware values follow a session zone the
        engine can scope to one query override it.
        """
        return nullcontext()

    def _error_details(self) -> dict[str, Any]:
        return redacted_error_details(self.engine, self.connection_kind, self.options)

    def query(self, sql: str, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self.query_prepared(
            dialect_for_warehouse(self.engine).prepare_query(sql), limits=limits
        )

    def query_prepared(
        self, prepared: PreparedQuery, *, limits: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        reject_parameters(prepared, self)
        timeout_s = _limit_timeout_seconds(limits)
        use_timeout = timeout_s > 0 and self.supports_statement_timeout
        try:
            with self._query_connection(timeout_s) as connection:
                cursor = self._query_cursor(connection, timeout_s)
                own = connection is self._conn  # else one opened for this statement alone
                kept = self._kept_timeout_s if own else 0
                try:
                    if use_timeout and timeout_s != kept:
                        self._apply_statement_timeout(cursor, timeout_s)
                    elif kept and not use_timeout:
                        self._reset_statement_timeout(cursor)
                    if self.one_call and own:
                        self._kept_timeout_s = timeout_s if use_timeout else 0
                    zone = session_time_zone(limits)
                    with self._time_zone_scope(cursor, zone) if zone else nullcontext():
                        if self.engine in {"ducklake", "motherduck"} and not (limits or {}).get(
                            "export_sink"
                        ):
                            description, fetched = materialized_duckdb_result(
                                cursor, prepared.sql, max_rows=_limit_max_rows(limits)
                            )
                            columns = [col[0] for col in description]
                            rows: list[dict[str, Any]] = QueryRows(
                                [dict(zip(columns, row, strict=False)) for row in fetched]
                            )
                        else:
                            cursor.execute(prepared.sql)
                            rows = rows_from_cursor(cursor, limits=limits)
                    return restore_column_names(_clip_rows(rows, limits), prepared)
                finally:
                    if use_timeout and not self.one_call:
                        with suppress(Exception):
                            self._reset_statement_timeout(cursor)
                    cursor.close()
        except SemanticLayerError:
            raise
        except Exception as exc:
            raise query_execution_error(self._error_details()) from exc

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
                self._kept_timeout_s = 0


class DuckDbApiAdapter(DbApiAdapter):
    def _time_zone_scope(self, cursor: Any, zone: str) -> AbstractContextManager[Any]:
        set_duckdb_time_zone(cursor, zone)
        return nullcontext()
