"""The SQL dialects and the connection options of the nine warehouses, from `_dialects/`.

:func:`dialect_for_warehouse` gives the dialect that the renderer and the compiler write for, and
:func:`warehouse_connector` a warehouse's connection kinds and options.
"""

from __future__ import annotations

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
)
from semantic_rails._dialects.expressions import (
    backslash_escaped_string_literal,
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
    SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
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
    "BIGQUERY_CONNECTION_OPTIONS",
    "BigQueryDialect",
    "CLICKHOUSE_CONNECTION_OPTIONS",
    "CLICKHOUSE_OUT_OF_DAYS",
    "ClickHouseDialect",
    "DATABRICKS_CONNECTION_OPTIONS",
    "DUCKLAKE_CONNECTION_OPTIONS",
    "DatabricksDialect",
    "DuckDbDialect",
    "MOTHERDUCK_CONNECTION_OPTIONS",
    "POSTGRES_CONNECTION_OPTIONS",
    "PostgresDialect",
    "SNOWFLAKE_ADBC_CONNECTION_OPTIONS",
    "SNOWFLAKE_NATIVE_CONNECTION_OPTIONS",
    "SNOWFLAKE_WEEK_START",
    "SnowflakeDialect",
    "SqlDialect",
    "backslash_escaped_string_literal",
    "connection_option_errors",
    "dialect_for_warehouse",
    "normalize_connection_option_name",
    "snowflake_adbc_connect_errors",
    "snowflake_native_direct_connect_errors",
    "supported_warehouses",
    "warehouse_connector",
]
