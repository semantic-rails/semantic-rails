"""SQL dialect for Snowflake."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..sql_ast import SqlCall, SqlCase, SqlCaseWhen, SqlCast, SqlDatePart, SqlIn, SqlLiteral
from ..sql_preparation import PreparedQuery, float_nullif_divisions
from .base import SqlDialect
from .expressions import (
    CONVERSION_WINDOW_UNITS,
    PORTABLE_CALL_NAMES,
    _null_where_null,
    backslash_escaped_string_literal,
)
from .mixins import _ConvertTimezone, _OrderedSetPercentile


@dataclass(frozen=True)
class SnowflakeDialect(_OrderedSetPercentile, _ConvertTimezone, SqlDialect):
    name: str = "snowflake"
    offset_only_limit = "NULL"
    reads_coverage = True
    boolean_bounds = ("BOOLAND_AGG", "BOOLOR_AGG")
    call_names = PORTABLE_CALL_NAMES | {"DATE_PART", "DATE_TRUNC", "LEFT", "RIGHT", "SPLIT"}
    # A column's own collation is set aside: COLLATE(x, '') is x with none, both sides alike.
    case_fold = "LOWER(COLLATE({}, ''))"
    date_diff_units = tuple(unit for unit in CONVERSION_WINDOW_UNITS if unit != "week")

    def prepare_query(self, sql: str) -> PreparedQuery:
        return PreparedQuery(float_nullif_divisions(sql))

    def quote_string_literal(self, value: str) -> str:
        return backslash_escaped_string_literal(value)

    # MIN_BY/MAX_BY ignore a NULL key but return the value at the edge even when it is NULL
    # (docs.snowflake.com/en/sql-reference/functions/min_by), and Snowflake has no aggregate
    # FILTER: a NULL value's key is NULL too, so its row is skipped as well.
    def first_value(self, expr: Any, order_expr: Any) -> Any:
        return SqlCall("MIN_BY", [expr, _null_where_null(expr, order_expr)])

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        return SqlCall("MAX_BY", [expr, _null_where_null(expr, order_expr)])

    def timestamp_type_name(self) -> str:
        return "TIMESTAMP_NTZ"

    def replay_peer(self, value: Any) -> Any:
        kind = SqlCall("TYPEOF", [SqlCall("TO_VARIANT", [value])])
        aware = SqlIn(kind, [SqlLiteral("TIMESTAMP_LTZ"), SqlLiteral("TIMESTAMP_TZ")])
        utc = SqlCall("CONVERT_TIMEZONE", [SqlLiteral("UTC"), value])
        return SqlCase(
            [SqlCaseWhen(aware, SqlCast(utc, "TIMESTAMP_NTZ"))], SqlCast(value, "TIMESTAMP_NTZ")
        )

    def number_or_blank(self, value: Any) -> Any:
        # TRY_CAST takes only a string here
        # (docs.snowflake.com/en/sql-reference/functions/try_cast). AS_DOUBLE gives a VARIANT's
        # integer, decimal or float as a FLOAT and is NULL for any other type
        # (docs.snowflake.com/en/sql-reference/functions/as), so a float keeps the digits its text
        # drops. A value it leaves blank is read through its text: a DECFLOAT or a number's text
        # has its value, and a date, a time, a boolean or any other text is blank.
        number = SqlCall("AS_DOUBLE", [SqlCall("TO_VARIANT", [value])])
        text = SqlCast(SqlCast(value, "VARCHAR"), "DOUBLE", try_cast=True)
        return SqlCall("COALESCE", [number, text])

    def date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        return SqlCall(
            "DATEDIFF",
            [SqlLiteral(unit), self.timestamp_cast(start_expr), self.timestamp_cast(end_expr)],
        )

    def date_add(self, unit: str, value_expr: Any, date_expr: Any) -> Any:
        return SqlCall("DATEADD", [SqlDatePart(unit), value_expr, date_expr])

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        return SqlCall("EQUAL_NULL", [left, right])

    def capabilities(self) -> dict[str, Any]:
        payload = super().capabilities()
        payload.update(
            {
                "qualify": True,
                "null_safe_equality_function": "EQUAL_NULL",
                "conditional_aggregate_native": True,
            }
        )
        return payload
