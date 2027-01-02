"""SQL dialect for Databricks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..sql_ast import (
    SqlAggregateFilter,
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlDatePart,
    SqlIn,
    SqlLiteral,
)
from ..sql_preparation import (
    PreparedQuery,
    float_nullif_divisions,
    rewrite_double_quoted_identifiers,
)
from .base import SqlDialect
from .expressions import PORTABLE_CALL_NAMES, _value_and_key_known, backslash_quoted_string_literal
from .mixins import _ConvertTimezone, _OrderedSetPercentile

# As a table's alias, and as a column in an expression (docs.databricks.com/aws/en/sql/
# language-manual/sql-ref-reserved-words).
_RESERVED = """
ANTI CROSS DEFAULT EXCEPT FALSE FULL INNER INTERSECT JOIN LATERAL LEFT MASK MINUS NATURAL NULL ON
RIGHT SEMI TRUE UNION USING
"""


@dataclass(frozen=True)
class DatabricksDialect(_OrderedSetPercentile, _ConvertTimezone, SqlDialect):
    """Databricks / Spark SQL. Null-safe equality is ``<=>``.

    Parity notes (vs the DuckDB reference):

    - ``DATE_TRUNC('grain', ts)`` is valid Spark SQL and ``'week'``
      truncates to Monday (ISO-8601) — the portable default is kept.
    - ``TIMESTAMPDIFF``/``TIMESTAMPADD`` take the unit as a keyword
      (``SqlDatePart``), not a string literal.
    - ``PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY x)`` is supported on
      Databricks SQL and uses linear interpolation — same semantics as
      DuckDB's ``QUANTILE_CONT``.
    - ``MEDIAN`` and ``CONVERT_TIMEZONE(src, tgt, ts)`` match the
      portable defaults, so they are not overridden.
    """

    name: str = "databricks"
    offset_only_limit = "ALL"  # its LIMIT is a 32-bit count
    quoted_identifiers_case_sensitive = False
    reserved_words = frozenset(_RESERVED.split())
    call_names = PORTABLE_CALL_NAMES | {"DATE_PART", "DATE_TRUNC", "LEFT", "RIGHT", "SPLIT"}
    # A column's own collation (UNICODE, UTF8_LCASE) is set aside: LIKE reads binary text.
    case_fold = "LOWER(({}) COLLATE UTF8_BINARY)"
    text_cast = "CAST({} AS STRING)"

    def prepare_query(self, sql: str) -> PreparedQuery:
        sql = rewrite_double_quoted_identifiers(sql, backslash=True)
        return PreparedQuery(float_nullif_divisions(sql, backslash=True))

    @staticmethod
    def _type_name(value: Any) -> Any:
        """The type's name in lower case with no precision, as TIMESTAMP_NTZ(9) has one."""
        name = SqlCall("LOWER", [SqlCall("TYPEOF", [value])])
        return SqlCall("SUBSTRING_INDEX", [name, SqlLiteral("("), SqlLiteral(1)])

    def _aware(self, value: Any) -> Any:
        """Whether a value is an instant: TIMESTAMP is one here, shown in the session's zone."""
        kind = self._type_name(value)
        return SqlIn(kind, [SqlLiteral("timestamp"), SqlLiteral("timestamp_ltz")])

    def replay_peer(self, value: Any) -> Any:
        """Read an instant in UTC, preserving a plain timestamp's written coordinates."""
        wall = SqlCast(value, "TIMESTAMP_NTZ")
        return SqlCase([SqlCaseWhen(self._aware(value), self._utc_instant(value))], wall)

    def _utc_instant(self, value: Any) -> Any:
        """An instant as its wall time in UTC, whatever the session's zone."""
        # Epoch microseconds identify both occurrences of a repeated hour without a date parser.
        micros = SqlCall("UNIX_MICROS", [SqlCast(value, "TIMESTAMP_LTZ")])
        seconds = SqlBinary(micros, "*", SqlCast(SqlLiteral("0.000001"), "DECIMAL(7,6)"))
        duration = SqlCall(
            "MAKE_DT_INTERVAL", [SqlLiteral(0), SqlLiteral(0), SqlLiteral(0), seconds]
        )
        return SqlBinary(SqlCast(SqlLiteral("1970-01-01"), "TIMESTAMP_NTZ"), "+", duration)

    # A cast of a TIMESTAMP to TIMESTAMP_NTZ, which CONVERT_TIMEZONE makes of its input, gives the
    # wall time of the session's zone, not of UTC (docs.databricks.com/aws/en/sql/language-manual/
    # functions/cast, .../convert_timezone).
    def wall_time(self, clock: Any, zone: str) -> Any:
        is_date = SqlBinary(self._type_name(clock), "=", SqlLiteral("date"))
        midnight = SqlCast(self.timestamp_cast(clock), "TIMESTAMP_NTZ")
        shown = self.convert_timezone("UTC", zone, self._utc_instant(clock))
        return SqlCase(
            [SqlCaseWhen(is_date, midnight), SqlCaseWhen(self._aware(clock), shown)],
            super().wall_time(clock, zone),
        )

    def utc_time(self, clock: Any) -> Any:
        is_date = SqlBinary(self._type_name(clock), "=", SqlLiteral("date"))
        return SqlCase([SqlCaseWhen(is_date, SqlLiteral(None))], self.replay_peer(clock))

    def wall_type_name(self) -> str:
        return "TIMESTAMP_NTZ"

    def moved_alike(self, moment: Any, in_utc: Any, shown: Any) -> Any:
        # Two TIMESTAMP_NTZ differ by an interval, which is added with no session's zone read
        # (docs.databricks.com/aws/en/sql/language-manual/functions/minussign, .../plussign).
        return SqlBinary(moment, "+", SqlBinary(shown, "-", in_utc))

    def shown_in(self, value: Any, zone: str) -> Any:
        shown = self.convert_timezone("UTC", zone, self._utc_instant(value))
        wall = SqlCase([SqlCaseWhen(self._aware(value), shown)], SqlCast(value, "TIMESTAMP_NTZ"))
        return SqlCast(wall, "TIMESTAMP_NTZ")  # the type call_date_diff counts with no session

    def number_or_blank(self, value: Any) -> Any:
        # TRY_CAST guards a value, not a type: a DATE or a TIMESTAMP_NTZ cast to DOUBLE is refused
        # as the statement compiles, and a TIMESTAMP gives its seconds since 1970
        # (docs.databricks.com/aws/en/sql/language-manual/functions/try_cast, .../cast). Every
        # type is cast to STRING, and the text of a date, a time or a boolean is no number. A
        # FLOAT's text is read back as a FLOAT first, so it widens to the DOUBLE the column holds.
        text = SqlCast(value, "STRING")
        single = SqlBinary(self._type_name(value), "=", SqlLiteral("float"))
        widened = SqlCast(SqlCast(text, "FLOAT", try_cast=True), "DOUBLE")
        return SqlCase([SqlCaseWhen(single, widened)], SqlCast(text, "DOUBLE", try_cast=True))

    def cast_type_name(self, logical_type: str) -> str:
        return "STRING" if logical_type == "VARCHAR" else super().cast_type_name(logical_type)

    def cast_call(self, value: Any, logical_type: str) -> Any:
        # A cast to a whole number cuts the fraction off here, and refuses a text that has one
        # (docs.databricks.com/aws/en/sql/language-manual/functions/cast), where DuckDB rounds: a
        # float's half to the even number, a decimal's or a text's away from zero. The type is
        # tested where the statement runs, so each branch must compile for every type: a float is
        # read by its text, which gives the same DOUBLE, since an interval has no cast to one. A
        # whole number keeps the plain cast, so a filter on it still reads as one on the column,
        # and an instant keeps its own second.
        if logical_type not in ("INTEGER", "BIGINT"):
            return super().cast_call(value, logical_type)
        kind = self._type_name(value)

        def one_of(*names: str) -> Any:
            return SqlIn(kind, [SqlLiteral(name) for name in names])

        even = SqlCall("BROUND", [SqlCast(SqlCast(value, "STRING"), "DOUBLE")])
        # DECIMAL(38,18) holds every whole number that a BIGINT does.
        away_from_zero = SqlCall("ROUND", [SqlCast(value, "DECIMAL(38,18)")])
        return SqlCase(
            [
                SqlCaseWhen(one_of("float", "double"), SqlCast(even, "BIGINT")),
                SqlCaseWhen(
                    one_of("tinyint", "smallint", "int", "bigint", "timestamp"),
                    SqlCast(value, "BIGINT"),
                ),
            ],
            SqlCast(away_from_zero, "BIGINT"),
        )

    def quote_string_literal(self, value: str) -> str:
        # Spark reads `${name}` in a statement as a variable, in quotes too (spark.sql.variable.
        # substitute), so a text is written with the two characters apart, and reads as it is.
        parts = [backslash_quoted_string_literal(p) for p in re.split(r"(?<=\$)(?=\{)", value)]
        return parts[0] if len(parts) == 1 else f"CONCAT({', '.join(parts)})"

    # MIN_BY/MAX_BY return the value at the edge even when it is NULL; FILTER keeps the rows
    # whose value and key are both known (docs.databricks.com/en/sql/language-manual/
    # functions/min_by.html: min_by(expr, ordExpr) [FILTER (WHERE cond)]).
    def first_value(self, expr: Any, order_expr: Any) -> Any:
        known = _value_and_key_known(expr, order_expr)
        return SqlAggregateFilter(SqlCall("MIN_BY", [expr, order_expr]), known)

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        known = _value_and_key_known(expr, order_expr)
        return SqlAggregateFilter(SqlCall("MAX_BY", [expr, order_expr]), known)

    def call_date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        if not all(
            isinstance(v, SqlCast) and v.type_name == "TIMESTAMP_NTZ"
            for v in (start_expr, end_expr)
        ):
            return self.date_diff(unit, start_expr, end_expr)

        def boundary(value: Any) -> Any:
            # DATE_TRUNC converts an NTZ value to session time, which may skip its hour.
            day = SqlCast(value, "DATE")
            if unit in {"month", "quarter", "year"}:
                year = SqlCall("YEAR", [day])
                if unit == "year":
                    return year
                return SqlBinary(
                    SqlBinary(year, "*", SqlLiteral(4 if unit == "quarter" else 12)),
                    "+",
                    SqlCall(unit.upper(), [day]),
                )
            days = SqlCast(SqlCall("UNIX_DATE", [day]), "BIGINT")
            if unit in {"week", "day"}:
                return days
            hours = SqlBinary(SqlBinary(days, "*", SqlLiteral(24)), "+", SqlCall("HOUR", [value]))
            if unit == "hour":
                return hours
            return SqlBinary(SqlBinary(hours, "*", SqlLiteral(60)), "+", SqlCall("MINUTE", [value]))

        delta = SqlBinary(boundary(end_expr), "-", boundary(start_expr))
        return SqlCast(SqlBinary(delta, "/", SqlLiteral(7)), "BIGINT") if unit == "week" else delta

    def date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        """Boundary-crossing date difference matching DuckDB ``DATE_DIFF``.

        Spark's ``TIMESTAMPDIFF`` counts COMPLETE elapsed units
        (``23:00 → 01:00 next day`` is 0 days), while the portable
        contract (DuckDB, Snowflake ``DATEDIFF``, the Postgres
        relowering) counts unit-boundary CROSSINGS (that pair is 1
        day). Truncating BOTH operands to the unit before
        ``TIMESTAMPDIFF`` makes complete-unit counting equal to
        boundary counting, because the endpoints are boundary-aligned.

        ``week`` is the documented DuckDB exception (see the Postgres
        dialect): NOT a Monday-boundary count but the day delta divided
        by 7, truncated toward zero. Spark ``/`` is float division, so
        the quotient is cast to BIGINT (Spark casts truncate toward
        zero, matching DuckDB for negative deltas).
        """
        normalized = str(unit or "").strip().lower()
        if normalized == "isoweek":
            normalized = "week"

        def _aligned_diff(grain: str) -> Any:
            return SqlCall(
                "TIMESTAMPDIFF",
                [
                    SqlDatePart(grain),
                    self.date_trunc(grain, start_expr),
                    self.date_trunc(grain, end_expr),
                ],
            )

        if normalized == "week":
            return SqlCast(SqlBinary(_aligned_diff("day"), "/", SqlLiteral(7)), "BIGINT")
        return _aligned_diff(normalized)

    def date_add(self, unit: str, value_expr: Any, date_expr: Any) -> Any:
        return SqlCall("TIMESTAMPADD", [SqlDatePart(unit), value_expr, date_expr])

    def moves_as_wall_time(self, start: Any) -> Any:
        return SqlBinary(self._type_name(start), "=", SqlLiteral("date"))

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        return SqlBinary(left, "<=>", right)
