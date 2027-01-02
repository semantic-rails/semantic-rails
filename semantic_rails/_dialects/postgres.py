"""SQL dialect for PostgreSQL."""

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
    SqlCollate,
    SqlIn,
    SqlIsNull,
    SqlLiteral,
    SqlOrderTerm,
)
from ..sql_preparation import PreparedQuery, postgres_compat_sql
from .base import SqlDialect
from .expressions import PORTABLE_CALL_NAMES, _value_and_key_known, hash_joinable_null_safe_eq
from .mixins import _MovesToPlainTime, _NestedTimezone, _OrderedSetPercentile

# PostgreSQL's names (regtype) of the number types and of the text types.
_PG_NUMBER_TYPES = ("smallint", "integer", "bigint", "numeric", "real", "double precision")
_PG_TEXT_TYPES = ("text", "character varying", "character")


def _pg_type_name(value: Any) -> Any:
    """PostgreSQL's name of ``value``'s type, as text (compared with a text, not an oid)."""
    return SqlCast(SqlCall("PG_TYPEOF", [value]), "VARCHAR")


@dataclass(frozen=True)
class PostgresDialect(_MovesToPlainTime, _OrderedSetPercentile, _NestedTimezone, SqlDialect):
    """PostgreSQL (ADBC, ``postgres_native``).

    Quirks covered here (each verified against PostgreSQL 16):

    - No ``MEDIAN`` / ``QUANTILE_CONT`` — both lower to the ordered-set
      aggregate ``PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY expr ASC)``
      (linear interpolation, matching DuckDB ``QUANTILE_CONT``).
    - No ``ARG_MIN`` / ``ARG_MAX`` — ``first_value`` / ``last_value``
      lower to ``(ARRAY_AGG(expr ORDER BY order))[1]``.
    - No ``DATE_DIFF`` — boundary-crossing differences are rebuilt per
      unit from ``DATE_PART`` / ``DATE_TRUNC`` / date subtraction so the
      semantics match DuckDB's ``DATE_DIFF`` exactly.
    - No ``DATE_ADD`` and no renderable ``INTERVAL`` literal — interval
      addition is rebuilt from timestamp arithmetic (fixed-length units)
      or calendar reconstruction with day clamping (month-ish units).
    - ``IS NOT DISTINCT FROM``, ``TIMESTAMP``, and the portable
      ``<AGG>(CASE WHEN …)`` conditional-aggregate default are native.
    """

    name: str = "postgres"
    folds_unquoted_to_lower = True
    label = "Postgres"
    round_ties_to_even = True
    concat_skips_blank = True
    # In quotes a 0 takes the type of the sum beside it in the CASE; a bare one is an integer,
    # which PostgreSQL puts beside no money and no interval.
    zero_sum = "0"
    call_names = PORTABLE_CALL_NAMES | {"DATE_PART", "DATE_TRUNC", "LEFT", "RIGHT"}
    # LOWER folds by its operand's collation, and a column's own collation can differ from a
    # literal's: both read as text (an enum or char column too) and fold under the ICU root
    # collation, built in wherever Postgres has ICU; without it the query fails rather than
    # folding the two apart.
    case_fold = 'LOWER(CAST({} AS TEXT) COLLATE "und-x-icu")'
    # The fold already reads any type as text.
    text_cast = "{}"
    # ADBC binds the text as ``text``, and ``uuid = text`` has no operator; the cast keeps the
    # column's index.
    uuid_parameter = "CAST({} AS UUID)"

    # Fixed-length units expressed as a timestamp difference (PG renders
    # no bare INTERVAL literal through this AST, but `ts2 - ts1` IS an
    # interval, so `value * (ts2 - ts1)` scales it exactly).
    _FIXED_UNIT_BOUNDS = {
        "second": ("2000-01-01 00:00:01", "2000-01-01 00:00:00"),
        "minute": ("2000-01-01 00:01:00", "2000-01-01 00:00:00"),
        "hour": ("2000-01-01 01:00:00", "2000-01-01 00:00:00"),
        "day": ("2000-01-02", "2000-01-01"),
        "week": ("2000-01-08", "2000-01-01"),
        "isoweek": ("2000-01-08", "2000-01-01"),
    }

    _MONTHS_PER_UNIT = {"month": 1, "quarter": 3, "year": 12}

    def quote_string_literal(self, value: str) -> str:
        # With `standard_conforming_strings` off, a backslash escapes in '...' as well, and an
        # executor's session is its own. In E'...' it escapes in either setting: doubled there, as
        # the quote is, a text reads the same on every session.
        if "\\" not in value:
            return super().quote_string_literal(value)
        return "E" + super().quote_string_literal(value.replace("\\", "\\\\"))

    def prepare_query(self, sql: str) -> PreparedQuery:
        sql, alias_map = postgres_compat_sql(sql)
        return PreparedQuery(sql, tuple(alias_map.items()))

    settles_range = True

    def settles_literal(self, value: Any) -> bool:
        # A quoted literal takes the column's type where the statement is parsed, and an operator
        # between two types that have none is refused there
        # (postgresql.org/docs/16/typeconv-oper.html).
        return True

    def cast_type_name(self, logical_type: str) -> str:
        return "FLOAT8" if logical_type == "DOUBLE" else super().cast_type_name(logical_type)

    def whole_sum(self, total: Any) -> Any:
        # SUM of a BIGINT (every COUNT) is NUMERIC here, where DuckDB and ClickHouse keep it
        # an integer: a sum the builder knows is of whole numbers is cast back.
        return SqlCast(total, "BIGINT")

    def mean(self, average: Any) -> Any:
        # AVG of an integer or a NUMERIC is NUMERIC here; DuckDB and ClickHouse give a float.
        return SqlCast(average, "FLOAT8")

    def round(self, args: list[Any]) -> Any:
        # No ROUND(double precision, integer) here, and ROUND of a float breaks a tie to even:
        # to places, the value is rounded as a NUMERIC, a half away from zero as DuckDB rounds
        # (a float through its shortest exact text). A CASE of the value and the NUMERIC has the
        # value's own type when it is a float, and a NUMERIC otherwise.
        if len(args) != 2:
            return super().round(args)
        value, places = args
        # DuckDB's scale is the lesser of the decimal's and the places (round(1.5, 2) is 1.5).
        number = SqlCast(value, "NUMERIC")
        fewer = SqlCall("LEAST", [places, SqlCall("SCALE", [number])])
        rounded = SqlCall("ROUND", [number, fewer])
        return SqlCase([SqlCaseWhen(SqlIsNull(value), value)], rounded)

    def number_or_blank(self, value: Any) -> Any:
        # A number's text read as FLOAT8 is the value FLOAT8 gives it (a float's text is its
        # shortest exact form, a NUMERIC is cast through its text); any other type is blank.
        # A REAL is read back as a REAL first, so it widens to the FLOAT8 DuckDB gives it, and a
        # MONEY as a MONEY, whose text is its currency's; an answer holds an OID as an integer.
        kind = _pg_type_name(value)
        text = SqlCast(value, "VARCHAR")
        single = SqlBinary(kind, "=", SqlLiteral("real"))
        money = SqlBinary(kind, "=", SqlLiteral("money"))
        numeric = SqlIn(kind, [SqlLiteral(n) for n in (*_PG_NUMBER_TYPES, "oid")])
        return SqlCase(
            [
                SqlCaseWhen(single, SqlCast(SqlCast(text, "FLOAT4"), "FLOAT8")),
                SqlCaseWhen(money, SqlCast(SqlCast(SqlCast(text, "MONEY"), "NUMERIC"), "FLOAT8")),
                SqlCaseWhen(numeric, SqlCast(text, "FLOAT8")),
            ]
        )

    def text_order(self, test: Any, value: Any, op: str, other: Any) -> Any:
        # A text column compares under its database's collation, which may not be C: when the
        # value is text, it is compared by code point; any other type as written.
        is_text = SqlIn(_pg_type_name(value), [SqlLiteral(n) for n in _PG_TEXT_TYPES])
        right = other if isinstance(other, SqlLiteral) else SqlCast(other, "VARCHAR")
        by_code_point = SqlBinary(SqlCollate(SqlCast(value, "VARCHAR"), "C"), op, right)
        return SqlCase([SqlCaseWhen(is_text, by_code_point)], test)

    def least(self, expr: Any) -> Any:
        # No MIN or MAX of a boolean here: the first of the known values in the type's own order.
        return self.first_value(expr, expr)

    def greatest(self, expr: Any) -> Any:
        return self.last_value(expr, expr)

    def extremum(self, function: str, expr: Any) -> Any:
        # The database's collation may not be C: a text is ordered by its code points first.
        from ..sql_ast import SqlCallWithOrder, SqlIndexAccess

        is_text = SqlIn(_pg_type_name(expr), [SqlLiteral(n) for n in _PG_TEXT_TYPES])
        text = SqlCollate(SqlCase([SqlCaseWhen(is_text, SqlCast(expr, "VARCHAR"))]), "C")
        direction = "DESC" if function == "max" else "ASC"
        ordered = SqlCallWithOrder(
            SqlCall("ARRAY_AGG", [expr]),
            order_by=[SqlOrderTerm(expr=key, direction=direction) for key in (text, expr)],
        )
        known = SqlBinary(expr, "IS NOT", SqlLiteral(None))
        return SqlIndexAccess(SqlAggregateFilter(ordered, known), SqlLiteral(1))

    def median(self, expr: Any) -> Any:
        # PG has no MEDIAN; PERCENTILE_CONT(0.5) is the exact equivalent.
        return self.percentile_cont(expr, 0.5)

    def _value_by(self, expr: Any, order_expr: Any, direction: str) -> Any:
        # ARRAY_AGG keeps NULL values and sorts a NULL key last ascending but first
        # descending: FILTER keeps the rows whose value and key are both known.
        from ..sql_ast import SqlCallWithOrder, SqlIndexAccess

        ordered = SqlCallWithOrder(
            SqlCall("ARRAY_AGG", [expr]),
            order_by=[SqlOrderTerm(expr=order_expr, direction=direction)],
        )
        return SqlIndexAccess(
            SqlAggregateFilter(ordered, _value_and_key_known(expr, order_expr)), SqlLiteral(1)
        )

    def first_value(self, expr: Any, order_expr: Any) -> Any:
        return self._value_by(expr, order_expr, "ASC")

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        return self._value_by(expr, order_expr, "DESC")

    def _date_of(self, expr: Any) -> Any:
        return SqlCast(expr, "DATE")

    def _date_part(self, part: str, expr: Any) -> Any:
        return SqlCall("DATE_PART", [SqlLiteral(part), expr])

    def date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        """Boundary-crossing date difference matching DuckDB ``DATE_DIFF``.

        PG has no DATEDIFF; each unit counts how many unit *boundaries*
        lie between start and end (NOT elapsed time), exactly like
        DuckDB/Snowflake:

        - day:   ``end::date - start::date`` (integer days)
        - week:  day-difference of the ISO Monday week truncations / 7
        - month/quarter/year: DATE_PART arithmetic on calendar fields
        - hour/minute/second: epoch difference of the unit truncations
        """
        normalized = str(unit or "").strip().lower()
        start_ts = self.timestamp_cast(start_expr)
        end_ts = self.timestamp_cast(end_expr)
        if normalized == "day":
            return SqlBinary(self._date_of(end_ts), "-", self._date_of(start_ts))
        if normalized in ("week", "isoweek"):
            # DuckDB's date_diff('week', …) is NOT a boundary count: it
            # is the day difference divided by 7, truncated toward zero
            # (verified by probe). PG integer division also truncates
            # toward zero, so `(end::date - start::date) / 7` is exact.
            day_delta = SqlBinary(self._date_of(end_ts), "-", self._date_of(start_ts))
            return SqlBinary(day_delta, "/", SqlLiteral(7))
        if normalized in ("month", "quarter", "year"):
            year_delta = SqlBinary(
                self._date_part("year", end_ts), "-", self._date_part("year", start_ts)
            )
            if normalized == "year":
                return SqlCast(year_delta, "BIGINT")
            per_year = 12 if normalized == "month" else 4
            sub_delta = SqlBinary(
                self._date_part(normalized, end_ts), "-", self._date_part(normalized, start_ts)
            )
            return SqlCast(
                SqlBinary(SqlBinary(year_delta, "*", SqlLiteral(per_year)), "+", sub_delta),
                "BIGINT",
            )
        if normalized in ("hour", "minute", "second"):

            def _epoch_of_trunc(ts: Any) -> Any:
                return self._date_part("epoch", SqlCall("DATE_TRUNC", [SqlLiteral(normalized), ts]))

            delta = SqlBinary(_epoch_of_trunc(end_ts), "-", _epoch_of_trunc(start_ts))
            divisor = {"hour": 3600, "minute": 60, "second": 1}[normalized]
            if divisor == 1:
                return SqlCast(delta, "BIGINT")
            # Exact: truncated epochs are multiples of the divisor.
            return SqlCast(SqlBinary(delta, "/", SqlLiteral(divisor)), "BIGINT")
        return super().date_diff(unit, start_expr, end_expr)

    def _one_unit_interval(self, unit: str) -> Any:
        upper, lower = self._FIXED_UNIT_BOUNDS[unit]
        return SqlBinary(
            SqlCast(SqlLiteral(upper), "TIMESTAMP"), "-", SqlCast(SqlLiteral(lower), "TIMESTAMP")
        )

    def _month_index(self, ts: Any, months_offset: Any) -> Any:
        """``year*12 + (month-1) + offset`` — a linear month index."""
        return SqlBinary(
            SqlBinary(self._date_part("year", ts), "*", SqlLiteral(12)),
            "+",
            SqlBinary(
                SqlBinary(self._date_part("month", ts), "-", SqlLiteral(1)), "+", months_offset
            ),
        )

    def _month_first_day(self, month_index: Any) -> Any:
        """First day of the month at ``month_index`` as a timestamp.

        PG renders no INTERVAL literal through this AST, so the date is
        rebuilt as text: ``CAST(CONCAT(year, '-', month, '-01') AS
        TIMESTAMP)``. FLOOR keeps negative offsets correct (floor
        division, not truncation).
        """
        year = SqlCast(SqlCall("FLOOR", [SqlBinary(month_index, "/", SqlLiteral(12))]), "INTEGER")
        month = SqlCast(
            SqlBinary(
                SqlBinary(
                    month_index,
                    "-",
                    SqlBinary(
                        SqlCall("FLOOR", [SqlBinary(month_index, "/", SqlLiteral(12))]),
                        "*",
                        SqlLiteral(12),
                    ),
                ),
                "+",
                SqlLiteral(1),
            ),
            "INTEGER",
        )
        first = SqlCast(
            SqlCall("CONCAT", [year, SqlLiteral("-"), month, SqlLiteral("-01")]), "TIMESTAMP"
        )
        # CONCAT reads a NULL part as '', so a blank timestamp would be the text '--01', which
        # is no timestamp: a blank stays blank, as on every other warehouse.
        return SqlCase(
            whens=[
                SqlCaseWhen(
                    condition=SqlBinary(month_index, "IS NOT", SqlLiteral(None)), result=first
                )
            ],
            else_expr=None,
        )

    def date_add(self, unit: str, value_expr: Any, date_expr: Any) -> Any:
        """Interval addition without INTERVAL literals (PG syntax gap).

        ``INTERVAL (n) MONTH`` is a syntax error in PostgreSQL (the
        parenthesized form is reserved for precision), so the portable
        ``DATE_ADD(date, INTERVAL (n) UNIT)`` cannot render. Instead:

        - Fixed-length units (day/week/hour/minute/second) become
          ``ts + value * (ts_hi - ts_lo)`` where ``ts_hi - ts_lo`` is
          exactly one unit (timestamp subtraction IS an interval).
        - month/quarter/year rebuild the target calendar month and clamp
          the day-of-month (Jan 31 + 1 month = Feb 29/28), matching
          native ``+ INTERVAL`` semantics on PG and DuckDB, preserving
          the time of day.
        """
        normalized = str(unit or "").strip().lower()
        ts = self.timestamp_cast(date_expr)
        if normalized in self._FIXED_UNIT_BOUNDS:
            return SqlBinary(
                ts, "+", SqlBinary(value_expr, "*", self._one_unit_interval(normalized))
            )
        if normalized in self._MONTHS_PER_UNIT:
            months_per = self._MONTHS_PER_UNIT[normalized]
            offset = (
                value_expr
                if months_per == 1
                else SqlBinary(value_expr, "*", SqlLiteral(months_per))
            )
            target_first = self._month_first_day(self._month_index(ts, offset))
            next_first = self._month_first_day(
                self._month_index(ts, SqlBinary(offset, "+", SqlLiteral(1)))
            )
            days_in_target = SqlBinary(self._date_of(next_first), "-", self._date_of(target_first))
            day_of_month = self._date_part("day", ts)
            clamped_day_offset = SqlCase(
                whens=[
                    SqlCaseWhen(
                        condition=SqlBinary(day_of_month, "<=", days_in_target),
                        result=SqlBinary(day_of_month, "-", SqlLiteral(1)),
                    )
                ],
                else_expr=SqlBinary(days_in_target, "-", SqlLiteral(1)),
            )
            time_of_day = SqlBinary(ts, "-", SqlCast(self._date_of(ts), "TIMESTAMP"))
            return SqlBinary(
                SqlBinary(
                    target_first,
                    "+",
                    SqlBinary(clamped_day_offset, "*", self._one_unit_interval("day")),
                ),
                "+",
                time_of_day,
            )
        return super().date_add(unit, value_expr, date_expr)

    def later(self, unit: str, count: Any, moment: Any, zone: str, *, compared: bool) -> Any:
        # `date_add` reads an instant as its wall time in the session's zone, and 48 hours added to
        # that end 47 or 49 hours later where the clocks change in between. So hours and minutes
        # are added to the instant. A cast or a text says its own type, which is never an instant's.
        moved = self.date_add(unit, count, moment)
        known = isinstance(moment, SqlCast | SqlLiteral)
        if zone == "UTC" or unit not in ("hour", "minute") or known:
            return moved
        span = SqlBinary(count, "*", self._one_unit_interval(unit))
        if compared:
            return SqlBinary(moment, "+", span)
        # Then its wall time, since `date_add` gives a TIMESTAMP for a clock of every type.
        aware = SqlBinary(_pg_type_name(moment), "=", SqlLiteral("timestamp with time zone"))
        instant = SqlBinary(SqlCast(moment, "TIMESTAMPTZ"), "+", span)
        return SqlCase([SqlCaseWhen(aware, SqlCast(instant, "TIMESTAMP"))], moved)

    def is_instant(self, clock: Any) -> Any:
        return SqlBinary(_pg_type_name(clock), "=", SqlLiteral("timestamp with time zone"))

    def moves_as_wall_time(self, start: Any) -> Any:
        # `date_add` casts an instant to a TIMESTAMP too: its wall time in the session's zone,
        # which is the package's.
        return SqlIn(
            _pg_type_name(start), [SqlLiteral("date"), SqlLiteral("timestamp with time zone")]
        )

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        """Null-safe equality that stays FULL JOIN-compatible on PG.

        ``IS NOT DISTINCT FROM`` alone fails with "FULL JOIN is only
        supported with merge-joinable or hash-joinable join
        conditions" — see :func:`hash_joinable_null_safe_eq` for the
        shared workaround (PG's text type is ``TEXT``).
        """
        return hash_joinable_null_safe_eq(left, right, text_cast_type="TEXT", trimmed="-0.")
