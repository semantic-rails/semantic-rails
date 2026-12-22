"""SQL dialect for Athena."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..sql_ast import (
    SqlAggregateFilter,
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlLiteral,
    SqlOrderTerm,
)
from ..sql_preparation import PreparedQuery, float_nullif_divisions
from .base import SqlDialect
from .expressions import _ISO_TEMPORAL, PORTABLE_CALL_NAMES, _value_and_key_known

# docs.aws.amazon.com/athena/latest/ug/reserved-words.html, in SELECT statements
_RESERVED = """
ALTER AND AS BETWEEN BY CASE CAST CONSTRAINT CREATE CROSS CUBE CURRENT_CATALOG CURRENT_DATE
CURRENT_PATH CURRENT_SCHEMA CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DEALLOCATE DELETE DESCRIBE
DISTINCT DROP ELSE END ESCAPE EXCEPT EXECUTE EXISTS EXTRACT FALSE FIRST FOR FROM FULL GROUP GROUPING
HAVING IN INNER INSERT INTERSECT INTO IS JOIN JSON_ARRAY JSON_EXISTS JSON_OBJECT JSON_QUERY
JSON_TABLE JSON_VALUE LAST LEFT LIKE LISTAGG LOCALTIME LOCALTIMESTAMP NATURAL NORMALIZE NOT NULL OF
ON OR ORDER OUTER PREPARE RECURSIVE RIGHT ROLLUP SELECT SKIP TABLE THEN TRIM TRUE UESCAPE UNION
UNNEST USING VALUES WHEN WHERE WITH
"""


@dataclass(frozen=True)
class AthenaDialect(SqlDialect):
    """AWS Athena (Trino SQL): exact array-based percentiles,
    ``date_diff('unit', start, end)``, ``IS NOT DISTINCT FROM``.

    The portable defaults already match Trino for ``date_trunc``
    (``DATE_TRUNC('month', CAST(.. AS TIMESTAMP))``), null-safe equality
    (``IS NOT DISTINCT FROM``), and the conditional aggregate CASE form.
    Native ``date_diff`` counts complete elapsed units. The authored day
    unit compares dates to count midnight boundaries.
    Overrides cover ``DATE_ADD('unit', n, ts)``
    (Trino rejects the INTERVAL form), ``MIN_BY``/``MAX_BY``, and the
    percentile family — Trino has NO exact ``PERCENTILE_CONT``
    aggregate and ``APPROX_PERCENTILE`` is a t-digest sketch, so
    percentiles lower to an EXACT linear interpolation over a sorted
    ``ARRAY_AGG`` (see :meth:`percentile_cont`).
    """

    name: str = "athena"
    quoted_identifiers_case_sensitive = False
    reserved_words = frozenset(_RESERVED.split())
    reads_coverage = True
    offset_before_limit = True
    boolean_bounds = ("BOOL_AND", "BOOL_OR")
    call_names = PORTABLE_CALL_NAMES | {"DATE_TRUNC", "JSON_EXTRACT", "SPLIT"}
    date_diff_units = ("day",)

    def call_date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        def day(value: Any) -> Any:
            if isinstance(value, SqlLiteral) and isinstance(value.value, str):
                value = SqlLiteral(value.value, temporal=True)
            return SqlCast(value, "DATE")

        return SqlCall("DATE_DIFF", [SqlLiteral(unit), day(start_expr), day(end_expr)])

    def prepare_query(self, sql: str) -> PreparedQuery:
        return PreparedQuery(float_nullif_divisions(sql, cast_type="DOUBLE"))

    def temporal_literal(self, value: str) -> str:
        # Trino refuses a timestamp compared with text (TYPE_MISMATCH) where DuckDB coerces the
        # text; a typed literal compares the same way, and a DATE operand coerces to it. Its
        # TIMESTAMP literal separates the date and the time with a space, never ISO's ``T``.
        if not _ISO_TEMPORAL.fullmatch(value):
            return self.quote_string_literal(value)
        return f"TIMESTAMP {self.quote_string_literal(value.replace('T', ' '))}"

    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        return self._wall_time_of(
            SqlCall("with_timezone", [ts_expr, SqlLiteral(source_tz)]), target_tz
        )

    # An instant's wall time in a zone, a time with no zone. Open-source Trino casts an instant that
    # at_timezone shows in a zone to its wall time there. On Athena such a cast counted live rows by
    # their time in UTC, and its documentation does not say what it gives. So only an instant shown
    # in UTC is cast, which is the same time either way, and the zone's offset at that moment is
    # added (docs.aws.amazon.com/athena/latest/ug/athena-supported-time-zones.html). An instant is
    # never compared with a plain timestamp as it is: Trino reads that one in the session's zone.
    def _wall_time_of(self, instant: Any, zone: str) -> Any:
        in_utc = self.timestamp_cast(SqlCall("at_timezone", [instant, SqlLiteral("UTC")]))
        if zone == "UTC":
            return in_utc
        shown = SqlCall("at_timezone", [instant, SqlLiteral(zone)])
        hours = SqlBinary(SqlCall("timezone_hour", [shown]), "*", SqlLiteral(60))
        offset = SqlBinary(hours, "+", SqlCall("timezone_minute", [shown]))
        return self.date_add("minute", offset, in_utc)

    def wall_time(self, clock: Any, zone: str) -> Any:
        kind = SqlCall("LOWER", [SqlCall("TYPEOF", [clock])])
        aware = SqlBinary(kind, "LIKE", SqlLiteral("%with time zone"))
        instant = SqlCast(clock, "TIMESTAMP WITH TIME ZONE")
        return SqlCase(
            [
                SqlCaseWhen(SqlBinary(kind, "=", SqlLiteral("date")), self.timestamp_cast(clock)),
                SqlCaseWhen(aware, self._wall_time_of(instant, zone)),
            ],
            super().wall_time(clock, zone),
        )

    def shown_in(self, value: Any, zone: str) -> Any:
        kind = SqlCall("LOWER", [SqlCall("TYPEOF", [value])])
        aware = SqlBinary(kind, "LIKE", SqlLiteral("%with time zone"))
        instant = SqlCast(value, "TIMESTAMP WITH TIME ZONE")
        shown = self._wall_time_of(instant, zone)
        return SqlCase([SqlCaseWhen(aware, shown)], self.timestamp_cast(value))

    def percentile_cont(self, expr: Any, percentile: float) -> Any:
        # Trino has no exact percentile aggregate (APPROX_PERCENTILE is
        # a t-digest sketch that deviates from PERCENTILE_CONT's linear
        # interpolation). Compose the exact value from a sorted array:
        #
        #   n    = COUNT(x)                  -- non-NULL count
        #   arr  = ARRAY_AGG(x ORDER BY x)   -- ASC NULLS LAST (Trino
        #                                       default), so positions
        #                                       1..n are the sorted
        #                                       non-NULL values
        #   pos  = p * (n - 1)               -- 0-based rank
        #   lo   = arr[CAST(FLOOR(pos) AS BIGINT) + 1]   -- 1-based
        #   hi   = arr[CAST(CEIL(pos)  AS BIGINT) + 1]
        #   frac = pos - FLOOR(pos)
        #   PERCENTILE_CONT = lo + (hi - lo) * frac
        #
        # For p in [0, 1] both indexes stay within [1, n]. The CASE
        # guard returns NULL on an empty (or all-NULL) input set —
        # matching PERCENTILE_CONT — instead of indexing arr[0].
        # Emitting ARRAY_AGG twice is fine: Trino deduplicates
        # identical aggregate expressions within a select.
        from ..sql_ast import SqlCallWithOrder, SqlIndexAccess

        count = SqlCall("COUNT", [expr])
        position = SqlBinary(
            SqlLiteral(float(percentile)), "*", SqlBinary(count, "-", SqlLiteral(1))
        )
        floor_position = SqlCall("FLOOR", [position])

        def _sorted_element(zero_based_index: Any) -> Any:
            return SqlIndexAccess(
                expr=SqlCallWithOrder(
                    call=SqlCall("ARRAY_AGG", [expr]),
                    order_by=[SqlOrderTerm(expr=expr, direction="ASC")],
                ),
                index=SqlBinary(SqlCast(zero_based_index, "BIGINT"), "+", SqlLiteral(1)),
            )

        lower_value = _sorted_element(floor_position)
        upper_value = _sorted_element(SqlCall("CEIL", [position]))
        fraction = SqlBinary(position, "-", floor_position)
        interpolated = SqlBinary(
            lower_value,
            "+",
            SqlBinary(SqlBinary(upper_value, "-", lower_value), "*", fraction),
        )
        return SqlCase(
            whens=[
                SqlCaseWhen(
                    condition=SqlBinary(count, ">", SqlLiteral(0)),
                    result=interpolated,
                )
            ],
            else_expr=None,
        )

    def median(self, expr: Any) -> Any:
        return self.percentile_cont(expr, 0.5)

    def number_or_blank(self, value: Any) -> Any:
        # TRY_CAST guards a value, not a type: Trino has no cast from a DATE, a TIME or a TIMESTAMP
        # to DOUBLE, and refuses one as the statement compiles. Each of them is cast to VARCHAR,
        # as every number is (a DOUBLE with up to 20 decimals), and only a number's text is read.
        # A REAL gives the value its text shows, as Athena returns it.
        return SqlCast(SqlCast(value, "VARCHAR"), "DOUBLE", try_cast=True)

    # Trino's min_by/max_by don't ignore NULLs as other aggregates do (trino.io/docs/current/
    # functions/aggregate.html); FILTER, which every Trino aggregate takes, keeps the rows whose
    # value and key are both known.
    def first_value(self, expr: Any, order_expr: Any) -> Any:
        known = _value_and_key_known(expr, order_expr)
        return SqlAggregateFilter(SqlCall("MIN_BY", [expr, order_expr]), known)

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        known = _value_and_key_known(expr, order_expr)
        return SqlAggregateFilter(SqlCall("MAX_BY", [expr, order_expr]), known)

    def date_add(self, unit: str, value_expr: Any, date_expr: Any) -> Any:
        # Trino form: DATE_ADD('unit', value, ts) — unit as a string
        # literal first. The portable INTERVAL form is rejected by Trino.
        return SqlCall("DATE_ADD", [SqlLiteral(unit), value_expr, date_expr])

    def capabilities(self) -> dict[str, Any]:
        payload = super().capabilities()
        payload.update(
            {
                # Percentiles/medians are EXACT: linear interpolation
                # over a sorted ARRAY_AGG (Trino has no PERCENTILE_CONT
                # aggregate; APPROX_PERCENTILE is not used because its
                # t-digest sketch deviates from exact interpolation).
                "percentile_exact": True,
                "median_exact": True,
                "percentile_cont_method": (
                    "sorted ARRAY_AGG linear interpolation — "
                    "arr[floor(p*(n-1))+1] + (arr[ceil(p*(n-1))+1] - "
                    "arr[floor(p*(n-1))+1]) * frac; exact DuckDB "
                    "QUANTILE_CONT parity. Materializes the group's "
                    "values in memory; very large groups may prefer "
                    "APPROX_PERCENTILE."
                ),
            }
        )
        return payload
