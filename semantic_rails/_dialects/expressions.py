"""Shared SQL expressions, call validation and literal quoting."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from ..errors import SemanticLayerError
from ..sql_ast import SqlBinary, SqlCall, SqlCase, SqlCaseWhen, SqlCast, SqlIsNull, SqlLiteral

# The units a date difference counts, and the calls and casts a package's expression may write on
# every warehouse; each dialect below adds or drops its own.
CONVERSION_WINDOW_UNITS = ("minute", "hour", "day", "week", "month", "quarter", "year")

CALL_CAST_FORMS = ("DOUBLE", "DECIMAL(p,s)", "INTEGER", "BIGINT", "VARCHAR")


def call_cast_type(value: Any, *, decimal: bool = True, warehouse: str = "") -> str:
    """Validate the authored logical type before it can become a SQL token; ``decimal`` says
    whether the warehouse's CAST can enforce ``DECIMAL(p,s)``."""
    if isinstance(value, str):
        normalized = value.strip().upper()
        normalized = re.sub(r"\s*([(),])\s*", r"\1", normalized)
        if normalized in {"DOUBLE", "INTEGER", "BIGINT", "VARCHAR"}:
            return normalized
        match = re.fullmatch(r"DECIMAL\(([0-9]+),([0-9]+)\)", normalized)
        if match:
            # Strip zero padding and bound tokens before Python's integer conversion.
            precision, scale = (token.lstrip("0") or "0" for token in match.groups())
            if (
                len(precision) <= 2
                and len(scale) <= 2
                and 0 <= int(scale) <= int(precision) <= 38
                and int(precision) > 0
            ):
                if not decimal:
                    raise SemanticLayerError(
                        "INVALID_EXPRESSION_AST",
                        f"CAST on warehouse '{warehouse}' cannot enforce DECIMAL precision and "
                        "scale; use DOUBLE or a warehouse column with a parameterized decimal "
                        "type.",
                        details={"warehouse": warehouse, "target_type": normalized},
                    )
                return f"DECIMAL({int(precision)},{int(scale)})"
    raise SemanticLayerError(
        "INVALID_EXPRESSION_AST",
        "CAST requires two args, with a string literal type: " + ", ".join(CALL_CAST_FORMS),
        details={"accepted_types": list(CALL_CAST_FORMS)},
    )


# Scalar spellings valid as plain calls on every warehouse, independently of engine SQL tokens;
# each dialect's ``call_names`` adds its own or drops one.
PORTABLE_CALL_NAMES = frozenset(
    {
        "ABS",
        "CAST",
        "CEIL",
        "CEILING",
        "COALESCE",
        "CONCAT",
        "DATE_DIFF",
        "EXP",
        "FLOOR",
        "LENGTH",
        "LN",
        "LOG",
        "LOWER",
        "NULLIF",
        "POWER",
        "REPLACE",
        "ROUND",
        "SQRT",
        "SUBSTR",
        "SUBSTRING",
        "TRIM",
        "UPPER",
    }
)


def validate_call_name(name: str, allowed: frozenset[str]) -> str:
    normalized = name.strip().upper()
    if normalized not in allowed:
        raise SemanticLayerError(
            "INVALID_EXPRESSION_AST",
            f"Unsupported scalar call: {name!r}"
            + ("; use CAST with " + ", ".join(CALL_CAST_FORMS) if normalized == "TRY_CAST" else ""),
            details={
                "function": name,
                "token_kind": "function",
                "token": name,
                "allowed": sorted(allowed),
            },
        )
    return normalized


def call_date_diff_unit(
    value: Any, *, arg_count: int, warehouse: str, units: Iterable[str] = ()
) -> str:
    """Refuse invalid shapes and nonportable units before dialect lowering; ``units`` are those
    whose boundary count on the warehouse matches the portable meaning."""
    if arg_count == 3 and isinstance(value, str):
        unit = value.strip().lower()
        if unit in CONVERSION_WINDOW_UNITS:
            if unit not in units:
                raise SemanticLayerError(
                    "INVALID_EXPRESSION_AST",
                    f"Unsupported DATE_DIFF for warehouse '{warehouse}' and unit '{unit}': "
                    "the warehouse's date difference does not match the portable semantics.",
                    details={"function": "DATE_DIFF", "warehouse": warehouse, "unit": unit},
                )
            return unit
    raise SemanticLayerError(
        "INVALID_EXPRESSION_AST",
        "DATE_DIFF requires exactly three args: a string literal unit, start, end; "
        "supported units: " + ", ".join(CONVERSION_WINDOW_UNITS),
        details={"supported_units": list(CONVERSION_WINDOW_UNITS), "required_args": 3},
    )


def hash_joinable_null_safe_eq(left: Any, right: Any, *, text_cast_type: str) -> Any:
    """Null-safe equality paired with a planner-friendly plain equality.

    Some planners (PostgreSQL, BigQuery) reject or refuse to hash/merge
    FULL OUTER JOINs whose condition is only ``IS NOT DISTINCT FROM`` —
    and the compiler combines measure leaves with FULL OUTER JOINs on
    null-safe key equality. Emit a conjunction instead:

    - a hash-joinable plain equality over text-normalized,
      NULL-coalesced operands (the planner's join clause), AND
    - the exact ``IS NOT DISTINCT FROM`` predicate (the filter).

    The first clause is implied by the second (equal values of one type
    render identical text; two NULLs both coalesce to the sentinel), so
    sentinel collisions can only produce candidate pairs that the exact
    predicate filters out — semantics are unchanged while the planner
    gets its joinable clause. ``text_cast_type`` is the dialect's text
    type (``TEXT`` on Postgres, ``STRING`` on BigQuery).
    """

    def _text_of(operand: Any) -> Any:
        return SqlCall("COALESCE", [SqlCast(operand, text_cast_type), SqlLiteral("__sr_null__")])

    return SqlBinary(
        SqlBinary(_text_of(left), "=", _text_of(right)),
        "AND",
        SqlBinary(left, "IS NOT DISTINCT FROM", right),
    )


def backslash_escaped_string_literal(value: str) -> str:
    """Quote ``value`` for dialects where ``\\`` escapes inside string literals.

    Snowflake and ClickHouse treat a backslash as introducing an escape
    sequence inside a single-quoted literal. Doubling only the quote is
    therefore not enough: a value ending in a backslash escapes the
    *closing* quote, so everything the caller supplied after it is parsed
    as SQL rather than as data.

    Backslashes are doubled before quotes so the doubling cannot be
    applied to a quote-escape this function introduced itself.
    """
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def backslash_quoted_string_literal(value: str) -> str:
    """Quote ``value`` where only a backslash escapes a quote: BigQuery reads ``''`` inside
    a literal as two literals (an error) and Spark as two concatenated ones (the quote is
    lost), so the quote is ``\\'`` and a backslash ``\\\\``."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


# An ISO date or naive timestamp, the text a TIMESTAMP literal reads.
_ISO_TEMPORAL = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?)?")


def _value_and_key_known(expr: Any, order_expr: Any) -> Any:
    """The rows a first or last value reads: its value and its order key both known. DuckDB's
    ``arg_min``/``arg_max``, the reference, skip a row where either is NULL."""
    known = SqlBinary(expr, "IS NOT", SqlLiteral(None))
    return SqlBinary(known, "AND", SqlBinary(order_expr, "IS NOT", SqlLiteral(None)))


def _null_where_null(expr: Any, value: Any) -> Any:
    """``value``, NULL where ``expr`` is NULL."""
    return SqlCase([SqlCaseWhen(SqlIsNull(expr), SqlLiteral(None))], else_expr=value)


def _round_half_away(value: Any) -> Any:
    """``ROUND(value)`` with a half rounded away from zero, as DuckDB rounds: the warehouse's own
    ROUND, moved one further from zero where it broke an exact tie toward zero. The value keeps
    the type ROUND gives it (a float stays a float, a decimal a decimal)."""
    rounded = SqlCall("ROUND", [value])
    size = SqlCall("ABS", [value])
    tie = SqlBinary(
        SqlBinary(SqlBinary(size, "-", SqlCall("FLOOR", [size])), "=", SqlLiteral(0.5)),
        "AND",
        SqlBinary(SqlCall("ABS", [rounded]), "<", size),
    )
    step = SqlCase(
        whens=[
            SqlCaseWhen(SqlBinary(tie, "AND", SqlBinary(value, ">", SqlLiteral(0))), SqlLiteral(1)),
            SqlCaseWhen(
                SqlBinary(tie, "AND", SqlBinary(value, "<", SqlLiteral(0))), SqlLiteral(-1)
            ),
        ],
        else_expr=SqlLiteral(0),
    )
    return SqlBinary(rounded, "+", step)
