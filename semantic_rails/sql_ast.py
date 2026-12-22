"""Typed SQL AST nodes that the compiler emits and the renderer consumes.

Defines :class:`SqlSelect`, :class:`SqlCte`, :class:`SqlJoin`,
:class:`SqlBinary`, :class:`SqlCall`, :class:`SqlCase`, …, plus the
``SQL_BINARY_OPERATORS`` whitelist that gates which operators the
renderer is allowed to emit. The compiler builds this tree;
:mod:`semantic_rails.renderer` turns it into the rendered SQL string.
Treating SQL as data — not as a string — is how the runtime stays
dialect-portable and inspectable.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from functools import cached_property
from typing import Any, Literal

from .errors import SemanticLayerError
from .sql_preparation import ParameterSlot

SQL_BINARY_OPERATORS = frozenset(
    {
        "!=",
        "*",
        "+",
        "-",
        "/",
        "<",
        "<=",
        # Spark SQL / ClickHouse null-safe equality operator, emitted by
        # those dialects' `null_safe_eq`.
        "<=>",
        "<>",
        "=",
        ">",
        ">=",
        "AND",
        "IS",
        "IS DISTINCT FROM",
        "IS NOT",
        "IS NOT DISTINCT FROM",
        "LIKE",
        "NOT LIKE",
        "OR",
    }
)
SQL_CAST_TYPE_NAMES = frozenset(
    {
        "BIGNUMERIC",
        "BIGINT",
        "BOOLEAN",
        "CHAR",
        "DATE",
        "DATETIME",
        "DECIMAL",
        "DOUBLE",
        "FLOAT",
        "FLOAT4",
        "FLOAT8",
        "FLOAT64",
        "INT64",
        "INTEGER",
        # PostgreSQL: a money's text read back (dialects.PostgresDialect.number_or_blank).
        "MONEY",
        "NUMBER",
        "NUMERIC",
        "STRING",
        "TEXT",
        "TIMESTAMP",
        "TIMESTAMPTZ",
        "TIMESTAMP WITH TIME ZONE",
        "TIMESTAMP_NTZ",
        "TIMESTAMP_LTZ",
        "VARCHAR",
    }
)
SQL_FUNCTION_NAMES = frozenset(
    {
        "ABS",
        # BigQuery: a blank of a column's own type, over no rows (_statements._answer._with_types).
        # Engine-only: the dialects' call_names keep it out of `call` expressions.
        "ANY_VALUE",
        # Trino/Athena percentile aggregate.
        "APPROX_PERCENTILE",
        # BigQuery percentile path (PERCENTILE_CONT is window-only there).
        "APPROX_QUANTILES",
        "ARG_MAX",
        "ARG_MIN",
        # ClickHouse arg-min/max (case-sensitive — see canonical map).
        "ARGMAX",
        "ARGMIN",
        "ARRAY_AGG",
        # A generated series of days, in Snowflake's, BigQuery's, Trino/Athena's and Databricks'
        # spellings. Engine-only: the dialects' call_names keep them out of `call` expressions.
        "ARRAY_GENERATE_RANGE",
        # Snowflake: a VARIANT's number as a float, blank for any other type
        # (dialects.SnowflakeDialect.number_or_blank).
        "AS_DOUBLE",
        "AVG",
        # A boolean group's lowest and highest value (dialects.SqlDialect.boolean_bounds).
        "BOOL_AND",
        "BOOL_OR",
        "BOOLAND_AGG",
        "BOOLOR_AGG",
        "CEIL",
        "CEILING",
        "COALESCE",
        "CONCAT",
        "CONVERT_TIMEZONE",
        "COUNT",
        # Snowflake's and BigQuery's native conditional-aggregate forms.
        "COUNT_IF",
        "COUNTIF",
        # Numbers the keys of several columns met by an unmatched count.
        "DENSE_RANK",
        # MotherDuck: the database the connection names (_profiler). Engine-only.
        "CURRENT_DATABASE",
        "DATE_ADD",
        "DATEADD",
        "DATEDIFF",
        "DATE_DIFF",
        # Postgres extraction (used to compose date_diff arithmetic).
        "DATE_PART",
        "DATE_TRUNC",
        # BigQuery DATETIME (naive timestamp) family. Bare DATETIME /
        # TIMESTAMP are the two-argument constructors BigQuery uses for
        # timezone conversion (it has no CONVERT_TIMEZONE).
        "DATETIME",
        "DATETIME_ADD",
        "DATETIME_DIFF",
        "DATETIME_TRUNC",
        "EQUAL_NULL",
        "EXP",
        "EXPLODE",
        "FLATTEN",
        "FLOOR",
        "GENERATE_DATE_ARRAY",
        "GENERATE_SERIES",
        "JSON_EXTRACT",
        "JSON_EXTRACT_STRING",
        "LAG",
        # BigQuery: a JSON number as a float, blank for a JSON value that is none
        # (dialects.BigQueryDialect.number_or_blank).
        "LAX_FLOAT64",
        "LEAD",
        "LEFT",
        "LENGTH",
        "LN",
        "LOG",
        "LOGICAL_AND",
        "LOGICAL_OR",
        "LOWER",
        "MAX",
        "MAX_BY",
        "MEDIAN",
        "MIN",
        "MIN_BY",
        # The current time and a value's physical type, on DuckDB and Postgres. Engine-only:
        # the dialects' call_names keep them out of `call` expressions.
        "NOW",
        "NULLIF",
        # Spark SQL exact percentile aggregate.
        "PERCENTILE",
        "PERCENTILE_CONT",
        "POWER",
        "PG_TYPEOF",
        "SYSTEM$TYPEOF",
        "TYPEOF",
        "TO_JSON",
        "TO_VARIANT",
        "SUBSTRING_INDEX",
        "UNIX_MICROS",
        "MAKE_DT_INTERVAL",
        "UNIX_DATE",
        "HOUR",
        "MINUTE",
        "MONTH",
        "QUARTER",
        "YEAR",
        # ClickHouse exact quantiles (case-sensitive — see canonical map).
        "QUANTILE_EXACT",
        "QUANTILE_EXACT_INCLUSIVE",
        "QUANTILE_CONT",
        "RANK",
        "REPLACE",
        "RIGHT",
        "ROUND",
        "ROW_NUMBER",
        "SEQUENCE",
        "SQRT",
        "SPLIT",
        "STRING_SPLIT",
        "STR_SPLIT",
        "SUBSTR",
        "SUBSTRING",
        "SUM",
        "SUM_IF",
        # BigQuery TIMESTAMP family / Spark SQL timestamp arithmetic.
        "TIMESTAMP",
        "TIMESTAMP_ADD",
        "TIMESTAMP_DIFF",
        "TIMESTAMP_TRUNC",
        "TIMESTAMPADD",
        "TIMESTAMPDIFF",
        # Timezone conversion, one spelling per dialect family:
        # DuckDB/Postgres `timezone(tz, ts)`, Trino/Athena
        # `at_timezone(with_timezone(ts, src), tgt)` and that zone's offset, ClickHouse
        # `toTimeZone(toDateTime(ts, src), tgt)` (case-sensitive — see
        # the canonical map below).
        "AT_TIMEZONE",
        "TIMEZONE",
        "TIMEZONE_HOUR",
        "TIMEZONE_MINUTE",
        "TO_DATE_TIME",
        # ClickHouse: a clock read as its wall time in the package's zone
        # (dialects.ClickHouseDialect.wall_time).
        "TO_DATE_TIME64",
        "TO_STRING",
        # ClickHouse: round()'s decimal scale made DuckDB's (dialects.ClickHouseDialect.round).
        "CAST",
        "REPLACE_REGEXP_ONE",
        # ClickHouse: a period's first day as a Date32, so a day from 1900 to 2299 keeps its
        # period (dialects.ClickHouseDialect.period_start).
        "TO_DATE32",
        "MAKE_DATE32",
        "TO_YEAR",
        "TO_MONTH",
        "TO_QUARTER",
        "TO_DAY_OF_WEEK",
        # ClickHouse: a moment or a period start ClickHouse cannot hold is refused, never
        # wrapped (ClickHouseDialect.wall_time, period_start).
        "TO_DAY_OF_YEAR",
        "ADD_DAYS",
        # ClickHouse: round and cast with DuckDB's value (ClickHouseDialect.round,
        # cast_call), a value read as a number or blank (number_or_blank) and an Enum or a
        # FixedString read as its text (as_text).
        "TO_DECIMAL256",
        "ROUND_BANKERS",
        "TO_FLOAT64_OR_NULL",
        "TO_STRING_CUT_TO_ZERO",
        "POSITION",
        "THROW_IF",
        # PostgreSQL: round(x, n) keeps a decimal's lesser scale, as DuckDB does.
        "SCALE",
        "LEAST",
        "TO_TIME_ZONE",
        # ClickHouse's name of a value's type, for a column's type in a reply. Engine-only: the
        # dialects' call_names keep it out of `call` expressions.
        "TO_TYPE_NAME",
        "TRIM",
        "UNNEST",
        "UPPER",
        "WITH_TIMEZONE",
    }
)
SQL_JOIN_TYPES = frozenset(
    {"CROSS", "FULL", "FULL OUTER", "INNER", "LEFT", "LEFT OUTER", "RIGHT", "RIGHT OUTER"}
)
SQL_SORT_DIRECTIONS = frozenset({"ASC", "DESC"})
SQL_SET_OPERATORS = frozenset({"UNION ALL"})
# ISOWEEK is BigQuery's Monday-start week token — the parity match for
# DuckDB/Postgres/Trino `date_trunc('week', …)` (all ISO-8601 Monday).
SQL_DATE_PARTS = frozenset(
    {"DAY", "WEEK", "ISOWEEK", "MONTH", "QUARTER", "YEAR", "HOUR", "MINUTE", "SECOND"}
)

_FUNCTION_CANONICAL_NAMES = {
    "ARG_MAX": "arg_max",
    "ARG_MIN": "arg_min",
    # ClickHouse built-ins are case-sensitive; keep their canonical case.
    "ARGMAX": "argMax",
    "ARGMIN": "argMin",
    "QUANTILE_EXACT": "quantileExact",
    "QUANTILE_EXACT_INCLUSIVE": "quantileExactInclusive",
    "TO_DATE_TIME": "toDateTime",
    "TO_DATE_TIME64": "toDateTime64",
    "TO_STRING": "toString",
    "REPLACE_REGEXP_ONE": "replaceRegexpOne",
    "TO_DATE32": "toDate32",
    "MAKE_DATE32": "makeDate32",
    "TO_YEAR": "toYear",
    "TO_MONTH": "toMonth",
    "TO_QUARTER": "toQuarter",
    "TO_DAY_OF_WEEK": "toDayOfWeek",
    "TO_DAY_OF_YEAR": "toDayOfYear",
    "ADD_DAYS": "addDays",
    "TO_DECIMAL256": "toDecimal256",
    "ROUND_BANKERS": "roundBankers",
    "TO_FLOAT64_OR_NULL": "toFloat64OrNull",
    "TO_STRING_CUT_TO_ZERO": "toStringCutToZero",
    "THROW_IF": "throwIf",
    "TO_TIME_ZONE": "toTimeZone",
    "TO_TYPE_NAME": "toTypeName",
}
_FUNCTION_CANONICAL_VALUES = frozenset(_FUNCTION_CANONICAL_NAMES.values())
_CAST_TYPE_RE = re.compile(
    r"^(?P<base>TIMESTAMP WITH TIME ZONE|[A-Z_][A-Z0-9_]*)(?:\((?P<args>\d+(?:,\d+)?)\))?$"
)
_WINDOW_FRAME_RE = re.compile(r"^ROWS BETWEEN (?:UNBOUNDED|\d+) PRECEDING AND CURRENT ROW$")


def _compact_token(value: str) -> str:
    return " ".join(str(value).strip().split())


def _invalid_sql_token(kind: str, value: object, allowed: frozenset[str] | None = None) -> None:
    details: dict[str, Any] = {"token_kind": kind, "token": str(value)}
    if allowed is not None:
        details["allowed"] = sorted(allowed)
    raise SemanticLayerError(
        "INVALID_EXPRESSION_AST", f"Unsafe SQL {kind} token: {value!r}", details=details
    )


def _normalize_keyword_token(kind: str, value: str, allowed: frozenset[str]) -> str:
    if value in allowed:  # already as the tree writes it
        return value
    normalized = _compact_token(value).upper()
    if normalized not in allowed:
        _invalid_sql_token(kind, value, allowed)
    return normalized


def normalize_sql_binary_operator(op: str) -> str:
    return _normalize_keyword_token("operator", op, SQL_BINARY_OPERATORS)


def normalize_sql_function_name(name: str) -> str:
    # Idempotence: already-canonical names (possibly case-sensitive, e.g.
    # ClickHouse's quantileExactInclusive) pass through unchanged so
    # re-normalizing a constructed node never rejects its own output.
    if name in _FUNCTION_CANONICAL_VALUES:
        return name
    normalized = _normalize_keyword_token("function", name, SQL_FUNCTION_NAMES)
    return _FUNCTION_CANONICAL_NAMES.get(normalized, normalized)


def normalize_sql_join_type(join_type: str) -> str:
    return _normalize_keyword_token("join", join_type, SQL_JOIN_TYPES)


def normalize_sql_sort_direction(direction: str) -> str:
    return _normalize_keyword_token("sort", direction, SQL_SORT_DIRECTIONS)


def normalize_sql_set_operator(operator: str) -> str:
    return _normalize_keyword_token("set operator", operator, SQL_SET_OPERATORS)


def normalize_sql_date_part(part: str) -> str:
    return _normalize_keyword_token("date part", part, SQL_DATE_PARTS)


def normalize_sql_cast_type_name(type_name: str) -> str:
    # Nullable targets preserve NULL on ClickHouse regardless of session settings.
    nullable = re.fullmatch(
        r"Nullable\((Float64|Int64|String|Date32|DateTime|DateTime64\(6\)|DECIMAL\(\d+,\d+\))\)",
        type_name,
    )
    if nullable:
        return type_name
    normalized = _compact_token(type_name).upper()
    normalized = re.sub(r"\s*\(\s*", "(", normalized)
    normalized = re.sub(r"\s*,\s*", ",", normalized)
    normalized = re.sub(r"\s*\)\s*", ")", normalized)
    match = _CAST_TYPE_RE.fullmatch(normalized)
    if match is None or match.group("base") not in SQL_CAST_TYPE_NAMES:
        _invalid_sql_token("cast", type_name, SQL_CAST_TYPE_NAMES)
    return normalized


def normalize_sql_window_frame(frame: str) -> str:
    if not frame:
        return ""
    normalized = _compact_token(frame).upper()
    if _WINDOW_FRAME_RE.fullmatch(normalized) is None:
        _invalid_sql_token("window frame", frame)
    return normalized


@dataclass(frozen=True)
class SqlIdentifier:
    parts: list[str]


@dataclass(frozen=True)
class SqlLiteral:
    value: Any
    # Date or timestamp text compared with a clock or date column, which a warehouse whose
    # comparisons don't coerce text spells with its type (``SqlDialect.temporal_literal``).
    temporal: bool = False


@dataclass(frozen=True)
class SqlParameter:
    """A positional ``?`` that the runtime binds per request; never a value."""

    slot: ParameterSlot


@dataclass(frozen=True)
class SqlCall:
    name: str
    args: list[SqlExpr] = field(default_factory=list)
    distinct: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", normalize_sql_function_name(self.name))


@dataclass(frozen=True)
class SqlBinary:
    left: SqlExpr
    op: str
    right: SqlExpr

    def __post_init__(self) -> None:
        object.__setattr__(self, "op", normalize_sql_binary_operator(self.op))
        if (
            self.op in {"IS", "IS NOT"}
            and isinstance(self.right, SqlLiteral)
            and not (self.right.value is None or isinstance(self.right.value, bool))
        ):
            raise SemanticLayerError(
                "INVALID_QUERY",
                f"expression: op '{self.op}' accepts only NULL, TRUE or FALSE",
                details={"path": "expression", "op": self.op},
            )
        if self.op in _NULL_LITERAL_GUARDED_OPS and (
            is_null_literal(self.left) or is_null_literal(self.right)
        ):
            raise SemanticLayerError(
                "INVALID_EXPRESSION_AST",
                "A null literal is tested with IS NULL or IS NOT NULL, never compared",
            )


# The most arguments a boolean's SQL joins one after another; a longer one joins its two halves,
# so the SQL nests with the logarithm of a boolean's width rather than the width.
CHAIN_WIDTH = 16


def boolean_chain(op: str, args: Sequence[SqlExpr]) -> SqlExpr:
    """``args`` (one or more) joined by ``op`` (``AND`` or ``OR``): one after another, as SQL reads
    ``a AND b AND c``, up to ``CHAIN_WIDTH`` of them, else its two halves joined, nested as deep
    as the base-2 logarithm of their count."""
    if len(args) > CHAIN_WIDTH:
        middle = (len(args) + 1) // 2
        return SqlBinary(boolean_chain(op, args[:middle]), op, boolean_chain(op, args[middle:]))
    current = args[0]
    for arg in args[1:]:
        current = SqlBinary(current, op, arg)
    return current


@dataclass(frozen=True)
class SqlLike:
    """``fold(expr) [NOT] LIKE fold(pattern)``, both sides folded by the dialect's one lowercase
    function; ``\\`` escapes ``%``, ``_`` and itself in ``pattern``. ``as_text`` reads ``expr``
    through the dialect's cast to text first (an id stored as a number or a UUID)."""

    expr: SqlExpr
    pattern: str
    negated: bool = False
    as_text: bool = False


@dataclass(frozen=True)
class SqlLikeOf:
    """0.4.0: ``fold(expr) [NOT] LIKE fold(pattern) ESCAPE '\\'``, the pattern an expression: a text
    word of a caller's row condition against a bound value. The pattern escapes ``%``, ``_`` and
    ``\\`` in the value itself, as ``like_pattern`` does for a text in quotes, so the value is
    matched literally."""

    expr: SqlExpr
    pattern: SqlExpr
    negated: bool = False


@dataclass(frozen=True)
class SqlIn:
    expr: SqlExpr
    values: list[SqlExpr]
    negated: bool = False

    def __post_init__(self) -> None:
        if not self.values:
            raise SemanticLayerError(
                "INVALID_EXPRESSION_AST", "IN expressions require at least one value"
            )


@dataclass(frozen=True)
class SqlDatePart:
    part: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "part", normalize_sql_date_part(self.part))


@dataclass(frozen=True)
class SqlInterval:
    value: SqlExpr
    unit: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "unit", normalize_sql_date_part(self.unit))


@dataclass(frozen=True)
class SqlExists:
    query: SqlSelect
    negated: bool = False


@dataclass(frozen=True)
class SqlInQuery:
    """``expr IN (SELECT …)``: an uncorrelated subquery returning one column."""

    expr: SqlExpr
    query: SqlSelect


@dataclass(frozen=True)
class SqlIsNull:
    expr: SqlExpr


@dataclass(frozen=True)
class SqlCaseWhen:
    condition: SqlExpr
    result: SqlExpr


@dataclass(frozen=True)
class SqlCase:
    whens: list[SqlCaseWhen]
    else_expr: SqlExpr | None = None


@dataclass(frozen=True)
class SqlCast:
    expr: SqlExpr
    type_name: str
    # TRY_CAST: blank where the value has no such reading, the type pair included on DuckDB;
    # Snowflake takes only a string.
    try_cast: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "type_name", normalize_sql_cast_type_name(self.type_name))


@dataclass(frozen=True)
class SqlCollate:
    """``expr COLLATE "<collation>"`` (PostgreSQL): a text compared by code point."""

    expr: SqlExpr
    collation: str


@dataclass(frozen=True)
class SqlOrderTerm:
    expr: SqlExpr
    direction: str = "ASC"

    def __post_init__(self) -> None:
        object.__setattr__(self, "direction", normalize_sql_sort_direction(self.direction))


@dataclass(frozen=True)
class SqlWindow:
    function: SqlExpr
    partition_by: list[SqlExpr] = field(default_factory=list)
    order_by: list[SqlOrderTerm] = field(default_factory=list)
    frame: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame", normalize_sql_window_frame(self.frame))


@dataclass(frozen=True)
class SqlWithinGroup:
    function: SqlExpr
    order_by: list[SqlOrderTerm] = field(default_factory=list)


@dataclass(frozen=True)
class SqlCallWithOrder:
    """Aggregate call with function-internal ORDER BY (and optional LIMIT):
    ``name(args [IGNORE NULLS] ORDER BY … [LIMIT n])``. Used by dialects without
    MIN_BY/ARG_MIN — Postgres ``array_agg(x ORDER BY y)``, BigQuery
    ``ARRAY_AGG(x IGNORE NULLS ORDER BY y LIMIT 1)``."""

    call: SqlCall
    order_by: list[SqlOrderTerm] = field(default_factory=list)
    limit: int | None = None
    ignore_nulls: bool = False


@dataclass(frozen=True)
class SqlAggregateFilter:
    """``call FILTER (WHERE where)``: an aggregate that reads only the rows ``where`` keeps."""

    call: SqlExpr
    where: SqlExpr


_INDEX_WRAPPERS = frozenset({"", "OFFSET", "ORDINAL", "SAFE_OFFSET"})


@dataclass(frozen=True)
class SqlIndexAccess:
    """Array subscript: ``expr[index]``, or BigQuery's ``expr[OFFSET(index)]`` /
    ``expr[ORDINAL(index)]`` / ``expr[SAFE_OFFSET(index)]`` (NULL out of bounds)."""

    expr: SqlExpr
    index: SqlExpr
    wrapper: str = ""

    def __post_init__(self) -> None:
        normalized = _compact_token(self.wrapper).upper()
        if normalized not in _INDEX_WRAPPERS:
            _invalid_sql_token("index wrapper", self.wrapper, _INDEX_WRAPPERS)
        object.__setattr__(self, "wrapper", normalized)


@dataclass(frozen=True)
class SqlParameterizedCall:
    """Parameterized aggregate call — ClickHouse combinator syntax:
    ``name(params)(args)`` (e.g. ``quantileExactInclusive(0.5)(x)``)."""

    name: str
    params: list[SqlExpr] = field(default_factory=list)
    args: list[SqlExpr] = field(default_factory=list)

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", normalize_sql_function_name(self.name))


@dataclass(frozen=True)
class SqlJsonExtract:
    expr: SqlExpr
    path: list[str] = field(default_factory=list)
    as_text: bool = True


@dataclass(frozen=True)
class SqlNamedArg:
    name: str
    value: SqlExpr


SqlExpr = (
    SqlIdentifier
    | SqlLiteral
    | SqlParameter
    | SqlCall
    | SqlBinary
    | SqlLike
    | SqlLikeOf
    | SqlIn
    | SqlDatePart
    | SqlInterval
    | SqlExists
    | SqlInQuery
    | SqlIsNull
    | SqlCase
    | SqlCast
    | SqlCollate
    | SqlWindow
    | SqlWithinGroup
    | SqlCallWithOrder
    | SqlAggregateFilter
    | SqlIndexAccess
    | SqlParameterizedCall
    | SqlJsonExtract
    | SqlNamedArg
)


@dataclass(frozen=True)
class SqlTableRef:
    name: str
    alias: str = ""
    distinct: tuple[str, ...] = ()  # physical projection, before any outer expressions


@dataclass(frozen=True)
class SqlTableFunction:
    name: str
    args: list[SqlExpr] = field(default_factory=list)
    named_args: list[SqlNamedArg] = field(default_factory=list)
    alias: str = ""
    columns: list[str] = field(default_factory=list)
    lateral: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", normalize_sql_function_name(self.name))


SqlFrom = SqlTableRef | SqlTableFunction


@dataclass(frozen=True)
class SqlField:
    expression: SqlExpr
    alias: str


@dataclass(frozen=True)
class SqlJoin:
    join_type: str
    table: SqlFrom
    on: SqlExpr | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "join_type", normalize_sql_join_type(self.join_type))


@dataclass(frozen=True)
class SqlOrder:
    expression: SqlExpr
    direction: str
    nulls_last: bool = False
    # The collation the key sorts by: "C" for a text key on PostgreSQL, so text sorts by code
    # point there as elsewhere; None keeps the warehouse's own.
    collation: str | None = None
    # With a collation: False when the key may not be text (a plain column; the package holds no
    # types). PostgreSQL then sorts by the key cast to text when it is text, then by the key
    # itself, so no column type fails.
    text_known: bool = True
    # ClickHouse: a key that may be an Enum sorts by its text first, as every other text does,
    # then by the key itself, so no column type fails.
    enum_as_text: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "direction", normalize_sql_sort_direction(self.direction))


@dataclass(frozen=True)
class SqlSelect:
    select: list[SqlField]
    from_table: SqlFrom | None = None
    joins: list[SqlJoin] = field(default_factory=list)
    where: list[SqlExpr] = field(default_factory=list)
    group_by: list[SqlExpr] = field(default_factory=list)
    having: list[SqlExpr] = field(default_factory=list)
    qualify: list[SqlExpr] = field(default_factory=list)
    order_by: list[SqlOrder] = field(default_factory=list)
    limit: int | None = None
    # Rows the statement skips before its first (engine-only: a page of `values`).
    offset: int | None = None
    ctes: list[SqlCte] = field(default_factory=list)
    distinct: bool = False
    observation_scan: bool = False  # Engine-only coverage/observation scan, filter every read.


@dataclass(frozen=True)
class SqlCte:
    name: str
    query: SqlQuery


@dataclass(frozen=True)
class SqlSetQuery:
    operator: str
    queries: list[SqlSelect]

    def __post_init__(self) -> None:
        object.__setattr__(self, "operator", normalize_sql_set_operator(self.operator))


SqlQuery = SqlSelect | SqlSetQuery


# The comparisons under which SqlBinary refuses a null literal: only IS / IS NOT may hold one.
_NULL_LITERAL_GUARDED_OPS = frozenset({"=", "!=", "<>", "<", "<=", ">", ">=", "LIKE", "NOT LIKE"})

# The filter words the 0.4.0 lowering writes (`_statements/_lower.py`, `_values.py`), each with
# the shape of value it takes: one value or a list (is, not), one value (the ranges), text (the
# text words) or true and false (missing). "Unknown" is SQL NULL: `not` and the `not_` text words
# keep the rows whose value is unknown; every other word drops them.
_VALUE_SHAPES = {
    "is": "scalar_or_list",
    "not": "scalar_or_list",
    "gt": "scalar",
    "gte": "scalar",
    "lt": "scalar",
    "lte": "scalar",
    "contains": "text",
    "starts_with": "text",
    "ends_with": "text",
    "not_contains": "text",
    "not_starts_with": "text",
    "not_ends_with": "text",
    "missing": "boolean",
}
COMPARISON_SQL = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
NEGATED_WORDS = frozenset({"not", "not_contains", "not_starts_with", "not_ends_with"})
LIKE_ESCAPE = "\\"


def like_pattern(word: str, text: str) -> str:
    """The LIKE pattern for a text word (its ``not_`` form negates the match): literal text,
    ``%``/``_``/``\\`` escaped, with ``%`` on the side or sides the word leaves open. The SQL folds
    its case, as the column's, so both fold alike."""
    escaped = (
        text.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    shape = word.removeprefix("not_")
    return f"{'' if shape == 'starts_with' else '%'}{escaped}{'' if shape == 'ends_with' else '%'}"


def _invalid_value(path: str, message: str, hint: str) -> SemanticLayerError:
    return SemanticLayerError(
        "INVALID_QUERY",
        f"{path}: {message}",
        details={
            "path": path,
            "recovery_hints": [{"code": "USE_FILTER_VALUE_SHAPE", "message": hint}],
        },
    )


def _check_strings(value: Any, path: str) -> None:
    """Refuse, at its path, a string anywhere in ``value`` that holds NUL or a lone surrogate:
    no warehouse reads either as text, and a lone surrogate is not UTF-8. The first such string
    in the order ``value`` is written is the one refused."""
    stack: list[tuple[Any, str]] = [(value, path)]
    while stack:
        item, at = stack.pop()
        if isinstance(item, str):
            bad = next((ch for ch in item if ch == "\x00" or "\ud800" <= ch <= "\udfff"), None)
            if bad is not None:
                raise SemanticLayerError(
                    "INVALID_QUERY",
                    f"{at}: holds U+{ord(bad):04X}, which no warehouse reads as text",
                    details={
                        "path": at,
                        "code_point": f"U+{ord(bad):04X}",
                        "recovery_hints": [{"code": "FIX_QUERY_CALL", "message": "Remove it."}],
                    },
                )
        elif isinstance(item, Mapping):
            pairs: list[tuple[Any, str]] = []
            for key, part in item.items():
                inner = f"{at}.{key}" if at else str(key)
                pairs.extend(((key, inner), (part, inner)))
            stack.extend(reversed(pairs))
        elif isinstance(item, (list, tuple)):
            stack.extend(
                (part, f"{at}[{index}]") for index, part in reversed(list(enumerate(item)))
            )


def _is_scalar(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool))


def _filter_value(word: str, value: Any) -> Any:
    """The value ``word`` compares with: null, a list where one value is due, an item of a list
    that is not a string, a number or a boolean, and text another word's shape refuses are
    refused. A one-item list is the same value as its item for ``is`` and ``not``."""
    path = "where.value"
    _check_strings(value, path)
    shape = _VALUE_SHAPES[word]
    if shape == "boolean":
        if not isinstance(value, bool):
            raise _invalid_value(
                path,
                "'missing' takes true or false",
                "missing: true keeps rows with no value; missing: false keeps rows with one.",
            )
        return value
    if value is None:
        raise _invalid_value(
            path,
            f"'{word}' cannot compare against null",
            'To keep rows with no value write {"op": "missing", "value": true}.',
        )
    if isinstance(value, (list, tuple)):
        if shape != "scalar_or_list":
            raise _invalid_value(
                path,
                f"'{word}' compares against one value, got a list",
                "Pass one value, or use 'is' / 'not' with a list.",
            )
        items = list(value)
        for index, item in enumerate(items):
            if item is None:
                raise _invalid_value(
                    f"{path}[{index}]",
                    "a list holds no null",
                    'For rows with no value add {"op": "missing", "value": true}.',
                )
            if not _is_scalar(item):
                raise _invalid_value(
                    f"{path}[{index}]", "list items are strings, numbers or booleans", ""
                )
        return items[0] if len(items) == 1 else items
    if not _is_scalar(value):
        raise _invalid_value(
            path,
            "a filter value is a string, number or boolean",
            "Compute a threshold in its own query and pass the number here.",
        )
    if shape == "text" and not isinstance(value, str):
        raise _invalid_value(path, f"'{word}' takes text", "Pass the text to look for.")
    if shape == "text":
        from .grammar import _UNSTABLE_CASE_LETTERS

        found = sorted({letter for letter in value if letter in _UNSTABLE_CASE_LETTERS})
        if found:
            raise _invalid_value(
                path,
                f"{' '.join(found)} folds to lower case differently on different warehouses (by "
                "the next letter, or into a letter of another length), so no text word reads it",
                'Match the exact values with {"op": "is", "value": [...]}, which values lists.',
            )
    return value


def build_filter_condition(
    expr: SqlExpr,
    word: str,
    value: Any,
    *,
    temporal: bool = False,
    as_text: bool = False,
) -> SqlExpr:
    """The SQL condition for a filter word of the 0.4.0 lowering and its value.

    ``is`` / ``not`` with null test for a blank (``missing``); with an empty list they hold for
    no row (``is``) or every row (``not``). ``not`` keeps rows whose value is unknown:
    ``(x <> v OR x IS NULL)``, the portable form on every dialect. The text words are
    case-insensitive literal matches, and their ``not_`` forms keep unknown rows the same way.
    ``temporal`` says the field is a date or timestamp, so its text values are temporal
    literals. ``as_text`` says the field is an id, which a text word reads through a cast to its
    text; every other word compares it as stored.
    """

    def literal(item: Any) -> SqlLiteral:
        return SqlLiteral(item, temporal=temporal and isinstance(item, str))

    if word not in _VALUE_SHAPES:
        raise ValueError(f"{word!r} is not a filter word")
    if value is None and word in {"is", "not"}:
        word, value = "missing", word == "is"
    elif not (word == "is" and isinstance(value, bool)):
        if word in {"is", "not"} and isinstance(value, (list, tuple)) and not value:
            value = []
        else:
            value = _filter_value(word, value)
    if word == "missing":
        return SqlIsNull(expr=expr) if value else SqlBinary(expr, "IS NOT", SqlLiteral(None))
    if word in {"is", "not"}:
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        if not values:
            # Membership in no values: vacuously false (is) or true (not).
            return SqlLiteral(word == "not")
        literals: list[SqlExpr] = [literal(item) for item in values]
        if word == "is":
            return (
                SqlBinary(expr, "=", literals[0]) if len(literals) == 1 else SqlIn(expr, literals)
            )
        differs = (
            SqlBinary(expr, "<>", literals[0])
            if len(literals) == 1
            else SqlIn(expr, literals, negated=True)
        )
        return SqlBinary(differs, "OR", SqlIsNull(expr=expr))
    if word in COMPARISON_SQL:
        return SqlBinary(expr, COMPARISON_SQL[word], literal(value))
    negated = word in NEGATED_WORDS
    like = SqlLike(expr, like_pattern(word, str(value)), negated, as_text=as_text)
    return SqlBinary(like, "OR", SqlIsNull(expr=expr)) if negated else like


def is_null_literal(expr: object) -> bool:
    return isinstance(expr, SqlLiteral) and expr.value is None


def build_negation(arg: SqlExpr) -> SqlExpr:
    """``NOT arg`` as ``FALSE = arg`` (no unary-NOT node), which has the same truth table.

    The arg goes on the right so the renderer parenthesizes it (``FALSE = (x > y)``); chained
    comparisons are non-associative in Snowflake/Postgres. ``NOT NULL`` is a boolean
    NULL expression, distinct from an authored null literal for comparison lowering.
    """
    if is_null_literal(arg):
        return SqlCast(SqlLiteral(None), "BOOLEAN")
    return SqlBinary(SqlLiteral(False), "=", arg)


_FIELD_NAMES: dict[type, tuple[str, ...] | None] = {}


def field_names(node: Any) -> tuple[str, ...] | None:
    """The names of a dataclass instance's fields, in order, read once for its class; None for
    anything else, a class included. The tree walks ask it for every node they visit."""
    cls = type(node)
    if cls not in _FIELD_NAMES:
        _FIELD_NAMES[cls] = tuple(f.name for f in fields(cls)) if is_dataclass(cls) else None
    return _FIELD_NAMES[cls]


def sql_nodes(node: Any, *, descend_into_queries: bool = True) -> Iterator[Any]:
    """Every node of a SQL AST, parents first, found generically so no node type can hide a
    read. An explicit stack keeps each node's cost constant however deep it sits. When walking
    an expression with ``descend_into_queries=False``, subqueries keep their own name scope."""
    stack = [node]
    while stack:
        node = stack.pop()
        if isinstance(node, list | tuple):
            stack.extend(reversed(node))
        elif (names := field_names(node)) is not None:
            yield node
            if descend_into_queries or not isinstance(node, SqlSelect):
                stack.extend(getattr(node, name) for name in reversed(names))


def relation_names(query: Any) -> set[str]:
    """Every CTE, table and alias name in ``query``, at any depth, in lower case, so that a new
    one is like none of them."""
    found: set[str] = set()
    for node in sql_nodes(query):
        if isinstance(node, SqlTableRef):
            # a table's schema or database too, which a CTE of that name would hide
            found |= {node.name, node.alias, *node.name.split(".")}
        elif isinstance(node, SqlCte):
            found.add(node.name)
    return {name.lower() for name in found}


# ---------------------------------------------------------------- the statements of one call
# What build_statements returns and render_statement gives back.
Purpose = Literal[
    "comparison_types",
    "answer",
    "page",
    "rows_total",
    "column_summaries",
    "total",
    "data_through",
    "unmatched",
]


@dataclass(frozen=True)
class Statement:
    """One statement of a call."""

    purposes: frozenset[Purpose]  # what it is run for; one statement may serve several
    tree: Any  # an SqlQuery
    # total: the value columns it totals, and the per columns whose members it counts;
    # data_through: the measures whose data_through it reads; else empty.
    about: tuple[str, ...] = ()
    # Lineage only: a statement that serves several parts, each feeding its own result columns
    # (the counts of the for entries), gives each part's own query and the
    # columns it feeds; its reads then feed those columns and not ``about``.
    parts: tuple[tuple[Any, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class StatementSet:
    """Every statement one call would run."""

    answer: Any  # an SqlSelect: the reply's sql, with ORDER BY, no LIMIT, no OFFSET
    column_names: tuple[str, ...]  # the result columns' names, in the order of answer.select
    statements: tuple[Statement, ...]  # every statement that runs, in the order it runs
    before_show: SqlSelect | None = None  # original grain, full column lineage and summary order

    @cached_property
    def governed_names(self) -> tuple[str, ...]:
        if self.before_show is None:
            return self.column_names
        return tuple(f.alias for f in self.before_show.select)


@dataclass(frozen=True)
class RenderedStatement:
    """One statement's text for one warehouse, and its placeholders in text order."""

    sql: str
    parameters: tuple[Any, ...]  # one ParameterSlot per placeholder
    # (the name in the text, the name written) where the warehouse cannot hold the written one
    column_mapping: tuple[tuple[str, str], ...] = ()
