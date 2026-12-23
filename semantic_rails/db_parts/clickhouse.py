"""ClickHouse warehouse adapter.

Uses ``clickhouse-connect`` (HTTP protocol). The driver is NOT DB-API
(PEP 249) — it exposes a client object with ``query``/``insert`` — so
this adapter subclasses :class:`WarehouseAdapter` directly while
reusing the shared :mod:`semantic_rails.db_parts.common` helpers for
option normalization, secret resolution, lazy driver import, and
redacted errors.

Statement timeouts are enforced natively via the per-query
``max_execution_time`` setting, so ``supports_statement_timeout`` is
``True``.

The client session sets ``allow_experimental_join_condition=1``:
conversion-window queries join on ``key <=> key AND time > base_time``
and ClickHouse 24.x rejects the non-equi part of a JOIN ON without it
(verified live on 24.8).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from ..dialects import CLICKHOUSE_CONNECTION_OPTIONS
from ..errors import SemanticLayerError, query_execution_error
from ..sql_preparation import ParameterValue, PreparedQuery, checked_bound_values, parameters_denied
from .base import WarehouseAdapter, _clip_rows, _limit_timeout_seconds, restore_column_names
from .common import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    client_wait_timeout,
    import_driver,
    int_option,
    normalize_connection_options,
    option_or_env,
    require_missing_env,
    secret_value,
    timeout_option,
)

_TRUTHY = frozenset({"1", "true", "yes", "on"})


# Rendered SQL uses ANSI quoted identifiers and single-quoted values. Skip them and
# comments when locating slots. Reject pre-existing server parameters and syntax the
# renderer never emits instead of passing a partially translated policy to the driver.
# `//` is such syntax: ClickHouse documents no comment of that form, so it is refused
# rather than read either way.
_BIND_TOKENS = re.compile(
    r"""'(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.|"")*"|`(?:[^`\\]|\\.|``)*`|"""
    r"--[^\n]*|\#[ !][^\n]*|/\*(?:(?!/\*|\*/).)*\*/|"
    r"""[?{}$'"`‘’“”]|/\*|//""",
    re.DOTALL,
)
_BIND_TYPES = {"string": "String", "uuid": "UUID", "boolean": "Bool", "integer": "Int64"}


def _server_parameters(
    prepared: PreparedQuery, parameters: Sequence[Any]
) -> tuple[str, dict[str, ParameterValue]]:
    """Name each authored slot in text order; only its type enters the SQL."""
    values = checked_bound_values(prepared, parameters)
    bound: dict[str, ParameterValue] = {}

    def replace(token: re.Match[str]) -> str:
        text = token[0]
        if len(text) > 1 and text not in ("/*", "//"):
            return text
        index = len(bound)
        if text != "?" or index >= len(values):
            raise parameters_denied("parameter_placeholder_mismatch")
        slot, value = prepared.parameters[index], values[index]
        kind = _BIND_TYPES[slot.type]
        if slot.type == "integer" and isinstance(value, int):
            # A positive value may also need all the bits of ClickHouse's unsigned integer.
            if not -(1 << 255) <= value < (1 << 256):
                raise parameters_denied("attribute_type_mismatch", attribute=slot.attribute)
            if not -(1 << 63) <= value < (1 << 63):
                kind = "UInt256" if value >= 1 << 255 else "Int256"
        name = f"sr_p{index}"
        bound[name] = int(value) if isinstance(value, bool) else value
        return "{" + name + ":" + kind + "}"

    sql = _BIND_TOKENS.sub(replace, prepared.sql)
    if len(bound) != len(values):
        raise parameters_denied("parameter_placeholder_mismatch")
    return sql, bound


def _export_type(native: Any, arrow: Any) -> Any:
    """Use the native logical type, including under Nullable and LowCardinality."""
    if arrow is None:
        return native.name
    kind = native.base_type
    if kind in ("Date", "Date32"):
        return arrow.date32()
    if kind in ("DateTime", "DateTime64"):
        return arrow.timestamp("us", tz=str(native.tzinfo) if native.tzinfo else None)
    if native.python_type is Decimal:
        decimal_type = arrow.decimal128 if native.prec <= 38 else arrow.decimal256
        return decimal_type(native.prec, native.scale)
    if kind in ("UUID", "Enum8", "Enum16"):
        return arrow.string()
    try:
        return arrow.type_for_alias(kind.lower())
    except ValueError:
        return native.name  # the writer infers other driver values across chunks


class ClickHouseAdapter(WarehouseAdapter):
    engine = "clickhouse"
    connection_kind = "clickhouse_native"
    # Honors limits.statement_timeout_ms via the per-query
    # max_execution_time setting (ClickHouse aborts the statement
    # server-side when it is exceeded).
    supports_statement_timeout = True
    supports_parameters = True

    def __init__(self, options: dict[str, Any] | None = None):
        self.options = normalize_connection_options(
            "clickhouse",
            self.connection_kind,
            options or {},
            CLICKHOUSE_CONNECTION_OPTIONS,
            label="ClickHouse",
        )
        self._client: Any = None
        self._pool: Any = None

    def _connect_kwargs(self) -> dict[str, Any]:
        missing: list[str] = []
        host = option_or_env(self.options, "host", missing)
        user = option_or_env(self.options, "user", missing)
        password = secret_value(
            "password",
            self.options.get("password_env", ""),
            self.options.get("password_file", ""),
            missing,
            engine=self.engine,
            label="ClickHouse",
        )
        require_missing_env(missing, engine=self.engine, label="ClickHouse")
        port = int_option(self.options, "port", 8123, engine=self.engine, label="ClickHouse")
        kwargs: dict[str, Any] = {
            "host": host or "localhost",
            "port": port,
            "username": user or "default",
            "password": password,
            "secure": str(self.options.get("secure", "")).strip().lower() in _TRUTHY,
            # Non-equi JOIN ON conditions (conversion-window joins) need
            # this on ClickHouse 24.x; see module docstring.
            "settings": {"allow_experimental_join_condition": 1},
            "connect_timeout": timeout_option(
                self.options,
                "connect_timeout_seconds",
                DEFAULT_CONNECT_TIMEOUT_SECONDS,
                engine=self.engine,
                label="ClickHouse",
            ),
            "send_receive_timeout": timeout_option(
                self.options,
                "read_timeout_seconds",
                DEFAULT_READ_TIMEOUT_SECONDS,
                engine=self.engine,
                label="ClickHouse",
            ),
        }
        if self.options.get("database"):
            # Default namespace so unqualified table names (orders, …)
            # resolve without package-side qualification.
            kwargs["database"] = self.options["database"]
        return kwargs

    def _client_handle(self) -> Any:
        if self._client is None:
            driver = import_driver(
                "clickhouse_connect",
                extra="clickhouse",
                connection_kind=self.connection_kind,
            )
            from clickhouse_connect.driver import _parse_connection_params, httputil

            kwargs = self._connect_kwargs()
            self._pool = _no_redirect_pool(httputil, _parse_connection_params, kwargs)
            try:
                # get_client sends autoconnect requests before it returns. Give it
                # the guarded pool up front, including for those first requests.
                self._client = driver.get_client(**kwargs, pool_mgr=self._pool)
            except Exception:
                self._close_pool(httputil)
                raise
        return self._client

    def query_prepared(
        self,
        prepared: PreparedQuery,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        if not (prepared.parameters or parameters or "?" in prepared.sql or "{" in prepared.sql):
            return restore_column_names(self._query(prepared.sql, limits, {}), prepared)
        sql, bound = _server_parameters(prepared, parameters)
        return restore_column_names(self._query(sql, limits, bound), prepared)

    def _query(
        self, sql: str, limits: dict[str, Any] | None, bound: dict[str, ParameterValue]
    ) -> list[dict[str, Any]]:
        timeout_s = _limit_timeout_seconds(limits)
        settings = {"max_execution_time": timeout_s} if timeout_s > 0 else None
        try:
            client = self._client_handle()
            original_form = client.form_encode_query_params if bound else False
            original = client.timeout
            wait = client_wait_timeout(original.read_timeout, timeout_s)
            client.timeout = type(original)(connect=original.connect_timeout, read=wait)
            try:
                if bound:
                    # The native HTTP driver otherwise puts small binds in the request URL.
                    client.form_encode_query_params = True
                if sink := (limits or {}).get("export_sink"):
                    settings = {**(settings or {}), "max_block_size": sink.chunk_size}
                    stream = client.query_row_block_stream(sql, parameters=bound, settings=settings)
                    with stream as blocks:
                        columns = list(
                            zip(
                                stream.source.column_names,
                                (_export_type(t, sink.arrow) for t in stream.source.column_types),
                                strict=True,
                            )
                        )
                        if columns:
                            sink.describe(columns)
                        for block in blocks:
                            sink.write(block)
                    if not columns:
                        metadata = client.query(
                            f"DESCRIBE TABLE ({sql})", parameters=bound, settings=settings
                        )
                        from clickhouse_connect.datatypes.registry import get_from_name

                        sink.describe(
                            (name, _export_type(get_from_name(sql_type), sink.arrow))
                            for name, sql_type, *_ in metadata.result_rows
                        )
                    return []
                result = (
                    client.query(sql, parameters=bound, settings=settings)
                    if bound
                    else client.query(sql, settings=settings)
                )
            finally:
                client.timeout = original
                if bound:
                    client.form_encode_query_params = original_form
            rows = [dict(zip(result.column_names, row, strict=False)) for row in result.result_rows]
            return _clip_rows(rows, limits)
        except SemanticLayerError:
            raise
        except Exception as exc:
            error = query_execution_error()
            if not bound:
                raise error from exc
            if isinstance(code := getattr(exc, "code", None), int):
                error.details["server_code"] = code
        # Raised after the handler has ended: a driver's error may quote a bound value in its
        # escaped wire form, so it is neither the cause nor the context of this one. Only the
        # server's number for it is kept.
        raise error

    def close(self) -> None:
        if self._client is None and self._pool is None:
            return
        from clickhouse_connect.driver import httputil

        try:
            if self._client is not None:
                self._client.close()
        finally:
            self._client = None
            self._close_pool(httputil)

    def _close_pool(self, httputil: Any) -> None:
        if self._pool is not None:
            try:
                self._pool.clear()
            finally:
                httputil.all_managers.pop(self._pool, None)
                self._pool = None


# ClickHouse takes at most 128 KiB in one field of a form (http_max_field_value_size), and a
# character takes at most 4 bytes.
_FIELD_CHARACTERS = 32_000


def _query_in_parts(fields: dict[str, Any]) -> list[tuple[str, Any]]:
    """The form of a statement with parameters, its text in as many `query` fields as it needs:
    ClickHouse reads them as one text, in order."""
    query = fields["query"]
    parts = [
        ("query", query[start : start + _FIELD_CHARACTERS])
        for start in range(0, len(query), _FIELD_CHARACTERS)
    ]
    return [*parts, *((name, value) for name, value in fields.items() if name != "query")]


def _no_redirect_pool(httputil: Any, parse_connection_params: Any, kwargs: dict[str, Any]) -> Any:
    """Use the driver's TLS/proxy pool options with redirects off from request one."""
    host, _, _, port, _, interface = parse_connection_params(
        host=kwargs.get("host"),
        username=kwargs.get("username"),
        password=kwargs.get("password", ""),
        port=kwargs.get("port", 0),
        database=kwargs.get("database", "__default__"),
        interface=kwargs.get("interface"),
        secure=kwargs.get("secure", False),
        dsn=kwargs.get("dsn"),
        kwargs={},
    )
    proxy = httputil.check_env_proxy(interface, host, port)
    proxy_arg = {f"{interface}_proxy": proxy} if proxy else {}
    pool = httputil.get_pool_manager(**proxy_arg)
    request = pool.request

    def without_redirects(*args: Any, **request_kwargs: Any) -> Any:
        request_kwargs["redirect"] = False
        fields = request_kwargs.get("fields")
        if isinstance(fields, dict) and isinstance(fields.get("query"), str):
            request_kwargs["fields"] = _query_in_parts(fields)
        return request(*args, **request_kwargs)

    # Keep the original manager identity: the driver keys expiration and
    # cleanup bookkeeping by the manager object itself.
    pool.request = without_redirects
    return pool
