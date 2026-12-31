"""The column summaries of an answer, read from its rows instead of asked of the warehouse.

``column_summaries`` is a statement over all the answer's rows. When the page already holds every
one of them, the same values can be read here, and the statement is one the warehouse need not
run. It is skipped only for values that come out the same to the last digit whatever the
warehouse's own rules: anything else gives None, and the statement runs as before.

- A text's order and equality are its collation's. The least and greatest of a text are never
  shown; its different values are counted only where no collation could make two of them one.
- A median is read as a float: a number whose float depends on how it is converted, and a middle
  whose last digit depends on the formula, give None.
- NaN, infinities, -0.0, the endless dates, and equal decimals written with different digits are
  ordered or picked by each warehouse in its own way.
- A column with no value has no type here: the statement reads it from the warehouse."""

from __future__ import annotations

import datetime as dt
import math
import re
import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

# Where the two are compared over random data (tests/query/test_local_summaries.py; DuckLake runs
# DuckDB in this process). A warehouse joins once it passes there. ClickHouse reads a median's
# input from its text, so only a whole number's is known.
_PROVEN = frozenset({"duckdb", "ducklake", "postgres", "clickhouse"})
_SCALARS = frozenset({str, bool, int, Decimal, float, dt.date, dt.datetime, uuid.UUID})
_ORDERED = frozenset({int, Decimal, float, dt.date, dt.datetime})
_EXACT = 2**51  # a whole number below it, and the middle of two of them, is a float exactly
# What a collation may hold equal in two plain texts: case, punctuation, a number's first zeros;
# and a jsonb its last ones after the point (1, 1.0 and 1.50, 1.5).
_LOOSE = re.compile(r"[^0-9a-z]+|(?<![0-9])0+(?=[0-9])")
_LAST_ZEROS = re.compile(r"(\.[0-9]*?)0+(?![0-9])")


def local_summaries(
    warehouse: str, rows: Sequence[Sequence[Any]], keys: int, width: int
) -> dict[str, Any] | None:
    """The row the ``column_summaries`` statement would give over ``rows``, all of the answer's,
    whose first ``keys`` columns of ``width`` are its groups; None when any value of it could
    come out different."""
    if warehouse not in _PROVEN or not rows:
        return None
    out: dict[str, Any] = {}
    for i in range(width):
        known = [row[i] for row in rows if row[i] is not None]
        kinds = {type(value) for value in known}
        if len(kinds) != 1 or not kinds <= _SCALARS or not all(map(_plain, known)):
            return None
        kind = kinds.pop()
        if kind is Decimal and len({value.as_tuple().exponent for value in known}) > 1:
            return None
        if i < keys:
            different = _different(known, kind, alone=keys == 1)
            if different is None:
                return None
            out[f"c{i}_values"] = different
        elif kind in (int, Decimal, float):
            median = _median(known, kind, whole=warehouse == "clickhouse")
            if median is None:
                return None
            out[f"c{i}_median"] = median
        if kind in _ORDERED:
            order = _moment if kind is dt.datetime else None
            out[f"c{i}_min"], out[f"c{i}_max"] = min(known, key=order), max(known, key=order)
    return out


def _moment(value: dt.datetime) -> dt.datetime:
    """What a time is ordered by. Python orders two times of one zone by the clock, which shows an
    hour twice when it goes back: a time with a zone is ordered in UTC, as the warehouse does."""
    return value if value.tzinfo is None else value.astimezone(dt.UTC)


def _plain(value: Any) -> bool:
    """Whether every warehouse orders and compares the value alike."""
    if isinstance(value, float):
        return math.isfinite(value) and (value != 0 or math.copysign(1, value) > 0)
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, dt.date):
        return dt.MINYEAR < value.year < dt.MAXYEAR
    return True


def _different(known: list[Any], kind: type, *, alone: bool) -> int | None:
    """How many different values there are, or None where the warehouse could count fewer. The
    groups of a key that is ``alone`` are already different by the warehouse's own rules."""
    values = set(known)
    if alone and len(values) == len(known):
        return len(values)
    if kind is dt.datetime:  # the driver may have cut digits two of them differ by
        return None
    if kind is str:
        if not all(value.isascii() for value in values):
            return None
        loose = {_LOOSE.sub("", _LAST_ZEROS.sub(r"\1", value.lower())) for value in values}
        if len(loose) < len(values):
            return None
    return len(values)


def _median(known: list[Any], kind: type, *, whole: bool) -> float | None:
    """The median as a float, or None where its last digit is the warehouse's to choose."""
    if kind is not int and whole:
        return None
    if kind is int and max(map(abs, known)) > _EXACT:
        return None
    if kind is Decimal and any(
        abs(value.scaleb(-value.as_tuple().exponent)) > _EXACT or value.as_tuple().exponent < -22
        for value in known
    ):
        return None
    ordered = sorted(map(float, known))
    low, high = ordered[(len(ordered) - 1) // 2], ordered[len(ordered) // 2]
    middles = {low + (high - low) * 0.5, (low + high) / 2, low * 0.5 + high * 0.5}
    return middles.pop() if len(middles) == 1 else None
