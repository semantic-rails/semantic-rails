"""SQL dialect for BigQuery."""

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
    SqlInterval,
    SqlLiteral,
    SqlNamedArg,
    SqlOrderTerm,
)
from ..sql_preparation import PreparedQuery, bigquery_compat_sql
from .base import SqlDialect
from .expressions import (
    CONVERSION_WINDOW_UNITS,
    PORTABLE_CALL_NAMES,
    _null_where_null,
    backslash_quoted_string_literal,
    hash_joinable_null_safe_eq,
)

# docs.cloud.google.com/bigquery/docs/reference/standard-sql/lexical#reserved_keywords
_RESERVED = """
ALL AND ANY ARRAY AS ASC ASSERT_ROWS_MODIFIED AT BETWEEN BY CASE CAST COLLATE CONTAINS CREATE CROSS
CUBE CURRENT DEFAULT DEFINE DESC DISTINCT ELSE END ENUM ESCAPE EXCEPT EXCLUDE EXISTS EXTRACT FALSE
FETCH FOLLOWING FOR FROM FULL GRAPH_TABLE GROUP GROUPING GROUPS HASH HAVING IF IGNORE IN INNER
INTERSECT INTERVAL INTO IS JOIN LATERAL LEFT LIKE LIMIT LOOKUP MERGE NATURAL NEW NO NOT NULL NULLS OF
ON OR ORDER OUTER OVER PARTITION PRECEDING PROTO QUALIFY RANGE RECURSIVE RESPECT RIGHT ROLLUP ROWS
SELECT SET SOME STRUCT TABLESAMPLE THEN TO TREAT TRUE UNBOUNDED UNION UNNEST USING WHEN WHERE WINDOW
WITH WITHIN
"""


@dataclass(frozen=True)
class BigQueryDialect(SqlDialect):
    """Google BigQuery (Standard SQL).

    Known quirks the implementation must cover: ``DATE_TRUNC(ts, unit)``
    and ``TIMESTAMP_DIFF(end, start, unit)`` reverse the portable
    argument order; ``PERCENTILE_CONT`` is window-only so percentile
    aggregates lower to ``APPROX_QUANTILES``.

    The fixture/loader convention stores naive timestamps as
    ``DATETIME``, so every temporal function uses the ``DATETIME_*``
    family (which, unlike ``TIMESTAMP_*``, supports MONTH/QUARTER/YEAR
    arithmetic).
    """

    like_escape_clause = False
    reads_coverage = True
    boolean_bounds = ("LOGICAL_AND", "LOGICAL_OR")
    quoted_identifiers_case_sensitive = False
    reserved_words = frozenset(_RESERVED.split())
    call_names = PORTABLE_CALL_NAMES | {"LEFT", "RIGHT", "JSON_EXTRACT", "SPLIT"}
    # A column's own collation is set aside: COLLATE(x, '') is x with none, both sides alike.
    case_fold = "LOWER(COLLATE({}, ''))"
    text_cast = "CAST({} AS STRING)"
    date_diff_units = tuple(unit for unit in CONVERSION_WINDOW_UNITS if unit != "week")
    decimal_cast = False

    name: str = "bigquery"
    offset_only_limit = "9223372036854775807"  # INT64_MAX covers every row index

    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        # BigQuery has no CONVERT_TIMEZONE. DATETIME(timestamp, tz) renders an instant as
        # naive wall time in the target zone, matching the DATETIME_* family the rest of this
        # dialect uses. Stored in UTC, the value becomes its instant through CAST AS TIMESTAMP,
        # which reads a DATETIME or a DATE in UTC and keeps a TIMESTAMP as it is, so the one
        # form serves a DATETIME, DATE or TIMESTAMP column (an instant column declares UTC).
        # Stored as wall time in another zone, the value is a DATETIME or a DATE, and
        # TIMESTAMP(value, tz) reads it in that zone; TIMESTAMP(...) takes no TIMESTAMP.
        if source_tz == "UTC":
            instant: Any = SqlCast(ts_expr, "TIMESTAMP")
        else:
            instant = SqlCall("TIMESTAMP", [ts_expr, SqlLiteral(source_tz)])
        return SqlCall("DATETIME", [instant, SqlLiteral(target_tz)])

    def wall_time(self, clock: Any, zone: str) -> Any:
        # The base form reads a DATETIME in UTC and keeps a TIMESTAMP's instant, so only a DATE, a
        # day and no instant, takes its own way (docs.cloud.google.com/bigquery/docs/reference/
        # standard-sql/conversion_rules, .../utility-functions for TYPEOF).
        is_date = SqlBinary(SqlCall("TYPEOF", [clock]), "=", SqlLiteral("DATE"))
        own_day = SqlCaseWhen(is_date, SqlCast(clock, self.timestamp_type_name()))
        return SqlCase([own_day], self.convert_timezone("UTC", zone, clock))

    def shown_in(self, value: Any, zone: str) -> Any:
        instant = SqlBinary(SqlCall("TYPEOF", [value]), "=", SqlLiteral("TIMESTAMP"))
        shown = SqlCall("DATETIME", [SqlCast(value, "TIMESTAMP"), SqlLiteral(zone)])
        return SqlCase([SqlCaseWhen(instant, shown)], SqlCast(value, "DATETIME"))

    def quote_table_part(self, part: str) -> str:
        # In backticks here, since `prepare_query` takes a double-quoted name for a field's and
        # writes a character that no field may have as another: a project's id may hold a dash.
        return "`" + part.replace("\\", "\\\\").replace("`", "\\`") + "`"

    def prepare_query(self, sql: str) -> PreparedQuery:
        sql, alias_map = bigquery_compat_sql(sql)
        return PreparedQuery(sql, tuple(alias_map.items()))

    def call_date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        # Force calendar boundaries, including TIMESTAMP endpoints: in UTC here, unless
        # ``shown_in`` gave the wall times of another zone. Unwrapped TIMESTAMPs select BigQuery's
        # elapsed-duration overload.
        return self.date_diff(unit, SqlCast(start_expr, "DATETIME"), SqlCast(end_expr, "DATETIME"))

    def cast_type_name(self, logical_type: str) -> str:
        # DECIMAL never reaches here: decimal_cast is False.
        base = logical_type.split("(")[0]
        return {"DOUBLE": "FLOAT64", "INTEGER": "INT64", "BIGINT": "INT64", "VARCHAR": "STRING"}[
            base
        ]

    def quote_string_literal(self, value: str) -> str:
        return backslash_quoted_string_literal(value)

    def percentile_cont(self, expr: Any, percentile: float) -> Any:
        """EXACT linear-interpolation percentile (DuckDB QUANTILE_CONT
        parity) as an aggregate expression.

        ``PERCENTILE_CONT`` is window-only in BigQuery and
        ``APPROX_QUANTILES`` is approximate (it returns existing
        elements, no interpolation — verified live: p80 over small
        groups deviates from the DuckDB reference). Rebuild the exact
        definition from aggregates instead. With ``v`` the values
        sorted ascending, ``n = COUNT(v)`` and ``h = p * (n - 1)``::

            v[FLOOR(h)] + (h - FLOOR(h)) * (v[CEIL(h)] - v[FLOOR(h)])

        via ``(ARRAY_AGG(expr IGNORE NULLS ORDER BY expr ASC))[SAFE_OFFSET(...)]``
        array references. When ``h`` is integral FLOOR = CEIL and the fraction
        term is 0, so the result is the element itself. NULLs are left out, as
        DuckDB's QUANTILE_CONT leaves them out (an array holding NULL is an error
        on BigQuery), and a group with no value reads NULL: its position is
        negative, which SAFE_OFFSET reads as NULL.
        """
        from ..sql_ast import SqlCallWithOrder, SqlIndexAccess

        def sorted_values() -> Any:
            return SqlCallWithOrder(
                call=SqlCall("ARRAY_AGG", [expr]),
                order_by=[SqlOrderTerm(expr=expr, direction="ASC")],
                ignore_nulls=True,
            )

        def position() -> Any:
            # h = p * (COUNT(expr) - 1); COUNT(expr) is ARRAY_AGG's element
            # count (both leave NULLs out).
            return SqlBinary(
                SqlLiteral(float(percentile)),
                "*",
                SqlBinary(SqlCall("COUNT", [expr]), "-", SqlLiteral(1)),
            )

        def element_at(index_call: str) -> Any:
            return SqlIndexAccess(
                expr=sorted_values(),
                index=SqlCast(SqlCall(index_call, [position()]), "BIGINT"),
                wrapper="SAFE_OFFSET",
            )

        lower = element_at("FLOOR")
        upper = element_at("CEIL")
        fraction = SqlBinary(position(), "-", SqlCall("FLOOR", [position()]))
        return SqlBinary(lower, "+", SqlBinary(fraction, "*", SqlBinary(upper, "-", lower)))

    def median(self, expr: Any) -> Any:
        return self.percentile_cont(expr, 0.5)

    def number_or_blank(self, value: Any) -> Any:
        # SAFE_CAST guards a value, not a type: a DATE cast to FLOAT64 is refused as the statement
        # compiles (docs.cloud.google.com/bigquery/docs/reference/standard-sql/
        # conversion_functions). TO_JSON takes every type, and LAX_FLOAT64 gives the float of a
        # JSON number, or of a JSON string that holds one, and NULL for any other value
        # (.../json_functions). A decimal or a whole number that a float does not hold exactly is
        # an error in TO_JSON unless it is written as a string. The text CAST gives a FLOAT64 is
        # documented as approximate, so the number is not read from it.
        exact = SqlNamedArg("stringify_wide_numbers", SqlLiteral(True))
        return SqlCall("LAX_FLOAT64", [SqlCall("TO_JSON", [value, exact])])

    def _array_agg_edge(self, expr: Any, order_expr: Any, direction: str) -> Any:
        # No MIN_BY/MAX_BY: ARRAY_AGG(expr IGNORE NULLS ORDER BY o … LIMIT 1)
        # [SAFE_OFFSET(0)], the first non-NULL value (an array holding NULL is an
        # error on BigQuery), or NULL for a group with none. A row with no key reads NULL
        # too: BigQuery sorts NULL first ascending, and IGNORE NULLS applies before ORDER BY
        # and LIMIT (aggregate function calls, GoogleSQL reference).
        from ..sql_ast import SqlCallWithOrder, SqlIndexAccess

        return SqlIndexAccess(
            expr=SqlCallWithOrder(
                call=SqlCall("ARRAY_AGG", [_null_where_null(order_expr, expr)]),
                order_by=[SqlOrderTerm(expr=order_expr, direction=direction)],
                limit=1,
                ignore_nulls=True,
            ),
            index=SqlLiteral(0),
            wrapper="SAFE_OFFSET",
        )

    def first_value(self, expr: Any, order_expr: Any) -> Any:
        return self._array_agg_edge(expr, order_expr, "ASC")

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        return self._array_agg_edge(expr, order_expr, "DESC")

    def timestamp_type_name(self) -> str:
        # Naive (zone-less) timestamps are DATETIME in BigQuery; the
        # fixture loader stores timestamp columns as DATETIME.
        return "DATETIME"

    def timestamp_cast(self, expr: Any) -> Any:
        # DATETIME_TRUNC keeps a TIMESTAMP a TIMESTAMP and DATETIME_ADD takes none, so every
        # moment is read as the one type (.../datetime_functions).
        already = isinstance(expr, SqlCast) and expr.type_name == self.timestamp_type_name()
        return expr if already else super().timestamp_cast(expr)

    def date_trunc(self, grain: str, ts_expr: Any) -> Any:
        # BigQuery reverses the portable order: DATETIME_TRUNC(ts, unit)
        # with the unit as a keyword. 'week' maps to ISOWEEK (Monday
        # start) for parity with DuckDB's ISO-8601 date_trunc('week').
        part = "isoweek" if str(grain).strip().lower() == "week" else str(grain)
        return SqlCall("DATETIME_TRUNC", [self.timestamp_cast(ts_expr), SqlDatePart(part)])

    def date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        # BigQuery reverses the portable order: DATETIME_DIFF(end,
        # start, unit) — END FIRST. Week boundaries differ from DuckDB,
        # so authored week calls are refused by the scalar-call guard.
        return SqlCall(
            "DATETIME_DIFF",
            [
                self.timestamp_cast(end_expr),
                self.timestamp_cast(start_expr),
                SqlDatePart(unit),
            ],
        )

    def date_add(self, unit: str, value_expr: Any, date_expr: Any) -> Any:
        # DATETIME_ADD(dt, INTERVAL (n) UNIT); BigQuery accepts the
        # parenthesized interval value the SqlInterval node renders.
        moment = self.timestamp_cast(date_expr)
        return SqlCall("DATETIME_ADD", [moment, SqlInterval(value_expr, unit)])

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        """Null-safe equality that stays FULL JOIN-compatible on BigQuery.

        ``IS NOT DISTINCT FROM`` is valid GoogleSQL but BigQuery rejects
        FULL OUTER JOINs whose condition has no conjunct that is a plain
        equality of fields from both sides ("FULL OUTER JOIN cannot be
        used without a condition that is an equality of fields…") — see
        :func:`hash_joinable_null_safe_eq` for the shared workaround
        (GoogleSQL's text type is ``STRING``).
        """
        return hash_joinable_null_safe_eq(left, right, text_cast_type="STRING")

    def capabilities(self) -> dict[str, Any]:
        payload = super().capabilities()
        payload.update(
            {
                "conditional_aggregate_native": True,
                "null_safe_equality_function": "IS NOT DISTINCT FROM",
                "percentile_cont_exact": True,
                "percentile_cont_method": (
                    "exact linear interpolation over (ARRAY_AGG(expr IGNORE NULLS ORDER BY "
                    "expr))[SAFE_OFFSET(FLOOR/CEIL(p * (COUNT(expr) - 1)))] — PERCENTILE_CONT "
                    "is window-only in BigQuery, so the exact DuckDB QUANTILE_CONT definition "
                    "is rebuilt from aggregates; NULLs are left out."
                ),
                "median_exact": True,
                "first_last_value_method": (
                    "(ARRAY_AGG(CASE WHEN order IS NULL THEN NULL ELSE expr END IGNORE NULLS "
                    "ORDER BY order LIMIT 1))[SAFE_OFFSET(0)] — the first value whose value and "
                    "order are both known, NULL when there is none."
                ),
            }
        )
        return payload
