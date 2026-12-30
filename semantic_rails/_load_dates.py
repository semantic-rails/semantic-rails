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
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from semantic_rails.package_model import LoadedPackage, LoadsDef, Package, same_table
from semantic_rails.sql_ast import (
    SqlCall,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    Statement,
)

if TYPE_CHECKING:
    from semantic_rails.routing import RoutedCall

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


@dataclass(frozen=True)
class LoadsEntry:
    """What the loads table holds under one name: how many rows, and their least days."""

    rows: Any
    first: Any
    through: Any


def dated_by_loads(loaded: LoadedPackage, routed: RoutedCall) -> tuple[str, ...]:
    """The models a call reads whose covered days are in the loads table."""
    read = [measure.model for measure in routed.measures]
    if routed.listing is not None:
        read.append(routed.listing.model)
    return tuple(name for name in dict.fromkeys(read) if loaded.models[name].from_loads)


def table_of_a_model(loaded: LoadedPackage) -> str | None:
    """The model whose table, or a rollup of it, the loads table is; None when it is its own."""
    if loaded.loads is None:
        return None
    for name, model in loaded.models.items():
        for table in (model.table, *(rollup.table for rollup in model.rollups.values())):
            if same_table(loaded.warehouse, loaded.schema, loaded.loads.table, table):
                return name
    return None


def loads_table(loaded: LoadedPackage, loads: LoadsDef) -> str:
    """The loads table as the SQL names it, under `schema:` unless it is written with its own."""
    return loads.table if "." in loads.table else f"{loaded.schema}.{loads.table}"


def loads_statement(loaded: LoadedPackage, models: Collection[str]) -> Statement:
    """One row per table of the models: how many rows the loads table has for it and its days."""
    loads = loaded.loads
    assert loads is not None  # the loader refuses as_of: loads without it
    source = "loads_1"
    tree = entries_select(
        SqlTableRef(loads_table(loaded, loads), source),
        SqlIdentifier([source, loads.name]),
        None if loads.from_ is None else SqlIdentifier([source, loads.from_]),
        SqlIdentifier([source, loads.through]),
        sorted({loaded.models[name].table for name in models}),
    )
    return Statement(frozenset({"coverage"}), tree)


def entries_select(
    source: SqlTableRef,
    name: SqlExpr,
    first: SqlExpr | None,
    through: SqlExpr,
    tables: Sequence[str],
) -> SqlSelect:
    """The loads table's entries for tables, each under the name it is written with there. A
    query and `check` send this one statement and read it by `entries_of` and `covered_days`."""
    fields = [
        SqlField(name, _TABLE),
        SqlField(SqlCall("COUNT", [SqlLiteral(1)]), _ROWS),
        *([] if first is None else [SqlField(SqlCall("MIN", [first]), _FROM)]),
        SqlField(SqlCall("MIN", [through]), _THROUGH),  # of one row, its own value
    ]
    return SqlSelect(
        select=fields,
        from_table=source,
        where=[SqlIn(name, [SqlLiteral(table) for table in tables])],
        group_by=[name],
    )


def entries_of(table: str, rows: Iterable[Mapping[str, Any]]) -> list[LoadsEntry]:
    """The entries of a table, from the rows of `entries_select`: those under its name exactly as
    the model writes it. A warehouse may compare names in any letter case; this does not."""
    return [
        LoadsEntry(row[_ROWS], row.get(_FROM), row[_THROUGH])
        for row in rows
        if row[_TABLE] == table
    ]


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
    found = [dict(zip(names, row, strict=True)) for row in rows]
    covered: dict[str, tuple[dt.date | None, dt.date]] = {}
    for model in models:
        entries = entries_of(loaded.models[model].table, found)
        days = covered_days(entries, loaded.warehouse, text_days=text_days)
        if days is not None:
            covered[model] = days
    return LoadDates(MappingProxyType(covered), frozenset(models) - frozenset(covered))


def covered_days(
    entries: Sequence[LoadsEntry], warehouse: str, *, text_days: bool
) -> tuple[dt.date | None, dt.date] | None:
    """The first and last covered day of a table's entries; None when they cannot be used."""
    if len(entries) != 1 or entries[0].rows not in (1, "1"):  # no single row to go by
        return None
    entry = entries[0]
    through = _day(entry.through, text_days=text_days)
    first = None if entry.first is None else _day(entry.first, text_days=text_days)
    if through is None or (entry.first is not None and first is None):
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
