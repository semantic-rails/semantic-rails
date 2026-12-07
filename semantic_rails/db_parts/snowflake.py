"""Snowflake warehouse adapters and connection-option helpers.

Extracted from :mod:`semantic_rails.db` to keep that module under the
500-LOC ceiling. The public API is unchanged — :mod:`semantic_rails.db`
re-exports every name defined here, so external callers should keep
importing from ``semantic_rails.db``.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, cast

from ..dialects import (
    SNOWFLAKE_CLI_CONNECTION_OPTIONS,
    SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
    dialect_for_warehouse,
    normalize_connection_option_name,
    snowflake_native_direct_connect_errors,
)
from ..errors import SemanticLayerError, query_execution_error
from ..sql_preparation import PreparedQuery
from .base import (
    ConnectionCredentialProvider,
    WarehouseAdapter,
    _clip_rows,
    _limit_timeout_seconds,
    reject_parameters,
    restore_column_names,
)
from .common import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    client_wait_timeout,
    int_option,
    normalize_connection_options,
    require_missing_env,
    rows_from_cursor,
    secret_value,
    timeout_option,
)
from .common import (
    env_value as _env_value,
)


def _extract_snowflake_json_rows(stdout: str) -> list[dict[str, Any]]:
    text = str(stdout or "").strip()
    if not text:
        return []
    # CLI stdout may contain query result rows — never attach it to error
    # details, which flow into public HTTP/MCP/CLI error envelopes. Only
    # bounded metadata (length, JSON error position) is safe to surface.
    try:
        payload = json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise SemanticLayerError(
            "QUERY_EXECUTION_ERROR",
            f"Snowflake CLI returned invalid JSON_EXT output: {exc}",
            details={"engine": "snowflake", "stdout_bytes": len(text), "stdout_redacted": True},
        ) from exc
    if isinstance(payload, list):
        return [dict(row or {}) for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return [dict(row or {}) for row in payload["data"] if isinstance(row, dict)]
    raise SemanticLayerError(
        "QUERY_EXECUTION_ERROR",
        "Snowflake CLI returned an unexpected JSON_EXT payload",
        details={"engine": "snowflake", "stdout_bytes": len(text), "stdout_redacted": True},
    )


class SnowflakeCliAdapter(WarehouseAdapter):
    engine = "snowflake"
    # Honors statement_timeout_ms via ALTER SESSION wrapper around the SQL.
    supports_statement_timeout = True

    def __init__(self, connection_name: str, options: dict[str, Any] | None = None):
        self.connection_name = str(connection_name).strip()
        if not self.connection_name:
            raise SemanticLayerError(
                "INVALID_CONFIG", "Snowflake adapter requires a connection name"
            )
        self.options = _normalize_snowflake_cli_options(options or {})

    def query(self, sql: str, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self.query_prepared(
            dialect_for_warehouse(self.engine).prepare_query(sql), limits=limits
        )

    def query_prepared(
        self, prepared: PreparedQuery, *, limits: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        reject_parameters(prepared, self)
        timeout_s = _limit_timeout_seconds(limits)
        effective_sql = prepared.sql
        if timeout_s > 0:
            # Snowflake supports session-level statement timeout via ALTER SESSION.
            # Compose a multi-statement script so the timeout is set then released.
            effective_sql = (
                f"alter session set statement_timeout_in_seconds = {timeout_s};\n"
                f"{effective_sql};\n"
                "alter session unset statement_timeout_in_seconds;"
            )
        cmd = build_snowflake_cli_command(self.connection_name, effective_sql, self.options)
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise query_execution_error(
                {
                    "engine": self.engine,
                    "connection_kind": "snowflake_cli",
                    "connection": self.connection_name,
                    "option_keys": sorted(self.options),
                    "sql_redacted": True,
                    "exit_code": result.returncode,
                },
            )
        try:
            rows = _extract_snowflake_json_rows(result.stdout)
        except SemanticLayerError as exc:
            details = dict(exc.details)
            details.setdefault("connection_kind", "snowflake_cli")
            details.setdefault("connection", self.connection_name)
            details.setdefault("sql_redacted", True)
            raise SemanticLayerError(exc.code, str(exc), details=details) from exc
        return restore_column_names(_clip_rows(rows, limits), prepared)

    def close(self) -> None:
        return None


class SnowflakeNativeAdapter(WarehouseAdapter):
    engine = "snowflake"
    # Honors statement_timeout_ms via ALTER SESSION on the session-level
    # STATEMENT_TIMEOUT_IN_SECONDS parameter.
    supports_statement_timeout = True

    def __init__(
        self,
        connection_name: str = "",
        options: dict[str, Any] | None = None,
        *,
        credential_provider: ConnectionCredentialProvider | None = None,
    ):
        self.connection_name = str(connection_name).strip()
        self.options = _normalize_snowflake_native_options(options or {})
        if credential_provider is not None and not hasattr(credential_provider, "credentials_for"):
            raise TypeError("credential_provider must implement credentials_for(...)")
        self.credential_provider = credential_provider
        if credential_provider is None and not self.connection_name:
            direct_errors = snowflake_native_direct_connect_errors(self.options)
            if direct_errors:
                raise SemanticLayerError(
                    "INVALID_CONFIG",
                    f"Snowflake native connection is incomplete: {'; '.join(direct_errors)}",
                )
        self._conn: Any = None

    def _uses_direct_connection(self) -> bool:
        return self.credential_provider is not None or not snowflake_native_direct_connect_errors(
            self.options
        )

    def _provider_connect_kwargs(self) -> dict[str, Any]:
        provider = self.credential_provider
        if provider is None:
            return {}
        raw = provider.credentials_for(
            warehouse="snowflake",
            connection_kind="snowflake_native",
            connection_name=self.connection_name,
        )
        if not isinstance(raw, Mapping):
            raise SemanticLayerError(
                "INVALID_CONFIG",
                "Snowflake credential provider must return a mapping.",
                details={
                    "engine": "snowflake",
                    "connection_kind": "snowflake_native",
                    "credential_provider_result_type": type(raw).__name__,
                },
            )
        credentials = dict(raw)
        allowed = {
            "account",
            "authenticator",
            "password",
            "private_key",
            "private_key_file",
            "private_key_passphrase",
            "token",
            "user",
        }
        unknown = sorted(str(key) for key in credentials if str(key) not in allowed)
        if unknown:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                "Snowflake credential provider returned unsupported credential keys.",
                details={
                    "engine": "snowflake",
                    "connection_kind": "snowflake_native",
                    "unsupported_keys": unknown,
                    "supported_keys": sorted(allowed),
                },
            )
        missing = [
            key
            for key in ("account", "user")
            if not credentials.get(key) and not self.options.get(f"{key}_env")
        ]
        authenticator = str(
            credentials.get("authenticator") or self.options.get("authenticator") or ""
        ).lower()
        if not any(
            credentials.get(key) for key in ("password", "token", "private_key", "private_key_file")
        ) and authenticator not in {"externalbrowser"}:
            missing.append(
                "one of password, token, private_key, private_key_file, "
                "or authenticator=externalbrowser"
            )
        if missing:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                "Snowflake credential provider returned an incomplete credential set.",
                details={
                    "engine": "snowflake",
                    "connection_kind": "snowflake_native",
                    "missing_credentials": missing,
                },
            )
        kwargs = {str(key): value for key, value in credentials.items() if value not in (None, "")}
        passphrase = kwargs.pop("private_key_passphrase", None)
        if passphrase is not None:
            kwargs["private_key_file_pwd"] = passphrase
        return kwargs

    def _connect_kwargs(self) -> dict[str, Any]:
        kwargs = self._provider_connect_kwargs()
        if self.connection_name and not self._uses_direct_connection():
            kwargs["connection_name"] = self.connection_name
            if self.options.get("query_tag"):
                raise SemanticLayerError(
                    "INVALID_CONFIG",
                    "Snowflake native query_tag must be configured in the named profile, "
                    "not package.connection.options.",
                    details={
                        "engine": "snowflake",
                        "connection_kind": "snowflake_native",
                        "option": "query_tag",
                        "sql_redacted": True,
                    },
                )
        missing_env: list[str] = []
        account = (
            _env_value(self.options.get("account_env", ""), missing_env)
            if "account" not in kwargs
            else ""
        )
        user = (
            _env_value(self.options.get("user_env", ""), missing_env)
            if "user" not in kwargs
            else ""
        )
        password = (
            _env_value(self.options.get("password_env", ""), missing_env)
            if "password" not in kwargs
            else ""
        )
        token_file = self.options.get("token_file", "")
        token = (
            _secret_value(
                "token",
                self.options.get("token_env", ""),
                token_file,
                missing_env if not token_file else None,
            )
            if "token" not in kwargs
            else ""
        )
        private_key_file = self.options.get("private_key_file", "")
        private_key = (
            _secret_value(
                "private_key",
                self.options.get("private_key_env", ""),
                "",
                missing_env if not private_key_file else None,
            )
            if "private_key" not in kwargs
            else ""
        )
        private_key_passphrase = (
            _env_value(self.options.get("private_key_passphrase_env", ""), missing_env)
            if "private_key_file_pwd" not in kwargs
            else ""
        )
        require_missing_env(
            missing_env,
            engine="snowflake",
            connection_kind="snowflake_native",
            label="Snowflake native",
        )
        if account:
            kwargs["account"] = account
        if user:
            kwargs["user"] = user
        if password:
            kwargs["password"] = password
        if token:
            kwargs["token"] = token
        if private_key:
            kwargs["private_key"] = private_key
        if private_key_file:
            kwargs["private_key_file"] = private_key_file
        if private_key_passphrase:
            kwargs["private_key_file_pwd"] = private_key_passphrase
        for key in ("authenticator", "database", "schema", "warehouse", "role"):
            if self.options.get(key):
                kwargs[key] = self.options[key]
        session_parameters: dict[str, Any] = {}
        if self.options.get("query_tag"):
            session_parameters["QUERY_TAG"] = self.options["query_tag"]
        statement_timeout = int_option(
            self.options,
            "statement_timeout_seconds",
            0,
            engine=self.engine,
            connection_kind="snowflake_native",
            label="Snowflake native",
        )
        if "statement_timeout_seconds" in self.options:
            session_parameters["STATEMENT_TIMEOUT_IN_SECONDS"] = statement_timeout
        # Named profiles own their session map. Apply authored numeric timeouts separately
        # after connecting so connector's shallow merge cannot drop inherited keys.
        named_profile = "connection_name" in kwargs
        if session_parameters and not named_profile:
            kwargs["session_parameters"] = session_parameters
        if not named_profile or "connect_timeout_seconds" in self.options:
            kwargs["login_timeout"] = timeout_option(
                self.options,
                "connect_timeout_seconds",
                DEFAULT_CONNECT_TIMEOUT_SECONDS,
                engine=self.engine,
                connection_kind="snowflake_native",
                label="Snowflake native",
            )
        if not named_profile or "read_timeout_seconds" in self.options:
            read_timeout = timeout_option(
                self.options,
                "read_timeout_seconds",
                client_wait_timeout(DEFAULT_READ_TIMEOUT_SECONDS, statement_timeout),
                engine=self.engine,
                connection_kind="snowflake_native",
                label="Snowflake native",
            )
            kwargs["network_timeout"] = read_timeout
            kwargs["socket_timeout"] = read_timeout
        if "cert_revocation_check_mode" in self.options or not (
            named_profile and _profile_sets_revocation_mode(self.connection_name)
        ):
            kwargs.update(_revocation_check_kwargs(self.options))
        kwargs.setdefault("application", "semantic-rails")
        return kwargs

    def _connection(self) -> Any:
        if self._conn is None:
            try:
                import snowflake.connector
            except ImportError as exc:  # pragma: no cover - optional dependency
                raise SemanticLayerError(
                    "MISSING_DEPENDENCY",
                    "Install semantic-rails[snowflake] to use package.connection.kind snowflake_native.",
                    details={"engine": "snowflake", "connection_kind": "snowflake_native"},
                ) from exc
            kwargs = self._connect_kwargs()
            connection = snowflake.connector.connect(**kwargs)
            if "connection_name" in kwargs and "statement_timeout_seconds" in self.options:
                try:
                    cursor = connection.cursor()
                    try:
                        timeout = int(self.options["statement_timeout_seconds"])
                        cursor.execute(
                            f"alter session set statement_timeout_in_seconds = {timeout}"
                        )
                    finally:
                        cursor.close()
                except Exception:
                    # Cache only fully initialized sessions, even when close fails.
                    connection.close()
                    raise
            self._conn = connection
        return self._conn

    def query(self, sql: str, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self.query_prepared(
            dialect_for_warehouse(self.engine).prepare_query(sql), limits=limits
        )

    def query_prepared(
        self, prepared: PreparedQuery, *, limits: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        reject_parameters(prepared, self)
        timeout_s = _limit_timeout_seconds(limits)
        try:
            connection = self._connection()
            cursor = connection.cursor()
            original_waits = {
                key: getattr(connection, key, None)
                for key in ("_network_timeout", "_socket_timeout")
            }
            original_timeout: int | None = None
            try:
                if timeout_s > 0:
                    read_timeout = timeout_option(
                        self.options,
                        "read_timeout_seconds",
                        DEFAULT_READ_TIMEOUT_SECONDS,
                        engine=self.engine,
                        connection_kind="snowflake_native",
                        label="Snowflake native",
                    )
                    for key, value in original_waits.items():
                        setattr(
                            connection,
                            key,
                            client_wait_timeout(max(read_timeout, value or 0), timeout_s),
                        )
                    cursor.execute("show parameters like 'STATEMENT_TIMEOUT_IN_SECONDS' in session")
                    original_timeout = int(cursor.fetchone()[1])
                    cursor.execute(f"alter session set statement_timeout_in_seconds = {timeout_s}")
                cursor.execute(prepared.sql)
                rows = rows_from_cursor(cursor, limits=limits)
                return restore_column_names(_clip_rows(rows, limits), prepared)
            finally:
                if original_timeout is not None:
                    try:
                        cursor.execute(
                            f"alter session set statement_timeout_in_seconds = {original_timeout}"
                        )
                    except Exception:
                        # A session whose inherited deadline could not be restored
                        # must never be reused by the next query.
                        self._conn = None
                        connection.close()
                        raise
                for key, value in original_waits.items():
                    setattr(connection, key, value)
                cursor.close()
        except SemanticLayerError:
            raise
        except Exception as exc:
            raise query_execution_error(
                {
                    "engine": self.engine,
                    "connection_kind": "snowflake_native",
                    "connection": self.connection_name,
                    "option_keys": sorted(self.options),
                    "sql_redacted": True,
                },
            ) from exc

    def close(self) -> None:
        try:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
        finally:
            provider = self.credential_provider
            self.credential_provider = None
            clear = getattr(provider, "clear", None)
            if callable(clear):
                with contextlib.suppress(Exception):
                    clear()


def _normalize_snowflake_options(
    kind: str, options: dict[str, Any], allowed: tuple[str, ...]
) -> dict[str, str]:
    # Shared logic (unknown-option rejection, literal-secret rejection,
    # key normalization) lives in db_parts.common so every adapter
    # enforces the same secrets contract.
    label = "Snowflake CLI" if kind == "snowflake_cli" else "Snowflake native"
    return normalize_connection_options("snowflake", kind, options, allowed, label=label)


def _normalize_snowflake_cli_options(options: dict[str, Any]) -> dict[str, str]:
    return _normalize_snowflake_options("snowflake_cli", options, SNOWFLAKE_CLI_CONNECTION_OPTIONS)


def _normalize_snowflake_native_options(options: dict[str, Any]) -> dict[str, str]:
    normalized = _normalize_snowflake_options(
        "snowflake_native", options, SNOWFLAKE_NATIVE_CONNECTION_OPTIONS
    )
    secret_literal_keys = {"password", "token", "private_key"}
    for key in secret_literal_keys:
        if key in {normalize_connection_option_name(str(raw_key)) for raw_key in (options or {})}:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                f"Snowflake native package.connection option '{key}' is not allowed; use env/file indirection instead",
            )
    return normalized


# Connector 4.8 leaves certificate revocation checks off unless the caller opts
# in. CRL checking is the connector's successor to OCSP; in advisory mode only a
# revoked certificate fails the connection, so an unreachable CRL server never
# stops queries. The connector applies the latest connection's mode to the whole
# process, so every connection sends one. Its on-disk CRL cache lives under the
# home directory and an unwritable one fails the connection even in advisory
# mode, so CRLs stay in the connector's in-process cache. Option values are
# checked against SNOWFLAKE_CERT_REVOCATION_CHECK_MODES when the package loads.
def _revocation_check_kwargs(options: dict[str, str]) -> dict[str, Any]:
    mode = options.get("cert_revocation_check_mode", "advisory")
    return {"cert_revocation_check_mode": mode.upper(), "enable_crl_file_cache": False}


def _profile_sets_revocation_mode(connection_name: str) -> bool:
    """Whether the named connector profile chooses its own revocation mode."""
    try:
        from snowflake.connector.config_manager import CONFIG_MANAGER

        profile = cast(Any, CONFIG_MANAGER["connections"]).get(connection_name) or {}
        return "cert_revocation_check_mode" in profile
    except Exception:
        # Unreadable or missing profiles fail later in connect(); default on until then.
        return False


def _secret_value(
    option_name: str, env_name: str, file_name: str, missing_env: list[str] | None = None
) -> str:
    return secret_value(
        option_name,
        env_name,
        file_name,
        missing_env,
        engine="snowflake",
        connection_kind="snowflake_native",
        label="Snowflake native",
    )


def create_adapter(package: Any, *, db_path: str = "") -> WarehouseAdapter:
    """Registry entry point for the snowflake warehouse (see dialects.py)."""
    kind = package.connection.kind
    if kind == "snowflake_adbc":
        if package.connection.name:
            raise SemanticLayerError(
                "INVALID_CONFIG", "snowflake_adbc does not support package.connection.name"
            )
        from .adbc import SNOWFLAKE_PROFILE, AdbcAdapter

        return AdbcAdapter(package.connection.options, profile=SNOWFLAKE_PROFILE)
    if kind not in ("snowflake_cli", "snowflake_native"):
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"Unsupported Snowflake connection kind '{kind}'",
        )
    if kind == "snowflake_native":
        return SnowflakeNativeAdapter(package.connection.name, options=package.connection.options)
    return SnowflakeCliAdapter(package.connection.name, options=package.connection.options)


def build_snowflake_cli_command(
    connection_name: str, sql: str, options: dict[str, Any] | None = None
) -> list[str]:
    connection = str(connection_name).strip()
    if not connection:
        raise SemanticLayerError("INVALID_CONFIG", "Snowflake adapter requires a connection name")
    normalized = _normalize_snowflake_cli_options(options or {})
    cmd = ["snow", "sql", "-c", connection]
    option_flags = {
        "database": "--database",
        "schema": "--schema",
        "warehouse": "--warehouse",
        "role": "--role",
    }
    for option_name in SNOWFLAKE_CLI_CONNECTION_OPTIONS:
        if option_name in normalized:
            cmd.extend([option_flags[option_name], normalized[option_name]])
    cmd.extend(["--format", "JSON_EXT", "-q", sql])
    return cmd
