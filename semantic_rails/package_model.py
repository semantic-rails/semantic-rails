"""semantic_rails.package_model: the loaded package, its entity graph, and the public Package."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import (
    PrivateAttr,
)

from semantic_rails.findings import Finding
from semantic_rails.grammar import ForEntry, Governance, MeasureLine, Reference
from semantic_rails.shapes import Empty, Gaps, Grain, Shape


@dataclass(frozen=True)
class KeyLine:  # one line of a model's keys:
    columns: tuple[
        str, ...
    ]  # one or more columns as written, in order; a derived name may stand here
    kind: Literal["primary", "unique", "foreign"]
    entity: str
    role: str | None  # None: a plain key
    line: int  # 1-based line in the model's file


@dataclass(frozen=True)
class DerivedColumn:  # one entry of a model's derived:
    name: str
    value: Any  # a RowValue over the table's real columns
    line: int


@dataclass(frozen=True)
class ClockDef:  # one entry of a model's clocks:
    name: str  # as listed: "sent_at", or "order.ordered_at" for a borrowed one
    borrowed: Reference | None  # the chain and column of a borrowed clock; None for the table's own


@dataclass(frozen=True)
class SnapshotDef:  # a model's snapshot:
    of: str | None
    every: str
    gaps: Gaps | None  # None: the package's fill.snapshot_gaps
    line: int


@dataclass(frozen=True)
class RollupDef:  # one entry of a model's rollups:; used by no call in 0.4.0
    table: str  # the rollup table's own name
    grain: Grain
    clock: str
    date: str
    keys: tuple[str, ...]
    dimensions: tuple[str, ...]
    measures: Mapping[str, str]  # measure -> the rollup's column that stores it


@dataclass(frozen=True)
class ModelDef:  # one model file
    name: str  # the file's name without .yml
    file: str  # "models/accounts.yml"
    table: str  # the warehouse name as written
    keys: tuple[KeyLine, ...]
    derived: Mapping[str, DerivedColumn]
    clocks: tuple[ClockDef, ...]
    dimensions: tuple[str, ...]
    measures: tuple[str, ...]  # names, in the file's order
    snapshot: SnapshotDef | None
    valid: tuple[str, str] | None  # (valid_from column, valid_to column)
    shared: bool
    rollups: Mapping[str, RollupDef]
    description: str | None
    business_owner: str | None = None
    technical_owner: str | None = None
    # The last covered day: written in the file or, with `from_loads`, put on a call's own copy of
    # the package once the loads table is read (`_load_dates`). None there: not known.
    as_of: dt.date | None = None
    from_loads: bool = False  # as_of: loads
    covered_from: dt.date | None = None  # the first covered day, from the loads table only
    unique: tuple[str, ...] = ()  # only an explicit model-level row key
    unique_line: int | None = None
    distinct: tuple[str, ...] = ()  # project these physical columns and remove repeated tuples
    # Which columns of `valid` a rename writes in double quotes: Snowflake keeps their letter case.
    valid_in_quotes: frozenset[str] = frozenset()


def same_table(warehouse: str, schema: str, one: str, other: str) -> bool:
    """Whether two `table:` names can be one table of the warehouse. Letter case and quote marks
    do not tell them apart, and neither does a database that only one of them names."""

    def readings(table: str) -> list[tuple[str, ...]]:
        whole = table if "." in table else f"{schema}.{table}"
        parts = tuple(part.strip(" `[]'\"").casefold() for part in whole.split("."))
        if len(parts) == 2 and warehouse in ("duckdb", "motherduck", "ducklake"):
            # there `a.t` is a table of the schema a, or of the main schema of the database a
            return [parts, (parts[0], "main", parts[1])]
        return [parts]

    return any(
        a[-len(b) :] == b or b[-len(a) :] == a for a in readings(one) for b in readings(other)
    )


# Warehouses that keep the letter case of a table's name as the engine writes it.
_TABLE_CASE_KEPT = frozenset({"bigquery", "clickhouse", "postgres"})


def physical_table(warehouse: str, schema: str, table: str) -> tuple[str, ...]:
    """A `table:` name as the parts that tell it from every other table. Unlike `same_table`, two
    names that may be two tables stay two: a database only one of them names keeps them apart."""
    whole = table if "." in table else f"{schema}.{table}"
    return tuple((whole if warehouse in _TABLE_CASE_KEPT else whole.casefold()).split("."))


@dataclass(frozen=True)
class LoadsDef:  # package.yml's loads:
    table: str  # the warehouse name as written
    name: str  # the column that holds a model's table
    from_: str | None  # the column of the first covered day
    through: str  # the column of the last complete day


@dataclass(frozen=True)
class MeasureDef:
    name: str
    model: str
    tree: MeasureLine
    text: str  # print_tree(tree)
    governance: Governance  # class and allowed operations, after allow:
    allow: tuple[str, ...] | None  # the allow: list as written; None when not written
    pinned_clock: str | None  # the clock after "by"; None when the line pins none
    unit: str | None
    internal: bool
    gaps: Gaps | None
    description: str | None
    tags: tuple[str, ...]
    file: str
    line: int
    business_owner: str | None = None
    technical_owner: str | None = None
    label: str | None = None
    empty: Empty | None = None  # None: 0 for a sum that may be added up, blank otherwise


@dataclass(frozen=True)
class MetricDef:
    name: str
    tree: Any  # a Formula
    text: str  # print_tree of its metric line, without the unit
    unit: str | None
    for_: tuple[ForEntry, ...]  # the long form's for: entries
    internal: bool
    description: str | None
    tags: tuple[str, ...]
    file: str
    line: int
    business_owner: str | None = None
    technical_owner: str | None = None
    label: str | None = None


@dataclass(frozen=True)
class EntityDef:  # one entity of graph.yml
    name: str
    disallowed_names: tuple[str, ...]
    primary_model: str | None  # the model that holds it as primary; None when no model does
    unique_models: tuple[str, ...]  # its unique side tables
    attributes: Mapping[str, str]  # attribute name -> the model that lists it under dimensions


@dataclass(frozen=True)
class LinkDef:  # one line of links:
    source: str  # a, in "a -> b"
    target: str  # b
    arrow: Literal["->", "<->"]
    model: str  # the model that holds it
    cardinality: Literal["many_to_one", "one_to_one"] | None  # None for a bridge
    dated: bool  # the model has valid:
    description: str | None
    line: int  # 1-based line in graph.yml
    optional: bool = False
    inferred: bool = False


@dataclass(frozen=True)
class RouteDef:  # one line of routes:
    model: str
    entity: str
    through: tuple[str, ...]
    as_role: str | None
    line: int


@dataclass(frozen=True)
class EntityGraph:  # graph.yml, checked against the models
    entities: Mapping[str, EntityDef]  # in graph.yml's order
    links: tuple[LinkDef, ...]
    routes: tuple[RouteDef, ...]


# Stands before a name no reply may show: a code point Unicode keeps for a program's own use
UNNAMED = "\ufdd0"


@dataclass(frozen=True)
class LoadedPackage:
    name: str
    root: str  # the folder it was loaded from; "" for texts held in memory
    revision: str  # the first 12 hex characters of sha256
    sha256: str  # the SHA-256 of the canonical parsed definitions, 64 hex characters
    warehouse: str
    schema: str
    timezone: str
    week_start: Literal["monday", "sunday"]
    empty_periods: Literal["none", "zero"]
    empty_periods_set_by: Literal["package", "default"]  # whether package.yml wrote the line
    snapshot_gaps: Gaps
    connection: (
        Mapping[str, str | int | bool] | None
    )  # package.yml's map, as data; not in the revision
    graph: EntityGraph
    models: Mapping[str, ModelDef]
    measures: Mapping[str, MeasureDef]  # every model's measures, by their one flat name
    metrics: Mapping[str, MetricDef]
    business_owner: str | None = None
    technical_owner: str | None = None
    loads: LoadsDef | None = None
    # Set only on the edition of a package one caller may name (`_undefined.edition`):
    unknown: frozenset[str] = frozenset()  # the names left out: words that mean nothing here,
    # also where a table or a column of the warehouse is spelled the same. A clock it has to keep
    # is named with `UNNAMED` before it, so no call writes it and no reply can show it unseen
    whole: LoadedPackage | None = None  # the package the names were left out of
    # Set only on the copy a call is written with again, once PostgreSQL has said that it has no
    # MIN or MAX of a type the call reads (`_answer.bounds_of_any_type`): a measure's min or max
    # of a column whose type the package does not say is then written for a value of any type
    bounds_of_any_type: bool = False


class Package(Shape):  # public
    name: str  # package: in package.yml
    root: str  # the folder it was loaded from
    revision: str
    warehouse: str
    timezone: str
    findings: tuple[Finding, ...]  # warnings and info findings only; a tuple, so a shared
    # Package cannot be changed; its JSON is a list
    _loaded: Any = PrivateAttr(default=None)  # the LoadedPackage; not in the dump


@dataclass(frozen=True)
class LoadResult:
    loaded: LoadedPackage | None  # None when any finding is an error
    package: Package | None  # the public value around loaded; None likewise
    findings: tuple[
        Finding, ...
    ]  # every finding, errors, warnings and info, ordered by file, then line
