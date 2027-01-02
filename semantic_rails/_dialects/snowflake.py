"""SQL dialect for Snowflake."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlDatePart,
    SqlIn,
    SqlLiteral,
)
from ..sql_preparation import PreparedQuery, float_nullif_divisions
from .base import SqlDialect
from .expressions import (
    CONVERSION_WINDOW_UNITS,
    PORTABLE_CALL_NAMES,
    _null_where_null,
    backslash_escaped_string_literal,
)
from .mixins import _ConvertTimezone, _OrderedSetPercentile

# The session parameter that gives DATE_TRUNC('week') a Monday, the week the SQL is written from: a
# Sunday week is made from it. An account or a user may start the week on another day
# (docs.snowflake.com/en/sql-reference/parameters).
SNOWFLAKE_WEEK_START = {"WEEK_START": 1}


@dataclass(frozen=True)
class SnowflakeDialect(_OrderedSetPercentile, _ConvertTimezone, SqlDialect):
    name: str = "snowflake"
    folds_unquoted_to_upper = True
    offset_only_limit = "NULL"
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

    def timestamp_cast(self, expr: Any) -> Any:
        already = isinstance(expr, SqlCast) and expr.type_name == self.timestamp_type_name()
        return expr if already else super().timestamp_cast(expr)

    # CONVERT_TIMEZONE(zone, x) shows a TIMESTAMP_TZ or a TIMESTAMP_LTZ in the zone by its own
    # offset or the session's, where a cast to TIMESTAMP_NTZ first would drop it, and the cast after
    # it keeps the zone's wall time (docs.snowflake.com/en/sql-reference/functions/
    # convert_timezone, .../to_timestamp). TYPEOF of the value as a VARIANT names a date DATE
    # (.../is_date-value).
    def wall_time(self, clock: Any, zone: str) -> Any:
        kind = SqlCall("TYPEOF", [SqlCall("TO_VARIANT", [clock])])
        aware = SqlIn(kind, [SqlLiteral("TIMESTAMP_LTZ"), SqlLiteral("TIMESTAMP_TZ")])
        shown = SqlCall("CONVERT_TIMEZONE", [SqlLiteral(zone), clock])
        return SqlCase(
            [
                SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("DATE")), self.timestamp_cast(clock)),
                SqlCaseWhen(aware, self.timestamp_cast(shown)),
            ],
            super().wall_time(clock, zone),
        )

    def utc_time(self, clock: Any) -> Any:
        kind = SqlCall("TYPEOF", [SqlCall("TO_VARIANT", [clock])])
        a_day = SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("DATE")), SqlLiteral(None))
        return SqlCase([a_day], self.replay_peer(clock))

    def replay_peer(self, value: Any, zone: str = "UTC") -> Any:
        """An instant as its wall time in ``zone``, and a plain timestamp or a date as stored."""
        kind = SqlCall("TYPEOF", [SqlCall("TO_VARIANT", [value])])
        aware = SqlIn(kind, [SqlLiteral("TIMESTAMP_LTZ"), SqlLiteral("TIMESTAMP_TZ")])
        shown = SqlCall("CONVERT_TIMEZONE", [SqlLiteral(zone), value])
        return SqlCase(
            [SqlCaseWhen(aware, SqlCast(shown, "TIMESTAMP_NTZ"))], SqlCast(value, "TIMESTAMP_NTZ")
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

    def moves_as_wall_time(self, start: Any) -> Any:
        # a date and days give a date, a date and hours a TIMESTAMP_NTZ
        # (docs.snowflake.com/en/sql-reference/functions/dateadd)
        kind = SqlCall("TYPEOF", [SqlCall("TO_VARIANT", [start])])
        return SqlBinary(kind, "=", SqlLiteral("DATE"))

    def shown_in(self, value: Any, zone: str) -> Any:
        return self.replay_peer(value, zone)

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        return SqlCall("EQUAL_NULL", [left, right])
