"""Comparing values and rows, by the rules.

  integers and decimal amounts   at full precision
  rates and averages             to 6 places, compared within 0.000001
  dates                          ISO text, a month as its first day
  timestamps                     ISO text; in rows, two spellings of one instant are equal

A reply holds JSON values: a number, text, true or false, or null. A decimal amount comes as text
("136863.53"), so no digit is lost; an integer and a float come as numbers. Whether each column came
in the right form is its own check (facts.py, "value_forms"); here "136863.53", 136863.53 and a whole
number that equals them are the same amount."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from typing import Any

TOLERANCE = Decimal("0.000001")
_SLACK = Decimal("0.0000000005")  # so a float's own last bit never decides a comparison
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def as_number(value: Any) -> Decimal | None:
    """The value as a number, or None when it is not one. true and false are not numbers."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return Decimal(repr(value))
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str) and _NUMBER.match(value.strip()):
        try:
            return Decimal(value.strip())
        except InvalidOperation:
            return None
    return None


def _places(number: Decimal) -> int:
    exponent = number.normalize().as_tuple().exponent
    return -exponent if isinstance(exponent, int) and exponent < 0 else 0


def numbers_equal(expected: Any, got: Any) -> bool:
    """Whole numbers and decimal amounts exactly; rates and averages within 0.000001.

    The two values say which it is. So is anything the reply sent as a float (a float cannot hold
    every digit), and a decimal the reply sent with more than 6 places (the expected value was
    rounded to 6). Those must be equal digit for digit."""
    want, have = as_number(expected), as_number(got)
    if want is None or have is None:
        return False
    if want == have:
        return True
    exact = _places(want) < 6 and not isinstance(got, float) and _places(have) <= 6
    if exact:
        return False
    return abs(want - have) <= TOLERANCE + _SLACK


def _instant(text: str) -> dt.datetime | None:
    if not _STAMP.match(text):
        return None
    try:
        value = dt.datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def cell_equal(expected: Any, got: Any) -> bool:
    """One value of a row against the reply's."""
    if isinstance(expected, (dt.date, dt.datetime)):
        expected = expected.isoformat()  # an ISO date left without quotes in a case file
    if expected is None or got is None:
        return expected is None and got is None
    if isinstance(expected, bool) or isinstance(got, bool):
        return isinstance(expected, bool) and isinstance(got, bool) and expected == got
    if isinstance(expected, str) and isinstance(got, str):
        if expected == got:
            return True
        first, second = _instant(expected), _instant(got)
        if first is not None and second is not None:
            return first == second
        if as_number(expected) is not None and as_number(got) is not None:
            return numbers_equal(expected, got)
        return False
    if isinstance(expected, str) and as_number(expected) is None:
        return False  # text against a number
    if isinstance(got, str) and as_number(got) is None:
        return False  # a number against text
    return numbers_equal(expected, got)


def row_equal(expected: list[Any], got: Any) -> bool:
    return (
        isinstance(got, (list, tuple))
        and len(expected) == len(got)
        and all(cell_equal(a, b) for a, b in zip(expected, got, strict=False))
    )


def rows_equal(expected: list[list[Any]], got: Any, ordered: bool) -> bool:
    return first_difference(expected, got, ordered) is None


def first_difference(expected: list[list[Any]], got: Any, ordered: bool) -> str | None:
    """None when the rows are equal; otherwise one line that says where they first differ."""
    if got is None:
        return f"expected {len(expected)} rows, got no rows (null)"
    if not isinstance(got, list):
        return f"expected {len(expected)} rows, got {type(got).__name__}"
    if ordered:
        for index, want in enumerate(expected):
            if index >= len(got):
                return f"row {index + 1}: expected {show_row(want)}, got no row"
            if not row_equal(want, got[index]):
                return f"row {index + 1}: expected {show_row(want)}, got {show_row(got[index])}"
        if len(got) > len(expected):
            return f"row {len(expected) + 1}: expected no row, got {show_row(got[len(expected)])}"
        return None
    left = list(got)
    missing = []
    for want in expected:
        hit = next((i for i, have in enumerate(left) if row_equal(want, have)), None)
        if hit is None:
            missing.append(want)
        else:
            left.pop(hit)
    if missing:
        near = _nearest(missing[0], left)
        tail = f", got {show_row(near)}" if near is not None else ", got no such row"
        return f"row {show_row(missing[0][:1])[1:-1] or '(only)'}: expected {show_row(missing[0])}{tail}"
    if left:
        return f"expected no such row, got {show_row(left[0])}"
    return None


def _nearest(want: list[Any], rows: list[Any]) -> Any:
    """The reply's row that shares the most leading values with the one that is missing."""
    best, best_score = None, 0
    for row in rows:
        if not isinstance(row, (list, tuple)):
            continue
        score = 0
        for a, b in zip(want, row, strict=False):
            if not cell_equal(a, b):
                break
            score += 1
        if score > best_score:
            best, best_score = row, score
    return best


def show(value: Any) -> str:
    if value is None:
        return "(blank)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value if len(value) <= 80 else value[:77] + "..."
    return str(value)


def show_row(row: Any) -> str:
    if not isinstance(row, (list, tuple)):
        return repr(row)
    return "[" + ", ".join(show(v) for v in row) + "]"


def deep_equal(expected: Any, got: Any) -> bool:
    """Two JSON values: maps key by key, lists entry by entry in order, numbers by the rules above,
    text exactly. Used for result_fields and for comparing one reply with another."""
    if isinstance(expected, dict):
        return (
            isinstance(got, dict)
            and set(expected) == set(got)
            and all(deep_equal(value, got[key]) for key, value in expected.items())
        )
    if isinstance(expected, (list, tuple)):
        return (
            isinstance(got, (list, tuple))
            and len(expected) == len(got)
            and all(deep_equal(a, b) for a, b in zip(expected, got, strict=False))
        )
    if isinstance(expected, (dt.date, dt.datetime)):
        expected = expected.isoformat()
    if expected is None or got is None:
        return expected is None and got is None
    if isinstance(expected, bool) or isinstance(got, bool):
        return isinstance(expected, bool) and isinstance(got, bool) and expected == got
    if isinstance(expected, str) and isinstance(got, str):
        return expected == got
    if isinstance(got, (dict, list)):
        return False
    if isinstance(expected, str) or isinstance(got, str):
        # A decimal amount is text in a reply and a number in a case file (or the other way round).
        return (
            as_number(expected) is not None
            and as_number(got) is not None
            and numbers_equal(expected, got)
        )
    return numbers_equal(expected, got)
