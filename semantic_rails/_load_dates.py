"""semantic_rails._load_dates: the covered days a warehouse table gives the models of a call.

A model written `as_of: loads` takes its last covered day, and the first one when the package names
a column for it, from the `loads:` table of `package.yml`. The days are data, not definitions: a
run reads them once, on its own connection and before the answer's statements are written, and puts
them on a copy of the package that lives for that call. The package and its revision never change.

A model has days only when the table says so without doubt: exactly one row under the model's
`table:` as the model writes it, a DATE in `through`, and in `from` a DATE on or before it or
nothing. A blank `from` is a table whose first covered day is not known. Anything else leaves the
model with no days (`LoadDates.unknown`), and nothing is assumed in their place: not today, not the
last row, and never 0.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from semantic_rails.package_model import LoadedPackage, LoadsDef, Package
from semantic_rails.routing import RoutedCall
from semantic_rails.sql_ast import (
    SqlCall,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    Statement,
)

# What the statement returns, in order. The columns are read by position under these names.
_TABLE, _ROWS, _FROM, _THROUGH = "loads_table", "loads_rows", "loads_from", "loads_through"
_ISO_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# The days a ClickHouse Date32 holds: a comparison with any other cannot be written there.
_CLICKHOUSE_DAYS = (dt.date(1900, 1, 1), dt.date(2299, 12, 31))


@dataclass(frozen=True)
class LoadDates:
    """The covered days read for some models, and the models that have none to go by."""

    covered: Mapping[str, tuple[dt.date | None, dt.date]]  # model -> its first and last day
    unknown: frozenset[str]


def dated_by_loads(loaded: LoadedPackage, routed: RoutedCall) -> tuple[str, ...]:
    """The models a call reads whose covered days are in the loads table."""
    read = [measure.model for measure in routed.measures]
    if routed.listing is not None:
        read.append(routed.listing.model)
    return tuple(name for name in dict.fromkeys(read) if loaded.models[name].from_loads)


def loads_table(loaded: LoadedPackage, loads: LoadsDef) -> str:
    """The loads table as the SQL names it, under `schema:` unless it is written with its own."""
    return loads.table if "." in loads.table else f"{loaded.schema}.{loads.table}"


def loads_statement(loaded: LoadedPackage, models: Collection[str]) -> Statement:
    """One row per table of the models: how many rows the loads table has for it and its days."""
    loads = loaded.loads
    assert loads is not None  # the loader refuses as_of: loads without it
    source = "loads_1"

    def column(name: str) -> SqlIdentifier:
        return SqlIdentifier([source, name])

    def least(name: str) -> SqlCall:  # of one row, its own value
        return SqlCall("MIN", [column(name)])

    fields = [
        SqlField(column(loads.name), _TABLE),
        SqlField(SqlCall("COUNT", [SqlLiteral(1)]), _ROWS),
        *([] if loads.from_ is None else [SqlField(least(loads.from_), _FROM)]),
        SqlField(least(loads.through), _THROUGH),
    ]
    tables = sorted({loaded.models[name].table for name in models})
    tree = SqlSelect(
        select=fields,
        from_table=SqlTableRef(loads_table(loaded, loads), source),
        where=[SqlIn(column(loads.name), [SqlLiteral(table) for table in tables])],
        group_by=[column(loads.name)],
    )
    return Statement(frozenset({"coverage"}), tree)


def read_load_dates(
    loaded: LoadedPackage,
    models: Collection[str],
    names: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    text_days: bool,
) -> LoadDates:
    """The days of each model, from the rows of `loads_statement`. `text_days`: a day may come as
    ISO text (an executor's own reading of the rows), and otherwise only as a date."""
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        values = dict(zip(names, row, strict=True))
        if isinstance(values[_TABLE], str):
            found.setdefault(values[_TABLE], []).append(values)
    covered: dict[str, tuple[dt.date | None, dt.date]] = {}
    for model in models:
        entries = found.get(loaded.models[model].table, [])
        days = (
            _days(entries[0], loaded.warehouse, text_days=text_days) if len(entries) == 1 else None
        )
        if days is not None:
            covered[model] = days
    return LoadDates(MappingProxyType(covered), frozenset(models) - frozenset(covered))


def _days(
    entry: Mapping[str, Any], warehouse: str, *, text_days: bool
) -> tuple[dt.date | None, dt.date] | None:
    """The first and last covered day of one table's entry; None when they cannot be used."""
    if entry[_ROWS] not in (1, "1"):  # no single row to go by
        return None
    through = _day(entry[_THROUGH], text_days=text_days)
    start = entry.get(_FROM)
    first = None if start is None else _day(start, text_days=text_days)
    if through is None or (start is not None and first is None):
        return None
    if first is not None and first > through:
        return None
    if warehouse == "clickhouse":
        low, high = _CLICKHOUSE_DAYS
        if through < low or (first is not None and first > high):
            return None
    return first, through


def _day(value: Any, *, text_days: bool) -> dt.date | None:
    """A DATE as returned. A timestamp is no day: its time and zone would have to be guessed."""
    if type(value) is dt.date:
        return value
    if text_days and isinstance(value, str) and _ISO_DAY.fullmatch(value):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def with_load_dates(package: Package, dates: LoadDates) -> Package:
    """A copy of the package for one call, its models dated; the package given is not changed."""
    loaded: LoadedPackage = package._loaded
    models = dict(loaded.models)
    for name, (first, through) in dates.covered.items():
        models[name] = replace(models[name], covered_from=first, as_of=through)
    dated = package.model_copy()
    dated._loaded = replace(loaded, models=MappingProxyType(models))
    return dated
