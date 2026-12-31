"""Snowflake's native-connector adapter and its connection options."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .._dialects.registry import SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS
from ..dialects import (
    SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
    SNOWFLAKE_WEEK_START,
    backslash_escaped_string_literal,
    normalize_connection_option_name,
    snowflake_native_direct_connect_errors,
)
from ..errors import SemanticLayerError, query_execution_error
from ..sql_preparation import PreparedQuery, check_snowflake_parameters, checked_bound_values
from .base import (
    WarehouseAdapter,
    _clip_rows,
    _limit_timeout_seconds,
    restore_column_names,
)
from .common import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    client_wait_timeout,
    normalize_connection_options,
    require_missing_env,
    rows_from_cursor,
    secret_value,
    session_time_zone,
    timeout_option,
)
from .common import (
    env_value as _env_value,
)


class SnowflakeNativeAdapter(WarehouseAdapter):
    engine = "snowflake"
    # Honors statement_timeout_ms via ALTER SESSION on the session-level
    # STATEMENT_TIMEOUT_IN_SECONDS parameter.
    supports_statement_timeout = True
    supports_parameters = True
    _kept_timeout_s = 0  # the timeout the statement before left; 0: the session's

    def __init__(
        self,
        options: dict[str, Any] | None = None,
        *,
        credentials: Mapping[str, str] | None = None,
    ):
        """``credentials`` are the values of the ``connection=`` argument that ``options`` cannot
        hold: its secrets, and the account and user written beside them."""
        self.options = _normalize_snowflake_native_options(options or {})
        self._credentials = credentials
        if credentials is None:
            direct_errors = snowflake_native_direct_connect_errors(self.options)
            if direct_errors:
                raise SemanticLayerError(
                    "INVALID_CONFIG",
                    f"Snowflake native connection is incomplete: {'; '.join(direct_errors)}",
                )
        self._conn: Any = None
        # The zone the session is opened in; blank leaves the account's or the user's. A
        # statement that names another runs in its own, and the session gets its zone back.
        self.time_zone = ""

    def _literal_credentials(self) -> dict[str, Any]:
        """The credentials given as values, under the connector's own names for them."""
        credentials = self._credentials
        if credentials is None:
            return {}
        named = all(credentials.get(k) or self.options.get(f"{k}_env") for k in ("account", "user"))
        secret = any(credentials.get(k) for k in ("password", "token", "private_key")) or any(
            self.options.get(k) for k in SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS
        )
        if not named or not (
            secret or self.options.get("authenticator", "").lower() == "externalbrowser"
        ):
            raise SemanticLayerError(
                "INVALID_CONFIG",
                "The Snowflake connection needs an account and a user, and one of password, token, "
                "private_key, private_key_file or authenticator: externalbrowser.",
            )
        kwargs = {key: value for key, value in credentials.items() if value}
        if "private_key_passphrase" in kwargs:
            kwargs["private_key_file_pwd"] = kwargs.pop("private_key_passphrase")
        return kwargs

    def _connect_kwargs(self) -> dict[str, Any]:
        kwargs = self._literal_credentials()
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
        password_file = self.options.get("password_file", "")
        password = (
            _secret_value(
                "password",
                self.options.get("password_env", ""),
                password_file,
                missing_env if not password_file else None,
            )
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
        passphrase_file = self.options.get("private_key_passphrase_file", "")
        private_key_passphrase = (
            _secret_value(
                "private_key_passphrase",
                self.options.get("private_key_passphrase_env", ""),
                passphrase_file,
                missing_env if not passphrase_file else None,
                strip_file_whitespace=False,
            )
            if "private_key_file_pwd" not in kwargs
            else ""
        )
        require_missing_env(missing_env, engine="snowflake", label="Snowflake native")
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
        if "private_key" in kwargs and not private_key_file:  # a file is the one that is read
            kwargs["private_key"] = _der_key(
                kwargs["private_key"], kwargs.pop("private_key_file_pwd", "")
            )
        for key in ("authenticator", "database", "schema", "warehouse", "role"):
            if self.options.get(key):
                kwargs[key] = self.options[key]
        session_parameters: dict[str, Any] = dict(SNOWFLAKE_WEEK_START)
        if self.options.get("query_tag"):
            session_parameters["QUERY_TAG"] = self.options["query_tag"]
        kwargs["session_parameters"] = session_parameters
        kwargs["login_timeout"] = timeout_option(
            self.options,
            "connect_timeout_seconds",
            DEFAULT_CONNECT_TIMEOUT_SECONDS,
            engine=self.engine,
            label="Snowflake native",
        )
        read_timeout = timeout_option(
            self.options,
            "read_timeout_seconds",
            DEFAULT_READ_TIMEOUT_SECONDS,
            engine=self.engine,
            label="Snowflake native",
        )
        kwargs["network_timeout"] = read_timeout
        kwargs["socket_timeout"] = read_timeout
        kwargs.update(_revocation_check_kwargs(self.options))
        kwargs["application"] = "semantic-rails"
        kwargs["paramstyle"] = "qmark"  # a value goes to the server beside the statement
        if self.time_zone:  # sent at login with the session's parameters
            kwargs["timezone"] = self.time_zone
        return kwargs

    def _connection(self) -> Any:
        if self._conn is None:
            try:
                import snowflake.connector
            except ImportError as exc:  # pragma: no cover - optional dependency
                raise SemanticLayerError(
                    "MISSING_DEPENDENCY",
                    "Install semantic-rails[snowflake] to use package.connection.kind snowflake_native.",
                ) from exc
            self._conn = snowflake.connector.connect(**self._connect_kwargs())
        return self._conn

    @staticmethod
    def _set_zone(cursor: Any, zone: str) -> None:
        cursor.execute("alter session set timezone = " + backslash_escaped_string_literal(zone))

    def query_prepared(
        self,
        prepared: PreparedQuery,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        values = checked_bound_values(prepared, parameters)
        check_snowflake_parameters(prepared)
        timeout_s = _limit_timeout_seconds(limits)
        try:
            connection = self._connection()
            cursor = connection.cursor()
            original_waits = {
                key: getattr(connection, key, None)
                for key in ("_network_timeout", "_socket_timeout")
            }
            zone = session_time_zone(limits)
            original_zone: str | None = None
            try:
                if timeout_s > 0:
                    read_timeout = timeout_option(
                        self.options,
                        "read_timeout_seconds",
                        DEFAULT_READ_TIMEOUT_SECONDS,
                        engine=self.engine,
                        label="Snowflake native",
                    )
                    for key, value in original_waits.items():
                        setattr(
                            connection,
                            key,
                            client_wait_timeout(max(read_timeout, value or 0), timeout_s),
                        )
                self._keep_timeout(cursor, timeout_s)
                if zone and zone != self.time_zone:
                    cursor.execute("show parameters like 'TIMEZONE' in session")
                    original_zone = str(cursor.fetchone()[1])
                    self._set_zone(cursor, zone)
                if values:
                    cursor.execute(prepared.sql, values)
                else:
                    cursor.execute(prepared.sql)
                rows = rows_from_cursor(cursor, limits=limits)
                return restore_column_names(_clip_rows(rows, limits), prepared)
            finally:
                try:
                    if original_zone is not None:
                        self._set_zone(cursor, original_zone)
                except Exception:
                    # A session whose own zone could not be put back must never be used by
                    # the next query.
                    self._conn = None
                    connection.close()
                    raise
                for key, value in original_waits.items():
                    setattr(connection, key, value)
                cursor.close()
        except SemanticLayerError:
            raise
        except Exception as exc:
            raise query_execution_error() from exc

    def _keep_timeout(self, cursor: Any, timeout_s: int) -> None:
        """Give the session this statement's timeout, if the statement before left another. With
        none, it is again the one the session was opened with."""
        if timeout_s == self._kept_timeout_s:
            return
        cursor.execute(
            f"alter session set statement_timeout_in_seconds = {timeout_s}"
            if timeout_s
            else "alter session unset statement_timeout_in_seconds"
        )
        self._kept_timeout_s = timeout_s

    def close(self) -> None:
        self._credentials = None
        if self._conn is not None:
            self._conn.close()
            self._conn = None
            self._kept_timeout_s = 0


def _normalize_snowflake_native_options(options: dict[str, Any]) -> dict[str, str]:
    # Shared logic (unknown-option rejection, literal-secret rejection,
    # key normalization) lives in db_parts.common so every adapter
    # enforces the same secrets contract.
    normalized = normalize_connection_options(
        "snowflake",
        "snowflake_native",
        options,
        SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
        label="Snowflake native",
    )
    secret_literal_keys = {"password", "token", "private_key"}
    for key in secret_literal_keys:
        if key in {normalize_connection_option_name(str(raw_key)) for raw_key in (options or {})}:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                f"Snowflake native package.connection option '{key}' is not allowed; use env/file indirection instead",
            )
    return normalized


def _der_key(key: str, passphrase: str) -> str | bytes:
    """A private key as the connector takes it. It reads no PEM text, so one is decoded here, with
    the passphrase that opens it; any other text is the base64 of the key's DER form."""
    if "-----BEGIN" not in key:
        return key
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization

    try:
        opened = serialization.load_pem_private_key(
            key.encode(), passphrase.encode() if passphrase else None
        )
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise SemanticLayerError(
            "INVALID_CONFIG",
            "The Snowflake private_key is not a PEM private key that its passphrase opens.",
        ) from None
    return opened.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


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


def _secret_value(
    option_name: str,
    env_name: str,
    file_name: str,
    missing_env: list[str] | None = None,
    *,
    strip_file_whitespace: bool = True,
) -> str:
    return secret_value(
        option_name,
        env_name,
        file_name,
        missing_env,
        engine="snowflake",
        label="Snowflake native",
        strip_file_whitespace=strip_file_whitespace,
    )
