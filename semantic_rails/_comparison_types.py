"""Type compatibility of two column operands, using known declarations or catalog types."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from semantic_rails._grammar.classification import row_family
from semantic_rails._grammar.literals import _period, _show_number
from semantic_rails._profiler import _family, _unwrapped_type
from semantic_rails.grammar import Comparison, InList, Lit, Reference, _walk, print_tree
from semantic_rails.package_model import ModelDef
from semantic_rails.refusal import CallError, Refusal
from semantic_rails.result import WarehouseError


def column_pairs(value: Any) -> Iterator[tuple[Reference, Reference]]:
    for node in _walk(value):
        if isinstance(node, Comparison) and isinstance(node.value, Reference):
            yield node.name, node.value


def column_family(
    model: ModelDef, column: str, physical: Callable[[str], str | None]
) -> str | None:
    def resolve(name: str) -> str | None:
        raw = physical(name)
        if raw:
            return family(raw)
        return "time" if any(c.name == name for c in model.clocks) else None

    derived = model.derived.get(column)
    return resolve(column) if derived is None else row_family(derived.value, resolve)


def family(raw: str) -> str | None:
    name = _unwrapped_type(raw)
    if name.startswith("TIME") and not name.startswith("TIMESTAMP"):
        return "time-of-day"
    if name.startswith(("ENUM(", "ENUM8(", "ENUM16(")):
        return "text"
    return _family(raw)


def mismatch(left: str | None, right: str | None) -> str | None:
    if left and right and left != right:
        return f"Cannot compare {left} and {right} columns. Compare columns of compatible types."
    return None


# How a warehouse says that a column and a literal do not compare: DuckDB's own words, since its
# driver gives no code, PostgreSQL's SQLSTATE and ClickHouse's numbered code.
_DUCKDB_WORDS = ("Binder Error: Cannot compare values of type", "Conversion Error: ")
_TYPE_CODES = {
    "postgres": {"42883", "42804", "22P02", "22007", "22008"},
    "clickhouse": {"6", "27", "38", "41", "43", "53", "70", "72", "376", "386", "467"},
}


def refused_by_type(warehouse: str, error: WarehouseError) -> bool:
    if error.kind != "warehouse_error":
        return False
    if warehouse in ("duckdb", "motherduck", "ducklake"):
        return (error.message or "").startswith(_DUCKDB_WORDS)
    return error.code in _TYPE_CODES.get(warehouse, ())


# A column's family as a reply names it, and what a literal beside it has to be.
_KINDS = {
    "text": ("a text", "text"),
    "number": ("a number", "a number"),
    "boolean": ("a true or false", "true or false"),
    "time": ("a date or time", "a date"),
    "time-of-day": ("a time of day", "a time of day"),
    "uuid": ("a UUID", "a UUID"),
}


def literal_fault(
    at: str,
    node: Comparison | InList,
    kind: str | None,
    *,
    clock: bool = False,
    exact: bool = False,
) -> CallError | None:
    """The fault of comparing a column of this family with a literal that is no value of it, with
    the comparison to write; None when every literal reads as one, or the family is not known.

    Some warehouses answer such a comparison (DuckDB casts the text of `code = 5`, ClickHouse
    compares a moment with a number), so this explains a refusal and never makes one, unless it
    is ``exact``: then a literal is taken only as its column's own type is written, which every
    warehouse compares whatever the rows hold."""
    if kind not in _KINDS:
        return None
    values = node.values if isinstance(node, InList) else (node.value,)
    period = clock and isinstance(node, Comparison)  # `ordered_at = 2026-01` is the whole month
    reads = _written_as if exact else _reads_as
    wrong = [v for v in values if isinstance(v, Lit) and not reads(kind, v, period)]
    if not wrong:
        return None
    if exact and kind == "number" == wrong[0].kind:
        return CallError(
            at=at,
            problem=f"{print_tree(node.name)} is compared with a number of at most "
            f"{_WHOLE_DIGITS} digits before the point and {_FRACTION_DIGITS} after it.",
            fix="write the number with fewer digits",
        )
    column, noun = _KINDS[kind]
    shown = print_tree(node.name)
    fixed = {id(v): _example(kind, v) for v in wrong}
    example = print_tree(
        replace(node, values=tuple(dict.fromkeys(fixed.get(id(v), v) for v in node.values)))
        if isinstance(node, InList)
        else replace(node, value=fixed[id(node.value)])
    )
    lead = "write" if kind == "text" else f"compare it with {noun}, such as"
    return CallError(
        at=at,
        problem=f"{shown} is {column} column, and {_written(wrong[0])} is not {noun}.",
        fix=f"{lead} {example}",
    )


def _reads_as(kind: str, value: Lit, period: bool) -> bool:
    if value.kind == "null" or value.kind == kind:
        return True
    if value.kind not in ("text", "period"):
        return False
    text = str(value.value)
    if kind == "text" or (period and _period(text) is not None):
        return True
    if kind == "boolean":
        return text.lower() in _BOOLEAN_TEXTS
    read: dict[str, Callable[[str], object]] = {
        "number": Decimal,
        "time": dt.datetime.fromisoformat,
        "time-of-day": dt.time.fromisoformat,
        "uuid": uuid.UUID,
    }
    try:
        read[kind](text.strip())
    except (ValueError, ArithmeticError):
        return False
    return True


# The digits of a number that fit beside a column of any whole or decimal type in common use.
_WHOLE_DIGITS, _FRACTION_DIGITS = 19, 9
_EXACT = {
    "time": re.compile(r"\d{4}-\d\d-\d\d([ T]\d\d:\d\d(:\d\d(\.\d{1,9})?)?(Z|[+-]\d\d:\d\d)?)?"),
    "time-of-day": re.compile(r"\d\d:\d\d(:\d\d(\.\d{1,6})?)?"),
    "uuid": re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"),
}


def _written_as(kind: str, value: Lit, period: bool) -> bool:
    """Whether a literal is written as a value of this family is, in the one form every
    warehouse reads."""
    if value.kind == "number" == kind:
        number = Decimal(value.value)  # type: ignore[arg-type]
        exponent = number.normalize().as_tuple().exponent
        return number.adjusted() < _WHOLE_DIGITS and (
            isinstance(exponent, int) and -exponent <= _FRACTION_DIGITS
        )
    if value.kind in ("null", kind):
        return True
    if value.kind not in ("text", "period") or not _reads_as(kind, value, period):
        return False
    text = str(value.value)
    if kind == "text" or (period and _period(text) is not None):
        return True
    form = _EXACT.get(kind)
    return form is not None and form.fullmatch(text) is not None


_BOOLEAN_TEXTS = {"true", "false", "t", "f", "yes", "no", "y", "n", "on", "off", "1", "0"}


def _written(value: Lit) -> str:
    if value.kind == "number":
        return _show_number(value.value)  # type: ignore[arg-type]
    if value.kind == "boolean":
        return str(value.value).lower()
    text = str(value.value)
    return "'" + text.replace("'", "''") + "'" if value.kind == "text" else text


def _example(kind: str, value: Lit) -> Lit:
    """The literal to write: the call's own as text, else one of the right kind, near it for a
    date (the first day of a year or a period)."""
    if kind == "text":
        return Lit("text", _written(value))
    if kind == "time":
        period = _period(_written(value).strip("'"))
        return Lit("period", period.first_day.isoformat() if period else "2026-01-31")
    if kind == "number":
        return Lit("number", 10)
    if kind == "boolean":
        return Lit("boolean", True)
    return Lit("text", "10:30:00" if kind == "time-of-day" else str(uuid.UUID(int=0)))


# A conditional numeric operation requires a positive type match. A user-defined name
# beginning with "int", or an array of integers, does not establish a numeric input.
# DuckDB's BIGNUM is excluded because multiplication promotes it to floating point.
_NUMERIC_TYPE = re.compile(
    r"(?:U?(?:(?:TINY|SMALL|BIG|HUGE)INT|INT(?:EGER|8|16|32|64|128|256)?)"
    r"|FLOAT(?:32|64)?|DOUBLE(?: PRECISION)?|REAL|DECFLOAT(?:\(\d+\))?"
    r"|(?:DECIMAL(?:32|64|128|256)?|NUMBER|(?:BIG)?NUMERIC)(?:\(\d+(?:,\s*\d+)?\))?)"
    r"(?:\[(?:SB\d+|DOUBLE)\])?"
)


def scalar_type(raw: str | None) -> str | None:
    """A compact catalog label for a known physical type. Do not guess from a column's name."""
    if not raw:
        return None
    name = _unwrapped_type(raw)
    if _NUMERIC_TYPE.fullmatch(name):
        return "int" if "INT" in name else "decimal"
    return {"time": "datetime", "text": "text", "boolean": "bool"}.get(family(raw) or "")


def probe_problem(
    rows: tuple[tuple[Any, ...], ...],
    columns: tuple[str, ...],
    written: Mapping[str, Sequence[Any]] | None = None,
) -> Refusal | None:
    """Why the types read refuse the call, or None. ``written``: the values that the call compares
    with the column a field ``takes`` names the type of."""
    pairs = sum(re.fullmatch(r"t\d+_\d", name) is not None for name in columns)
    if len(rows) != 1 or not columns or len(rows[0]) != len(columns) or pairs % 2:
        raise ValueError("The warehouse returned an unreadable type check.")
    relied = [
        i
        for i, name in enumerate(columns)
        if name.startswith(("number", "text", "flag", "same", "takes"))
    ]
    held = {columns[i]: str(rows[0][i]) for i in relied}
    if problem := _not_held(held, written or {}):
        return Refusal("not_available", "unsupported", None, problem)
    rows = (tuple(raw for i, raw in enumerate(rows[0]) if i not in relied),)
    types = [family(str(raw)) for raw in rows[0]]
    for left, right in zip(types[:pairs:2], types[1:pairs:2], strict=True):
        if problem := mismatch(left, right):
            return Refusal("not_available", "unsupported", None, problem)
    if any(not _NUMERIC_TYPE.fullmatch(_unwrapped_type(str(raw))) for raw in rows[0][pairs:]):
        return Refusal(
            "not_available",
            "forbidden_by_rule",
            None,
            "This operation requires a supported numeric min/max input.",
        )
    return None


# The first and the last year whose days every type of a date or a moment holds; one that counts
# nanoseconds in 64 bits ends in 2262.
CERTAIN_YEARS = range(1700, 2200)
_DAY = re.compile(r"\d{4}-\d\d-\d\d")
_MOMENT = re.compile(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(\.\d{1,6})?")
_WHOLE = re.compile(r"-?[0-9]{1,38}")  # not `\d`, which takes the digits of every script
_DECIMAL = re.compile(r"(?:DECIMAL\d*|NUMBER|NUMERIC)\((\d+)(?:,\s*(\d+))?\)(?:\[SB\d+\])?")
_INT = re.compile(r"(U?)(TINY|SMALL|BIG|HUGE)?INT(EGER|8|16|32|64|128|256)?")
_BITS = {"TINY": 8, "SMALL": 16, "BIG": 64, "HUGE": 128}
_FLOATS = ("DOUBLE", "FLOAT", "REAL")


def certain_day(text: str) -> bool:
    """Whether ``text`` is a real day, or a moment of one, that every type of either holds."""
    try:
        return dt.datetime.fromisoformat(text).year in CERTAIN_YEARS
    except ValueError:
        return False


def beside_numbers(
    columns: Sequence[str], row: Sequence[Any], written: Sequence[tuple[str, Sequence[Any]]]
) -> dict[Any, Any]:
    """Each placeholder of a text that stands beside a column of numbers, and the placeholder of a
    whole number it becomes (`as_bound`), once the types ``written`` is about are read. ``takes``
    has let the text through, so it writes a whole number that the column holds."""
    types = dict(zip(columns, row, strict=True))
    slots = (
        value.slot
        for name, values in written
        if family(str(types[name])) == "number"
        for value in values
        if hasattr(value, "slot")
    )
    return {slot: replace(slot, type="integer") for slot in slots if slot.type == "string"}


def as_bound(
    statement: Any, values: Sequence[Any], numbers: Mapping[Any, Any], purpose: str
) -> tuple[Any, Sequence[Any]]:
    """A rendered statement and its values as they are bound: a text that writes a whole number is
    that number beside a column of numbers. The statement that asks for the types is sent before
    they are known, and reads no row, so there it is `0`, which a column of any size compares."""
    if numbers:
        slots = statement.parameters
        values = [int(v) if slot in numbers else v for slot, v in zip(slots, values, strict=True)]
        statement = replace(statement, parameters=tuple(numbers.get(slot, slot) for slot in slots))
    if purpose == "comparison_types":
        values = ["0" if isinstance(v, str) and _WHOLE.fullmatch(v) else v for v in values]
    return statement, values


def takes(raw: str, value: Any) -> bool:
    """Whether a column of the type ``raw`` holds ``value``, as a condition writes it. A warehouse
    turns the value into the column's type when it compares the first row, so one the type does not
    hold stops a statement that finds a row and no other. What is not known here is not held."""
    name, kind = _unwrapped_type(raw), family(raw)
    if isinstance(value, bool):
        return kind == "boolean"
    if isinstance(value, int):
        return kind == "number" and _holds_whole(name, value, compared=True)
    if not isinstance(value, str) or kind == "text":
        return isinstance(value, str)
    if kind == "number":
        whole = _WHOLE.fullmatch(value) is not None
        return whole and _holds_whole(name, int(value), compared=False)
    if kind == "time":
        written = _DAY.fullmatch(value) or (name != "DATE" and _MOMENT.fullmatch(value))
        return bool(written) and certain_day(value)
    return kind == "uuid" and _EXACT["uuid"].fullmatch(value) is not None


def _holds_whole(name: str, value: int, *, compared: bool) -> bool:
    """Whether a type of numbers holds a whole one. ``compared``: a number beside a column of whole
    numbers is compared in 64 bits where the column's type has fewer."""
    if made := _DECIMAL.fullmatch(name):
        return abs(value) < 10 ** (int(made[1]) - int(made[2] or 0))
    if made := _INT.fullmatch(name):
        bits = int(made[3]) if (made[3] or "").isdigit() else _BITS.get(made[2] or "", 32)
        if compared and -(2**63) <= value < 2**63:
            return True
        return 0 <= value < 2**bits if made[1] else -(2 ** (bits - 1)) <= value < 2 ** (bits - 1)
    if name.startswith(_FLOATS):
        return abs(value) < 10**38
    return name in {"NUMERIC", "BIGNUMERIC", "DECIMAL"} and abs(value) < 10**19


# Whole numbers of at most 64 bits, or decimals with no fraction: each fits beside the others.
_WHOLE_TYPE = re.compile(
    r"U?(?:(?:TINY|SMALL|BIG)INT|INT(?:EGER|8|16|32|64)?)"
    r"|(?:DECIMAL|NUMBER|NUMERIC)\(\d+(?:,\s*0)?\)(?:\[SB\d+\])?"
)


def _one_type(first: str, second: str) -> bool:
    """Whether two columns compare with neither converted to a type that may not hold it."""
    left, right = _unwrapped_type(first), _unwrapped_type(second)
    if left == right or family(first) == family(second) == "text":
        return True
    return bool(_WHOLE_TYPE.fullmatch(left) and _WHOLE_TYPE.fullmatch(right))


def _not_held(held: dict[str, str], written: Mapping[str, Sequence[Any]]) -> str | None:
    """Why a call under row conditions is refused for the types of its columns: a comparison would
    convert a column, for the rows the view hides too. It names no column: the view may hide it."""
    for name, raw in held.items():
        if name.startswith("takes"):
            if not all(takes(raw, value) for value in written[name]):
                return (
                    "This call compares a column with a value that the column's type may not hold, "
                    "so it is not answered under a caller's row conditions. Compare each column "
                    "with a value of its own type."
                )
            continue
        if name.startswith("same"):
            if name.endswith("_0") and not _one_type(raw, held[name[:-1] + "1"]):
                return (
                    "Two columns this call joins or compares hold different types, so it is not "
                    "answered under a caller's row conditions. Give both one type in the warehouse."
                )
            continue
        what = name.rstrip("0123456789_")
        wanted = {"number": "number", "text": "text", "flag": "boolean"}[what]
        if family(raw) != wanted:
            noun = {"number": "a number", "text": "a text", "flag": "true or false"}[what]
            return (
                f"This call compares a column with {noun}, and the column holds no such value, so "
                "it is not answered under a caller's row conditions. Compare each column with a "
                "value of its own type."
            )
    return None
