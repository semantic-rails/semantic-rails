"""Databricks SQL warehouse adapter (``databricks_native``).

Backed by the DB-API ``databricks-sql-connector`` driver (module
``databricks.sql``; pip extra ``semantic-rails[databricks]``). The
adapter subclasses :class:`~semantic_rails.db_parts.common.DbApiAdapter`
so query execution, row mapping, limits, redacted errors, and close are
shared — only connection creation and the statement-timeout hooks live
here.

Connection contract (see ``DATABRICKS_CONNECTION_OPTIONS`` in
:mod:`semantic_rails.dialects`):

- ``host`` / ``host_env`` — workspace hostname; any ``https://`` scheme
  prefix is stripped before it is passed as ``server_hostname``.
- ``http_path`` / ``http_path_env`` — the SQL Warehouse HTTP path.
- ``token_env`` / ``token_file`` — personal access token (secrets are
  never literals in package YAML; normalization enforces this).
- ``catalog`` / ``schema`` — passed to ``databricks.sql.connect`` so
  UNQUALIFIED table names (e.g. ``orders``) resolve in the
  configured namespace.

Every session is opened in UTC, whatever the SQL warehouse's default and the
package's ``timezone``: see ``_SESSION``.

The values of a statement go as the connector's own typed parameters, by
position, which it sends beside the text.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from ..dialects import DATABRICKS_CONNECTION_OPTIONS
from ..errors import SemanticLayerError
from ..sql_preparation import ParameterValue, PreparedQuery, checked_qmark_values
from .common import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    DbApiAdapter,
    client_wait_timeout,
    import_driver,
    normalize_connection_options,
    option_or_env,
    require_missing_env,
    secret_value,
    timeout_option,
)

# The dialect writes the package's zone into the SQL. What it leaves to the session (a TIMESTAMP cut
# into days or cast to TIMESTAMP_NTZ, a quoted day read as a TIMESTAMP) it writes for UTC, where no
# hour is skipped: in a zone with daylight saving, the round trip of a plain timestamp through
# TIMESTAMP moves an hour of the year. An administrator can change the default, which is UTC
# (docs.databricks.com/aws/en/sql/language-manual/parameters/timezone).
_SESSION = {"timezone": "UTC"}

_SCHEME_PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


def _server_hostname(host: str) -> str:
    """Normalize a host option to the bare hostname the driver expects."""
    return _SCHEME_PREFIX_RE.sub("", str(host or "").strip()).strip("/")


class DatabricksNativeAdapter(DbApiAdapter):
    engine = "databricks"
    connection_kind = "databricks_native"
    # Honors limits.statement_timeout_ms via Databricks SQL's
    # session-level STATEMENT_TIMEOUT configuration parameter (seconds).
    supports_statement_timeout = True
    supports_parameters = True

    def __init__(self, options: dict[str, Any] | None = None):
        super().__init__()
        self.options = normalize_connection_options(
            "databricks",
            self.connection_kind,
            options or {},
            DATABRICKS_CONNECTION_OPTIONS,
            label="Databricks",
        )

    def _connect_kwargs(self) -> dict[str, Any]:
        missing_env: list[str] = []
        host = option_or_env(self.options, "host", missing_env)
        http_path = option_or_env(self.options, "http_path", missing_env)
        token_file = self.options.get("token_file", "")
        token = secret_value(
            "token",
            self.options.get("token_env", ""),
            token_file,
            missing_env if not token_file else None,
            engine=self.engine,
            label="Databricks",
        )
        require_missing_env(missing_env, engine=self.engine, label="Databricks")
        # Option KEYS only in errors — never resolved values.
        missing_options = [
            name
            for name, value in (
                ("host (or host_env)", host),
                ("http_path (or http_path_env)", http_path),
                ("token_env (or token_file)", token),
            )
            if not value
        ]
        if missing_options:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                "Databricks connection is missing required options: " + ", ".join(missing_options),
            )
        kwargs: dict[str, Any] = {
            "server_hostname": _server_hostname(host),
            "http_path": http_path,
            "access_token": token,
        }
        # Default the namespace from connection options so unqualified
        # table names resolve without per-query qualification.
        for key in ("catalog", "schema"):
            if self.options.get(key):
                kwargs[key] = self.options[key]
        return kwargs

    @contextmanager
    def _query_connection(self, timeout_seconds: int) -> Iterator[Any]:
        read_timeout = timeout_option(
            self.options,
            "read_timeout_seconds",
            DEFAULT_READ_TIMEOUT_SECONDS,
            engine=self.engine,
            label="Databricks",
        )
        wait = client_wait_timeout(read_timeout, timeout_seconds)
        if wait <= read_timeout:
            yield self._connection()
        else:
            connection = self._create_connection(read_timeout=wait)
            try:
                yield connection
            finally:
                connection.close()

    def _create_connection(self, *, read_timeout: int | None = None) -> Any:
        driver = import_driver(
            "databricks.sql",
            extra="databricks",
            connection_kind=self.connection_kind,
        )
        connect_timeout = timeout_option(
            self.options,
            "connect_timeout_seconds",
            DEFAULT_CONNECT_TIMEOUT_SECONDS,
            engine=self.engine,
            label="Databricks",
        )
        read_timeout = read_timeout or timeout_option(
            self.options,
            "read_timeout_seconds",
            DEFAULT_READ_TIMEOUT_SECONDS,
            engine=self.engine,
            label="Databricks",
        )
        # The connector exposes one socket deadline for connect/send/receive.
        return driver.connect(
            **self._connect_kwargs(),
            session_configuration=dict(_SESSION),
            use_cloud_fetch=False,
            _socket_timeout=max(connect_timeout, read_timeout),
        )

    def query_prepared(
        self,
        prepared: PreparedQuery,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        checked_qmark_values(prepared, parameters)
        return super().query_prepared(prepared, limits=limits, parameters=parameters)

    def _execute(self, cursor: Any, sql: str, values: tuple[ParameterValue, ...]) -> None:
        if not values:
            cursor.execute(sql)
            return
        # Of a bare value the connector would read the type itself, a whole number's from its size.
        driver = import_driver(
            "databricks.sql.parameters",
            extra="databricks",
            connection_kind=self.connection_kind,
        )
        kinds = {
            str: driver.StringParameter,
            int: driver.BigIntegerParameter,
            bool: driver.BooleanParameter,
        }
        cursor.execute(sql, [kinds[type(value)](value) for value in values])

    def _apply_statement_timeout(self, cursor: Any, timeout_seconds: int) -> None:
        cursor.execute(f"SET STATEMENT_TIMEOUT = {int(timeout_seconds)}")

    def _reset_statement_timeout(self, cursor: Any) -> None:
        cursor.execute("RESET STATEMENT_TIMEOUT")
