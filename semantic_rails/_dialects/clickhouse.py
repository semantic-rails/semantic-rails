"""SQL dialect for ClickHouse."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..sql_ast import SqlBinary, SqlCall, SqlCase, SqlCaseWhen, SqlCast, SqlIn, SqlLiteral
from ..sql_identifiers import quote_identifier
from ..sql_preparation import PreparedQuery
from .base import SqlDialect
from .expressions import (
    CONVERSION_WINDOW_UNITS,
    PORTABLE_CALL_NAMES,
    backslash_escaped_string_literal,
)

# ClickHouse holds a date or a time from 1900-01-01 to 2299-12-31 only: a statement that meets a
# moment or a period start outside them stops with these words (throwIf), and the call is
# refused, never answered with a day wrapped or clamped.
CLICKHOUSE_OUT_OF_DAYS = (
    "ClickHouse holds days from 1900-01-01 to 2299-12-31; a row of this call is read as a "
    "moment or a period outside them"
)
# The largest scale a ClickHouse Decimal takes (Decimal256).
_MOST_DECIMAL_SCALE = 76
# ClickHouse: the scale a value is read at before round and a cast to a decimal or an integer
# (Decimal256 then holds 38 digits before the point, as a DECIMAL(38, s) target does).
_EXACT_SCALE = 38


@dataclass(frozen=True)
class ClickHouseDialect(SqlDialect):
    """ClickHouse: ``quantile*`` aggregates, its own date functions,
    null-safe equality via ``<=>`` / isNotDistinctFrom.

    Quirks (verified live on ClickHouse 24.8):

    - ``quantileExactInclusive(p)(x)`` is the linear-interpolation
      percentile matching DuckDB's ``QUANTILE_CONT`` / standard
      ``PERCENTILE_CONT`` semantics.
    - ``date_trunc`` returns ``Date`` (not ``DateTime``) for week and
      coarser grains, so the result is re-cast to the timestamp type to
      keep rows comparable with the DuckDB reference. Week truncation
      is ISO Monday (``date_trunc('week', '2026-06-11') = 2026-06-08``),
      matching DuckDB.
    - ``<=>`` (isNotDistinctFrom) is accepted ONLY inside JOIN ON
      sections — which is the only place the compiler emits
      ``null_safe_eq`` (temporal joins, entity-hop joins, snapshot
      joins). The portable ``IS NOT DISTINCT FROM`` is equally
      JOIN-ON-only on ClickHouse, so ``<=>`` is the native spelling.
    - ``DATE_DIFF('unit', start, end)`` needs explicitly nullable DateTime64
      endpoint casts to preserve NULLs and pre-1970 dates. Its Monday-start
      week boundaries differ from DuckDB, so
      authored week calls are refused by the scalar-call guard.
      ``DATE_ADD(date, INTERVAL n UNIT)`` uses the portable default.
    - Conditional aggregates keep the portable ``CASE`` default —
      ClickHouse ``COUNT``/``SUM`` skip NULLs correctly.
    """

    like_escape_clause = False
    # ClickHouse's Date takes no NULL; Date32 holds the days DateTime64 does, 1900 to 2299.
    date_type_name = "Nullable(Date32)"
    # LOWER folds ASCII only, and lowerUTF8 refuses FixedString and Enum: toString reads any type
    # as String (NULL stays NULL), and only a FixedString loses its zero padding; a String keeps
    # every byte. The letters lowerUTF8 leaves as they are are refused on every warehouse.
    case_fold = (
        "lowerUTF8(if(position(toTypeName({0}), 'FixedString') > 0, "
        "toStringCutToZero(toString({0})), toString({0})))"
    )
    # The fold already reads any type as text.
    text_cast = "{}"
    identifiers_case_sensitive = True
    null_boolean_type = "Nullable(Bool)"
    label = "ClickHouse"
    call_names = PORTABLE_CALL_NAMES - {"TRIM"}
    date_diff_units = tuple(unit for unit in CONVERSION_WINDOW_UNITS if unit != "week")

    name: str = "clickhouse"
    offset_only_limit = "9223372036854775807"  # INT64_MAX covers every row index

    def prepare_query(self, sql: str) -> PreparedQuery:
        # An unmatched outer-join field reads its type's default (0 or '') unless the join
        # yields NULLs, and a group a leaf has no row for must read NULL, not a made-up 0.
        return PreparedQuery(f"{sql}\nSETTINGS join_use_nulls = 1")

    def cast_type_name(self, logical_type: str) -> str:
        base = logical_type.split("(")[0]
        native = {"DOUBLE": "Float64", "INTEGER": "Int64", "BIGINT": "Int64", "VARCHAR": "String"}
        return f"Nullable({native.get(base, logical_type)})"

    def date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        # DateTime64 preserves pre-1970 dates; Nullable preserves NULL even with
        # cast_keep_nullable=0.
        return SqlCall(
            "DATE_DIFF",
            [
                SqlLiteral(unit),
                SqlCast(start_expr, "Nullable(DateTime64(6))"),
                SqlCast(end_expr, "Nullable(DateTime64(6))"),
            ],
        )

    def round(self, args: list[Any]) -> Any:
        # ROUND of a float breaks a tie to even here, and keeps a decimal's scale (round(Decimal(10,
        # 4), 2) is 1.2300) where DuckDB gives the lesser of its scale and the places (1.23). The
        # value is read exactly as a decimal (its text: a float's shortest exact form) and rounded
        # there, a half away from zero; then cast back to the input's type, a decimal's scale
        # set to the places when it is larger. A float, an infinity or a NaN, or a
        # value of 10^38 or more, is not a decimal: those are not rounded here.
        places = 0 if len(args) == 1 else args[1].value if isinstance(args[1], SqlLiteral) else None
        if not isinstance(places, int) or isinstance(places, bool) or places < 0:
            return SqlCall("ROUND", args)
        if places >= _EXACT_SCALE:
            return args[0]
        value = args[0]
        rounded = SqlCall("ROUND", [self._exact(value), SqlLiteral(places)])
        larger = "|".join(str(scale) for scale in range(places + 1, _MOST_DECIMAL_SCALE + 1))
        kind = SqlCall(
            "REPLACE_REGEXP_ONE",
            [
                SqlCall("TO_TYPE_NAME", [value]),
                SqlLiteral(rf"Decimal\((\d+), (?:{larger})\)"),
                SqlLiteral(rf"Decimal(\1, {places})"),
            ],
        )
        # Through its text: a Decimal256 cast to a float is not the nearest float.
        return SqlCall("CAST", [SqlCall("TO_STRING", [rounded]), kind])

    @classmethod
    def _exact(cls, value: Any) -> Any:
        """A number (or a number's text) as a Decimal256 holding every digit of its text. A Bool's
        text is ``true`` or ``false``: it is read as its number, 1 or 0, as DuckDB casts it."""
        own = SqlCall("TO_TYPE_NAME", [value])
        is_bool = SqlIn(own, [SqlLiteral("Bool"), SqlLiteral("Nullable(Bool)")])
        number = cls._retyped(value, is_bool, "Nullable(UInt8)")
        return SqlCall("TO_DECIMAL256", [SqlCall("TO_STRING", [number]), SqlLiteral(_EXACT_SCALE)])

    @staticmethod
    def _retyped(value: Any, test: Any, type_name: str) -> Any:
        """``value`` cast to ``type_name`` where ``test`` (of its type's name, read where the
        statement runs) holds, and of its own type elsewhere: the type is a constant, so one
        expression serves a column of any type."""
        own = SqlCall("TO_TYPE_NAME", [value])
        return SqlCall("CAST", [value, SqlCase([SqlCaseWhen(test, SqlLiteral(type_name))], own)])

    def orderable(self, value: Any) -> Any:
        # An Enum orders by its number here: read as its text, as every text orders,
        # in MIN and MAX as in ORDER BY.
        own = SqlCall("TO_TYPE_NAME", [value])
        is_enum = SqlBinary(
            SqlBinary(SqlCall("POSITION", [own, SqlLiteral("Enum")]), "=", SqlLiteral(1)),
            "OR",
            SqlBinary(SqlCall("POSITION", [own, SqlLiteral("Nullable(Enum")]), "=", SqlLiteral(1)),
        )
        return self._retyped(value, is_enum, "Nullable(String)")

    def concat(self, args: list[Any]) -> Any:
        # concat is blank when a part is; DuckDB (and PostgreSQL) read a blank part as no text.
        return SqlCall(
            "CONCAT",
            [SqlCall("COALESCE", [SqlCall("TO_STRING", [arg]), SqlLiteral("")]) for arg in args],
        )

    def cast_call(self, value: Any, logical_type: str) -> Any:
        # A cast to a decimal or an integer cuts the fraction off here, where DuckDB rounds: a
        # decimal's places and a decimal's or a text's last digit a half away from zero, a float
        # to an integer a half to even. The value is read exactly as a decimal from its text
        # (a float's shortest exact form; a text as written), rounded there, then cast.
        found = re.fullmatch(r"DECIMAL\((\d+),(\d+)\)", logical_type)
        if found is not None:
            digits, scale = int(found.group(1)), int(found.group(2))
            rounded = SqlCall("ROUND", [self._exact(value), SqlLiteral(scale)])
            # A Decimal holds more digits than its precision here: a value too large for it is
            # refused, as DuckDB and PostgreSQL refuse it, never cut.
            limit = SqlCall(
                "TO_DECIMAL256", [SqlLiteral(str(10 ** (digits - scale))), SqlLiteral(0)]
            )
            too_large = SqlCall(
                "THROW_IF",
                [
                    SqlBinary(SqlCall("ABS", [rounded]), ">=", limit),
                    SqlLiteral(f"the value does not fit decimal({digits},{scale})"),
                ],
            )
            return SqlCast(SqlBinary(rounded, "+", too_large), self.cast_type_name(logical_type))
        if logical_type not in ("INTEGER", "BIGINT"):
            return super().cast_call(value, logical_type)
        exact = self._exact(value)
        is_float = SqlBinary(
            SqlCall("POSITION", [SqlCall("TO_TYPE_NAME", [value]), SqlLiteral("Float")]),
            ">",
            SqlLiteral(0),
        )
        whole = SqlCase(
            [SqlCaseWhen(is_float, SqlCall("ROUND_BANKERS", [exact, SqlLiteral(0)]))],
            SqlCall("ROUND", [exact, SqlLiteral(0)]),
        )
        return SqlCast(whole, self.cast_type_name(logical_type))

    def scalar_call(self, name: str, args: list[Any], *, distinct: bool = False) -> Any:
        # upper and lower take a String only: an Enum or a FixedString is read as its text, as
        # the case fold reads it (an Enum is text to a caller).
        call = super().scalar_call(name, args, distinct=distinct)
        if isinstance(call, SqlCall) and call.name in ("UPPER", "LOWER"):
            return SqlCall(call.name, [self.as_text(arg) for arg in call.args])
        return call

    @staticmethod
    def as_text(value: Any) -> Any:
        """An Enum as its text, a FixedString without its zero padding; any other type as text
        (a String keeps every byte)."""
        fixed = SqlBinary(
            SqlCall("POSITION", [SqlCall("TO_TYPE_NAME", [value]), SqlLiteral("FixedString")]),
            ">",
            SqlLiteral(0),
        )
        text = SqlCall("TO_STRING", [value])
        return SqlCase([SqlCaseWhen(fixed, SqlCall("TO_STRING_CUT_TO_ZERO", [text]))], text)

    def period_start(self, grain: str, moment: Any, week_start: str = "monday") -> Any:
        # DATE_TRUNC (and toStartOf* without a setting) gives a Date or a DateTime here, which
        # hold 1970 to 2106 (2149) only: a period outside wraps to another date. Written from
        # Date32 parts, the first day of every period from 1900 to 2299 is its own.
        # A week that starts before 1900-01-01 (a Sunday week of 1900's first days) is refused.
        day = SqlCall("TO_DATE32", [self.timestamp_cast(moment)])
        year = SqlCall("TO_YEAR", [day])
        first: Any
        if grain == "day":
            first = day
        elif grain == "week":
            weekday = SqlCall("TO_DAY_OF_WEEK", [day])  # Monday 1 to Sunday 7
            back = (
                SqlBinary(weekday, "-", SqlLiteral(1))
                if week_start == "monday"
                else SqlCase(
                    [SqlCaseWhen(SqlBinary(weekday, "=", SqlLiteral(7)), SqlLiteral(0))], weekday
                )
            )
            before_1900 = SqlBinary(
                SqlBinary(year, "=", SqlLiteral(1900)),
                "AND",
                SqlBinary(SqlCall("TO_DAY_OF_YEAR", [day]), "<=", back),
            )
            first = SqlBinary(SqlBinary(day, "-", back), "+", self.refused_if(before_1900))
        elif grain == "month":
            first = SqlCall("MAKE_DATE32", [year, SqlCall("TO_MONTH", [day]), SqlLiteral(1)])
        elif grain == "quarter":
            quarter = SqlCall("TO_QUARTER", [day])
            month = SqlBinary(
                SqlBinary(SqlBinary(quarter, "-", SqlLiteral(1)), "*", SqlLiteral(3)),
                "+",
                SqlLiteral(1),
            )
            first = SqlCall("MAKE_DATE32", [year, month, SqlLiteral(1)])
        elif grain == "year":
            first = SqlCall("MAKE_DATE32", [year, SqlLiteral(1), SqlLiteral(1)])
        else:
            return self.date_trunc(grain, moment)
        return self.timestamp_cast(first)

    @staticmethod
    def refused_if(test: Any) -> Any:
        """0 where ``test`` does not hold; the statement stops with CLICKHOUSE_OUT_OF_DAYS where it
        does (a blank test holds nowhere)."""
        known = SqlCall("COALESCE", [test, SqlLiteral(False)])
        return SqlCall("THROW_IF", [known, SqlLiteral(CLICKHOUSE_OUT_OF_DAYS)])

    def number_or_blank(self, value: Any) -> Any:
        # A number's text read as a Float64; any other type (a date, a time, a text) is blank.
        return SqlCall("TO_FLOAT64_OR_NULL", [SqlCall("TO_STRING", [value])])

    def text_order(self, test: Any, value: Any, op: str, other: Any) -> Any:
        # An Enum compares by its number here: as its text, as every text compares.
        def is_enum(operand: Any) -> Any:
            return SqlBinary(
                SqlCall("POSITION", [SqlCall("TO_TYPE_NAME", [operand]), SqlLiteral("Enum")]),
                ">",
                SqlLiteral(0),
            )

        enum = is_enum(value)
        other_text = other
        if not isinstance(other, SqlLiteral):
            enum = SqlBinary(enum, "OR", is_enum(other))
            other_text = SqlCall("TO_STRING", [other])
        # Switch between two predicates. CAST's type argument cannot depend on a HAVING aggregate.
        as_text = SqlBinary(SqlCall("TO_STRING", [value]), op, other_text)
        return SqlCase([SqlCaseWhen(enum, as_text)], test)

    def wall_time(self, clock: Any, zone: str) -> Any:
        """A clock as its wall time in ``zone``, a DateTime64 with no zone of its own.
        ``toDateTime64(clock, 6, zone)`` reads each type so: a ``Date`` or ``Date32`` is midnight
        of its own day in ``zone``; a ``DateTime`` or ``DateTime64``, with a zone or without, is an
        instant (a plain one stored as UTC), shown in ``zone``. Its text is that wall time, read
        back with no zone, so every later step (a cast, ``date_trunc``, a comparison with a
        literal) sees the wall time whatever zone the session has."""
        shown = SqlCall("TO_DATE_TIME64", [clock, SqlLiteral(6), SqlLiteral(zone)])
        text = SqlCall("TO_STRING", [shown])
        wall = SqlCall("TO_DATE_TIME64", [text, SqlLiteral(6)])
        if zone == "UTC":
            return wall
        # A wall time before 1900-01-01 or after 2299-12-31 is shown clamped (1900-01-01 00:00,
        # or a time of 2299-12-31): such a row is refused, never put in a wrong day.
        # The clock a day later (earlier) is shown as it is, a day after (before) its
        # own wall time.

        def a_day_off(days: int) -> Any:
            moved = SqlCall("ADD_DAYS", [clock, SqlLiteral(days)])
            return SqlCall(
                "TO_STRING", [SqlCall("TO_DATE_TIME64", [moved, SqlLiteral(6), SqlLiteral(zone)])]
            )

        before_1900 = SqlBinary(
            SqlBinary(text, "<", SqlLiteral("1900-01-03")),
            "AND",
            SqlBinary(a_day_off(1), "<", SqlLiteral("1900-01-02")),
        )
        after_2299 = SqlBinary(
            SqlBinary(text, ">=", SqlLiteral("2299-12-30")),
            "AND",
            SqlBinary(a_day_off(-1), ">=", SqlLiteral("2299-12-31")),
        )
        outside = SqlBinary(before_1900, "OR", after_2299)
        return SqlBinary(wall, "+", self.refused_if(outside))

    def utc_time(self, clock: Any) -> Any:
        # `Date` and `Date32`, Nullable or not, are days; `DateTime` and `DateTime64` are moments.
        kind = SqlCall("TO_TYPE_NAME", [clock])
        a_date = SqlBinary(SqlCall("POSITION", [kind, SqlLiteral("Date")]), ">", SqlLiteral(0))
        no_time = SqlBinary(SqlCall("POSITION", [kind, SqlLiteral("Time")]), "=", SqlLiteral(0))
        a_day = SqlCaseWhen(SqlBinary(a_date, "AND", no_time), SqlLiteral(None))
        return SqlCase([a_day], self.shown_in(clock, "UTC"))

    def shown_in(self, value: Any, zone: str) -> Any:
        # Every DateTime is an instant here. One whose type names a zone (DateTime('UTC')) is the
        # timestamp with a zone of the other warehouses; one with none is a plain timestamp, stored
        # in UTC, and a date is its own day in every zone. The text is read back as wall_time's is.
        named = SqlBinary(
            SqlCall("POSITION", [SqlCall("TO_TYPE_NAME", [value]), SqlLiteral("'")]),
            ">",
            SqlLiteral(0),
        )

        def text(shown: str) -> Any:
            at = SqlCall("TO_DATE_TIME64", [value, SqlLiteral(6), SqlLiteral(shown)])
            return SqlCall("TO_STRING", [at])

        wall = SqlCase([SqlCaseWhen(named, text(zone))], text("UTC"))
        return SqlCall("TO_DATE_TIME64", [wall, SqlLiteral(6)])

    @staticmethod
    def held_wall_time(local: Any) -> tuple[Any, Any] | None:
        """A wall time ``wall_time`` wrote with its guard, as the wall time without the guard and
        the test that ClickHouse holds it; None for any other expression. A window lies within
        1900..2299, so a row whose wall time is outside is outside the window: the window's
        test reads it without stopping the statement."""
        if not (isinstance(local, SqlBinary) and local.op == "+"):
            return None
        guard = local.right
        if not (isinstance(guard, SqlCall) and guard.name == "throwIf"):
            return None
        return local.left, SqlBinary(guard.args[0], "=", SqlLiteral(False))

    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        # ClickHouse: toDateTime(ts, tz) reads the value in `tz`;
        # toTimeZone(dt, tz) re-renders it in the target zone.
        return SqlCall(
            "TO_TIME_ZONE",
            [SqlCall("TO_DATE_TIME", [ts_expr, SqlLiteral(source_tz)]), SqlLiteral(target_tz)],
        )

    def quote_name(self, name: str) -> str:
        # ClickHouse reads a backslash in a quoted name as an escape, as it does in a text
        # (clickhouse.com/docs/sql-reference/syntax), so one that belongs to the name is doubled.
        return quote_identifier(name.replace("\\", "\\\\"))

    def quote_string_literal(self, value: str) -> str:
        return backslash_escaped_string_literal(value)

    def percentile_cont(self, expr: Any, percentile: float) -> Any:
        # ClickHouse parameterized-aggregate syntax:
        # quantileExactInclusive(p)(x) — exact linear interpolation.
        from ..sql_ast import SqlParameterizedCall

        return SqlParameterizedCall("QUANTILE_EXACT_INCLUSIVE", [SqlLiteral(percentile)], [expr])

    def median(self, expr: Any) -> Any:
        return self.percentile_cont(expr, 0.5)

    # argMin/argMax skip a NULL value and a NULL key alike, as arg_min does
    # (clickhouse.com/docs/sql-reference/aggregate-functions/reference/argmin).
    def first_value(self, expr: Any, order_expr: Any) -> Any:
        return SqlCall("ARGMIN", [expr, order_expr])  # renders argMin

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        return SqlCall("ARGMAX", [expr, order_expr])  # renders argMax

    def date_trunc(self, grain: str, ts_expr: Any) -> Any:
        # ClickHouse date_trunc returns Date for 'week'/'month'/
        # 'quarter'/'year'; re-cast so every grain yields a timestamp
        # like DuckDB/Snowflake.
        return self.timestamp_cast(super().date_trunc(grain, ts_expr))

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        return SqlBinary(left, "<=>", right)
