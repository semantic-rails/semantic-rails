"""Reading and displaying names, numbers and periods."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import NoReturn

from .trees import GrammarError, Period
from .words import _NAME_RULE, RESERVED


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
