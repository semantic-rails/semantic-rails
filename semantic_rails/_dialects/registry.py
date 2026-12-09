"""Warehouse dialects, connector kinds and connection options."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Any

from .athena import AthenaDialect
from .base import SqlDialect
from .bigquery import BigQueryDialect
from .clickhouse import ClickHouseDialect
from .databricks import DatabricksDialect
from .duckdb import DuckDbDialect, DuckLakeDialect, MotherDuckDialect
from .postgres import PostgresDialect
from .snowflake import SnowflakeDialect

# Redshift is intentionally NOT registered yet (account pending
# verification). When it lands it is exactly one dialect class + one
# adapter + one registry entry, for example:
#
#   @dataclass(frozen=True)
#   class RedshiftDialect(SqlDialect):
#       name: str = "redshift"
#       # PG-flavored: PERCENTILE_CONT ... WITHIN GROUP, DATEDIFF/DATEADD,
#       # no IS NOT DISTINCT FROM pre-2023 clusters (use the portable
#       # CASE fallback when targeting those).
#
#   "redshift": WarehouseConnectorSpec(
#       name="redshift",
#       dialect=RedshiftDialect(),
#       connection_kinds=("redshift_native",),
#       connection_options=REDSHIFT_CONNECTION_OPTIONS,
#       adapter="semantic_rails.db_parts.redshift:create_adapter",
#   ),


@dataclass(frozen=True)
class WarehouseConnectorSpec:
    name: str
    dialect: SqlDialect
    connection_kinds: tuple[str, ...] = ()
    connection_options: tuple[str, ...] = ()
    requires_default_db: bool = False
    requires_seed: bool = False
    requires_connection_name: bool = False
    # "module:callable" entry point resolved lazily by
    # semantic_rails.db.create_warehouse_adapter. The callable receives
    # (package: PackageMeta, *, db_path: str) and returns a
    # WarehouseAdapter. Empty means the warehouse is dialect-only (it
    # can compile SQL but has no execution adapter).
    adapter: str = ""


SNOWFLAKE_CLI_CONNECTION_OPTIONS: tuple[str, ...] = ("database", "schema", "warehouse", "role")
SNOWFLAKE_NATIVE_CONNECTION_OPTIONS: tuple[str, ...] = (
    "account_env",
    "user_env",
    "password_env",
    "private_key_file",
    "private_key_env",
    "private_key_passphrase_env",
    "token_env",
    "token_file",
    "authenticator",
    "database",
    "schema",
    "warehouse",
    "role",
    "query_tag",
    "statement_timeout_seconds",
    "connect_timeout_seconds",
    "read_timeout_seconds",
    "cert_revocation_check_mode",
)

# Values of the snowflake_native ``cert_revocation_check_mode`` option.
SNOWFLAKE_CERT_REVOCATION_CHECK_MODES: tuple[str, ...] = ("advisory", "enabled", "disabled")

SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS: tuple[str, ...] = (
    "password_env",
    "token_env",
    "token_file",
    "private_key_file",
    "private_key_env",
)

# Experimental ADBC path: password or PKCS #8 key-pair auth only.
SNOWFLAKE_ADBC_CONNECTION_OPTIONS: tuple[str, ...] = (
    "account",
    "account_env",
    "user",
    "user_env",
    "password_env",
    "password_file",
    "private_key_file",
    "private_key_env",
    "private_key_passphrase_env",
    "private_key_passphrase_file",
    "database",
    "schema",
    "warehouse",
    "role",
    "query_tag",
    "statement_timeout_seconds",
    "use_high_precision",
)

# Per-warehouse connection-option schemas. Secrets follow the package
# convention: never literals — env-var indirection (`*_env`) or file
# paths (`*_file`) only. Non-secret locators (host, port, database,
# schema, …) may be literals or env-indirected.
POSTGRES_CONNECTION_OPTIONS: tuple[str, ...] = (
    "host",
    "host_env",
    # One address that `host` is reached at: libpq dials it without looking `host` up, while
    # TLS still sends and verifies `host`.
    "hostaddr",
    "port",
    "database",
    "schema",
    "user",
    "user_env",
    "password_env",
    "password_file",
    "sslmode",
    "statement_timeout_seconds",
    "connect_timeout_seconds",
    "read_timeout_seconds",
)

BIGQUERY_CONNECTION_OPTIONS: tuple[str, ...] = (
    "project",
    "project_env",
    "dataset",
    "location",
    "credentials_file",
    "credentials_file_env",
    "connect_timeout_seconds",
    "read_timeout_seconds",
)

DATABRICKS_CONNECTION_OPTIONS: tuple[str, ...] = (
    "host",
    "host_env",
    "http_path",
    "http_path_env",
    "token_env",
    "token_file",
    "catalog",
    "schema",
    "connect_timeout_seconds",
    "read_timeout_seconds",
)

MOTHERDUCK_CONNECTION_OPTIONS: tuple[str, ...] = (
    "database",
    "schema",
    "token_env",
    "token_file",
)

DUCKLAKE_CONNECTION_OPTIONS: tuple[str, ...] = (
    "catalog_path",
    "catalog_path_env",
    "data_path",
    "data_path_env",
    "schema",
)

ATHENA_CONNECTION_OPTIONS: tuple[str, ...] = (
    "region",
    "region_env",
    "database",
    "workgroup",
    "s3_staging_dir",
    "s3_staging_dir_env",
    "connect_timeout_seconds",
    "read_timeout_seconds",
)

CLICKHOUSE_CONNECTION_OPTIONS: tuple[str, ...] = (
    "host",
    "host_env",
    "port",
    "database",
    "user",
    "user_env",
    "password_env",
    "password_file",
    "secure",
    "connect_timeout_seconds",
    "read_timeout_seconds",
)


_WAREHOUSE_CONNECTORS: dict[str, WarehouseConnectorSpec] = {
    "duckdb": WarehouseConnectorSpec(
        name="duckdb",
        dialect=DuckDbDialect(),
        requires_default_db=True,
        requires_seed=True,
        adapter="semantic_rails.db:create_duckdb_adapter",
    ),
    "snowflake": WarehouseConnectorSpec(
        name="snowflake",
        dialect=SnowflakeDialect(),
        connection_kinds=("snowflake_cli", "snowflake_native", "snowflake_adbc"),
        connection_options=tuple(
            dict.fromkeys(
                [
                    *SNOWFLAKE_CLI_CONNECTION_OPTIONS,
                    *SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
                    *SNOWFLAKE_ADBC_CONNECTION_OPTIONS,
                ]
            )
        ),
        requires_connection_name=True,
        adapter="semantic_rails.db_parts.snowflake:create_adapter",
    ),
    "postgres": WarehouseConnectorSpec(
        name="postgres",
        dialect=PostgresDialect(),
        connection_kinds=("postgres_native",),
        connection_options=POSTGRES_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.postgres:create_adapter",
    ),
    "bigquery": WarehouseConnectorSpec(
        name="bigquery",
        dialect=BigQueryDialect(),
        connection_kinds=("bigquery_native",),
        connection_options=BIGQUERY_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.bigquery:create_adapter",
    ),
    "databricks": WarehouseConnectorSpec(
        name="databricks",
        dialect=DatabricksDialect(),
        connection_kinds=("databricks_native",),
        connection_options=DATABRICKS_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.databricks:create_adapter",
    ),
    "motherduck": WarehouseConnectorSpec(
        name="motherduck",
        dialect=MotherDuckDialect(),
        connection_kinds=("motherduck_native",),
        connection_options=MOTHERDUCK_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.motherduck:create_adapter",
    ),
    "ducklake": WarehouseConnectorSpec(
        name="ducklake",
        dialect=DuckLakeDialect(),
        connection_kinds=("ducklake_native",),
        connection_options=DUCKLAKE_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.ducklake:create_adapter",
    ),
    "athena": WarehouseConnectorSpec(
        name="athena",
        dialect=AthenaDialect(),
        connection_kinds=("athena_native",),
        connection_options=ATHENA_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.athena:create_adapter",
    ),
    "clickhouse": WarehouseConnectorSpec(
        name="clickhouse",
        dialect=ClickHouseDialect(),
        connection_kinds=("clickhouse_native",),
        connection_options=CLICKHOUSE_CONNECTION_OPTIONS,
        adapter="semantic_rails.db_parts.clickhouse:create_adapter",
    ),
}


def supported_warehouses() -> tuple[str, ...]:
    return tuple(sorted(_WAREHOUSE_CONNECTORS))


def warehouse_connector(warehouse: str) -> WarehouseConnectorSpec | None:
    return _WAREHOUSE_CONNECTORS.get(str(warehouse or "duckdb").strip().lower() or "duckdb")


def normalize_connection_option_name(name: str) -> str:
    return str(name or "").strip().lower().replace("-", "_")


def connection_option_errors(warehouse: str, kind: str, options: dict[str, Any]) -> tuple[str, ...]:
    connector = warehouse_connector(warehouse)
    if connector is None:
        return ()
    if warehouse_connector(warehouse) and kind == "snowflake_cli":
        option_keys = SNOWFLAKE_CLI_CONNECTION_OPTIONS
    elif warehouse_connector(warehouse) and kind == "snowflake_native":
        option_keys = SNOWFLAKE_NATIVE_CONNECTION_OPTIONS
    elif warehouse_connector(warehouse) and kind == "snowflake_adbc":
        option_keys = SNOWFLAKE_ADBC_CONNECTION_OPTIONS
    else:
        option_keys = tuple(
            connector.connection_options if kind in connector.connection_kinds else ()
        )
    allowed = set(option_keys)
    allowed_text = ", ".join(option_keys) or "none"
    errors = []
    for raw_key, value in sorted((options or {}).items(), key=lambda item: str(item[0])):
        key = normalize_connection_option_name(str(raw_key))
        if key not in allowed:
            errors.append(
                f"unsupported package.connection option '{raw_key}' for {kind or 'unspecified'} (supported: {allowed_text})"
            )
            continue
        if not isinstance(value, str) or not value.strip():
            errors.append(f"package.connection option '{raw_key}' must be a non-empty string")
        elif (
            key == "cert_revocation_check_mode"
            and value.strip().lower() not in SNOWFLAKE_CERT_REVOCATION_CHECK_MODES
        ):
            # The connector would silently skip the check on an unknown mode.
            errors.append(
                f"package.connection option '{raw_key}' must be one of: "
                + ", ".join(SNOWFLAKE_CERT_REVOCATION_CHECK_MODES)
            )
        elif key == "hostaddr":
            errors.extend(_hostaddr_errors(raw_key, value, options))
    return tuple(errors)


def _hostaddr_errors(raw_key: Any, value: str, options: dict[str, Any]) -> list[str]:
    """A pinned address is one plain IP address of the server `host` names.

    libpq would also read a comma-separated list, or dial `hostaddr` alone and verify TLS
    against no name at all; neither is the address of one named server.
    """
    errors = []
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        address = None
    if address is None or getattr(address, "scope_id", None):
        errors.append(
            f"package.connection option '{raw_key}' must be one IPv4 or IPv6 address, "
            "without brackets or a zone"
        )
    keys = {normalize_connection_option_name(str(key)) for key in options}
    if not keys & {"host", "host_env"}:
        errors.append(
            f"package.connection option '{raw_key}' needs host or host_env: "
            "the server name that TLS verifies"
        )
    return errors


def snowflake_adbc_connect_errors(options: dict[str, Any]) -> tuple[str, ...]:
    """Check authored credential sources without reading environment variables or files."""
    keys = {normalize_connection_option_name(str(key)) for key in options}
    errors = [
        f"snowflake_adbc requires {key} or {key}_env"
        for key in ("account", "user")
        if not keys & {key, f"{key}_env"}
    ]
    has_password = bool(keys & {"password_env", "password_file"})
    has_key = bool(keys & {"private_key_env", "private_key_file"})
    if has_password == has_key:
        errors.append("snowflake_adbc requires exactly one password or PKCS #8 key source")
    for key in ("private_key_passphrase_env", "private_key_passphrase_file"):
        if key in keys and not has_key:
            errors.append(f"snowflake_adbc {key} requires a key source")
    return tuple(errors)


def snowflake_native_direct_connect_errors(options: dict[str, Any]) -> tuple[str, ...]:
    normalized = {
        normalize_connection_option_name(str(key)): value
        for key, value in dict(options or {}).items()
    }
    missing = []
    for key in ("account_env", "user_env"):
        value = normalized.get(key)
        if not isinstance(value, str) or not value.strip():
            missing.append(key)
    has_auth_option = any(
        isinstance(normalized.get(key), str) and str(normalized.get(key)).strip()
        for key in SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS
    )
    authenticator = str(normalized.get("authenticator", "") or "").strip().lower()
    if authenticator == "externalbrowser":
        has_auth_option = True
    if not has_auth_option:
        missing.append(
            "one of password_env, token_env, token_file, private_key_file, private_key_env, or authenticator=externalbrowser"
        )
    if missing:
        return (
            "snowflake_native direct connection without package.connection.name requires "
            + ", ".join(missing),
        )
    return ()


def dialect_for_warehouse(warehouse: str) -> SqlDialect:
    connector = warehouse_connector(warehouse)
    if connector is not None:
        return connector.dialect
    return SqlDialect(name=str(warehouse or "generic"))
