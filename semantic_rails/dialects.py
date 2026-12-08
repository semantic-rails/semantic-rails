"""SQL dialect adapters — DuckDB, Snowflake, and warehouse capabilities.

Defines :class:`SqlDialect` and concrete subclasses for the supported
warehouses, plus the :func:`dialect_for_warehouse` factory the renderer
and compiler call. Also owns the connection-option schema that validates
warehouse blocks (``supported_warehouses``, ``connection_option_errors``).
"""

from __future__ import annotations

import ipaddress as ipaddress
import re as re
from collections.abc import Iterable as Iterable
from dataclasses import dataclass as dataclass
from typing import Any as Any
from typing import ClassVar as ClassVar

from ._dialects.athena import AthenaDialect as AthenaDialect
from ._dialects.base import SqlDialect as SqlDialect
from ._dialects.bigquery import BigQueryDialect as BigQueryDialect
from ._dialects.clickhouse import _EXACT_SCALE as _EXACT_SCALE
from ._dialects.clickhouse import _MOST_DECIMAL_SCALE as _MOST_DECIMAL_SCALE
from ._dialects.clickhouse import CLICKHOUSE_OUT_OF_DAYS as CLICKHOUSE_OUT_OF_DAYS
from ._dialects.clickhouse import ClickHouseDialect as ClickHouseDialect
from ._dialects.databricks import DatabricksDialect as DatabricksDialect
from ._dialects.duckdb import DuckDbDialect as DuckDbDialect
from ._dialects.duckdb import DuckLakeDialect as DuckLakeDialect
from ._dialects.duckdb import MotherDuckDialect as MotherDuckDialect
from ._dialects.expressions import _ISO_TEMPORAL as _ISO_TEMPORAL
from ._dialects.expressions import CALL_CAST_FORMS as CALL_CAST_FORMS
from ._dialects.expressions import CONVERSION_WINDOW_UNITS as CONVERSION_WINDOW_UNITS
from ._dialects.expressions import PORTABLE_CALL_NAMES as PORTABLE_CALL_NAMES
from ._dialects.expressions import _null_where_null as _null_where_null
from ._dialects.expressions import _round_half_away as _round_half_away
from ._dialects.expressions import _value_and_key_known as _value_and_key_known
from ._dialects.expressions import (
    backslash_escaped_string_literal as backslash_escaped_string_literal,
)
from ._dialects.expressions import (
    backslash_quoted_string_literal as backslash_quoted_string_literal,
)
from ._dialects.expressions import call_cast_type as call_cast_type
from ._dialects.expressions import call_date_diff_unit as call_date_diff_unit
from ._dialects.expressions import hash_joinable_null_safe_eq as hash_joinable_null_safe_eq
from ._dialects.expressions import validate_call_name as validate_call_name
from ._dialects.mixins import _ConvertTimezone as _ConvertTimezone
from ._dialects.mixins import _NestedTimezone as _NestedTimezone
from ._dialects.mixins import _OrderedSetPercentile as _OrderedSetPercentile
from ._dialects.postgres import _PG_NUMBER_TYPES as _PG_NUMBER_TYPES
from ._dialects.postgres import _PG_TEXT_TYPES as _PG_TEXT_TYPES
from ._dialects.postgres import PostgresDialect as PostgresDialect
from ._dialects.postgres import _pg_type_name as _pg_type_name
from ._dialects.registry import _WAREHOUSE_CONNECTORS as _WAREHOUSE_CONNECTORS
from ._dialects.registry import ATHENA_CONNECTION_OPTIONS as ATHENA_CONNECTION_OPTIONS
from ._dialects.registry import BIGQUERY_CONNECTION_OPTIONS as BIGQUERY_CONNECTION_OPTIONS
from ._dialects.registry import CLICKHOUSE_CONNECTION_OPTIONS as CLICKHOUSE_CONNECTION_OPTIONS
from ._dialects.registry import DATABRICKS_CONNECTION_OPTIONS as DATABRICKS_CONNECTION_OPTIONS
from ._dialects.registry import DUCKLAKE_CONNECTION_OPTIONS as DUCKLAKE_CONNECTION_OPTIONS
from ._dialects.registry import MOTHERDUCK_CONNECTION_OPTIONS as MOTHERDUCK_CONNECTION_OPTIONS
from ._dialects.registry import POSTGRES_CONNECTION_OPTIONS as POSTGRES_CONNECTION_OPTIONS
from ._dialects.registry import (
    SNOWFLAKE_ADBC_CONNECTION_OPTIONS as SNOWFLAKE_ADBC_CONNECTION_OPTIONS,
)
from ._dialects.registry import (
    SNOWFLAKE_CERT_REVOCATION_CHECK_MODES as SNOWFLAKE_CERT_REVOCATION_CHECK_MODES,
)
from ._dialects.registry import SNOWFLAKE_CLI_CONNECTION_OPTIONS as SNOWFLAKE_CLI_CONNECTION_OPTIONS
from ._dialects.registry import (
    SNOWFLAKE_NATIVE_CONNECTION_OPTIONS as SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
)
from ._dialects.registry import (
    SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS as SNOWFLAKE_NATIVE_DIRECT_AUTH_OPTIONS,
)
from ._dialects.registry import WarehouseConnectorSpec as WarehouseConnectorSpec
from ._dialects.registry import __annotations__ as __annotations__
from ._dialects.registry import _hostaddr_errors as _hostaddr_errors
from ._dialects.registry import connection_option_errors as connection_option_errors
from ._dialects.registry import dialect_for_warehouse as dialect_for_warehouse
from ._dialects.registry import normalize_connection_option_name as normalize_connection_option_name
from ._dialects.registry import snowflake_adbc_connect_errors as snowflake_adbc_connect_errors
from ._dialects.registry import (
    snowflake_native_direct_connect_errors as snowflake_native_direct_connect_errors,
)
from ._dialects.registry import supported_warehouses as supported_warehouses
from ._dialects.registry import warehouse_connector as warehouse_connector
from ._dialects.snowflake import SnowflakeDialect as SnowflakeDialect
from .errors import SemanticLayerError as SemanticLayerError
from .sql_ast import SqlAggregateFilter as SqlAggregateFilter
from .sql_ast import SqlBinary as SqlBinary
from .sql_ast import SqlCall as SqlCall
from .sql_ast import SqlCase as SqlCase
from .sql_ast import SqlCaseWhen as SqlCaseWhen
from .sql_ast import SqlCast as SqlCast
from .sql_ast import SqlCollate as SqlCollate
from .sql_ast import SqlDatePart as SqlDatePart
from .sql_ast import SqlIn as SqlIn
from .sql_ast import SqlInterval as SqlInterval
from .sql_ast import SqlIsNull as SqlIsNull
from .sql_ast import SqlLiteral as SqlLiteral
from .sql_ast import SqlOrderTerm as SqlOrderTerm
from .sql_ast import SqlWithinGroup as SqlWithinGroup
from .sql_preparation import PreparedQuery as PreparedQuery
from .sql_preparation import bigquery_compat_sql as bigquery_compat_sql
from .sql_preparation import float_nullif_divisions as float_nullif_divisions
from .sql_preparation import postgres_compat_sql as postgres_compat_sql
from .sql_preparation import rewrite_double_quoted_identifiers as rewrite_double_quoted_identifiers

# Keep the original module path for introspection and serialized dialect objects.
for _export in tuple(globals().values()):
    if getattr(_export, "__module__", "").startswith("semantic_rails._dialects."):
        _export.__module__ = __name__
del _export
