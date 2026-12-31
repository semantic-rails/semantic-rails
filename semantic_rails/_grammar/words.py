"""The closed vocabulary of the grammar."""

from __future__ import annotations

import re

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
    "now": "now(), the call's UTC timestamp",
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
_TO_DATE = {"ytd": "year", "qtd": "quarter", "mtd": "month"}  # what each one starts again with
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
    "conversion": "conversion(<base>, <converted> per <name> [+ <name> ...], within <n> <unit>), such as "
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
    | (set(ROW_CALLS) - {"now"})  # now() and a column named now are unambiguous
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

# Letters that different warehouses fold to lower case differently; no text word reads one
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

# What a warehouse cannot take, from its dialect (dialects.py): call names, date_diff units,
# and decimal casts
_NO_CALLS = {"clickhouse": frozenset({"trim"})}
_DIFF_UNITS_DROPPED = {
    "snowflake": frozenset({"week"}),
    "bigquery": frozenset({"week"}),
    "clickhouse": frozenset({"week"}),
    "athena": frozenset(_DIFF_UNITS) - {"day"},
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
    "condition": "<name> <comparison> <literal or name>, in (literal, ...), or a text word with "
    "'quoted text', joined by and, or, not",
    "row_condition": "<name> <comparison> :<parameter>, such as region = :region",
    "for_entry": "<entity> with <measure> <comparison> <number>, or <entity> with (<measure> where "
    "<condition>) <comparison> <number>, then [ over window | over all time | over <period>], such "
    "as account with (users where country = 'US') > 0",
    "call_for_entry": "<entity> with <measure> <comparison> <number>, or <entity> with (<measure> "
    "where <condition>) <comparison> <number>, or <entity> with [not ]any(<entity>[ where "
    "<condition>]), then [ over window | over all time | over <period>], such as account with "
    "any(user where country = 'US')",
    "reference": "a name, or a chain of names joined by dots, such as account.plan or any(user).country",
    "order_entry": "<result column>[ asc | desc], such as emails_sent desc",
    "period": "a period literal: 2026, 2026-Q1, 2026-06 or 2026-06-30; a week is written as its first day",
    "key_columns": "a column, or columns joined by +, such as currency + rate_date",
    "key_line": "<kind> <entity>[ as <role>], the kind primary, unique or foreign, such as "
    "foreign user as owner",
    "link_key": "write a -> b, a ->? b or a <-> b",
    "route_key": "<model> -> <entity>",
    "route_value": "through <name>[.<name>...][ as <role>], or as <role>",
}
