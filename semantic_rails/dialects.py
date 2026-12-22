"""SQL dialect adapters — DuckDB, Snowflake, and warehouse capabilities.

Defines :class:`SqlDialect` and concrete subclasses for the supported
warehouses, plus the :func:`dialect_for_warehouse` factory the renderer
and compiler call. Also owns the connection-option schema that validates
warehouse blocks (``supported_warehouses``, ``connection_option_errors``).
"""

from __future__ import annotations

from semantic_rails._dialects.athena import (
    AthenaDialect,
)
from semantic_rails._dialects.base import (
    SqlDialect,
)
from semantic_rails._dialects.bigquery import (
    BigQueryDialect,
)
from semantic_rails._dialects.clickhouse import (
    CLICKHOUSE_OUT_OF_DAYS,
    ClickHouseDialect,
)
from semantic_rails._dialects.databricks import (
    DatabricksDialect,
)
from semantic_rails._dialects.duckdb import (
    DuckDbDialect,
    DuckLakeDialect,
    MotherDuckDialect,
)
from semantic_rails._dialects.expressions import (
    CALL_CAST_FORMS,
    CONVERSION_WINDOW_UNITS,
    PORTABLE_CALL_NAMES,
    backslash_escaped_string_literal,
    backslash_quoted_string_literal,
    call_cast_type,
    call_date_diff_unit,
    hash_joinable_null_safe_eq,
    validate_call_name,
)
from semantic_rails._dialects.postgres import (
    PostgresDialect,
)
from semantic_rails._dialects.registry import (
    ATHENA_CONNECTION_OPTIONS,
    BIGQUERY_CONNECTION_OPTIONS,
    CLICKHOUSE_CONNECTION_OPTIONS,
    DATABRICKS_CONNECTION_OPTIONS,
    DUCKLAKE_CONNECTION_OPTIONS,
    MOTHERDUCK_CONNECTION_OPTIONS,
    POSTGRES_CONNECTION_OPTIONS,
    SNOWFLAKE_ADBC_CONNECTION_OPTIONS,
    SNOWFLAKE_CERT_REVOCATION_CHECK_MODES,
    SNOWFLAKE_CLI_CONNECTION_OPTIONS,
    SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
    SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS,
    WarehouseConnectorSpec,
    connection_option_errors,
    dialect_for_warehouse,
    normalize_connection_option_name,
    snowflake_adbc_connect_errors,
    snowflake_native_direct_connect_errors,
    supported_warehouses,
    warehouse_connector,
)
from semantic_rails._dialects.snowflake import (
    SNOWFLAKE_WEEK_START,
    SnowflakeDialect,
)

__all__ = [
    "ATHENA_CONNECTION_OPTIONS",
    "AthenaDialect",
    "BIGQUERY_CONNECTION_OPTIONS",
    "BigQueryDialect",
    "CALL_CAST_FORMS",
    "CLICKHOUSE_CONNECTION_OPTIONS",
    "CLICKHOUSE_OUT_OF_DAYS",
    "CONVERSION_WINDOW_UNITS",
    "ClickHouseDialect",
    "DATABRICKS_CONNECTION_OPTIONS",
    "DUCKLAKE_CONNECTION_OPTIONS",
    "DatabricksDialect",
    "DuckDbDialect",
    "DuckLakeDialect",
    "MOTHERDUCK_CONNECTION_OPTIONS",
    "MotherDuckDialect",
    "PORTABLE_CALL_NAMES",
    "POSTGRES_CONNECTION_OPTIONS",
    "PostgresDialect",
    "SNOWFLAKE_ADBC_CONNECTION_OPTIONS",
    "SNOWFLAKE_CERT_REVOCATION_CHECK_MODES",
    "SNOWFLAKE_CLI_CONNECTION_OPTIONS",
    "SNOWFLAKE_NATIVE_CONNECTION_OPTIONS",
    "SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS",
    "SNOWFLAKE_WEEK_START",
    "SnowflakeDialect",
    "SqlDialect",
    "WarehouseConnectorSpec",
    "backslash_escaped_string_literal",
    "backslash_quoted_string_literal",
    "call_cast_type",
    "call_date_diff_unit",
    "connection_option_errors",
    "dialect_for_warehouse",
    "hash_joinable_null_safe_eq",
    "normalize_connection_option_name",
    "snowflake_adbc_connect_errors",
    "snowflake_native_direct_connect_errors",
    "supported_warehouses",
    "validate_call_name",
    "warehouse_connector",
]
