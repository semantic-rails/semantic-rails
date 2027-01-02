"""The SQL dialect interface and its default operations."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from ..errors import SemanticLayerError
from ..sql_ast import SqlBinary, SqlCall, SqlCast, SqlInterval, SqlLiteral
from ..sql_identifiers import quote_identifier
from ..sql_preparation import PreparedQuery
from .expressions import (
    CONVERSION_WINDOW_UNITS,
    _round_half_away,
    call_cast_type,
    call_date_diff_unit,
    validate_call_name,
)


@dataclass(frozen=True)
class SqlDialect:
    name: str
    # Whether LIKE needs an explicit ``ESCAPE '\\'`` (BigQuery and ClickHouse escape with a
    # backslash by default and have no ESCAPE clause).
    like_escape_clause = True
    # Whether OFFSET comes before LIMIT (Trino's order); elsewhere ``LIMIT n OFFSET m``.
    offset_before_limit = False
    # The LIMIT written with an OFFSET that has none, where OFFSET cannot stand alone.
    offset_only_limit: ClassVar[str | None] = None
    # Whether names the SQL leaves unquoted are case-sensitive (ClickHouse); elsewhere a warehouse
    # reads them in any ASCII case.
    identifiers_case_sensitive = False
    # Whether the warehouse reads an unquoted name in lower case (PostgreSQL), so a column whose
    # name has an upper-case letter is quoted to be read as it is written.
    folds_unquoted_to_lower = False
    # Whether the warehouse reads an unquoted name in upper case (Snowflake), so a name written in
    # quotes (or read from the catalog) with a lower-case letter is kept in quotes.
    folds_unquoted_to_upper = False
    # Whether quoted names are case-sensitive (Postgres, Snowflake, ClickHouse); DuckDB, BigQuery,
    # Databricks and Athena read a quoted name in any ASCII case as one column.
    quoted_identifiers_case_sensitive = True
    # The words, in upper case, that this warehouse takes as a name only in quotes, beyond the few
    # that are quoted on every warehouse.
    reserved_words: ClassVar[frozenset[str]] = frozenset()
    # How a text word folds both its column and its text ("{}" is the operand), so the two always
    # fold alike: one Unicode-aware lowercase function on every warehouse.
    case_fold = "LOWER({})"
    # How a text word reads an id's column ("{}") as text before folding it, whatever type the
    # warehouse stores it as: a number's digits (203), a UUID's lowercase hyphenated form.
    text_cast = "CAST({} AS VARCHAR)"
    # The type a NULL boolean casts to.
    null_boolean_type = "BOOLEAN"
    # How a ``uuid`` row-filter parameter ("{}", bound as canonical lower-case text) reads: as is
    # where the driver's text takes the column's type (DuckDB) or the column holds that text
    # (no UUID type), cast where text never compares with a UUID column (Postgres). Only the
    # trusted value is cast, never a row's column, so no hidden row can fail the cast.
    uuid_parameter = "{}"
    # How a refusal that only this warehouse makes names it.
    label: ClassVar[str] = "This warehouse"
    # The scalar calls a package or query expression may name (``scalar_call``).
    call_names: ClassVar[frozenset[str]] = frozenset()
    # The DATE_DIFF units whose boundary count matches the portable meaning.
    date_diff_units: ClassVar[tuple[str, ...]] = CONVERSION_WINDOW_UNITS
    # Whether a CAST call can enforce DECIMAL(p,s).
    decimal_cast = True

    # Whether ROUND of a float breaks a tie to even (PostgreSQL), where DuckDB rounds a half away
    # from zero: a call's round(x) is then written to give DuckDB's value.
    round_ties_to_even = False
    # Whether CONCAT skips a blank part (DuckDB, PostgreSQL); elsewhere one blank part makes the
    # whole text blank.
    concat_skips_blank = False
    # What a sum reads where its measure counted no row.
    zero_sum: ClassVar[int | str] = 0
    # The type a call's date_trunc(...) is cast to: a date.
    date_type_name = "DATE"

    # Whether a whole number that a column's type does not hold is settled so too: compared in a type
    # that holds both, or refused.
    settles_range = False

    def settles_literal(self, value: Any) -> bool:
        """Whether a plain column compares with the literal ``value`` by their types alone, both
        settled before a row is read: no row's value then stops the statement. Elsewhere the
        column or the literal may be converted while the rows are read."""
        return False

    def scalar_call(self, name: str, args: list[Any], *, distinct: bool = False) -> Any:
        """Central lowering guard for every query, package and relation call."""
        name = validate_call_name(name, self.call_names)
        if distinct:
            raise SemanticLayerError(
                "INVALID_EXPRESSION_AST", "Scalar calls do not support distinct"
            )
        if name == "DATE_DIFF":
            unit = call_date_diff_unit(
                args[0].value if args and isinstance(args[0], SqlLiteral) else None,
                arg_count=len(args),
                warehouse=self.name,
                units=self.date_diff_units,
            )
            return self.call_date_diff(unit, args[1], args[2])
        if name == "ROUND":
            return self.round(args)
        if name == "CONCAT":
            return self.concat(args)
        if name != "CAST":
            return SqlCall(name, args)
        value = args[1].value if len(args) == 2 and isinstance(args[1], SqlLiteral) else None
        logical_type = call_cast_type(value, decimal=self.decimal_cast, warehouse=self.name)
        return self.cast_call(args[0], logical_type)

    def concat(self, args: list[Any]) -> Any:
        """A call's ``concat(...)``: a blank part reads as no text, as DuckDB reads it."""
        if not self.concat_skips_blank:
            args = [
                arg
                if isinstance(arg, SqlLiteral) and isinstance(arg.value, str)
                else SqlCall("COALESCE", [self.concat_text(arg), SqlLiteral("")])
                for arg in args
            ]
        return SqlCall("CONCAT", args)

    def concat_text(self, part: Any) -> Any:
        """The text CONCAT makes of one part of any type, blank where the part is."""
        # Not a cast, which on Snowflake drops a column's own collation: texts that the collation
        # holds equal would come apart (docs.snowflake.com/en/sql-reference/functions/cast).
        return SqlCall("CONCAT", [part, SqlLiteral("")])

    def cast_call(self, value: Any, logical_type: str) -> Any:
        """A call's ``cast(x, '<type>')``."""
        return SqlCast(value, self.cast_type_name(logical_type))

    def round(self, args: list[Any]) -> Any:
        """A call's ``round(x[, n])``, with DuckDB's value: a half rounded away from zero where the
        warehouse breaks a tie to even."""
        if len(args) == 1 and self.round_ties_to_even:
            return _round_half_away(args[0])
        return SqlCall("ROUND", args)

    def call_date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        """An authored ``DATE_DIFF`` call: boundaries counted on the values' own calendar."""
        return self.date_diff(unit, start_expr, end_expr)

    def cast_type_name(self, logical_type: str) -> str:
        """The warehouse's spelling of a CAST call's logical type (``CALL_CAST_FORMS``)."""
        base = logical_type.split("(")[0]
        return "BIGINT" if base in {"INTEGER", "BIGINT"} else logical_type

    def prepare_query(self, sql: str) -> PreparedQuery:
        """Finalize the executable statement and result-column mapping, once, before
        execution: the warehouse's last syntax and precision rules."""
        return PreparedQuery(sql)

    def quote_name(self, name: str) -> str:
        """Render ``name`` as a double-quoted SQL name: a column's, an alias, or one part of a
        table's.

        Standard-conforming default: the double quote is the only character with meaning inside a
        quoted name, and it is escaped by doubling it.
        """
        return quote_identifier(name)

    def quote_table_part(self, part: str) -> str:
        """One part of a warehouse table's dotted name, in quotes."""
        return self.quote_name(part)

    def quote_string_literal(self, value: str) -> str:
        """Render ``value`` as a single-quoted SQL string literal.

        Standard-conforming default: the single quote is the only
        character with meaning inside a literal, and it is escaped by
        doubling it. This is correct for DuckDB, MotherDuck, DuckLake
        and Trino/Athena, and for Postgres where the text holds no
        backslash. Dialects that also honour backslash
        escapes override this with
        :func:`backslash_escaped_string_literal` or
        :func:`backslash_quoted_string_literal` — doubling backslashes
        *here* would corrupt the value on these warehouses instead.
        """
        return "'" + value.replace("'", "''") + "'"

    def temporal_literal(self, value: str) -> str:
        """Date or timestamp text compared with a clock or date column (``SqlLiteral.temporal``);
        the comparison coerces the text."""
        return self.quote_string_literal(value)

    def percentile_cont(self, expr: Any, percentile: float) -> Any:
        return SqlCall("QUANTILE_CONT", [expr, SqlLiteral(percentile)])

    def median(self, expr: Any) -> Any:
        return SqlCall("MEDIAN", [expr])

    def first_value(self, expr: Any, order_expr: Any) -> Any:
        """``expr`` at the least ``order_expr``, over the rows where both are known: a row
        with a NULL value or a NULL key is skipped, as DuckDB's ``arg_min`` skips it."""
        return SqlCall("arg_min", [expr, order_expr])

    def last_value(self, expr: Any, order_expr: Any) -> Any:
        return SqlCall("arg_max", [expr, order_expr])

    def timestamp_type_name(self) -> str:
        return "TIMESTAMP"

    def timestamp_cast(self, expr: Any) -> Any:
        return SqlCast(expr, self.timestamp_type_name())

    def whole_sum(self, total: Any) -> Any:
        """A sum (or a window sum) of whole numbers, as a whole number: DuckDB and ClickHouse keep
        an integer sum an integer already."""
        return total

    def period_start(self, grain: str, moment: Any, week_start: str = "monday") -> Any:
        """The first instant of the period of ``grain`` (a day or coarser; a week from
        ``week_start``) that holds ``moment``: the engine's bucket. A
        Sunday week is the Monday week of the next day, a day earlier."""
        if grain != "week" or week_start == "monday":
            return self.date_trunc(grain, moment)
        ahead = self.date_add("day", SqlLiteral(1), self.timestamp_cast(moment))
        return self.date_add("day", SqlLiteral(-1), self.period_start("week", ahead))

    def orderable(self, value: Any) -> Any:
        """``value`` as ``MIN`` and ``MAX`` order it: a text by code point, as text sorts.
        Every type is its own here."""
        return value

    def number_or_blank(self, value: Any) -> Any:
        """``value`` as a float, blank where it is no number (a date, a time, a text): a column
        summary's median reads a value column of any type without failing."""
        return SqlCast(value, "DOUBLE", try_cast=True)

    def text_order(self, test: Any, value: Any, op: str, other: Any) -> Any:
        """``value <op> other`` (``test``, as written; ``other`` a text literal or a column) with
        a text compared by code point, as text sorts on every warehouse. DuckDB
        compares text by bytes already."""
        return test

    def row_test(self, test: Any) -> Any:
        """``test``, a condition of the call or the package on rows, as this warehouse tests it
        right."""
        return test

    def mean(self, average: Any) -> Any:
        """An ``AVG``, as the float DuckDB and ClickHouse give for every input."""
        return average

    def least(self, expr: Any) -> Any:
        """The least value of a column of any type the warehouse orders, a boolean among them."""
        return SqlCall("MIN", [self.orderable(expr)])

    def greatest(self, expr: Any) -> Any:
        return SqlCall("MAX", [self.orderable(expr)])

    def extremum(self, function: str, expr: Any) -> Any:
        """``min`` or ``max`` of a dimension of any type: ``least`` or ``greatest``, a text by
        code point, as a text sorts."""
        return self.greatest(expr) if function == "max" else self.least(expr)

    def date_trunc(self, grain: str, ts_expr: Any) -> Any:
        return SqlCall("DATE_TRUNC", [SqlLiteral(grain), self.timestamp_cast(ts_expr)])

    def convert_timezone(self, source_tz: str, target_tz: str, ts_expr: Any) -> Any:
        """Reinterpret a naive timestamp from ``source_tz`` into ``target_tz``. No spelling is
        portable, so each dialect writes its own."""
        raise NotImplementedError

    def wall_time(self, clock: Any, zone: str) -> Any:
        """A clock as its wall time in ``zone``, a time with no zone of its own. Here it is read as
        a plain timestamp stored in UTC. Each hosted warehouse reads the clock's type where the
        statement runs: a plain timestamp in the form here, an instant in ``zone``, and a date as
        midnight of its own day, whatever the zone. The type is not known when the SQL is written,
        so every branch of its CASE must compile for every type of time. A type name that is not
        known takes the form here."""
        return self.convert_timezone("UTC", zone, self.timestamp_cast(clock))

    def utc_time(self, clock: Any) -> Any:
        """A clock that has a time of day as its moment, a time in UTC with no zone of its own:
        a plain timestamp as stored, an instant shown in UTC, and a date as blank, since it is a
        day and no moment. Here the clock is read as a plain timestamp. Each hosted warehouse
        reads its type where the statement runs, by the tests of ``wall_time``."""
        return self.timestamp_cast(clock)

    def wall_type_name(self) -> str:
        """The type of a time with no zone of its own, as ``wall_time`` and ``utc_time`` give it."""
        return self.timestamp_type_name()

    def moved_alike(self, moment: Any, in_utc: Any, shown: Any) -> Any:
        """``moment``, a time in UTC, moved by what the wall time ``shown`` is ahead of ``in_utc``,
        the time in UTC of the same moment: ``moment`` on the clock that showed that one."""
        return self.date_add("second", self.date_diff("second", in_utc, shown), moment)

    def moved_moment(
        self, moves: Sequence[tuple[str, Any]], clock: Any, at: Any, zone: str
    ) -> tuple[Any, Any] | None:
        """The wall time in ``zone`` and the time in UTC of ``clock`` after ``moves``, where
        ``date_add`` gives an instant as a time with no zone (``_MovesToPlainTime``). None here:
        what it gives keeps its type, and ``shown_in`` and ``utc_time`` read that."""
        return None

    def shown_in(self, value: Any, zone: str) -> Any:
        """An operand of an authored ``DATE_DIFF`` in a package whose ``zone`` is not UTC: an
        instant as its wall time in ``zone``, and a plain timestamp or a date as stored. Here the
        session is in ``zone`` and shows an instant so; a warehouse whose session is not, or whose
        instants keep an offset of their own, tests the type where the statement runs."""
        return value

    def date_diff(self, unit: str, start_expr: Any, end_expr: Any) -> Any:
        return SqlCall(
            "DATE_DIFF",
            [SqlLiteral(unit), self.timestamp_cast(start_expr), self.timestamp_cast(end_expr)],
        )

    def date_add(self, unit: str, value_expr: Any, date_expr: Any) -> Any:
        return SqlCall("DATE_ADD", [date_expr, SqlInterval(value_expr, unit)])

    def later(self, unit: str, count: Any, moment: Any, zone: str, *, compared: bool) -> Any:
        """``date_add`` in a package of ``zone``, where a day may have 23 or 25 hours: an instant
        moves by the hours and minutes that are named, whatever the clocks do. ``compared`` says
        that the result only stands beside moments of the type ``moment`` has."""
        return self.date_add(unit, count, moment)

    def moves_as_wall_time(self, start: Any) -> Any | None:
        """A test, made where the statement runs, whether ``date_add`` counted from ``start`` gives
        a wall time in the package's zone. A date is its own day in every zone and so is its sum,
        but the sum may be a TIMESTAMP, which by its own type would pass for one stored in UTC.
        None where a date and days give a date (Athena, ClickHouse)."""
        return None

    def null_safe_eq(self, left: Any, right: Any) -> Any:
        return SqlBinary(left, "IS NOT DISTINCT FROM", right)

    def partition_key(self, key: Any) -> Any:
        """A group column as a window is partitioned by it."""
        return key
