"""semantic_rails.grammar: the one-line grammar, and governed runtime aggregation on its trees.

Implements the package grammar, every form; governed runtime aggregation, its rules and the
non-additive grouping rule; and the spellings the compiler lowers. Its boundary is `parse`,
`print_tree`, `classify_measure`, `names_in`, `check_formula`, the parsed tree, `Governance` and
`MeasureFacts`.

The parser is written with pyparsing. SLayer's grammar
(`slayer/core/syntax.py`, MIT) was read and not ported: it is a SQL grammar of some 4,000 lines,
and this one is small and closed. No code of it is here.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from decimal import Decimal
from typing import Any, Literal, NoReturn, cast

import pyparsing as pp

from semantic_rails.refusal import Instead, Refusal
from semantic_rails.shapes import Grain, MeasureClass

Form = Literal[
    "measure_line",  # a measure's line                         -> MeasureLine
    "row_value",  # a derived: value                         -> RowValue
    "metric_line",  # a metric file's line                     -> MetricLine
    "call_formula",  # a composition in a call                  -> Formula
    "condition",  # a condition                              -> Condition
    "row_condition",  # a caller's RowCondition.where          -> Condition, every value a Parameter
    "for_entry",  # a for: entry                             -> ForEntry
    "reference",  # a by entry, a chain, a clock as listed   -> Reference
    "order_entry",  # an order entry                           -> OrderEntry
    "period",  # a period literal                         -> Period
    "key_columns",  # the left of a key line: "a + b"          -> tuple[str, ...]
    "key_line",  # "<kind> <entity>[ as <role>]"            -> KeySpec
    "link_key",  # "a -> b", "a <-> b"                      -> LinkKey
    "route_key",  # "<model> -> <entity>"                    -> RouteKey
    "route_value",  # "through x.y[ as r]", "as r"             -> RouteValue
]


class GrammarError(ValueError):
    code: str  # the error's code
    problem: str  # what is wrong, plain words
    fix: str  # the accepted form, as a line to write
    text: str  # the text that was being read
    position: int  # 0-based offset in text where reading stopped

    def __init__(self, code: str, problem: str, fix: str, text: str, position: int) -> None:
        super().__init__(f"{code}: {problem}")
        self.code = code
        self.problem = problem
        self.fix = fix
        self.text = text
        self.position = max(0, min(position, len(text)))


# ---------------------------------------------------------------- the parsed tree
CmpOp = Literal["=", "!=", "<", "<=", ">", ">="]


@dataclass(frozen=True)
class ChainStep:
    name: str  # an entity, a role, an attribute, a dimension, a column or a clock
    any: bool = False  # written any(<name>)


@dataclass(frozen=True)
class Reference:  # a name with its way: status, account.plan, user.account.plan, any(user).country
    steps: tuple[ChainStep, ...]  # in the order written; the parser does not know what each names


@dataclass(frozen=True)
class Lit:  # a literal
    kind: Literal["text", "number", "boolean", "null", "period"]
    value: (
        str | int | Decimal | bool | None
    )  # text without its quotes; a period as written ("2026-06-30");
    # a number written without a point is an int (6), with one a Decimal
    # (Decimal("0.9")), never a float


@dataclass(frozen=True)
class Parameter:  # :name, in a caller's row condition only
    name: str  # without the colon


@dataclass(frozen=True)
class CallNode:  # one of the closed calls of a row value, in lower case
    name: str  # "substr", "date_trunc", "cast", "coalesce", ...
    args: tuple[RowValue, ...]  # a quoted unit, grain or type is a Lit of kind text


@dataclass(frozen=True)
class If:  # if(condition, a, b)
    condition: Condition
    then: RowValue
    otherwise: RowValue


@dataclass(frozen=True)
class Arithmetic:  # + - * /, in a row value and in a formula
    op: Literal["+", "-", "*", "/"]
    left: Any  # a RowValue in a row value, a Formula in a formula
    right: Any


@dataclass(frozen=True)
class Negative:  # -x
    operand: Any


@dataclass(frozen=True)
class Comparison:  # name cmp literal
    name: Reference
    op: CmpOp
    value: Lit | Parameter


@dataclass(frozen=True)
class InList:  # name in (...), name not in (...)
    name: Reference
    values: tuple[Lit | Parameter, ...]
    negated: bool = False


@dataclass(frozen=True)
class IsNull:  # name is null, name is not null
    name: Reference
    negated: bool = False


@dataclass(frozen=True)
class TextMatch:  # name contains 'x', starts_with, ends_with; "not" is a Not around it
    name: Reference
    word: Literal["contains", "starts_with", "ends_with"]
    text: str | Parameter


@dataclass(frozen=True)
class And:
    args: tuple[Condition, ...]  # two or more; "a and b and c" is one node of three


@dataclass(frozen=True)
class Or:
    args: tuple[Condition, ...]


@dataclass(frozen=True)
class Not:
    arg: Condition


@dataclass(frozen=True)
class MeasureLine:
    function: Literal[
        "count",
        "count_distinct",
        "sum",
        "avg",
        "min",
        "max",
        "median",
        "percentile",
        "last",
        "first",
    ]
    argument: Any  # None for count(); a Reference for count_distinct (entity, role, chain
    # or dimension: the loader decides which); otherwise a RowValue
    p: Decimal | None  # percentile only
    where: Condition | None
    by: Reference | None  # the clock, as the table lists it
    unit: str | None  # after "as"


@dataclass(frozen=True)
class NameRef:  # a measure or a metric by name, with an optional extra row condition
    name: str
    where: Condition | None = None


@dataclass(frozen=True)
class Statistic:  # stat(formula[ per target]); percentile(formula[ per target], p)
    stat: Literal["sum", "avg", "min", "max", "median", "percentile"]
    input: Any  # a Formula
    per: (
        Reference | str | None
    )  # an entity, role or chain as a Reference; a grain word as a plain string; None: row level
    p: Decimal | None


@dataclass(frozen=True)
class TimeFunction:  # ytd, qtd, mtd, running, previous, rolling
    function: Literal["ytd", "qtd", "mtd", "running", "previous", "rolling"]
    input: Any  # a Formula
    count: int | None = None  # previous(m, 1 year) -> 1; rolling(m, 7 days) -> 7
    unit: Grain | None = None  # in the singular
    over_all_time: bool = False  # running(m over all time)


@dataclass(frozen=True)
class Share:  # share(m), share(m across <by column>)
    input: Any
    across: Reference | None = None


@dataclass(frozen=True)
class Conversion:  # conversion(base, converted per <entity>, within <n> <unit>);
    base: str
    converted: str
    per: str
    count: int
    unit: Literal["minute", "hour", "day", "week", "month", "quarter", "year"]


@dataclass(frozen=True)
class DistinctCount:  # count_distinct(<dimension>), composed in a call only
    dimension: Reference


@dataclass(frozen=True)
class MetricLine:  # formula [ as unit ]
    formula: Any
    unit: str | None


@dataclass(frozen=True)
class Period:  # a period literal
    text: str  # as written: "2026", "2026-Q1", "2026-06", "2026-06-30"
    size: Literal["year", "quarter", "month", "day"]
    first_day: dt.date
    last_day: dt.date  # included


@dataclass(frozen=True)
class ForEntry:  # <entity> with <measure> | (<measure> where ...) <cmp> <number> [scope]
    entity: str
    measure: str  # a measure or a metric
    op: CmpOp
    number: int | Decimal
    where: Condition | None  # on the rows the measure counts
    scope: Any  # None (nothing written), "window", "all_time", or a Period


@dataclass(frozen=True)
class OrderEntry:  # "<result column> [asc|desc]"
    column: str
    descending: bool


@dataclass(frozen=True)
class KeySpec:  # the value of a key line
    kind: Literal["primary", "unique", "foreign"]
    entity: str
    role: str | None


@dataclass(frozen=True)
class LinkKey:  # the key of a links: line
    source: str
    target: str
    arrow: Literal["->", "<->"]


@dataclass(frozen=True)
class RouteKey:  # the key of a routes: line
    model: str
    entity: str


@dataclass(frozen=True)
class RouteValue:  # the value of a routes: line
    through: tuple[str, ...]  # every name between, in order; empty for a bare "as <role>"
    as_role: str | None


RowValue = Reference | Lit | CallNode | If | Arithmetic | Negative

Condition = Comparison | InList | IsNull | TextMatch | And | Or | Not

Formula = (
    Lit
    | NameRef
    | Statistic
    | TimeFunction
    | Share
    | Conversion
    | DistinctCount
    | Arithmetic
    | Negative
)

Tree = (
    MeasureLine
    | MetricLine
    | RowValue
    | Formula
    | Condition
    | ForEntry
    | OrderEntry
    | Period
    | KeySpec
    | LinkKey
    | RouteKey
    | RouteValue
    | tuple
)


# ---------------------------------------------------------------- governed aggregation
@dataclass(frozen=True)
class Governance:
    measure_class: MeasureClass
    allows: frozenset[str]  # the Operation names with at least one allowed form, after allow:
    across_groups: bool  # may the bare measure be added up across groups
    across_periods: bool  # and across periods


@dataclass(frozen=True)
class MeasureFacts:  # what check_formula needs to know about one measure
    name: str
    governance: Governance
    primary_entity: (
        str | None
    )  # the entity of its model's primary key line; None when the model has none
    snapshot_of: str | None  # the entity of its model's snapshot:; None when it has none
    snapshot_every: str | None  # that snapshot's every column
    internal: bool


# ---------------------------------------------------------------- the words of the grammar
GRAINS: tuple[str, ...] = ("day", "week", "month", "quarter", "year")
_GRAIN_RANK = {grain: rank for rank, grain in enumerate(GRAINS)}
_TIME_UNITS = {g: g for g in GRAINS} | {g + "s": g for g in GRAINS}  # unit_of_time
_CONVERSION_UNITS = _TIME_UNITS | {
    "minute": "minute",
    "minutes": "minute",
    "hour": "hour",
    "hours": "hour",
}
_DIFF_UNITS = ("minute", "hour", "day", "week", "month", "quarter", "year")  # date_diff, date_add

# The closed list of calls of a row value, with each call's form
_ROW_CALL_FORMS: dict[str, str] = {
    "abs": "abs(x)",
    "ceil": "ceil(x)",
    "ceiling": "ceiling(x)",
    "floor": "floor(x)",
    "exp": "exp(x)",
    "ln": "ln(x)",
    "sqrt": "sqrt(x)",
    "log": "log(x)",
    "round": "round(x) or round(x, n), n a whole number",
    "power": "power(x, y)",
    "coalesce": "coalesce(a, b, ...), two or more values",
    "nullif": "nullif(a, b)",
    "concat": "concat(a, b, ...), two or more values",
    "length": "length(t)",
    "lower": "lower(t)",
    "upper": "upper(t)",
    "trim": "trim(t)",
    "replace": "replace(t, from, to)",
    "substr": "substr(t, start) or substr(t, start, length)",
    "substring": "substring(t, start) or substring(t, start, length)",
    "date_diff": "date_diff('<unit>', start, end), the unit one of 'minute', 'hour', 'day', 'week', "
    "'month', 'quarter', 'year'",
    "date_trunc": "date_trunc('<grain>', x), the grain one of 'day', 'week', 'month', 'quarter', 'year'",
    "date_add": "date_add('<unit>', n, date), the unit one of 'minute', 'hour', 'day', 'week', "
    "'month', 'quarter', 'year'",
    "cast": "cast(x, '<type>'), the type one of 'double', 'integer', 'bigint', 'varchar', "
    "'decimal(p,s)'",
    "if": "if(condition, a, b)",
}
ROW_CALLS: tuple[str, ...] = tuple(_ROW_CALL_FORMS)
_ONE_ARG = {
    "abs",
    "ceil",
    "ceiling",
    "floor",
    "exp",
    "ln",
    "sqrt",
    "log",
    "length",
    "lower",
    "upper",
    "trim",
}

MEASURE_FUNCTIONS: tuple[str, ...] = (
    "count", "count_distinct", "sum", "avg", "min", "max", "median", "percentile", "last", "first",
)  # fmt: skip
_MEASURE_FORMS = (
    "count(), count_distinct(<entity or dimension>), sum(x), avg(x), min(x), max(x), median(x), "
    "percentile(x, p), last(column), first(column)"
)
_STATS = ("sum", "avg", "min", "max", "median")  # the statistics written stat(...)
_POINT_STATS = ("avg", "min", "max", "median", "percentile")  # "stat" in the class table
_SUMMING = ("ytd", "qtd", "mtd", "running", "rolling")  # the summing time functions
_TIME_FUNCTIONS = ("ytd", "qtd", "mtd", "running", "previous", "rolling")
FORMULA_FUNCTIONS: tuple[str, ...] = (
    *_STATS,
    "percentile",
    *_TIME_FUNCTIONS,
    "share",
    "conversion",
)
_FORMULA_FORMS: dict[str, str] = {
    **{s: f"{s}(<formula>) or {s}(<formula> per <entity or grain>)" for s in _STATS},
    "percentile": "percentile(<formula>, p) or percentile(<formula> per <entity or grain>, p), "
    "p from 0 to 1",
    "ytd": "ytd(<formula>)",
    "qtd": "qtd(<formula>)",
    "mtd": "mtd(<formula>)",
    "running": "running(<formula>) or running(<formula> over all time)",
    "previous": "previous(<formula>) or previous(<formula>, <n> <unit>), such as "
    "previous(emails_sent, 1 year)",
    "rolling": "rolling(<formula>, <n> <unit>), such as rolling(emails_sent, 7 days)",
    "share": "share(<formula>) or share(<formula> across <by column>)",
    "conversion": "conversion(<base>, <converted> per <entity>, within <n> <unit>), such as "
    "conversion(sessions, orders per customer, within 7 days)",
    "count_distinct": "count_distinct(<dimension>), such as count_distinct(status)",
}
_CAST_TYPES = ("double", "integer", "bigint", "varchar")

# The words of the grammar may not be used as a name
RESERVED: frozenset[str] = frozenset(
    {
        "where",
        "by",
        "as",
        "per",
        "and",
        "or",
        "not",
        "in",
        "is",
        "null",
        "true",
        "false",
        "with",
        "within",
        "across",
        "over",
        "contains",
        "starts_with",
        "ends_with",
        "like",
        "ilike",
    }  # fmt: skip
    | set(ROW_CALLS)
    | set(MEASURE_FUNCTIONS)
    | set(FORMULA_FUNCTIONS)
    | set(GRAINS)
)

# The currency codes of as <unit> are the active ISO 4217 codes of currencies in circulation, in
# lower case.
_CURRENCIES = frozenset(
    [
        "aed",
        "afn",
        "all",
        "amd",
        "aoa",
        "ars",
        "aud",
        "awg",
        "azn",
        "bam",
        "bbd",
        "bdt",
        "bhd",
        "bif",
        "bmd",
        "bnd",
        "bob",
        "brl",
        "bsd",
        "btn",
        "bwp",
        "byn",
        "bzd",
        "cad",
        "cdf",
        "chf",
        "clp",
        "cny",
        "cop",
        "crc",
        "cup",
        "cve",
        "czk",
        "djf",
        "dkk",
        "dop",
        "dzd",
        "egp",
        "ern",
        "etb",
        "eur",
        "fjd",
        "fkp",
        "gbp",
        "gel",
        "ghs",
        "gip",
        "gmd",
        "gnf",
        "gtq",
        "gyd",
        "hkd",
        "hnl",
        "htg",
        "huf",
        "idr",
        "ils",
        "inr",
        "iqd",
        "irr",
        "isk",
        "jmd",
        "jod",
        "jpy",
        "kes",
        "kgs",
        "khr",
        "kmf",
        "kpw",
        "krw",
        "kwd",
        "kyd",
        "kzt",
        "lak",
        "lbp",
        "lkr",
        "lrd",
        "lsl",
        "lyd",
        "mad",
        "mdl",
        "mga",
        "mkd",
        "mmk",
        "mnt",
        "mop",
        "mru",
        "mur",
        "mvr",
        "mwk",
        "mxn",
        "myr",
        "mzn",
        "nad",
        "ngn",
        "nio",
        "nok",
        "npr",
        "nzd",
        "omr",
        "pab",
        "pen",
        "pgk",
        "php",
        "pkr",
        "pln",
        "pyg",
        "qar",
        "ron",
        "rsd",
        "rub",
        "rwf",
        "sar",
        "sbd",
        "scr",
        "sdg",
        "sek",
        "sgd",
        "shp",
        "sle",
        "sos",
        "srd",
        "ssp",
        "stn",
        "svc",
        "syp",
        "szl",
        "thb",
        "tjs",
        "tmt",
        "tnd",
        "top",
        "try",
        "ttd",
        "twd",
        "tzs",
        "uah",
        "ugx",
        "usd",
        "uyu",
        "uzs",
        "ved",
        "ves",
        "vnd",
        "vuv",
        "wst",
        "xaf",
        "xcd",
        "xcg",
        "xof",
        "xpf",
        "yer",
        "zar",
        "zmw",
        "zwg",
    ]
)
UNITS: frozenset[str] = frozenset({"percent", "ratio", "count", "number"}) | _CURRENCIES

# 0.3.8's UNSTABLE_CASE_LETTERS (its filter words): letters different warehouses fold differently
_UNSTABLE_CASE_RANGES = (
    (0x00DF, 0x00DF), (0x0130, 0x0131), (0x019B, 0x019B), (0x023A, 0x023A), (0x023E, 0x0240),
    (0x0250, 0x0252), (0x025C, 0x025C), (0x0261, 0x0261), (0x0264, 0x0266), (0x026A, 0x026C),
    (0x0271, 0x0271), (0x027D, 0x027D), (0x0282, 0x0282), (0x0287, 0x0287), (0x029D, 0x029E),
    (0x0307, 0x0307), (0x03A3, 0x03A3), (0x03C2, 0x03C3), (0x10A0, 0x10C5), (0x10C7, 0x10C7),
    (0x10CD, 0x10CD), (0x1C89, 0x1C8A), (0x1D7D, 0x1D7D), (0x1E9E, 0x1E9E), (0x2126, 0x2126),
    (0x212A, 0x212B), (0x2132, 0x2132), (0x214E, 0x214E), (0x2160, 0x217F), (0x2183, 0x2184),
    (0x24B6, 0x24E9), (0x2C00, 0x2C70), (0x2C72, 0x2C73), (0x2C75, 0x2C76), (0x2C7E, 0x2CE3),
    (0x2CEB, 0x2CEE), (0x2CF2, 0x2CF3), (0x2D00, 0x2D25), (0x2D27, 0x2D27), (0x2D2D, 0x2D2D),
    (0xA78D, 0xA78D), (0xA7AA, 0xA7AE), (0xA7B0, 0xA7B2), (0xA7C0, 0xA7C1), (0xA7C5, 0xA7C5),
    (0xA7CB, 0xA7CD), (0xA7D0, 0xA7D1), (0xA7D6, 0xA7DC), (0x10570, 0x1057A), (0x1057C, 0x1058A),
    (0x1058C, 0x10592), (0x10594, 0x10595), (0x10597, 0x105A1), (0x105A3, 0x105B1),
    (0x105B3, 0x105B9), (0x105BB, 0x105BC), (0x10D50, 0x10D65), (0x10D70, 0x10D85),
)  # fmt: skip
_UNSTABLE_CASE_LETTERS = frozenset(
    chr(point) for low, high in _UNSTABLE_CASE_RANGES for point in range(low, high + 1)
)

# What a warehouse cannot take, from 0.3.8's dialects (dialects.py): call names, date_diff units,
# and decimal casts
_NO_CALLS = {"clickhouse": frozenset({"trim"})}
_DIFF_UNITS_DROPPED = {
    "snowflake": frozenset({"week"}),
    "bigquery": frozenset({"week"}),
    "clickhouse": frozenset({"week"}),
    "athena": frozenset(_DIFF_UNITS),
}
_NO_DECIMAL_CAST = frozenset({"bigquery"})

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_NAME_RULE = re.compile(r"[a-z][a-z0-9_]*")
_COLUMN_RULE = re.compile(_IDENT)
_MAX_DEPTH = 24  # brackets inside brackets; a deeper text is refused before it is read
# nodes inside nodes: a + b + ... folds to the left, one level for each operator, and the
# printer and the checker walk a tree level by level, so a deeper tree is refused by parse
_MAX_TREE_DEPTH = 120

# What each form reads, for the fix of a text the grammar cannot read
_FORM_SHAPES: dict[str, str] = {
    "measure_line": "<function>(...)[ where <condition>][ by <clock>][ as <unit>], such as "
    "count() where status = 'delivered'",
    "row_value": "a column, a number, a 'text', true, false, a call such as if(condition, a, b), "
    "or + - * / over them",
    "metric_line": "<formula>[ as <unit>], such as emails_delivered / emails_sent as percent",
    "call_formula": "a formula over defined names and earlier new names, such as "
    "emails_sent / sending_accounts",
    "condition": "<name> <comparison> <literal>, joined by and, or, not, such as status = 'delivered'",
    "row_condition": "<name> <comparison> :<parameter>, such as region = :region",
    "for_entry": "<entity> with <measure> <comparison> <number>, or <entity> with (<measure> where "
    "<condition>) <comparison> <number>, then [ over window | over all time | over <period>], such "
    "as account with (users where country = 'US') > 0",
    "reference": "a name, or a chain of names joined by dots, such as account.plan or any(user).country",
    "order_entry": "<result column>[ asc | desc], such as emails_sent desc",
    "period": "a period literal: 2026, 2026-Q1, 2026-06 or 2026-06-30; a week is written as its first day",
    "key_columns": "a column, or columns joined by +, such as currency + rate_date",
    "key_line": "<kind> <entity>[ as <role>], the kind primary, unique or foreign, such as "
    "foreign user as owner",
    "link_key": "<entity> -> <entity> or <entity> <-> <entity>",
    "route_key": "<model> -> <entity>",
    "route_value": "through <name>[.<name>...][ as <role>], or as <role>",
}


# ---------------------------------------------------------------- small helpers
def _fail(code: str, problem: str, fix: str, text: str, position: int) -> NoReturn:
    raise GrammarError(code, problem, fix, text, position)


def _number(raw: str) -> int | Decimal:
    """A number as written. One too long for Python's whole-number text conversion is kept as a
    Decimal of the same digits, so no text of a call or a package makes the reader raise; it
    reaches the warehouse as written."""
    whole = "." not in raw and len(raw.lstrip("-")) <= _LONGEST_WHOLE
    return int(raw) if whole else Decimal(raw)


# The most digits a whole number is read with as an int: Python's own default bound on converting
# text to int and back (4,300), less a margin.
_LONGEST_WHOLE = 4000


def _show_number(value: int | Decimal) -> str:
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def _period(text: str) -> Period | None:
    """The period a literal names, or None when it names none."""
    found = re.fullmatch(r"(\d{4})(?:-(?:Q(\d)|(\d{2})(?:-(\d{2}))?))?", text)
    if not found:
        return None
    year, quarter, month, day = found.groups()
    try:
        if quarter is not None:
            q = int(quarter)
            if not 1 <= q <= 4:
                return None
            first = dt.date(int(year), 3 * q - 2, 1)
            last = _month_end(int(year), 3 * q)
            return Period(text, "quarter", first, last)
        if day is not None:
            one = dt.date(int(year), int(month), int(day))
            return Period(text, "day", one, one)
        if month is not None:
            first = dt.date(int(year), int(month), 1)
            return Period(text, "month", first, _month_end(int(year), int(month)))
        return Period(text, "year", dt.date(int(year), 1, 1), dt.date(int(year), 12, 31))
    except ValueError:
        return None


def _month_end(year: int, month: int) -> dt.date:
    after = dt.date(year + 1, 1, 1) if month == 12 else dt.date(year, month + 1, 1)
    return after - dt.timedelta(days=1)


def _check_name(name: str, what: str, text: str, position: int) -> str:
    """A name an author invents, not a word of the grammar."""
    if name in RESERVED:
        _fail(
            "reserved_word",
            f"{name} is a word of the grammar and cannot be used as {what}.",
            f"use another name for the {what}, such as {name}_name",
            text,
            position,
        )
    if not _NAME_RULE.fullmatch(name):
        _fail(
            "bad_name",
            f"{name} is not a valid name for {what}.",
            f"write the {what} in lower-case letters, digits and _, starting with a letter, such as "
            f"{re.sub(r'[^a-z0-9_]', '_', name.lower()).lstrip('_0123456789') or 'name'}",
            text,
            position,
        )
    return name


def _function_list(names: Sequence[str]) -> str:
    return ", ".join(f"{name}(...)" for name in names)


# ---------------------------------------------------------------- the grammar, built once
@dataclass(frozen=True)
class _Word:
    """A bare grammar word where a call's argument is due: date_trunc(month, x)."""

    word: str
    position: int


@dataclass(frozen=True)
class _Tail:
    """The part of a condition after its name."""

    kind: str
    position: int
    a: Any = None
    b: Any = None


def _named(toks: pp.ParseResults, name: str) -> Any:
    """The one value a results name holds, or None when the text left it out."""
    if name not in toks:
        return None
    value = toks[name]
    while isinstance(value, pp.ParseResults):
        value = value[0]
    return value


def _kw(word: str) -> pp.ParserElement:
    return pp.Keyword(word)


def _skw(word: str) -> pp.ParserElement:
    return pp.Suppress(pp.Keyword(word))


_LP = pp.Suppress("(")
_RP = pp.Suppress(")")
_COMMA = pp.Suppress(",")


def _not_reserved(s: str, loc: int, toks: pp.ParseResults) -> bool:
    return str(toks[0]) not in RESERVED


def _name() -> pp.ParserElement:
    return pp.Regex(_IDENT).add_condition(_not_reserved)


def _quoted() -> pp.ParserElement:
    return pp.Regex(r'"[^"\x00\n]+"').set_parse_action(lambda s, loc, toks: toks[0][1:-1])


def _reference() -> pp.ParserElement:
    any_step = (_skw("any") + _LP + _name() + _RP).set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]), any=True)
    )
    plain_step = (_name() | _quoted()).set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]))
    )
    step = any_step | plain_step
    return (step + pp.ZeroOrMore(pp.Suppress(".") + step)).set_parse_action(
        lambda s, loc, toks: Reference(tuple(toks))
    )


def _text_value(s: str, loc: int, toks: pp.ParseResults) -> Lit:
    return Lit("text", str(toks[0])[1:-1].replace("''", "'"))


def _text() -> pp.ParserElement:
    return pp.Regex(r"'(?:[^']|'')*'").set_parse_action(_text_value)


def _unsigned_number() -> pp.ParserElement:
    return pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(
        lambda s, loc, toks: Lit("number", _number(str(toks[0])))
    )


def _signed_number() -> pp.ParserElement:
    return pp.Regex(r"-?\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(
        lambda s, loc, toks: Lit("number", _number(str(toks[0])))
    )


def _period_value(s: str, loc: int, toks: pp.ParseResults) -> Period:
    raw = str(toks[0])
    period = _period(raw)
    if period is None:
        _fail(
            "unknown_word",
            f"{raw} is not a period literal the grammar can read.",
            _FORM_SHAPES["period"],
            s,
            loc,
        )
    return period


def _period_literal() -> pp.ParserElement:
    """A period literal: a year, a quarter, a month or a day."""
    return pp.Regex(r"\d{4}(?:-(?:Q\d|\d{2}(?:-\d{2})?))?(?![A-Za-z0-9_.\-])").set_parse_action(
        _period_value
    )


def _dated_literal() -> pp.ParserElement:
    """A date or period literal in a condition (it has a dash; a bare year is a number)."""
    return pp.Regex(r"\d{4}-(?:Q\d|\d{2}(?:-\d{2})?)(?![A-Za-z0-9_.\-])").set_parse_action(
        lambda s, loc, toks: Lit("period", _period_value(s, loc, toks).text)
    )


def _parameter() -> pp.ParserElement:
    return pp.Regex(r":" + _IDENT).set_parse_action(
        lambda s, loc, toks: Parameter(str(toks[0])[1:])
    )


def _like_fix(name: str, negated: bool, pattern: str) -> str:
    """The one text word the pattern means, or all three where it fits none."""
    lead = "not " if negated else ""
    for word, shape in (
        ("contains", r"%([^%_\\]+)%"),
        ("starts_with", r"([^%_\\]+)%"),
        ("ends_with", r"%([^%_\\]+)"),
    ):
        found = re.fullmatch(shape, pattern)
        if found and not any(letter in _UNSTABLE_CASE_LETTERS for letter in found.group(1)):
            quoted = found.group(1).replace("'", "''")
            return f"{lead}{name} {word} '{quoted}'"
    return (
        f"write {lead}{name} contains 'x', {lead}{name} starts_with 'x' or {lead}{name} ends_with 'x', "
        f"or list the exact values with {name} in ('a', 'b')"
    )


def _build_atom(s: str, loc: int, toks: pp.ParseResults) -> Any:
    name: Reference = toks[0]
    tail: _Tail = toks[1]
    shown = _print_reference(name)
    if any(step.any for step in name.steps):
        _fail(
            "unknown_word",
            "any() is for by only; a condition cannot read many members as one.",
            # the for form
            "filter entities in for: account with (users where country = 'US') > 0",
            s,
            loc,
        )
    if tail.kind == "cmp":
        return Comparison(name, tail.a, tail.b)
    if tail.kind == "in":
        return InList(name, tuple(tail.b), negated=tail.a)
    if tail.kind == "is":
        return IsNull(name, negated=tail.a)
    if tail.kind == "like":
        pattern = tail.b.value if isinstance(tail.b, Lit) else ""
        _fail(
            "like_refused",
            "like and ilike are not in the grammar; a text word says what a pattern says.",
            _like_fix(shown, tail.a, str(pattern)),
            s,
            tail.position,
        )
    text = tail.b
    if isinstance(text, Lit):
        letters = sorted({c for c in str(text.value) if c in _UNSTABLE_CASE_LETTERS})
        if letters:
            _fail(
                "text_word_letter",
                f"{' '.join(letters)} folds to lower case differently on different warehouses, so "
                f"{tail.a} cannot read it.",
                f"match the exact values with {shown} in ('...')",
                s,
                tail.position,
            )
        text = str(text.value)
    return TextMatch(name, tail.a, text)


def _fold_logic(kind: type[And] | type[Or]) -> Callable[[str, int, pp.ParseResults], Any]:
    def fold(s: str, loc: int, toks: pp.ParseResults) -> Any:
        if len(toks) == 1:
            return toks[0]
        args: list[Any] = []
        for item in toks:
            args.extend(item.args if isinstance(item, kind) else (item,))
        return kind(tuple(args))

    return fold


def _conditions(value: pp.ParserElement, text_value: pp.ParserElement) -> pp.ParserElement:
    """A condition, with `value` the right side a comparison takes."""
    cond = pp.Forward()
    cmp_op = pp.Regex(r"!=|<=|>=|=|<|>")
    cmp_tail = (cmp_op + value).set_parse_action(
        lambda s, loc, toks: _Tail("cmp", loc, str(toks[0]), toks[1])
    )
    in_tail = (
        pp.Optional(_kw("not")) + _skw("in") + _LP + pp.Group(pp.DelimitedList(value)) + _RP
    ).set_parse_action(lambda s, loc, toks: _Tail("in", loc, len(toks) == 2, list(toks[-1])))
    is_tail = (_skw("is") + pp.Optional(_kw("not")) + _skw("null")).set_parse_action(
        lambda s, loc, toks: _Tail("is", loc, len(toks) == 1)
    )
    text_tail = (
        (_kw("contains") | _kw("starts_with") | _kw("ends_with")) + text_value
    ).set_parse_action(lambda s, loc, toks: _Tail("text", loc, str(toks[0]), toks[1]))
    like_tail = (
        pp.Optional(_kw("not")) + (_kw("like") | _kw("ilike")) + pp.Optional(_text())
    ).set_parse_action(
        lambda s, loc, toks: _Tail(
            "like", loc, str(toks[0]) == "not", toks[-1] if isinstance(toks[-1], Lit) else None
        )
    )
    atom = pp.Forward()
    core = (_reference() + (cmp_tail | in_tail | is_tail | text_tail | like_tail)).set_parse_action(
        _build_atom
    )
    negated = (_skw("not") + atom).set_parse_action(lambda s, loc, toks: Not(toks[0]))
    atom <<= negated | (_LP + cond + _RP) | core
    conjunction = (atom + pp.ZeroOrMore(_skw("and") + atom)).set_parse_action(_fold_logic(And))
    cond <<= (conjunction + pp.ZeroOrMore(_skw("or") + conjunction)).set_parse_action(
        _fold_logic(Or)
    )
    return cond


_LITERAL = (
    _dated_literal()
    | _signed_number()
    | _text()
    | _kw("true").set_parse_action(lambda s, loc, toks: Lit("boolean", True))
    | _kw("false").set_parse_action(lambda s, loc, toks: Lit("boolean", False))
)
_CONDITION = _conditions(_LITERAL, _text())
_ROW_CONDITION = _conditions(_parameter(), _parameter())


def _fold_arithmetic(s: str, loc: int, toks: pp.ParseResults) -> Any:
    node = toks[0]
    for index in range(1, len(toks), 2):
        node = Arithmetic(str(toks[index]), node, toks[index + 1])  # type: ignore[arg-type]
    return node


def _arithmetic(operand: pp.ParserElement, whole: pp.Forward) -> pp.ParserElement:
    """+ - * / with their precedence, and a leading minus: formula, term and factor of 5.3."""
    unary = pp.Forward()
    unary <<= (pp.Suppress("-") + unary).set_parse_action(
        lambda s, loc, toks: Negative(toks[0])
    ) | operand
    term = (unary + pp.ZeroOrMore(pp.one_of("* /") + unary)).set_parse_action(_fold_arithmetic)
    return (term + pp.ZeroOrMore(pp.one_of("+ -") + term)).set_parse_action(_fold_arithmetic)


# ---- row values
def _bad_call(name: str, problem: str, s: str, loc: int) -> NoReturn:
    _fail("bad_call", f"{name}(...) {problem}", _ROW_CALL_FORMS[name], s, loc)


def _row_arg(value: Any, name: str, s: str, loc: int) -> Any:
    """An argument that must be a row value (null is allowed as a call's argument)."""
    if isinstance(value, _Word):
        _fail(
            "reserved_word",
            f"{value.word} is a word of the grammar; a column of that name is written in double quotes.",
            f'write "{value.word}", or give the column another name with derived:',
            s,
            value.position,
        )
    if isinstance(value, Condition):
        _bad_call(name, "takes a value here, not a condition.", s, loc)
    return value


def _quoted_word(value: Any, name: str, accepted: Sequence[str], s: str, loc: int) -> str:
    if not (isinstance(value, Lit) and value.kind == "text" and value.value in accepted):
        _bad_call(name, f"takes {', '.join(repr(a) for a in accepted)} in quotes first.", s, loc)
    return str(value.value)


def _whole(value: Any) -> bool:
    return isinstance(value, Lit) and value.kind == "number" and isinstance(value.value, int)


def _build_call(s: str, loc: int, toks: pp.ParseResults) -> Any:
    name = str(toks[0])
    args = list(toks[1:])
    if name not in _ROW_CALL_FORMS:
        fix = f"use one of the calls the grammar has: {_function_list(ROW_CALLS)}"
        if name.lower() == "try_cast":
            fix = f"write cast(x, '<type>') in place of try_cast. {fix}"
        _fail("unknown_function", f"{name}(...) is not a call the grammar has.", fix, s, loc)
    count = len(args)
    if name == "if":
        if count != 3:
            _bad_call(name, f"takes a condition and two values, not {count} arguments.", s, loc)
        if not isinstance(args[0], Condition):
            _bad_call(name, "takes a condition first.", s, loc)
        return If(args[0], _row_arg(args[1], name, s, loc), _row_arg(args[2], name, s, loc))
    if name in _ONE_ARG or name in ("power", "nullif", "replace"):
        wanted = 1 if name in _ONE_ARG else {"power": 2, "nullif": 2, "replace": 3}[name]
        if count != wanted:
            _bad_call(name, f"takes {wanted} arguments, not {count}.", s, loc)
    elif name in ("coalesce", "concat"):
        if count < 2:
            _bad_call(name, "takes two or more values.", s, loc)
    elif name == "round":
        if count not in (1, 2) or (count == 2 and not _whole(args[1])):
            _bad_call(name, "takes a value and, optionally, a whole number.", s, loc)
    elif name in ("substr", "substring"):
        if count not in (2, 3):
            _bad_call(name, f"takes 2 or 3 arguments, not {count}.", s, loc)
        if any(isinstance(a, Lit) and a.kind == "number" and not _whole(a) for a in args[1:]):
            _bad_call(name, "counts from a whole number.", s, loc)
    elif name in ("date_diff", "date_add"):
        if count != 3:
            _bad_call(name, f"takes 3 arguments, not {count}.", s, loc)
        _quoted_word(args[0], name, _DIFF_UNITS, s, loc)
        if (
            name == "date_add"
            and isinstance(args[1], Lit)
            and args[1].kind == "number"
            and not _whole(args[1])
        ):
            _bad_call(name, "adds a whole number of units.", s, loc)
        return CallNode(
            name, (args[0], _row_arg(args[1], name, s, loc), _row_arg(args[2], name, s, loc))
        )
    elif name == "date_trunc":
        if count != 2:
            _bad_call(name, f"takes 2 arguments, not {count}.", s, loc)
        _quoted_word(args[0], name, GRAINS, s, loc)
        return CallNode(name, (args[0], _row_arg(args[1], name, s, loc)))
    elif name == "cast":
        if count != 2:
            _bad_call(name, f"takes 2 arguments, not {count}.", s, loc)
        target = args[1]
        if not (
            isinstance(target, Lit) and target.kind == "text" and _cast_type(str(target.value))
        ):
            _bad_call(name, "takes one of its types in quotes second.", s, loc)
        return CallNode(name, (_row_arg(args[0], name, s, loc), target))
    return CallNode(name, tuple(_row_arg(a, name, s, loc) for a in args))


def _cast_type(text: str) -> bool:
    if text in _CAST_TYPES:
        return True
    found = re.fullmatch(r"decimal\((\d+),(\d+)\)", text.replace(" ", ""))
    if found is None:
        return False
    return 1 <= int(found.group(1)) <= 38 and 0 <= int(found.group(2)) <= int(found.group(1))


def _call_fallback(place: str, allow_distinct: bool = False) -> pp.ParserElement:
    """A name before "(" that no form of this place reads: unknown_function, or bad_call for a
    function this place has whose arguments are not in its form."""

    def refuse(s: str, loc: int, toks: pp.ParseResults) -> NoReturn:
        name = str(toks[0])
        if place == "row":
            if name in _ROW_CALL_FORMS:
                _bad_call(name, "is not written in its form.", s, loc)
            _build_call(s, loc, toks)
        if place == "measure":
            if name == "count":
                inner = re.match(
                    r"count\s*\(\s*(?:distinct\s+)?(" + _IDENT + r"(?:\." + _IDENT + r")*)", s[loc:]
                )
                target = inner.group(1) if inner and inner.group(1) not in RESERVED else "<entity>"
                _fail(
                    "count_takes_nothing",
                    f"count() takes nothing in the brackets. For the number of different "
                    f"{target}s write count_distinct({target}).",
                    f"count(), or count_distinct({target})",
                    s,
                    loc,
                )
            if name in MEASURE_FUNCTIONS:
                _fail(
                    "bad_call",
                    f"{name}(...) is not written in its form.",
                    f"write a measure line as one of: {_MEASURE_FORMS}",
                    s,
                    loc,
                )
            extra = (
                " A time function belongs to a metric or a call."
                if name in FORMULA_FUNCTIONS
                else ""
            )
            _fail(
                "unknown_function",
                f"{name}(...) is not a function of a measure line.{extra}",
                f"use one of: {_MEASURE_FORMS}",
                s,
                loc,
            )
        if name in _FORMULA_FORMS and (name != "count_distinct" or allow_distinct):
            _fail(
                "bad_call",
                f"{name}(...) is not written in its form.",
                f"write {_FORMULA_FORMS[name]}",
                s,
                loc,
            )
        if name == "count_distinct":
            inner = re.match(r"count_distinct\s*\((.*?)\)", s[loc:])
            target = inner.group(1).strip() if inner else "<dimension>"
            _fail(
                "unknown_function",
                "A metric cannot compose count_distinct(...); a distinct count is a measure.",
                f"write the measure line count_distinct({target}) in the dimension's model, and name "
                "that measure here",
                s,
                loc,
            )
        names = list(FORMULA_FUNCTIONS) + (["count_distinct"] if allow_distinct else [])
        _fail(
            "unknown_function",
            f"{name}(...) is not a function of a formula.",
            f"use one of: {_function_list(names)}",
            s,
            loc,
        )

    return (pp.Regex(_IDENT) + pp.FollowedBy("(")).set_parse_action(refuse)


def _row_value() -> pp.ParserElement:
    row = pp.Forward()
    bare_word = (
        pp.Regex(_IDENT)
        .add_condition(lambda s, loc, toks: str(toks[0]) in RESERVED)
        .set_parse_action(lambda s, loc, toks: _Word(str(toks[0]), loc))
    )
    null = _kw("null").set_parse_action(lambda s, loc, toks: Lit("null", None))
    argument = _CONDITION | row | null | bare_word
    call = (
        pp.Regex(_IDENT) + _LP + pp.Optional(pp.DelimitedList(argument)) + _RP
    ).set_parse_action(_build_call)
    column = (_name() | _quoted()).set_parse_action(
        lambda s, loc, toks: Reference((ChainStep(str(toks[0])),))
    )
    operand = (
        _unsigned_number()
        | _text()
        | _kw("true").set_parse_action(lambda s, loc, toks: Lit("boolean", True))
        | _kw("false").set_parse_action(lambda s, loc, toks: Lit("boolean", False))
        | call
        | _call_fallback("row")
        | column
        | (_LP + row + _RP)
    )
    row <<= _arithmetic(operand, row)
    return row


_ROW = _row_value()


def _unit() -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> str:
        unit = str(toks[0])
        if unit not in UNITS:
            _fail(
                "unknown_unit",
                f"{unit} is not a unit.",
                "write as percent, as ratio, as count, as number, or as a lower-case currency code "
                "such as as usd",
                s,
                loc,
            )
        return unit

    return _skw("as") + pp.Regex(_IDENT).set_parse_action(check)("unit")


# ---- the measure line
def _measure_line() -> pp.ParserElement:
    def p_value(s: str, loc: int, toks: pp.ParseResults) -> Decimal:
        value = Decimal(str(toks[0]))
        if not 0 <= value <= 1:
            _fail(
                "bad_call",
                f"percentile takes p from 0 to 1, not {toks[0]}.",
                "percentile(x, p), such as percentile(latency_ms, 0.9)",
                s,
                loc,
            )
        return value

    def one_column(s: str, loc: int, toks: pp.ParseResults) -> MeasureLine:
        ref: Reference = toks[1]
        if len(ref.steps) != 1 or ref.steps[0].any:
            _fail(
                "bad_call",
                f"{toks[0]}(...) takes one column of this table.",
                _MEASURE_FORMS,
                s,
                loc,
            )
        return MeasureLine(toks[0], ref, None, None, None, None)

    def distinct(s: str, loc: int, toks: pp.ParseResults) -> MeasureLine:
        ref: Reference = toks[0]
        if any(step.any for step in ref.steps):
            _fail(
                "unknown_word",
                "any() is for by only; a measure counts each member once by one way.",
                f"count_distinct({ref.steps[-1].name})",
                s,
                loc,
            )
        return MeasureLine("count_distinct", ref, None, None, None, None)

    p = pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(p_value)
    aggregate = (
        (_skw("count") + _LP + _RP).set_parse_action(
            lambda s, loc, toks: MeasureLine("count", None, None, None, None, None)
        )
        | (_skw("count_distinct") + _LP + _reference() + _RP).set_parse_action(distinct)
        | (pp.one_of(list(_STATS), as_keyword=True) + _LP + _ROW + _RP).set_parse_action(
            lambda s, loc, toks: MeasureLine(toks[0], toks[1], None, None, None, None)
        )
        | (_skw("percentile") + _LP + _ROW + _COMMA + p + _RP).set_parse_action(
            lambda s, loc, toks: MeasureLine("percentile", toks[0], toks[1], None, None, None)
        )
        | ((_kw("last") | _kw("first")) + _LP + _reference() + _RP).set_parse_action(one_column)
        | _call_fallback("measure")
    )
    line = (
        aggregate("aggregate")
        + pp.Optional(_skw("where") + _CONDITION("where"))
        + pp.Optional(_skw("by") + _reference()("by"))
        + pp.Optional(_unit())
    )

    def build(s: str, loc: int, toks: pp.ParseResults) -> MeasureLine:
        base: MeasureLine = _named(toks, "aggregate")
        return MeasureLine(
            base.function,
            base.argument,
            base.p,
            _named(toks, "where"),
            _named(toks, "by"),
            _named(toks, "unit"),
        )

    return line.set_parse_action(build)


# ---- formulas
def _count_of(function: str) -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> int:
        raw = str(toks[0])
        if "." in raw or len(raw) > _LONGEST_WHOLE or int(raw) <= 0:
            _fail(
                "bad_call",
                f"{function} counts a whole number of units greater than 0, not {raw}.",
                f"write {_FORMULA_FORMS[function]}",
                s,
                loc,
            )
        return int(raw)

    return pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(check)


def _unit_of(function: str, units: Mapping[str, str]) -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> str:
        word = str(toks[0])
        if word not in units:
            _fail(
                "bad_call",
                f"{word} is not a unit {function} takes.",
                f"write {_FORMULA_FORMS[function]}, the unit one of {', '.join(sorted(set(units.values()), key=_unit_rank))}",
                s,
                loc,
            )
        return units[word]

    return pp.Regex(_IDENT).set_parse_action(check)


def _unit_rank(unit: str) -> int:
    return ("minute", "hour", *GRAINS).index(unit)


def _per_target() -> pp.ParserElement:
    def no_any(s: str, loc: int, toks: pp.ParseResults) -> Reference:
        ref: Reference = toks[0]
        if any(step.any for step in ref.steps):
            _fail(
                "unknown_word",
                "per any(...) is refused: any() is for by only.",
                "per <entity>, per <role>, per <chain> or per <grain>, such as per account",
                s,
                loc,
            )
        return ref

    grain = pp.one_of(list(GRAINS), as_keyword=True).set_parse_action(
        lambda s, loc, toks: str(toks[0])
    )
    return _skw("per") + (grain | _reference().add_parse_action(no_any))


def _formula(allow_distinct: bool) -> pp.ParserElement:
    formula = pp.Forward()
    per = pp.Optional(_per_target()("per"))
    p = pp.Regex(r"\d+(?:\.\d+)?(?![A-Za-z0-9_.])")

    def statistic(s: str, loc: int, toks: pp.ParseResults) -> Statistic:
        return Statistic(_named(toks, "stat"), _named(toks, "input"), _named(toks, "per"), None)

    def percentile(s: str, loc: int, toks: pp.ParseResults) -> Statistic:
        value = Decimal(str(_named(toks, "p")))
        if not 0 <= value <= 1:
            _fail(
                "bad_call",
                f"percentile takes p from 0 to 1, not {toks['p']}.",
                f"write {_FORMULA_FORMS['percentile']}",
                s,
                loc,
            )
        return Statistic("percentile", _named(toks, "input"), _named(toks, "per"), value)

    stat = (
        pp.one_of(list(_STATS), as_keyword=True)("stat") + _LP + formula("input") + per + _RP
    ).set_parse_action(statistic)
    pct = (
        _skw("percentile") + _LP + formula("input") + per + _COMMA + p("p") + _RP
    ).set_parse_action(percentile)
    to_date = (
        pp.one_of(["ytd", "qtd", "mtd"], as_keyword=True) + _LP + formula + _RP
    ).set_parse_action(lambda s, loc, toks: TimeFunction(toks[0], toks[1]))
    running = (
        _skw("running")
        + _LP
        + formula
        + pp.Optional(_kw("over") + _skw("all") + _skw("time"))
        + _RP
    ).set_parse_action(
        lambda s, loc, toks: TimeFunction("running", toks[0], over_all_time=len(toks) == 2)
    )
    previous = (
        _skw("previous")
        + _LP
        + formula
        + pp.Optional(_COMMA + _count_of("previous") + _unit_of("previous", _TIME_UNITS))
        + _RP
    ).set_parse_action(
        lambda s, loc, toks: TimeFunction(
            "previous", toks[0], *(toks[1:3] if len(toks) == 3 else ())
        )
    )
    rolling = (
        _skw("rolling")
        + _LP
        + formula
        + _COMMA
        + _count_of("rolling")
        + _unit_of("rolling", _TIME_UNITS)
        + _RP
    ).set_parse_action(lambda s, loc, toks: TimeFunction("rolling", toks[0], toks[1], toks[2]))
    share = (
        _skw("share") + _LP + formula + pp.Optional(_skw("across") + _reference()) + _RP
    ).set_parse_action(lambda s, loc, toks: Share(toks[0], toks[1] if len(toks) == 2 else None))
    conversion = (
        _skw("conversion")
        + _LP
        + _name()
        + _COMMA
        + _name()
        + _skw("per")
        + _name()
        + _COMMA
        + _skw("within")
        + _count_of("conversion")
        + _unit_of("conversion", _CONVERSION_UNITS)
        + _RP
    ).set_parse_action(
        lambda s, loc, toks: Conversion(str(toks[0]), str(toks[1]), str(toks[2]), toks[3], toks[4])
    )
    calls = stat | pct | to_date | running | previous | rolling | share | conversion
    if allow_distinct:

        def distinct(s: str, loc: int, toks: pp.ParseResults) -> DistinctCount:
            ref: Reference = toks[0]
            if any(step.any for step in ref.steps):
                _fail(
                    "unknown_word",
                    "any() is for by only.",
                    "count_distinct(<dimension>), such as count_distinct(status)",
                    s,
                    loc,
                )
            return DistinctCount(ref)

        calls = (_skw("count_distinct") + _LP + _reference() + _RP).set_parse_action(
            distinct
        ) | calls
    name = (_name() + pp.Optional(_skw("where") + _CONDITION)).set_parse_action(
        lambda s, loc, toks: NameRef(str(toks[0]), toks[1] if len(toks) == 2 else None)
    )
    factor = (
        _unsigned_number()
        | calls
        | _call_fallback("formula", allow_distinct)
        | name
        | (_LP + formula + _RP)
    )
    formula <<= _arithmetic(factor, formula)
    return formula


_CALL_FORMULA = _formula(allow_distinct=True)
_METRIC_FORMULA = _formula(allow_distinct=False)


# ---- the other forms
def _for_parts() -> tuple[pp.ParserElement, pp.ParserElement, pp.ParserElement]:
    """The pieces of a `for` entry: `<entity> with`, the comparison with its number, the scope."""
    cmp_op = pp.Regex(r"!=|<=|>=|=|<|>")
    number = pp.Regex(r"-?\d+(?:\.\d+)?(?![A-Za-z0-9_.])").set_parse_action(
        lambda s, loc, toks: _number(str(toks[0]))
    )
    scope = _skw("over") + (
        _kw("window").set_parse_action(lambda s, loc, toks: "window")
        | (_skw("all") + _skw("time")).set_parse_action(lambda s, loc, toks: "all_time")
        | _period_literal()
    )
    head = _name()("entity") + _skw("with")
    return head, cmp_op("op") + number("number"), pp.Optional(scope("scope"))


def _build_for(s: str, loc: int, toks: pp.ParseResults) -> ForEntry:
    return ForEntry(
        str(_named(toks, "entity")),
        str(_named(toks, "measure")),
        str(_named(toks, "op")),  # type: ignore[arg-type]
        _named(toks, "number"),
        _named(toks, "where"),
        _named(toks, "scope"),
    )


def _for_entry() -> pp.ParserElement:
    """A for: entry: a `where` on the measure stands inside
    brackets with it, `account with (users where country = 'US') > 0 over window`; with no
    `where` there are no brackets, `account with sms_sent > 1`."""
    head, comparison, scope = _for_parts()
    filtered = _LP + _name()("measure") + _skw("where") + _CONDITION("where") + _RP
    entry = head + (filtered | _name()("measure")) + comparison + scope
    return entry.set_parse_action(_build_for)


def _old_for_entries() -> pp.ParserElement:
    """The older spellings that are refused, read only to show the entry rewritten: the
    `where` after the number, brackets round a measure with no `where`, and the two together."""
    head, comparison, scope = _for_parts()
    where = _skw("where") + _CONDITION("where")
    after = head + _name()("measure") + comparison + where + scope
    bracketed = head + _LP + _name()("measure") + _RP + comparison + scope
    both = head + _LP + _name()("measure") + _RP + comparison + where + scope
    return (after | both | bracketed).set_parse_action(_build_for)


def _order_entry() -> pp.ParserElement:
    # the time column is named by its grain word, and an order entry names
    # a result column, so a grain word is read there as the time column's name
    time_column = pp.one_of(list(GRAINS), as_keyword=True)
    column = time_column | _reference().add_parse_action(
        lambda s, loc, toks: _print_reference(toks[0])
    )
    return (column + pp.Optional(_kw("asc") | _kw("desc"))).set_parse_action(
        lambda s, loc, toks: OrderEntry(str(toks[0]), len(toks) == 2 and toks[1] == "desc")
    )


def _key_columns() -> pp.ParserElement:
    def check(s: str, loc: int, toks: pp.ParseResults) -> str:
        column = str(toks[0])
        if column in RESERVED:
            _fail(
                "reserved_word",
                f"{column} is a word of the grammar and cannot be listed as a key column.",
                f'give the column another name first: derived: {{{column}_value: "{column}"}}',
                s,
                loc,
            )
        return column

    column = pp.Regex(_IDENT + r"(?![^\s+])").set_parse_action(check)
    return (column + pp.ZeroOrMore(pp.Suppress("+") + column)).set_parse_action(
        lambda s, loc, toks: [tuple(str(t) for t in toks)]
    )


def _key_line() -> pp.ParserElement:
    word = pp.Regex(r"\S+")
    line = (
        pp.one_of(["primary", "unique", "foreign"], as_keyword=True)("kind")
        + word.copy().add_condition(lambda s, loc, toks: toks[0] != "as")("entity")
        + pp.Optional(_skw("as") + word("role"))
    )

    def build(s: str, loc: int, toks: pp.ParseResults) -> KeySpec:
        entity = _check_name(str(toks["entity"]), "entity", s, s.find(str(toks["entity"])))
        role = toks.get("role")
        if role is not None:
            role = _check_name(str(role), "role", s, s.rfind(str(role)))
        return KeySpec(toks["kind"], entity, role)

    return line.set_parse_action(build)


def _arrowed(arrows: Sequence[str], what: tuple[str, str]) -> pp.ParserElement:
    word = pp.Regex(r"[^\s<>=\-]+")

    def build(s: str, loc: int, toks: pp.ParseResults) -> tuple[str, str, str]:
        left, arrow, right = str(toks[0]), str(toks[1]), str(toks[2])
        if arrow not in arrows:
            _fail(
                "bad_arrow",
                f"{arrow} is not an arrow of graph.yml.",
                "write -> or <->, such as user -> account or tag <-> account"
                if len(arrows) == 2
                else "write ->, such as email_sends -> account (a link takes -> or <->)",
                s,
                s.find(arrow),
            )
        _check_name(left, what[0], s, 0)
        _check_name(right, what[1], s, s.rfind(right))
        return (left, arrow, right)

    return (word + pp.Regex(r"[<>=\-]+") + word).set_parse_action(
        lambda s, loc, toks: [build(s, loc, toks)]
    )


def _route_value() -> pp.ParserElement:
    any_step = (_skw("any") + _LP + pp.Regex(_IDENT) + _RP).set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]), any=True)
    )
    step = any_step | pp.Regex(r"[^\s.()]+").set_parse_action(
        lambda s, loc, toks: ChainStep(str(toks[0]))
    )
    chain = pp.Group(step + pp.ZeroOrMore(pp.Suppress(".") + step))
    role = pp.Group(step)
    value = (_skw("through") + chain("through") + pp.Optional(_skw("as") + role("role"))) | (
        _skw("as") + role("role")
    )

    def build(s: str, loc: int, toks: pp.ParseResults) -> RouteValue:
        through = list(toks.get("through", []))
        role_steps = list(toks.get("role", []))
        for item in through + role_steps:
            if item.any:
                _fail(
                    "route_names_any",
                    "A route may never name an any() reading.",
                    "write one plain way: through <entity>[.<entity>][ as <role>]",
                    s,
                    s.find("any("),
                )
        names = tuple(_check_name(item.name, "entity", s, s.find(item.name)) for item in through)
        role_name = (
            _check_name(role_steps[0].name, "role", s, s.rfind(role_steps[0].name))
            if role_steps
            else None
        )
        return RouteValue(names, role_name)

    return value.set_parse_action(build)


_PARSERS: dict[str, pp.ParserElement] = {
    "measure_line": _measure_line(),
    "row_value": _ROW,
    "metric_line": (_METRIC_FORMULA + pp.Optional(_unit())).set_parse_action(
        lambda s, loc, toks: MetricLine(toks[0], _named(toks, "unit"))
    ),
    "call_formula": _CALL_FORMULA,
    "condition": _CONDITION,
    "row_condition": _ROW_CONDITION,
    "for_entry": _for_entry(),
    "reference": _reference(),
    "order_entry": _order_entry(),
    "period": _period_literal(),
    "key_columns": _key_columns(),
    "key_line": _key_line(),
    "link_key": _arrowed(("->", "<->"), ("entity", "entity")).add_parse_action(
        lambda s, loc, toks: LinkKey(toks[0][0], toks[0][2], toks[0][1])
    ),
    "route_key": _arrowed(("->",), ("model", "entity")).add_parse_action(
        lambda s, loc, toks: RouteKey(toks[0][0], toks[0][2])
    ),
    "route_value": _route_value(),
}
_OLD_FOR_ENTRIES = _old_for_entries()

# The parsers are shared by every thread, so nothing in them is set up on
# first use. Every parse action and condition above takes (s, loc, toks): pyparsing guesses the
# arity of a shorter one on its first call, in state the function's threads share, and two first
# calls at once could leave the guess wrong for the life of the process. And each parser is
# streamlined here, at import, where pyparsing would otherwise rewrite it on its first parse.
# Each also keeps the text's tabs: pyparsing would turn a tab into spaces before reading, inside
# a quoted value too, where it is part of the value; between words it is white space.
for _parser in (*_PARSERS.values(), _OLD_FOR_ENTRIES):
    _parser.parse_with_tabs().streamline()


# ---------------------------------------------------------------- reading a text the grammar refuses
_NOT_ADDITIVE = re.compile(r",\s*not\s+additive\b")
_TIME_WORDS = re.compile(
    r"(" + _IDENT + r")\s+(year to date|quarter to date|month to date|running total"
    r"|(?:last|previous|prior|this) (?:day|week|month|quarter|year))\b"
)
_SQL_WORDS = re.compile(r"\b(case|when|then|else|end|select|from|join|group|having|union)\b", re.I)
_TIME_WORD_FIX = {
    "year to date": "ytd",
    "quarter to date": "qtd",
    "month to date": "mtd",
    "running total": "running",
}


def _diagnose(text: str, form: str, position: int) -> GrammarError:
    """The one code that says why `text` is not of `form`, for a text no rule of the grammar read."""
    if form == "for_entry":
        rewritten = _rewritten_for_entry(text)
        if rewritten is not None:
            return GrammarError(
                "unknown_word",
                "In a for entry a where on the measure stands inside brackets with it, and a "
                "measure with no where stands without brackets.",
                rewritten,
                text,
                position,
            )
    if _NOT_ADDITIVE.search(text):
        return GrammarError(
            "unknown_word",
            "Additivity is not written in a line; it follows from the function and from allow:.",
            "remove ', not additive' and write allow: with the operations that stay allowed, "
            "leaving out sum",
            text,
            _NOT_ADDITIVE.search(text).start(),  # type: ignore[union-attr]
        )
    time_word = _TIME_WORDS.search(text)
    if time_word:
        name, words = time_word.group(1), time_word.group(2)
        function = _TIME_WORD_FIX.get(words, "previous")
        return GrammarError(
            "time_word",
            f"'{words}' after a name is English, not the grammar; time words are functions.",
            f"{function}({name})",
            text,
            time_word.start(2),
        )
    if _SQL_WORDS.search(text) and form in (
        "row_value",
        "measure_line",
        "condition",
        "call_formula",
        "metric_line",
    ):
        return GrammarError(
            "unknown_word",
            "SQL text is not in the grammar.",
            "write a row value in the grammar; a CASE is if(condition, a, b), such as "
            "if(plan = 'free', 'free', 'paid')",
            text,
            _SQL_WORDS.search(text).start(),  # type: ignore[union-attr]
        )
    if form in ("key_line", "key_columns"):
        problem = (
            "Columns of one key are joined by +, not by a comma."
            if form == "key_columns" and "," in text
            else "The text does not read as the form of a key."
        )
        return GrammarError("bad_key_line", problem, _FORM_SHAPES[form], text, position)
    if form in ("link_key", "route_key"):
        return GrammarError(
            "bad_arrow",
            "The text does not read as <name> -> <name>.",
            _FORM_SHAPES[form],
            text,
            position,
        )
    if form == "row_condition" and not re.search(r":" + _IDENT, text):
        return GrammarError(
            "unknown_word",
            "A row condition compares a name with a :parameter, never with a value written in it.",
            _FORM_SHAPES["row_condition"],
            text,
            position,
        )
    if form != "row_condition" and re.search(r"(?<![\w'])" + r":" + _IDENT, text):
        return GrammarError(
            "unknown_word",
            "A :parameter is read only in a caller's row condition.",
            "write the value itself, such as region = 'EU'",
            text,
            position,
        )
    word = re.match(_IDENT, text[position:])
    if (
        word
        and word.group(0) in {*GRAINS, "by", "where", "as"}
        and form in ("row_value", "reference")
    ):
        return GrammarError(
            "reserved_word",
            f"{word.group(0)} is a word of the grammar; a column of that name is written in double quotes.",
            f'write "{word.group(0)}", or give the column another name with derived:',
            text,
            position,
        )
    shown = text[position : position + 20].strip() or "the end of the text"
    return GrammarError(
        "unknown_word",
        f"The grammar cannot read the text at {shown!r}.",
        _FORM_SHAPES[form],
        text,
        position,
    )


def _rewritten_for_entry(text: str) -> str | None:
    """The entry in the accepted form, when `text` is an older spelling that is refused."""
    try:
        old = _OLD_FOR_ENTRIES.parse_string(text, parse_all=True)[0]
    except pp.ParseBaseException:
        return None
    return print_tree(old)


def _depth(text: str) -> int:
    depth = deepest = 0
    for char in text:
        if char == "(":
            depth += 1
            deepest = max(deepest, depth)
        elif char == ")":
            depth -= 1
    return deepest


def _tree_depth(tree: Any) -> int:
    """How many nodes deep a tree goes, counted with a stack so that no depth can overflow it."""
    deepest = 0
    stack: list[tuple[Any, int]] = [(tree, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, tuple):
            stack.extend((item, depth) for item in node)
        elif is_dataclass(node) and not isinstance(node, type):
            deepest = max(deepest, depth)
            for field in fields(node):
                value = getattr(node, field.name)
                if is_dataclass(value) or isinstance(value, tuple):
                    stack.append((value, depth + 1))
    return deepest


# ---------------------------------------------------------------- the entry functions
def parse(text: str, form: Form, *, warehouse: str | None = None) -> Tree:
    """Read `text` as `form`. Raises GrammarError and nothing else.

    A text read once is not read again: the tree is kept (a tree is frozen, so one tree may
    serve every caller), so a catalog that asks the router one question per table and name
    parses each name once. A text that does not read is read again each
    time, to raise its own error. Texts of a definition's or a name's length are kept by the
    thousand; a longer text (a call's long `where`) only among the last few, so a long-running
    server fed long calls holds little."""
    if not isinstance(text, str):
        return _parse_once.__wrapped__(text, form, warehouse)
    if len(text) <= _SHORT_TEXT:
        return _parse_once(text, form, warehouse)
    return _parse_long(text, form, warehouse)


_SHORT_TEXT = 500


@functools.lru_cache(maxsize=16384)
def _parse_once(text: str, form: Form, warehouse: str | None) -> Tree:
    if form not in _PARSERS:
        raise GrammarError(
            "unknown_word", f"{form} is not a form of the grammar.", ", ".join(_PARSERS), text, 0
        )
    if not text.strip():
        raise GrammarError("unknown_word", "The text is empty.", _FORM_SHAPES[form], text, 0)
    newline = re.search(r"[\r\n]", text)
    if newline:
        raise GrammarError(
            "unknown_word",
            "A definition is one line of text.",
            _FORM_SHAPES[form],
            text,
            newline.start(),
        )
    if _depth(text) > _MAX_DEPTH:
        raise GrammarError(
            "unknown_word",
            f"The text nests brackets more than {_MAX_DEPTH} deep.",
            "write it with fewer brackets, or name its parts as metrics",
            text,
            text.find("(" * 2),
        )
    try:
        tree = _PARSERS[form].parse_string(text, parse_all=True)[0]
    except pp.ParseBaseException as error:
        raise _diagnose(text, form, error.loc) from None
    except RecursionError:
        raise GrammarError(
            "unknown_word", "The text nests too deeply to read.", _FORM_SHAPES[form], text, 0
        ) from None
    if _tree_depth(tree) > _MAX_TREE_DEPTH:
        raise GrammarError(
            "unknown_word",
            f"The text chains more than {_MAX_TREE_DEPTH} operators or calls, one inside the other.",
            "write it in shorter parts, and name the parts as metrics",
            text,
            0,
        )
    if warehouse is not None:
        _check_warehouse(tree, warehouse, text)
    return tree


_parse_long = functools.lru_cache(maxsize=256)(_parse_once.__wrapped__)


def _walk(node: Any) -> Iterator[Any]:
    """Every node of a tree, the root first, with no recursion."""
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        if isinstance(item, tuple):
            stack.extend(reversed(item))
        elif is_dataclass(item) and not isinstance(item, type):
            values = [getattr(item, f.name) for f in fields(item)]
            stack.extend(v for v in reversed(values) if is_dataclass(v) or isinstance(v, tuple))


def _check_warehouse(tree: Any, warehouse: str, text: str) -> None:
    """A call the package's warehouse cannot take is bad_call at load."""
    for node in _walk(tree):
        if not isinstance(node, CallNode):
            continue
        where = max(text.find(node.name + "("), 0)
        first, last = node.args[0], node.args[-1]
        quoted_first = str(first.value) if isinstance(first, Lit) else ""
        quoted_last = str(last.value) if isinstance(last, Lit) else ""
        if node.name in _NO_CALLS.get(warehouse, ()):
            _fail(
                "bad_call",
                f"{node.name}(...) is not available on {warehouse}.",
                _ROW_CALL_FORMS[node.name] + f"; not on {warehouse}",
                text,
                where,
            )
        if node.name == "date_diff" and quoted_first in _DIFF_UNITS_DROPPED.get(warehouse, ()):
            kept = [u for u in _DIFF_UNITS if u not in _DIFF_UNITS_DROPPED[warehouse]]
            _fail(
                "bad_call",
                f"{warehouse} cannot count {quoted_first}s between two dates the portable way.",
                f"date_diff('<unit>', start, end), the unit one of {', '.join(kept) or 'none on ' + warehouse}",
                text,
                where,
            )
        if (
            node.name == "cast"
            and quoted_last.startswith("decimal")
            and warehouse in _NO_DECIMAL_CAST
        ):
            _fail(
                "bad_call",
                f"{warehouse}'s cast cannot hold a decimal to a precision and scale.",
                "cast(x, '<type>'), the type one of 'double', 'integer', 'bigint', 'varchar'",
                text,
                where,
            )


# ---------------------------------------------------------------- print_tree
def _quote_step(name: str) -> str:
    return name if _COLUMN_RULE.fullmatch(name) and name not in RESERVED else f'"{name}"'


def _print_reference(ref: Reference) -> str:
    return ".".join(f"any({s.name})" if s.any else _quote_step(s.name) for s in ref.steps)


def _print_value(value: Lit | Parameter | str) -> str:
    if isinstance(value, Parameter):
        return f":{value.name}"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if value.kind == "text":
        return "'" + str(value.value).replace("'", "''") + "'"
    if value.kind == "boolean":
        return "true" if value.value else "false"
    if value.kind == "null":
        return "null"
    if value.kind == "number":
        return _show_number(value.value)  # type: ignore[arg-type]
    return str(value.value)


def _print_condition(node: Any) -> str:
    if isinstance(node, Comparison):
        return f"{_print_reference(node.name)} {node.op} {_print_value(node.value)}"
    if isinstance(node, InList):
        word = "not in" if node.negated else "in"
        return f"{_print_reference(node.name)} {word} ({', '.join(_print_value(v) for v in node.values)})"
    if isinstance(node, IsNull):
        return f"{_print_reference(node.name)} is {'not ' if node.negated else ''}null"
    if isinstance(node, TextMatch):
        return f"{_print_reference(node.name)} {node.word} {_print_value(node.text)}"
    if isinstance(node, Not):
        inner = _print_condition(node.arg)
        return f"not ({inner})" if isinstance(node.arg, And | Or) else f"not {inner}"
    if isinstance(node, And):
        return " and ".join(
            f"({_print_condition(a)})" if isinstance(a, And | Or) else _print_condition(a)
            for a in node.args
        )
    if isinstance(node, Or):
        return " or ".join(
            f"({_print_condition(a)})" if isinstance(a, Or) else _print_condition(a)
            for a in node.args
        )
    raise TypeError(f"not a condition: {node!r}")


_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}


def _print_operand(node: Any, printer: Callable[[Any], str], parent: int, right: bool) -> str:
    shown = printer(node)
    if isinstance(node, Arithmetic):
        mine = _PRECEDENCE[node.op]
        if mine < parent or (right and mine == parent):
            return f"({shown})"
    if isinstance(node, NameRef) and node.where is not None:
        return f"({shown})"
    return shown


def _print_arithmetic(node: Arithmetic | Negative, printer: Callable[[Any], str]) -> str:
    if isinstance(node, Negative):
        inner = printer(node.operand)
        needs = isinstance(node.operand, Arithmetic) or (
            isinstance(node.operand, NameRef) and node.operand.where
        )
        return f"-({inner})" if needs else f"-{inner}"
    mine = _PRECEDENCE[node.op]
    left = _print_operand(node.left, printer, mine, right=False)
    right = _print_operand(node.right, printer, mine, right=True)
    return f"{left} {node.op} {right}"


def _print_row(node: Any) -> str:
    if isinstance(node, Reference):
        return _print_reference(node)
    if isinstance(node, Lit):
        return _print_value(node)
    if isinstance(node, CallNode):
        return f"{node.name}({', '.join(_print_row(a) for a in node.args)})"
    if isinstance(node, If):
        return f"if({_print_condition(node.condition)}, {_print_row(node.then)}, {_print_row(node.otherwise)})"
    if isinstance(node, Arithmetic | Negative):
        return _print_arithmetic(node, _print_row)
    raise TypeError(f"not a row value: {node!r}")


def _units(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def _print_formula(node: Any) -> str:
    if isinstance(node, Lit):
        return _print_value(node)
    if isinstance(node, NameRef):
        return (
            node.name if node.where is None else f"{node.name} where {_print_condition(node.where)}"
        )
    if isinstance(node, Statistic):
        per = ""
        if node.per is not None:
            per = f" per {node.per if isinstance(node.per, str) else _print_reference(node.per)}"
        p = f", {_show_number(node.p)}" if node.p is not None else ""
        return f"{node.stat}({_print_formula(node.input)}{per}{p})"
    if isinstance(node, TimeFunction):
        inner = _print_formula(node.input)
        if node.over_all_time:
            inner += " over all time"
        if node.count is not None and node.unit is not None:
            inner += f", {_units(node.count, node.unit)}"
        return f"{node.function}({inner})"
    if isinstance(node, Share):
        across = f" across {_print_reference(node.across)}" if node.across is not None else ""
        return f"share({_print_formula(node.input)}{across})"
    if isinstance(node, Conversion):
        return (
            f"conversion({node.base}, {node.converted} per {node.per}, "
            f"within {_units(node.count, node.unit)})"
        )
    if isinstance(node, DistinctCount):
        return f"count_distinct({_print_reference(node.dimension)})"
    if isinstance(node, Arithmetic | Negative):
        return _print_arithmetic(node, _print_formula)
    raise TypeError(f"not a formula: {node!r}")


def _print_measure_line(line: MeasureLine) -> str:
    if line.function == "count":
        text = "count()"
    elif line.function == "count_distinct":
        text = f"count_distinct({_print_reference(line.argument)})"
    elif line.function == "percentile":
        text = f"percentile({_print_row(line.argument)}, {_show_number(line.p)})"  # type: ignore[arg-type]
    else:
        text = f"{line.function}({_print_row(line.argument)})"
    if line.where is not None:
        text += f" where {_print_condition(line.where)}"
    if line.by is not None:
        text += f" by {_print_reference(line.by)}"
    if line.unit is not None:
        text += f" as {line.unit}"
    return text


def print_tree(tree: Tree) -> str:
    """The canonical one line of any tree `parse` returns."""
    if isinstance(tree, MeasureLine):
        return _print_measure_line(tree)
    if isinstance(tree, MetricLine):
        unit = f" as {tree.unit}" if tree.unit is not None else ""
        return _print_formula(tree.formula) + unit
    if isinstance(tree, Comparison | InList | IsNull | TextMatch | And | Or | Not):
        return _print_condition(tree)
    if isinstance(tree, Reference | CallNode | If):
        return _print_row(tree)
    if isinstance(tree, NameRef | Statistic | TimeFunction | Share | Conversion | DistinctCount):
        return _print_formula(tree)
    if isinstance(tree, Lit | Arithmetic | Negative):
        return _print_formula(tree) if _is_formula(tree) else _print_row(tree)
    if isinstance(tree, ForEntry):
        measure = tree.measure
        if tree.where is not None:
            measure = f"({measure} where {_print_condition(tree.where)})"
        text = f"{tree.entity} with {measure} {tree.op} {_show_number(tree.number)}"
        if tree.scope == "window":
            text += " over window"
        elif tree.scope == "all_time":
            text += " over all time"
        elif isinstance(tree.scope, Period):
            text += f" over {tree.scope.text}"
        return text
    if isinstance(tree, OrderEntry):
        return f"{tree.column} {'desc' if tree.descending else 'asc'}"
    if isinstance(tree, Period):
        return tree.text
    if isinstance(tree, KeySpec):
        return f"{tree.kind} {tree.entity}" + (f" as {tree.role}" if tree.role else "")
    if isinstance(tree, LinkKey):
        return f"{tree.source} {tree.arrow} {tree.target}"
    if isinstance(tree, RouteKey):
        return f"{tree.model} -> {tree.entity}"
    if isinstance(tree, RouteValue):
        through = f"through {'.'.join(tree.through)}" if tree.through else ""
        role = f"as {tree.as_role}" if tree.as_role else ""
        return " ".join(part for part in (through, role) if part)
    if isinstance(tree, tuple):
        return " + ".join(str(column) for column in tree)
    raise TypeError(f"not a tree of the grammar: {tree!r}")


def _is_formula(node: Any) -> bool:
    """Whether an arithmetic tree is a formula rather than a row value, judged by its operands only.

    A condition or a count_distinct inside a formula operand holds references too, so the walk stops
    at the first operand that is not arithmetic and does not descend into it.
    """
    if isinstance(node, Arithmetic):
        return _is_formula(node.left) and _is_formula(node.right)
    if isinstance(node, Negative):
        return _is_formula(node.operand)
    return not isinstance(node, Reference | CallNode | If)


# ---------------------------------------------------------------- classify_measure
# The cells of the class table: A allowed, F forbidden, U unsupported, P allowed only per the
# entity of the model's primary key (the non-additive row)
_FORMS = ("row_stat", "row_sum", "stat_entity", "sum_entity", "stat_grain", "sum_grain",
          "previous", "summing", "share", "conversion")  # fmt: skip
_TABLE: dict[str, dict[str, str]] = {
    "event_count": dict(zip(_FORMS, "FAAAAAAAAA", strict=True)),
    "additive_flow": dict(zip(_FORMS, "AAAAAAAAAU", strict=True)),
    "snapshot": dict(zip(_FORMS, "FFAAAFAFFU", strict=True)),
    "intensive": dict(zip(_FORMS, "AFAFAFAFFU", strict=True)),
    "distinct": dict(zip(_FORMS, "FFAFAFAFFU", strict=True)),
    "non_additive": dict(zip(_FORMS, "AFPFFFAFFU", strict=True)),
}
# The time functions and the share a refusal may offer, each with its cell of the table (6.2);
# rolling is left out, since its form needs a count and a unit the measure does not say.
_TIMED_FORMS = (
    ("previous", "previous"),
    ("ytd", "summing"),
    ("qtd", "summing"),
    ("mtd", "summing"),
    ("running", "summing"),
    ("share", "share"),
)
_WHY = {
    "event_count": "each row counts 1, so a statistic over its rows is always 1",
    "additive_flow": "it is a sum of a value per row",
    "snapshot": "it restates the same quantity on every day, so adding it across days counts it once per day",
    "intensive": "it is a statistic of a value, which adding up does not keep",
    "distinct": "a member is counted once per group, so adding groups or periods counts it again",
    "non_additive": "its stored rows may not be added up past one stored row",
}
_ACROSS = {
    "event_count": (True, True),
    "additive_flow": (True, True),
    "snapshot": (True, False),
    "intensive": (False, False),
    "distinct": (False, False),
    "non_additive": (False, False),
}


def _class_allows(measure_class: str, has_primary_key: bool) -> frozenset[str]:
    cells = _TABLE[measure_class]
    allows: set[str] = set()
    if "A" in (cells["row_sum"], cells["sum_entity"], cells["sum_grain"]):
        allows.add("sum")
    if {"A", "P"} & {cells["row_stat"], cells["stat_entity"], cells["stat_grain"]}:
        allows.update(_POINT_STATS)
    if cells["previous"] == "A":
        allows.add("previous")
    if cells["summing"] == "A":
        allows.update(_SUMMING)
    if cells["share"] == "A":
        allows.add("share")
    if cells["conversion"] == "A" and has_primary_key:
        allows.add("conversion")
    return frozenset(allows)


def classify_measure(
    line: MeasureLine,
    *,
    on_snapshot: bool,
    has_primary_key: bool,
    allow: Sequence[str] | None = None,
) -> Governance:
    """The measure's class and the operations it allows after allow:."""
    text = print_tree(line)
    function = line.function
    argument = _print_row(line.argument) if function not in ("count", "count_distinct") else ""
    if on_snapshot and function == "sum":
        _fail(
            "snapshot_sum",
            f"{text} adds a snapshot's rows, but a snapshot table holds one row per member per day: a "
            "sum would add each value once per day.",
            f"last({argument}); for an average, a metric avg(<measure> per <entity>) or avg(<measure> per day)",
            text,
            0,
        )
    if on_snapshot and function in _POINT_STATS:
        _fail(
            "snapshot_bare_statistic",
            f"{text} takes a statistic of every row of a snapshot table, which does not say what it runs over.",
            f"last({argument}) or first({argument}); for an average, a metric avg(<measure> per <entity>) "
            "or avg(<measure> per day)",
            text,
            0,
        )
    if on_snapshot and function == "count":
        _fail(
            "snapshot_count",
            "count() on a snapshot table would count member-days.",
            "count_distinct(<the snapshot's entity>)",
            text,
            0,
        )
    if not on_snapshot and function in ("last", "first"):
        _fail(
            "last_needs_snapshot",
            f"{function}() reads a snapshot's closing or opening day, and this table has no snapshot:.",
            "declare snapshot: {of: <entity>, every: <clock>} on the table, or use another function",
            text,
            0,
        )
    if function == "count":
        measure_class: MeasureClass = "event_count"
    elif function == "count_distinct":
        measure_class = "distinct"
    elif function == "sum":
        measure_class = (
            "non_additive" if allow is not None and "sum" not in allow else "additive_flow"
        )
    elif function in ("last", "first"):
        measure_class = "snapshot"
    else:
        measure_class = "intensive"
    full = _class_allows(measure_class, has_primary_key)
    allows = full
    if allow is not None:
        for entry in allow:
            if entry not in full:
                if measure_class == "non_additive" and entry in (*_SUMMING, "share"):
                    fix = f"add sum to allow:, or remove {entry}"
                elif entry == "conversion" and measure_class == "event_count":
                    fix = f"remove {entry}, or declare a primary key line on the table"
                else:
                    fix = f"remove {entry}; allow: may list only {', '.join(sorted(full)) or 'nothing'} here"
                _fail(
                    "allow_cannot_widen",
                    f"allow: lists {entry}, which a measure of the class {measure_class} never allows: "
                    f"{_WHY[measure_class]}.",
                    f"{fix} (the class {measure_class} never allows {entry}: {_WHY[measure_class]})",
                    text,
                    0,
                )
        allows = full & frozenset(allow)
    across_groups, across_periods = _ACROSS[measure_class]
    return Governance(measure_class, allows, across_groups, across_periods)


# ---------------------------------------------------------------- names_in
def names_in(formula: Formula, metrics: Mapping[str, Formula] | None = None) -> tuple[str, ...]:
    """Every defined name the formula reads, in order of first use, each once; with `metrics`,
    each metric is followed by the names its own formula reads.
    Walked with no recursion, each metric opened once, so a chain of any depth is read in time
    that grows with its length."""
    found: dict[str, None] = {}
    if metrics is None:  # no metric opened: the formula's own nodes, in the same order
        nodes = [formula]
        while nodes:
            node = nodes.pop()
            if isinstance(node, NameRef):
                found.setdefault(node.name)
            elif isinstance(node, Arithmetic):
                nodes += [node.right, node.left]
            elif isinstance(node, Statistic | TimeFunction | Share):
                nodes.append(node.input)
            elif isinstance(node, MetricLine):
                nodes.append(node.formula)
            elif isinstance(node, Conversion):
                found.setdefault(node.base)
                found.setdefault(node.converted)
            elif isinstance(node, DistinctCount):
                found.setdefault(_print_reference(node.dimension))
            elif isinstance(node, Negative):
                nodes.append(node.operand)
        return tuple(found)
    path: list[str] = []  # the metrics opened on the way to the node at hand
    on_path: set[str] = set()
    done: set[str] = set()  # metrics read whole: one met again adds no name and no loop
    stack: list[tuple[str, Any]] = [("walk", formula)]
    while stack:
        step, item = stack.pop()
        if step == "leave":
            on_path.discard(path.pop())
            done.add(item)
        elif step == "visit":
            found.setdefault(item)
            if metrics is None or item not in metrics or item in done:
                continue
            if item in on_path:
                loop = [*path[path.index(item) :], item]
                raise GrammarError(
                    "metric_cycle",
                    f"The metrics {', '.join(loop[:-1])} name each other in a loop.",
                    " -> ".join(loop),
                    item,
                    0,
                )
            path.append(item)
            on_path.add(item)
            stack.append(("leave", item))
            stack.append(("walk", metrics[item]))
        elif isinstance(item, MetricLine):
            stack.append(("walk", item.formula))
        elif isinstance(item, NameRef):
            stack.append(("visit", item.name))
        elif isinstance(item, Conversion):
            stack += [("visit", item.converted), ("visit", item.base)]
        elif isinstance(item, DistinctCount):
            found.setdefault(_print_reference(item.dimension))
        elif isinstance(item, Statistic | TimeFunction | Share):
            stack.append(("walk", item.input))
        elif isinstance(item, Arithmetic):
            stack += [("walk", item.right), ("walk", item.left)]
        elif isinstance(item, Negative):
            stack.append(("walk", item.operand))
    return tuple(found)


# ---------------------------------------------------------------- check_formula
_DISTINCT_GOVERNANCE = Governance("distinct", _class_allows("distinct", False), False, False)


class _Refused(Exception):
    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.message)
        self.refusal = refusal


_ON_ITS_OWN = Instead(send=None, means="ask for each measure on its own")


def _composed_name(expr: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", expr.lower()).strip("_")


def _composed(expr: str, means: str) -> Instead:
    return Instead(send={"metrics": [{_composed_name(expr): expr}]}, means=means)


class _Checker:
    """One run of check_formula: the arguments, read only."""

    def __init__(
        self,
        measures: Mapping[str, MeasureFacts],
        metrics: Mapping[str, Formula],
        columns: Collection[str],
        by: Sequence[Reference] | None,
        grain: Grain | None,
    ) -> None:
        self.measures = measures
        # a metric may arrive as its whole line (formula and unit): the rules read its formula
        self.metrics = {
            name: line.formula if isinstance(line, MetricLine) else line
            for name, line in metrics.items()
        }
        self.columns = frozenset(columns)
        self.by = by
        self.grain = grain
        self.at_call = by is not None
        # Metrics already checked clean by this checker, at load: their own nodes pass every
        # rule again, whatever reads them, so a formula that names one is not walked into it.
        self.trusted: set[str] = set()
        # What is worked out once per node of the opened trees, kept with the node itself so the
        # id stays its own: a metric chain of any depth is read with no recursion, in time that
        # grows with its length.
        self._memo: dict[str, dict[int, tuple[Any, Any]]] = {}

    # ---- the tree, with metric names opened
    def nodes(
        self, node: Any, opened: tuple[str, ...] = (), in_stat: bool = False
    ) -> Iterator[tuple[Any, bool]]:
        """Every node in pre-order, metrics opened, each with whether it sits inside a statistic.
        A metric this checker has already checked clean is not opened again (`trusted`)."""
        stack: list[tuple[Any, tuple[str, ...], bool]] = [(node, opened, in_stat)]
        while stack:
            item, path, inside = stack.pop()
            yield item, inside
            if (
                isinstance(item, NameRef)
                and item.name in self.metrics
                and item.name not in self.measures
            ):
                if item.name in path:
                    self.refuse(
                        "not_defined",
                        item.name,
                        f"The metrics {' and '.join(path)} name each other in a loop.",
                    )
                if item.name not in self.trusted:
                    stack.append((self.metrics[item.name], (*path, item.name), inside))
            elif isinstance(item, Statistic):
                stack.append((item.input, path, True))
            elif isinstance(item, TimeFunction | Share):
                stack.append((item.input, path, inside))
            elif isinstance(item, Arithmetic):
                stack += [(item.right, path, inside), (item.left, path, inside)]
            elif isinstance(item, Negative):
                stack.append((item.operand, path, inside))

    def _metric_of(self, node: Any) -> Any:
        """The formula a node stands for when it names a metric, else None."""
        if (
            isinstance(node, NameRef)
            and node.name in self.metrics
            and node.name not in self.measures
        ):
            return self.metrics[node.name]
        return None

    def opened(self, node: Any) -> Any:
        """The node with every metric name replaced by its formula, all the way down; built once
        per node, from the bottom up, with no recursion."""
        memo = self._memo.setdefault("opened", {})
        busy: set[int] = set()
        stack = [node]
        while stack:
            item = stack[-1]
            if id(item) in memo:
                stack.pop()
                continue
            target = self._metric_of(item)
            needs = (target,) if target is not None else _children(item)
            waiting = [n for n in needs if id(n) not in memo and id(n) not in busy]
            if waiting and id(item) not in busy:
                busy.add(id(item))
                stack.extend(reversed(waiting))
                continue
            stack.pop()
            busy.discard(id(item))
            built = [memo[id(n)][1] if id(n) in memo else n for n in needs]
            if target is not None:
                memo[id(item)] = (item, built[0])
            else:
                memo[id(item)] = (item, _rebuilt(item, built))
        return memo[id(node)][1]

    def fold(self, name: str, node: Any, combine: Callable[[Any, list[Any]], Any]) -> Any:
        """A value of an opened node worked out from its own and its children's, each node once,
        bottom up, with no recursion."""
        memo = self._memo.setdefault(name, {})
        stack = [node]
        while stack:
            item = stack[-1]
            if id(item) in memo:
                stack.pop()
                continue
            waiting = [n for n in _children(item) if id(n) not in memo]
            if waiting:
                stack.extend(reversed(waiting))
                continue
            stack.pop()
            memo[id(item)] = (item, combine(item, [memo[id(n)][1] for n in _children(item)]))
        return memo[id(node)][1]

    def leaves(self, node: Any) -> list[MeasureFacts]:
        """The measures under a node, metrics opened; a composed distinct count is in the distinct class."""

        def combine(item: Any, below: list[list[MeasureFacts]]) -> list[MeasureFacts]:
            own: list[MeasureFacts] = []
            if isinstance(item, NameRef) and item.name in self.measures:
                own.append(self.measures[item.name])
            elif isinstance(item, DistinctCount):
                shown = _print_reference(item.dimension)
                own.append(
                    MeasureFacts(
                        f"count_distinct({shown})", _DISTINCT_GOVERNANCE, None, None, None, False
                    )
                )
            return own + [facts for part in below for facts in part]

        return list(self.fold("leaves", self.opened(node), combine))

    def refuse(
        self, reason: str, subject: str, message: str, instead: Sequence[Instead] = ()
    ) -> NoReturn:
        raise _Refused(Refusal("not_available", reason, subject, message, instead=tuple(instead)))  # type: ignore[arg-type]

    # ---- the rules, in order
    def run(self, formula: Any) -> Refusal | None:
        try:
            self.check_names(formula)
            self.check_nesting(formula)
            self.check_operations(formula)
            self.check_products(formula)
            if self.at_call:
                self.check_call_shape(formula)
                self.check_grouping(formula)
        except _Refused as refused:
            return refused.refusal
        return None

    def check_names(self, formula: Any) -> None:
        """A column name is raw_column, an unknown name not_defined."""
        written = _direct_names(formula) if self.at_call else []
        for node, _ in self.nodes(formula):
            names: list[tuple[str, bool]] = []
            if isinstance(node, NameRef):
                names.append((node.name, node in written))
            elif isinstance(node, Conversion):
                names += [(node.base, False), (node.converted, False)]
            for name, direct in names:
                if name in self.measures:
                    if direct and self.at_call and self.measures[name].internal:
                        self.refuse("not_defined", name, f"{name} is not defined for a call.")
                elif name in self.metrics:
                    continue
                elif name in self.columns:
                    self.refuse(
                        "raw_column",
                        name,
                        f"{name} is a column; a formula reads measures and metrics, never a raw column.",
                        [
                            Instead(
                                send=None,
                                means=f"name a measure defined on {name}, or define one in its model",
                            )
                        ],
                    )
                else:
                    self.refuse("not_defined", name, f"{name} is not a measure or a metric.")

    def check_nesting(self, formula: Any) -> None:
        """One stage only; previous may wrap one other time function."""
        for node, _ in self.nodes(formula):
            if isinstance(node, TimeFunction):
                inner = self.fold("time_depth", self.opened(node.input), _time_depth)
                if inner > (1 if node.function == "previous" else 0):
                    self.refuse(
                        "unsupported",
                        print_tree(node),
                        f"{node.function}() wraps another time function; only previous may wrap one.",
                        [
                            Instead(
                                send=None,
                                means="previous may wrap one other time function, such as previous(ytd(m))",
                            )
                        ],
                    )
            if isinstance(node, Statistic):
                first, inner_stat = self.fold("special", self.opened(node.input), _special)
                if inner_stat is not None:
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        f"{node.stat}() runs over another statistic; a statistic is taken in one stage only: "
                        f"{_classes_of(self.leaves(inner_stat.input))}.",
                        [
                            *self.on_its_own(inner_stat, "the inner statistic on its own"),
                            *self.forms_of(node.input),
                        ],
                    )
                if first is not None:
                    self.refuse(
                        "unsupported",
                        print_tree(node),
                        f"{node.stat}() runs over a time function, a share or a conversion, which has no lowering.",
                        [
                            *self.on_its_own(first, "that function on its own"),
                            *self.forms_of(node.input),
                        ],
                    )

    def check_operations(self, formula: Any) -> None:
        """Each operation against the class and the allow: of every measure under it."""
        for node, _ in self.nodes(formula):
            if isinstance(node, Conversion):
                self.check_conversion(node)
            elif isinstance(node, Statistic):
                if node.per is None:
                    form = "row_sum" if node.stat == "sum" else "row_stat"
                elif isinstance(node.per, str):
                    form = "sum_grain" if node.stat == "sum" else "stat_grain"
                else:
                    form = "sum_entity" if node.stat == "sum" else "stat_entity"
                if form in ("row_stat", "row_sum", "sum_entity", "sum_grain") and self.fold(
                    "quotient", self.opened(node.input), _has_quotient
                ):
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        "A quotient of two values never takes a row-level statistic or a sum per members or periods.",
                        self.forms_of(node.input),
                    )
                self.check_cells(node, node.stat, form, node.per)
            elif isinstance(node, TimeFunction):
                summing = node.function in _SUMMING
                if summing:
                    self.check_summable(node)
                self.check_cells(node, node.function, "summing" if summing else "previous", None)
            elif isinstance(node, Share):
                if self.fold("quotient", self.opened(node.input), _has_quotient):
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        "A quotient of two values never takes a share.",
                        self.forms_of(node.input),
                    )
                self.check_summable(node)
                self.check_cells(node, "share", "share", None)

    def check_summable(self, node: TimeFunction | Share) -> None:
        """0.3.8's window rule: a summing window or a share reads sums and counts only."""
        if self.fold("unsummable", self.opened(node.input), _unsummable):
            self.refuse(
                "forbidden_by_rule",
                print_tree(node),
                f"{print_tree(node)} would add up a value that is not a sum or a count.",
                self.forms_of(node.input),
            )

    def check_cells(
        self, node: Any, operation: str, form: str, per: Reference | str | None
    ) -> None:
        for facts in self.leaves(node.input):
            governance = facts.governance
            cell = _TABLE[governance.measure_class][form]
            if cell == "P":
                own = (
                    Reference((ChainStep(facts.primary_entity),)) if facts.primary_entity else None
                )
                cell = "A" if own is not None and per == own else "F"
            if cell == "U":
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{operation} has no meaning for {facts.name}, a measure of the class {governance.measure_class}.",
                )
            if cell == "F" or operation not in governance.allows:
                why = (
                    f"its allow: leaves out {operation}"
                    if cell != "F"
                    else _WHY[governance.measure_class]
                )
                self.refuse(
                    "forbidden_by_rule",
                    print_tree(node),
                    f"{print_tree(node)} is forbidden by a rule of the definition: {facts.name} is "
                    f"{_article(governance.measure_class)} {governance.measure_class.replace('_', ' ')} "
                    f"measure, and {why}.",
                    self.forms(facts, timed=form in ("summing", "previous", "share")),
                )

    def check_conversion(self, node: Conversion) -> None:
        for name in (node.base, node.converted):
            facts = self.measures.get(name)
            if (
                facts is None
                or facts.governance.measure_class != "event_count"
                or facts.primary_entity is None
            ):
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{name} cannot be an operand of conversion: an operand counts the events of a table "
                    "with a primary key line.",
                )
            if "conversion" not in facts.governance.allows:
                self.refuse(
                    "forbidden_by_rule",
                    print_tree(node),
                    f"{name}'s allow: leaves out conversion.",
                    self.forms(facts),
                )

    def check_products(self, formula: Any) -> None:
        """No product rebuilds a forbidden sum."""
        for node, _ in self.nodes(formula):
            if isinstance(node, Arithmetic | Negative) or node is formula:
                bad = self.fold("bad_term", self.opened(node), self.bad_term)
                if bad is not None:
                    facts = [m for g in bad for m in self.leaves(g)]
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        f"{print_tree(node)} multiplies a value that may not be added up by a count or a "
                        f"sum, which rebuilds a sum the definitions forbid: {_classes_of(facts)}.",
                        [i for m in facts for i in self.forms(m)],
                    )

    def bad_term(self, node: Any, below: list[Any]) -> tuple[Any, ...] | None:
        """The product check over the terms of an opened node (split at + and -), in order: the
        first term that multiplies a guarded factor by a counting one at the same power, as its
        guarded factors at that power; None when no term does."""
        if isinstance(node, Arithmetic) and node.op in "+-":
            return below[0] if below[0] is not None else below[1]
        if isinstance(node, Negative):
            return cast("tuple[Any, ...] | None", below[0])
        by_power = self.fold("factor_kinds", node, self.factor_kinds)
        for power in (1, -1):
            guarded, counting = by_power[power]
            if guarded and counting:
                return guarded
        return None

    def factor_kinds(self, node: Any, below: list[Any]) -> dict[int, tuple[tuple[Any, ...], bool]]:
        """The factors of one term (split at * and /), read at the powers +1 and -1: the guarded
        factors at each power, in order, and whether a counting factor stands at it."""
        if isinstance(node, Arithmetic) and node.op in "*/":
            left, right = below
            if node.op == "/":
                right = {1: right[-1], -1: right[1]}
            return {p: (left[p][0] + right[p][0], left[p][1] or right[p][1]) for p in (1, -1)}
        if isinstance(node, Negative):
            return cast("dict[int, tuple[tuple[Any, ...], bool]]", below[0])
        kind = self.kind(node)
        return {1: ((node,) if kind == "guarded" else (), kind == "counting"), -1: ((), False)}

    def kind(self, factor: Any) -> str:
        """A factor is guarded, counting, or neither."""
        if isinstance(factor, NameRef):
            facts = self.measures.get(factor.name)
            if facts is None:
                return "neither"
            measure_class = facts.governance.measure_class
            if measure_class in ("snapshot", "intensive"):
                return "guarded"
            return (
                "counting"
                if measure_class in ("event_count", "additive_flow", "distinct")
                else "neither"
            )
        if isinstance(factor, DistinctCount):
            return "counting"
        if isinstance(factor, Statistic):
            classes = {m.governance.measure_class for m in self.leaves(factor.input)}
            if classes & {"snapshot", "intensive", "distinct", "non_additive"}:
                return "guarded"
            return "counting" if factor.stat == "sum" else "neither"
        if isinstance(factor, TimeFunction):
            return self.kind(factor.input)
        if isinstance(factor, Arithmetic | Negative):
            guarded, some, counting = self.fold("flat_kinds", factor, self.flat_kinds)
            if guarded:
                return "guarded"
            return "counting" if some and counting else "neither"
        return "neither"

    def flat_kinds(self, node: Any, below: list[Any]) -> tuple[bool, bool, bool]:
        """Over the factors of every term of a node (split at + - * / and a minus sign), a
        number aside: whether one is guarded, whether there is one, and whether all count."""
        if isinstance(node, Arithmetic | Negative):
            return (
                any(b[0] for b in below),
                any(b[1] for b in below),
                all(b[2] for b in below),
            )
        if isinstance(node, Lit):
            return (False, False, True)
        kind = self.kind(node)
        return (kind == "guarded", True, kind == "counting")

    def check_call_shape(self, formula: Any) -> None:
        """What the call's grain and by must hold."""
        for node, _ in self.nodes(formula):
            if isinstance(node, TimeFunction) and node.function == "rolling" and self.grain is None:
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    "rolling() needs a grain in the call.",
                    [
                        Instead(
                            send={"time": {"grain": node.unit}}, means=f"add the grain {node.unit}"
                        )
                    ],
                )
            if (
                isinstance(node, TimeFunction)
                and node.unit is not None
                and self.grain is not None
                and not _divides(node.unit, self.grain)
            ):
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{node.function}() steps by {node.unit}s, which is not a whole number of the "
                    f"call's {self.grain}s.",
                    [
                        Instead(
                            send={"time": {"grain": node.unit}},
                            means=f"ask at the grain {node.unit}",
                        )
                    ],
                )
            if (
                isinstance(node, Share)
                and node.across is not None
                and node.across not in (self.by or ())
            ):
                by = [_print_reference(r) for r in self.by or ()] + [_print_reference(node.across)]
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"share across {_print_reference(node.across)} needs that column in by.",
                    [
                        Instead(
                            send={"by": by}, means=f"group by {_print_reference(node.across)} too"
                        )
                    ],
                )

    def check_grouping(self, formula: Any) -> None:
        """A bare non-additive measure answers only at one stored row per output row."""
        for node, in_stat in self.nodes(formula):
            if in_stat or not isinstance(node, NameRef) or node.name not in self.measures:
                continue
            facts = self.measures[node.name]
            if facts.governance.measure_class != "non_additive":
                continue
            by = tuple(self.by or ())
            if facts.primary_entity is not None and _one_step(facts.primary_entity) in by:
                continue
            if (
                facts.snapshot_of is not None
                and _one_step(facts.snapshot_of) in by
                and (
                    self.grain == "day"
                    or (facts.snapshot_every is not None and _one_step(facts.snapshot_every) in by)
                )
            ):
                continue
            asked = ", ".join(_print_reference(r) for r in by) or "no grouping"
            instead = [
                _composed(f"{stat}({facts.name})", f"the row-level {stat} of {facts.name}")
                for stat in ("avg", "max", "min", "median")
                if stat in facts.governance.allows
            ]
            if facts.primary_entity is not None:
                instead += [
                    _composed(
                        f"{stat}({facts.name} per {facts.primary_entity})",
                        f"the {stat} over {facts.primary_entity}s",
                    )
                    for stat in ("avg", "max", "min", "median")
                    if stat in facts.governance.allows
                ]
                instead.append(
                    Instead(
                        send={"by": [facts.primary_entity]},
                        means=f"group by {facts.primary_entity}, one stored row per row",
                    )
                )
            elif facts.snapshot_of is not None:
                instead.append(
                    Instead(
                        send={
                            "by": [facts.snapshot_of, facts.snapshot_every],
                            "time": {"grain": "day"},
                        },
                        means=f"group by {facts.snapshot_of} and each day, one stored row per row",
                    )
                )
            else:
                instead.append(
                    Instead(
                        send=None,
                        means="declare the table's primary key, so its stored rows are known",
                    )
                )
            self.refuse(
                "forbidden_by_rule",
                facts.name,
                f"{facts.name} is a sum that may not be added up past its stored rows (its allow: leaves out "
                f"sum), and the call groups by {asked}.",
                instead,
            )

    # ---- the allowed forms a refusal names (6.5)
    def forms(self, facts: MeasureFacts, timed: bool = False) -> list[Instead]:
        """The allowed forms of one measure (6.5); with `timed`, for a refused time function or
        share, also the time functions and the share the measure allows."""
        governance = facts.governance
        name = facts.name
        cells = _TABLE[governance.measure_class]
        out: list[Instead] = []
        # a composed count_distinct(<dim>) has no name in measures: it is sent composed (decision 10)
        if name in self.measures:
            if governance.measure_class != "non_additive":
                out.append(Instead(send={"metrics": [name]}, means=f"{name} as defined"))
        else:
            out.append(_composed(name, f"{name} as defined"))
        if timed:
            out += [
                _composed(f"{op}({name})", f"{op} of {name}")
                for op, cell in _TIMED_FORMS
                if op in governance.allows
                and cells[cell] == "A"
                # a time function needs a grain: offered to a call only when it has one
                and (op == "share" or not self.at_call or self.grain is not None)
            ]
        stats = [s for s in ("avg", "max", "min", "median", "sum") if s in governance.allows]
        if not stats:
            return out or [_ON_ITS_OWN]
        for stat in stats:  # every statistic the measure allows (6.5: the allowed forms)
            level = "sum" if stat == "sum" else "stat"
            if cells[f"row_{level}"] == "A":
                out.append(_composed(f"{stat}({name})", f"the {stat} of {name} over its rows"))
            if cells[f"{level}_grain"] == "A":
                out.append(_composed(f"{stat}({name} per day)", f"the {stat} of each day's {name}"))
            for entity in self.entities(facts):
                if cells[f"{level}_entity"] == "A" or (
                    cells[f"{level}_entity"] == "P" and entity == facts.primary_entity
                ):
                    out.append(
                        _composed(
                            f"{stat}({name} per {entity})", f"the {stat} of each {entity}'s {name}"
                        )
                    )
        return out

    def on_its_own(self, node: Any, means: str) -> list[Instead]:
        """The inner form of a refused formula, offered only when the engine would answer it: it
        passes the nesting rules, the class table and allow: of every measure under it."""
        try:
            self.check_nesting(node)
            self.check_operations(node)
        except _Refused:
            return []
        return [_composed(print_tree(node), means)]

    def forms_of(self, node: Any) -> list[Instead]:
        out: list[Instead] = []
        for facts in self.leaves(node):
            out += [i for i in self.forms(facts) if i not in out]
        return out or [_ON_ITS_OWN]

    def entities(self, facts: MeasureFacts) -> list[str]:
        """The entities a per-entity form of this measure groups by: its own model's
        primary entity and snapshot entity. A measure with neither, such as emails_sent, still has
        its per-entity forms (such as avg(emails_sent per account)), and MeasureFacts
        says nothing of which entities reach it, so it is offered the entities the others name."""
        own = [e for e in (facts.primary_entity, facts.snapshot_of) if e]
        if own:
            return list(dict.fromkeys(own))
        found = [e for o in self.measures.values() for e in (o.primary_entity, o.snapshot_of)]
        return list(dict.fromkeys(e for e in found if e))


def _replace(node: Any, **changes: Any) -> Any:
    values = {f.name: getattr(node, f.name) for f in fields(node)}
    values.update(changes)
    return type(node)(**values)


def _article(word: str) -> str:
    return "an" if word[0] in "aeiou" else "a"


def _one_step(name: str) -> Reference:
    return Reference((ChainStep(name),))


def _divides(unit: str, grain: str) -> bool:
    """Whether one unit is a whole number of the call's periods."""
    if _GRAIN_RANK[unit] < _GRAIN_RANK[grain]:
        return False
    if grain == "day" or unit == grain:
        return True
    return grain != "week" and (grain, unit) in {
        ("month", "quarter"),
        ("month", "year"),
        ("quarter", "year"),
    }


def _children(node: Any) -> tuple[Any, ...]:
    """The formula nodes right under a node, in the order they are written."""
    if isinstance(node, Statistic | TimeFunction | Share):
        return (node.input,)
    if isinstance(node, Arithmetic):
        return (node.left, node.right)
    if isinstance(node, Negative):
        return (node.operand,)
    return ()


def _rebuilt(node: Any, children: list[Any]) -> Any:
    """The node with its children replaced (each a fresh node, as opening builds one)."""
    if isinstance(node, Statistic | TimeFunction | Share):
        return _replace(node, input=children[0])
    if isinstance(node, Arithmetic):
        return Arithmetic(node.op, children[0], children[1])
    if isinstance(node, Negative):
        return Negative(children[0])
    return node


def _time_depth(node: Any, below: list[int]) -> int:
    """How many time functions sit inside one another at the deepest point."""
    if isinstance(node, TimeFunction):
        return 1 + below[0]
    return max(below, default=0)


def _has_quotient(node: Any, below: list[bool]) -> bool:
    """Whether a formula is, or holds outside any function, a quotient of two values (not by a number)."""
    if isinstance(node, Arithmetic):
        if node.op == "/" and not isinstance(node.right, Lit) and not isinstance(node.left, Lit):
            return True
        return below[0] or below[1]
    if isinstance(node, Negative):
        return below[0]
    return isinstance(node, Conversion)


def _special(node: Any, below: list[tuple[Any, Any]]) -> tuple[Any, Any]:
    """In pre-order, the first statistic, time function, share or conversion of a tree, and its
    first statistic."""
    first = next((b[0] for b in below if b[0] is not None), None)
    stat = next((b[1] for b in below if b[1] is not None), None)
    if isinstance(node, Statistic):
        return node, node
    if isinstance(node, TimeFunction | Share | Conversion):
        return node, stat
    return first, stat


def _unsummable(node: Any, below: list[bool]) -> bool:
    """Whether a tree holds a statistic other than sum, a share or a conversion."""
    if (isinstance(node, Statistic) and node.stat != "sum") or isinstance(node, Share | Conversion):
        return True
    return any(below)


def _classes_of(facts: Sequence[MeasureFacts]) -> str:
    """Each measure once with its class, as a forbidden_by_rule message names them (the
    measure, its class)."""
    named = {f.name: f.governance.measure_class for f in facts}
    return ", ".join(
        f"{name} is {_article(c)} {c.replace('_', ' ')} measure" for name, c in named.items()
    )


def _direct_names(formula: Any) -> list[NameRef]:
    """The names the formula itself writes, outside any metric it names."""
    return [n for n in _walk(formula) if isinstance(n, NameRef)]


class _FormulaChecks:
    """check_formula at load for every metric of one package, sharing what each check works out:
    `check(formula)` gives what `check_formula(formula,
    measures=..., metrics=...)` gives. Checked inner metrics first, a metric chain of any depth is
    read once in all, with no recursion: a metric that passed is not walked again, since its own
    nodes pass every rule again whatever reads them."""

    def __init__(self, measures: Mapping[str, MeasureFacts], metrics: Mapping[str, Formula]):
        self._checker = _Checker(measures, metrics, (), None, None)
        self._done: dict[str, Refusal | None] = {}

    def check_metric(self, name: str) -> Refusal | None:
        """The refusal of one metric's formula, or None; worked out once."""
        if name not in self._done:
            formula = self._checker.metrics[name]
            self._done[name] = self.check(formula)
            if self._done[name] is None:
                self._checker.trusted.add(name)
        return self._done[name]

    def check(self, formula: Formula) -> Refusal | None:
        if isinstance(formula, MetricLine):
            formula = formula.formula
        return self._checker.run(formula)


def check_formula(
    formula: Formula,
    *,
    measures: Mapping[str, MeasureFacts],
    metrics: Mapping[str, Formula],
    columns: Collection[str] = (),
    by: Sequence[Reference] | None = None,
    grain: Grain | None = None,
) -> Refusal | None:
    """The formula rules and the non-additive grouping rule; with
    by=None (a metric at load) the call's grouping and grain are not read. Raises nothing."""
    if isinstance(formula, MetricLine):
        formula = formula.formula
    return _Checker(measures, metrics, columns, by, grain).run(formula)
