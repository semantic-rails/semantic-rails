"""semantic_rails._profiler: the profiler's warehouse statements, private to the engine.

`list_tables`, `profile_table`, `check_link` and `compare_routes` as typed statements, for
`profile` and its `Profile`, within the bounds of the profiling tools: the smallest and largest
value of every text column unless `counts_only`; up to 3 orphan key values and up to 3 key values
of the member table. A key is an SQL-tree expression, a column or a derived column's expression.

Every statement is built as an SQL tree of `sql_ast.py` and rendered by `renderer.py` with the
dialect of `dialects.py` for the connection's warehouse; no SQL text is written here. Every
statement is bounded: it returns a few rows by construction or carries a `LIMIT`, value lists hold
at most 8 values and examples at most 3, and `counts_only` turns every value off. The whole call
shares one time budget (`timeout_s`), which bounds each statement through the adapter's own
statement timeout; past it, the result is `stopped` and holds what was reached. Each statement
function runs on an adapter it is given and never opens or closes one.

Missing join partners are found with a constant `hit = 1` column, never with a blank joined column,
since ClickHouse fills a miss with 0 or ''.

The statements of `check`'s other live checks are built the same way: `check_unique`
(`key_unique`), `check_snapshot_grain` (`snapshot_grain`), `check_snapshot_gaps` (`snapshot_gaps`,
with each month's closing day the last day of the month that has any row) and `check_overlaps`
(`valid_overlaps`). Each reads its table whole, and above `max_rows` without `full` measures
nothing: uniqueness is never claimed from a sample.
Each statement function takes the session's `time_zone` (the package's `timezone`, in which days are
taken); `list_tables` reads one catalog of a dotted `schema:` and finds a table whatever its letter
case; a dated hop of `compare_routes` is read as of a moment.
"""

from __future__ import annotations

import datetime as dt
import decimal
import math
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from semantic_rails._connection_executor import UNREADABLE_ROWS, ExecutorAdapter
from semantic_rails._load_dates import covered_days, entries_of, entries_select
from semantic_rails._warehouse_errors import driver_kind
from semantic_rails.dialects import SqlDialect, dialect_for_warehouse
from semantic_rails.renderer import names_as_written, render_select_for_profile
from semantic_rails.reports import (
    ColumnProfile,
    ColumnTypeOf,
    GrainCheck,
    PackageInvalid,
    Profile,
    ProfileRead,
    SnapshotGuess,
    TableListing,
    ValueCount,
)
from semantic_rails.result import WarehouseError
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlJoin,
    SqlLiteral,
    SqlOrder,
    SqlOrderTerm,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    SqlWindow,
    boolean_chain,
    build_negation,
    sql_nodes,
)
from semantic_rails.sql_identifiers import HOLDS_A_VARIABLE, holds_a_variable
from semantic_rails.sql_preparation import marked

if TYPE_CHECKING:
    from semantic_rails.db_parts.base import WarehouseAdapter
    from semantic_rails.shapes import Cell

FEW_COLUMNS = 5  # columns read at once where DuckDB has no memory for all of them
SHORT_LIST = 8  # every value of a column with at most this many is listed
EXAMPLES = 3  # orphan keys, member keys and disagreeing pairs shown, never more
GRAIN_CHECKS = 3  # column sets tested for one row each
SNAPSHOT_FILL = 0.9  # a snapshot fills at least 90% of its key-by-date grid
MAX_TABLES = 1_000  # tables one listing reads
MAX_CATALOG_COLUMNS = 20_000  # columns one listing reads
# What a key column's name ends with, for the key-and-date grain candidates.
_KEY_SUFFIXES = ("_id", "_key", "_code", "_sk")
# Warehouses whose information_schema holds table_constraints and key_column_usage.
_DECLARES_KEYS = frozenset({"duckdb", "motherduck", "postgres"})
# Warehouses whose tables are named catalog.schema.table in a statement.
_THREE_PART_NAMES = frozenset({"duckdb", "motherduck", "ducklake", "bigquery"})
# The longest statement bound sent, in seconds (`_connection.py`'s `_LONGEST_S`): a 32-bit count
# of milliseconds, which every adapter takes.
_LONGEST_S = 2_147_483

Status = Literal["ok", "stopped", "failed"]
Key = Sequence[SqlExpr]

MATCH_COUNTS = ("null_source", "zero_matches", "one_match", "multiple_matches")
_ORPHANS = ("rows", "blank", "matched", "orphan_rows", "orphan_keys")
LINK_COUNTS = (*_ORPHANS, "targets_reached", "most_rows_per_target", *MATCH_COUNTS)
_REPEATS = ("rows", "distinct_keys", "blank_keys", "repeated_keys", "extra_rows")
UNIQUE_COUNTS = (*_REPEATS, *MATCH_COUNTS)


# ---------------------------------------------------------------- the typed results


@dataclass(frozen=True, kw_only=True)
class StatementRun:
    """What every statement reports: how it ended, the statements sent and the wall time."""

    status: Status
    sql: tuple[str, ...]
    seconds: float
    warehouse_error: WarehouseError | None


@dataclass(frozen=True, kw_only=True)
class ReadScope:
    """Which rows of the table read were read: all, or the first `max_rows` as a sample."""

    rows: int | None  # rows read (inside the sample when sampled)
    whole: bool | None
    sampled_rows: int | None  # the sample's size, or None when whole


@dataclass(frozen=True, kw_only=True)
class Listing(StatementRun):
    """`list_tables`: the tables and views of a schema, from the warehouse's catalog only."""

    tables: tuple[TableListing, ...] | None  # None when not reached
    complete: bool  # False when MAX_TABLES or MAX_CATALOG_COLUMNS cut the listing
    # Each table's name as a statement reads it (`relation`), for the other statements' `table`; a
    # table whose own name holds a dot has none
    relations: Mapping[str, str]


@dataclass(frozen=True, kw_only=True)
class TableProfile(StatementRun):
    """`profile_table`: one table, in the fields of its `TableProfile`."""

    read: ReadScope
    table_rows: int | None  # the table's own row count when it was counted before a sample
    columns: tuple[ColumnProfile, ...] | None
    not_profiled: tuple[str, ...]
    grain_checks: tuple[GrainCheck, ...]
    snapshot: SnapshotGuess | None
    message: str


@dataclass(frozen=True, kw_only=True)
class OrphanExample:
    """One orphan key of `check_link`, its rows, and one key value of the member table beside it
    (null when the member table has fewer key values than there are orphan examples)."""

    key: Cell | list[Cell]
    rows: int
    member_key: Cell | list[Cell]


@dataclass(frozen=True)
class MemberLookup:
    table: SqlTableRef
    source_key: Key
    member_key: Key
    as_of: tuple[SqlExpr, SqlExpr, SqlExpr] | None = None


@dataclass(frozen=True, kw_only=True)
class LinkCounts(StatementRun):
    """`check_link`: do a table's key values reach the member table's key
    (`link_orphans` and `key_orphans`)? A count not reached is None."""

    read: ReadScope
    counts: dict[str, int | None]
    bridge: dict[str, Any] | None
    examples: tuple[OrphanExample, ...]
    tables_read: dict[str, list[str]]


@dataclass(frozen=True, kw_only=True)
class RouteHop:
    """One hop of a way: the hop table, its key (matched to the values the way carries so far)
    and what it carries on (the next hop's values, or at the last hop the member's key)."""

    table: SqlTableRef
    key: Key
    to: Key
    # A dated hop (a table with `valid:`): its start and end columns and the moment it is read
    # at, so a key leads to the one version valid then.
    as_of: tuple[SqlExpr, SqlExpr, SqlExpr] | None = None


@dataclass(frozen=True, kw_only=True)
class Route:
    """A way from a table to an entity's member: the table's own values it starts from, then
    its hops (as a `routes` line writes it)."""

    start: Key
    hops: Sequence[RouteHop]


@dataclass(frozen=True, kw_only=True)
class RoutePair:
    """Two members the two ways land on for the same rows, and how many rows."""

    first: Cell | list[Cell]
    second: Cell | list[Cell]
    rows: int


@dataclass(frozen=True, kw_only=True)
class RouteCounts(StatementRun):
    """`compare_routes`: for each row of the table, which member each way lands on
    (`route_divergence`). A count not reached is None."""

    read: ReadScope
    rows: int | None
    agree: int | None
    disagree: int | None
    only_first: int | None
    only_second: int | None
    neither: int | None
    examples: tuple[RoutePair, ...]
    tables_read: dict[str, list[str]]


# ---------------------------------------------------------------- one call's session


class _Stopped(Exception):
    """The call's time budget ran out."""


# Whether the session reading now reads an executor's rows (`_Session`, `_int`).
_FROM_EXECUTOR: ContextVar[bool] = ContextVar("_FROM_EXECUTOR", default=False)


class _Failed(Exception):
    """The warehouse refused a statement."""

    def __init__(self, error: WarehouseError) -> None:
        super().__init__(error.message)
        self.error = error


@dataclass
class _Session:
    """The statements of one call on one adapter, inside one time budget."""

    adapter: WarehouseAdapter
    dialect: SqlDialect
    timeout_s: float
    # The zone the statements run their session in: the package's `timezone`, in which days are
    # taken, as the query path sends it. None leaves the adapter's own.
    time_zone: str | None = None
    started: float = field(default_factory=time.monotonic)
    sql: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Whose rows the counts read now are: an embedder's executor, or the engine's own
        # driver; `_int` blames each for its own.
        _FROM_EXECUTOR.set(isinstance(self.adapter, ExecutorAdapter))

    @property
    def seconds(self) -> float:
        return round(time.monotonic() - self.started, 3)

    def run(self, query: SqlSelect, *, rows: int) -> list[dict[str, Any]]:
        """Render `query` for the warehouse, send it with the time left and a row cap, and
        return its rows."""
        left = self.started + self.timeout_s - time.monotonic()
        if left <= 0:
            raise _Stopped
        with names_as_written():  # the catalog's spelling of a name, quoted where it must be
            rendered = render_select_for_profile(query, dialect=self.dialect)
        prepared = self.dialect.prepare_query(rendered)
        if holds_a_variable(prepared.sql, self.dialect.name):
            raise _Failed(
                WarehouseError(kind="warehouse_error", message=HOLDS_A_VARIABLE, code=None)
            )
        self.sql.append(prepared.sql)
        if not isinstance(self.adapter, ExecutorAdapter):
            prepared = replace(prepared, sql=marked(prepared.sql, "profile"))
        # rounded up, so the adapter stops a statement no earlier than the budget ends; at most
        # what every adapter takes, so a larger (or infinite) bound runs unbounded
        limits: dict[str, Any] = {
            "statement_timeout_ms": max(1, math.ceil(min(left, _LONGEST_S) * 1000)),
            "max_rows": rows,
        }
        if self.time_zone:
            limits["time_zone"] = self.time_zone
        try:
            found = self.adapter.query_prepared(prepared, limits=limits)
        except Exception as fault:
            if time.monotonic() >= self.started + self.timeout_s:
                raise _Stopped from fault
            raise _Failed(warehouse_error_of(fault, self.dialect.name)) from fault
        if time.monotonic() > self.started + self.timeout_s:
            # The statement outran the budget: a warehouse whose own timeout is counted in whole
            # seconds (ClickHouse) let it finish late. A call past timeout_s is STOPPED,
            # so its late answer is not used.
            raise _Stopped
        return self._read(query, found)

    def one(self, query: SqlSelect) -> dict[str, Any]:
        """The one row of a statement that always gives one (an aggregate with no grouping)."""
        rows = self.run(query, rows=1)
        if not rows:
            raise _Failed(self._unreadable())
        return rows[0]

    def _read(self, query: SqlSelect, found: Sequence[Any]) -> list[dict[str, Any]]:
        """Each row read strictly by the statement's own column names: a row that
        lacks one, or is no mapping, makes the statement `_Failed` with a
        `warehouse_error`, here where it is read, and never gives a partial answer."""
        names = [item.alias for item in query.select]
        rows: list[dict[str, Any]] = []
        for row in found:
            if not isinstance(row, Mapping) or any(name not in row for name in names):
                raise _Failed(self._unreadable())
            rows.append(dict(row))
        return rows

    def _unreadable(self) -> WarehouseError:
        message = (
            UNREADABLE_ROWS
            if isinstance(self.adapter, ExecutorAdapter)
            else "The warehouse returned rows that lack a column the statement names."
        )
        return WarehouseError(kind="warehouse_error", message=message, code=None)

    def ended(self, status: Status, error: WarehouseError | None = None) -> dict[str, Any]:
        return {
            "status": status,
            "sql": tuple(self.sql),
            "seconds": self.seconds,
            "warehouse_error": error,
        }


def warehouse_error_of(fault: BaseException, warehouse: str) -> WarehouseError:
    """The warehouse's own error, unchanged: the innermost cause the adapter wrapped. Its kind
    says when DuckDB ran out of memory, as a query's does."""
    root = fault
    while root.__cause__ is not None:
        root = root.__cause__
    message = str(root).strip() or type(root).__name__
    kind = driver_kind(fault, warehouse, "warehouse_error")
    return WarehouseError(kind=kind, message=message, code=None)


# ---------------------------------------------------------------- list_tables


def list_tables(
    adapter: WarehouseAdapter,
    warehouse: str,
    schema: str,
    *,
    table: str | None = None,
    timeout_s: float = 30.0,
    catalog: str | None = None,
    ignore_case: bool = False,
) -> Listing:
    """The tables and views of `schema` (or the one `table`), each with its columns and types as
    the catalog writes them and its declared keys. Reads the catalog only: no table is scanned.
    The adapter path has no row estimates, so `row_estimate` is null.
    `catalog` keeps the schema of that catalog only (a dotted `schema:`, `catalog.schema`);
    `ignore_case` finds `table` whatever the letter case the catalog writes it in."""
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s)
    try:
        tables, complete, relations = _catalog(
            session, warehouse, schema, table, catalog=catalog, ignore_case=ignore_case
        )
    except _Stopped:
        return Listing(tables=None, complete=False, relations={}, **session.ended("stopped"))
    except _Failed as failed:
        return Listing(
            tables=None, complete=False, relations={}, **session.ended("failed", failed.error)
        )
    return Listing(
        tables=tuple(tables), complete=complete, relations=relations, **session.ended("ok")
    )


def _catalog_view(warehouse: str, catalog: str | None, schema: str, view: str) -> SqlTableRef:
    """A view of the warehouse's catalog. BigQuery keeps one in each dataset, and refuses a read
    that names neither a dataset nor a region (docs.cloud.google.com/bigquery/docs/
    information-schema-intro)."""
    if warehouse != "bigquery":
        return SqlTableRef(f"information_schema.{view}")
    dataset = f"{catalog}.{schema}" if catalog else schema
    return SqlTableRef(f"{dataset}.INFORMATION_SCHEMA.{view.upper()}")


def _catalog(
    session: _Session,
    warehouse: str,
    schema: str,
    table: str | None,
    *,
    catalog: str | None = None,
    ignore_case: bool = False,
) -> tuple[list[TableListing], bool, dict[str, str]]:
    def named(prefix: str, column: str, value: str) -> SqlExpr:
        if ignore_case:
            return _eq(SqlCall("LOWER", [_col(prefix, column)]), SqlLiteral(value.lower()))
        return _eq(_col(prefix, column), SqlLiteral(value))

    def where(prefix: str) -> list[SqlExpr]:
        found: list[SqlExpr] = [named(prefix, "table_schema", schema)]
        if catalog is not None:
            found.append(named(prefix, "table_catalog", catalog))
        elif warehouse == "motherduck":  # which lists the tables of every database of the account
            named_one = SqlCall("LOWER", [SqlCall("CURRENT_DATABASE", [])])
            found.append(_eq(SqlCall("LOWER", [_col(prefix, "table_catalog")]), named_one))
        if table is not None:
            found.append(named(prefix, "table_name", table))
        return found

    kinds = session.run(
        SqlSelect(
            select=[
                _field(_col("", "table_catalog"), "catalog"),
                _field(_col("", "table_schema"), "schema"),
                _field(_col("", "table_name"), "name"),
                _field(_col("", "table_type"), "kind"),
            ],
            from_table=_catalog_view(warehouse, catalog, schema, "tables"),
            where=where(""),
            order_by=[SqlOrder(_col("", "table_name"), "ASC")],
            limit=MAX_TABLES + 1,
        ),
        rows=MAX_TABLES + 1,
    )
    # An output name is quoted wherever it is read, and Snowflake holds these columns under names
    # in capitals: so no output name here is a column's.
    columns = session.run(
        SqlSelect(
            select=[
                _field(_col("", "table_catalog"), "catalog"),
                _field(_col("", "table_schema"), "schema"),
                _field(_col("", "table_name"), "name"),
                _field(_col("", "column_name"), "column"),
                _field(_col("", "data_type"), "type"),
            ],
            from_table=_catalog_view(warehouse, catalog, schema, "columns"),
            where=where(""),
            order_by=[
                SqlOrder(_col("", "table_name"), "ASC"),
                SqlOrder(_col("", "ordinal_position"), "ASC"),
            ],
            limit=MAX_CATALOG_COLUMNS + 1,
        ),
        rows=MAX_CATALOG_COLUMNS + 1,
    )
    # Ignoring letter case, a schema may be found under two spellings (`BIG` and `big`): the one
    # spelled as written is kept, else the first, so two tables are never read as one.
    place: tuple[object, object] | None = None
    if ignore_case and kinds:
        place = next(
            ((row.get("catalog"), row["schema"]) for row in kinds if row["schema"] == schema),
            (kinds[0].get("catalog"), kinds[0]["schema"]),
        )

    def kept(row: Mapping[str, Any]) -> bool:
        return place is None or (row.get("catalog"), row["schema"]) == place

    kinds = [row for row in kinds if kept(row)]
    columns = [row for row in columns if kept(row)]
    keys: dict[str, dict[str, list[str]]] = {}
    if warehouse in _DECLARES_KEYS:
        on = boolean_chain(
            "AND",
            [_eq(_col("c", part), _col("k", part)) for part in _CONSTRAINT_KEY],
        )
        declared = session.run(
            SqlSelect(
                select=[
                    _field(_col("c", "table_catalog"), "catalog"),
                    _field(_col("c", "table_schema"), "schema"),
                    _field(_col("c", "table_name"), "table_name"),
                    _field(_col("c", "constraint_name"), "constraint_name"),
                    _field(_col("k", "column_name"), "column_name"),
                ],
                from_table=SqlTableRef("information_schema.table_constraints", "c"),
                joins=[
                    SqlJoin("INNER", SqlTableRef("information_schema.key_column_usage", "k"), on)
                ],
                where=[
                    *where("c"),
                    SqlIn(
                        _col("c", "constraint_type"),
                        [SqlLiteral("PRIMARY KEY"), SqlLiteral("UNIQUE")],
                    ),
                ],
                order_by=[
                    SqlOrder(_col("c", "table_name"), "ASC"),
                    SqlOrder(_col("c", "constraint_type"), "ASC"),  # PRIMARY KEY first
                    SqlOrder(_col("c", "constraint_name"), "ASC"),
                    SqlOrder(_col("k", "ordinal_position"), "ASC"),
                ],
                limit=MAX_CATALOG_COLUMNS,
            ),
            rows=MAX_CATALOG_COLUMNS,
        )
        for row in declared:
            if not kept(row):
                continue
            per_table = keys.setdefault(str(row["table_name"]), {})
            per_table.setdefault(str(row["constraint_name"]), []).append(str(row["column_name"]))
    complete = len(kinds) <= MAX_TABLES and len(columns) <= MAX_CATALOG_COLUMNS
    by_table: dict[str, list[ColumnTypeOf]] = {}
    for row in columns[:MAX_CATALOG_COLUMNS]:
        by_table.setdefault(str(row["name"]), []).append(
            ColumnTypeOf(name=str(row["column"]), type=str(row["type"]))
        )
    listed = [
        TableListing(
            name=str(row["name"]),
            kind="view" if "VIEW" in str(row["kind"]).upper() else "table",
            row_estimate=None,
            declared_keys=list(keys.get(str(row["name"]), {}).values()),
            columns=by_table.get(str(row["name"]), []),
        )
        for row in kinds[:MAX_TABLES]
    ]
    # A dot parts a path, here as in a package's `table:`, so a table whose own name holds one would
    # be read as another: `shop.a.b` as the table b of a schema a.
    relations = {
        str(row["name"]): relation(
            warehouse, row.get("catalog"), str(row["schema"] or schema), str(row["name"])
        )
        for row in kinds[:MAX_TABLES]
        if "." not in str(row["name"])
    }
    return listed, complete, relations


def relation(warehouse: str, catalog: object, schema: str, table: str) -> str:
    """A table's name as a statement reads it: `schema.table`, and on DuckDB, MotherDuck and
    DuckLake `catalog.schema.table`, since a database file named like its schema makes
    `schema.table` ambiguous there. So it is on BigQuery, where `schema.table` is read in the
    connection's project, which a package may not mean."""
    if warehouse in _THREE_PART_NAMES and isinstance(catalog, str) and catalog:
        return f"{catalog}.{schema}.{table}"
    return f"{schema}.{table}"


# Why a table is listed and never read, after its name.
DOTTED_NAME = (
    "its name holds a dot, which parts a path, so read it through a view with a plain name"
)

_CONSTRAINT_KEY = ("constraint_schema", "constraint_name", "table_schema", "table_name")


# ---------------------------------------------------------------- profile_table


@dataclass
class _Column:
    name: str
    type: str
    family: Literal["time", "text", "number", "boolean", "uuid"]
    blank: int | None = None
    distinct: int | None = None
    first: Any = None
    last: Any = None
    values: list[ValueCount] | None = None


def profile_table(
    adapter: WarehouseAdapter,
    warehouse: str,
    schema: str,
    table: str,
    *,
    full: bool = False,
    counts_only: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
    catalog: str | None = None,
    ignore_case: bool = False,
) -> TableProfile:
    """One table: rows, which columns are unique, blanks, every value of a column with at most 8,
    the first and last value of each date or time column and the smallest and largest of each
    text column (no values under `counts_only`), up to 3 column sets tested for one row each,
    and whether it looks like a snapshot.

    Above `max_rows`, unless `full`, the first `max_rows` rows the warehouse returns are read as
    a sample: uniqueness and the snapshot shape are then not measured. A table the schema does
    not hold is `failed`, its message naming the table as asked.
    `ignore_case` finds the schema, its catalog and the table whatever the letter case the
    catalog writes them in, as `list_tables` does."""
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    columns: list[_Column] = []
    not_profiled: list[str] = []
    scope = ReadScope(rows=None, whole=None, sampled_rows=None)
    counted: int | None = None
    grains: list[GrainCheck] = []
    snapshot: SnapshotGuess | None = None
    listing: TableListing | None = None
    absent = False
    dotted = False
    twins: list[str] = []  # tables whose names differ from the one asked only in letter case
    where = f"{catalog}.{schema}" if catalog else schema

    def result(status: Status, error: WarehouseError | None = None) -> TableProfile:
        profiled = (
            tuple(_column_profile(c, scope, counts_only) for c in columns)
            if scope.rows is not None
            else None
        )
        return TableProfile(
            read=scope,
            table_rows=counted,
            columns=profiled,
            not_profiled=tuple(not_profiled),
            grain_checks=tuple(grains),
            snapshot=snapshot,
            message=(
                f"{_shown(table)}: {len(twins)} tables in {where} have that name in other "
                f"letter cases ({', '.join(_shown(t) for t in twins)}); nothing was profiled. "
                "Ask again with the name as the catalog writes it."
                if twins
                else f"{_shown(table)}: no table or view of that name in {where}; nothing was "
                "profiled. "
                "List the schema's tables, and ask again for one of them."
                if absent
                else f"{_shown(table)}: {DOTTED_NAME}; nothing was profiled."
                if dotted
                else _table_message(table, status, scope, counted, profiled, grains, snapshot)
            ),
            **session.ended(status, error),
        )

    try:
        found, _, relations = _catalog(
            session, warehouse, schema, table, catalog=catalog, ignore_case=ignore_case
        )
        if not found:
            absent = True
            return result("failed")
        # The name as written wins; ignoring letter case, two tables whose names differ only in
        # case are never read as one, and neither is chosen for the other.
        same = [found_one for found_one in found if found_one.name == table]
        if not same and len(found) > 1:
            twins = sorted(found_one.name for found_one in found)
            return result("failed")
        listing = (same or found)[0]
        dotted = listing.name not in relations
        if dotted:
            return result("failed")
        relation = relations[listing.name]  # the catalog's spelling
        for column in listing.columns:
            family = _family(column.type)
            if family is None:
                not_profiled.append(column.name)
            else:
                columns.append(_Column(column.name, column.type, family))
        if not full:
            counted = _count(session, SqlTableRef(relation, quoted=True))
        sampled = counted is not None and counted > max_rows and bool(columns)
        source, ctes = _source(relation, [c.name for c in columns], max_rows if sampled else None)
        rows = _column_counts(session, source, ctes, columns)
        scope = ReadScope(rows=rows, whole=not sampled, sampled_rows=rows if sampled else None)
        if not counts_only:
            _short_lists(session, source, ctes, columns, rows)
        if not sampled and rows > 0:
            _grain_checks(session, source, ctes, columns, listing, rows, grains)
        snapshot = _snapshot(columns, grains, rows, sampled)
    except _Stopped:
        return result("stopped")
    except _Failed as failed:
        return result("failed", failed.error)
    return result("ok")


def _count(session: _Session, source: SqlTableRef) -> int:
    row = session.one(SqlSelect(select=[_field(_count_all(), "row_count")], from_table=source))
    return _int(row["row_count"], blank_is_zero=False)


def _source(
    relation: str, names: list[str], sample: int | None
) -> tuple[SqlTableRef, list[SqlCte]]:
    """The relation the counts read: the table itself, or a sample of its first `sample` rows,
    holding only the columns profiled (the SQL tree has no `SELECT *`)."""
    if sample is None or not names:
        return table_read(relation), []
    query = SqlSelect(
        select=[_field(own_column(name), name, quoted=True) for name in names],
        from_table=table_read(relation),
        limit=sample,
    )
    return table_read("sampled", quoted=False), [SqlCte("sampled", query)]


def _column_counts(
    session: _Session, source: SqlTableRef, ctes: list[SqlCte], columns: list[_Column]
) -> int:
    """Statement A over all the columns; where DuckDB runs out of memory, one for every few
    columns, then one for each. It holds some memory for every column on every thread that it
    cannot move to disk. No other warehouse has that error, so none is sent more statements."""
    rows = 0
    parts = [columns]
    while parts:
        part = parts.pop(0)
        try:
            rows = _counted_together(session, source, ctes, part)
        except _Failed as failed:
            if failed.error.kind != "memory_limit_exceeded" or len(part) <= 1:
                raise
            size = FEW_COLUMNS if len(part) > FEW_COLUMNS else 1
            parts[:0] = [part[i : i + size] for i in range(0, len(part), size)]
    return rows


def _counted_together(
    session: _Session, source: SqlTableRef, ctes: list[SqlCte], columns: list[_Column]
) -> int:
    """Statement A: one pass, every count: rows, and per column its blanks and distinct values,
    and the smallest and largest value of a date, time or text column."""
    fields = [_field(_count_all(), "row_count")]
    for index, column in enumerate(columns):
        ref = own_column(column.name)
        fields.append(_field(SqlCall("COUNT", [ref]), f"c{index}_valued"))
        fields.append(_field(SqlCall("COUNT", [ref], distinct=True), f"c{index}_distinct"))
        if column.family in ("time", "text"):
            ordered = session.dialect.orderable(ref)  # an Enum by its text, as text sorts
            fields.append(_field(SqlCall("MIN", [ordered]), f"c{index}_first"))
            fields.append(_field(SqlCall("MAX", [ordered]), f"c{index}_last"))
    row = session.one(SqlSelect(select=fields, from_table=source, ctes=ctes))
    rows = _int(row["row_count"], blank_is_zero=False)
    for index, column in enumerate(columns):
        column.blank = rows - _int(row[f"c{index}_valued"], blank_is_zero=False)
        column.distinct = _int(row[f"c{index}_distinct"], blank_is_zero=False)
        column.first = row.get(f"c{index}_first")
        column.last = row.get(f"c{index}_last")
        column.values = [] if column.distinct == 0 else None
    return rows


def _short_lists(
    session: _Session,
    source: SqlTableRef,
    ctes: list[SqlCte],
    columns: list[_Column],
    rows: int,
) -> None:
    """Statement B: every value of each column with at most 8, in one UNION ALL, each value
    read as text so the branches agree on one type."""
    short = [c for c in columns if c.distinct is not None and 1 <= c.distinct <= SHORT_LIST]
    if not short or rows == 0:
        return
    text = session.dialect.cast_type_name("VARCHAR")
    branches = []
    for index, column in enumerate(short):
        value = SqlCast(own_column(column.name), text)
        branches.append(
            SqlSelect(
                select=[
                    _field(SqlLiteral(index), "list"),
                    _field(value, "value"),
                    _field(_count_all(), "row_count"),
                ],
                from_table=source,
                where=[_not_null(own_column(column.name))],
                group_by=[value],
            )
        )
    union = SqlCte("short_lists", SqlSetQuery("UNION ALL", branches))
    found = session.run(
        SqlSelect(
            select=[
                _field(_col("short_lists", "list"), "list"),
                _field(_col("short_lists", "value"), "value"),
                _field(_col("short_lists", "row_count"), "row_count"),
            ],
            from_table=SqlTableRef("short_lists"),
            ctes=[*ctes, union],
            order_by=[
                SqlOrder(_col("short_lists", "list"), "ASC"),
                SqlOrder(_col("short_lists", "value"), "ASC"),
            ],
            limit=len(short) * SHORT_LIST,
        ),
        rows=len(short) * SHORT_LIST,
    )
    lists: list[list[tuple[Cell, int]]] = [[] for _ in short]
    for row in found:
        index = _int(row["list"])
        lists[index].append((_typed(short[index], row["value"]), _int(row["row_count"])))
    for column, values in zip(short, lists, strict=True):
        ordered = sorted((_order(column, value), value, count) for value, count in values)
        column.values = [ValueCount(value=value, count=count) for _, value, count in ordered]


def _typed(column: _Column, text: Any) -> Cell:
    """A short-list value read back from its text by the column's family: a whole number, a
    float (an exact decimal stays text), a true or false, a date or time in ISO 8601."""
    if not isinstance(text, str):
        return _cell(text)
    try:
        if column.family == "number":
            if column.type.strip().upper().startswith(("DECIMAL", "NUMERIC", "BIGNUMERIC")):
                return text
            number = float(text)
            return int(text) if number.is_integer() and "." not in text else number
        if column.family == "boolean":
            low = text.strip().lower()
            if low in ("true", "t", "1"):
                return True
            if low in ("false", "f", "0"):
                return False
        if column.family == "time":
            if len(text) == 10 and text[4] == "-":
                return dt.date.fromisoformat(text).isoformat()
            if text[2:3] == ":":
                return dt.time.fromisoformat(text).isoformat()
            return dt.datetime.fromisoformat(text).isoformat()
    except ValueError:
        return text
    return text


def _order(column: _Column, value: Cell) -> tuple[int, Any]:
    """A sort key that orders a number column's values as numbers, exact decimals included,
    NaN after them, and every other value as its text (ISO dates and times sort by time)."""
    if isinstance(value, bool | int | float) or (
        column.family == "number" and isinstance(value, str)
    ):
        try:
            number = decimal.Decimal(value)
        except decimal.InvalidOperation:
            pass
        else:
            if not number.is_nan():  # which has no order among numbers
                return (0, number)
    return (1, str(value))


def _grain_checks(
    session: _Session,
    source: SqlTableRef,
    ctes: list[SqlCte],
    columns: list[_Column],
    listing: TableListing,
    rows: int,
    checks: list[GrainCheck],
) -> None:
    """Statements C: up to 3 column sets tested for one row each: the declared key, then each
    key column with each date or time column whose grid the rows could fill. Each check is
    added to `checks` as it ends, so a call stopped at the time limit keeps those reached."""
    by_name = {c.name: c for c in columns}
    candidates: list[tuple[list[str], bool]] = []
    if listing.declared_keys and all(name in by_name for name in listing.declared_keys[0]):
        candidates.append((list(listing.declared_keys[0]), True))
    unique = {c.name for c in columns if c.blank == 0 and c.distinct == rows}
    keys = [c for c in columns if _key_like(c.name) and c.name not in unique]
    clocks = [c for c in columns if c.family == "time" and c.name not in unique]
    for key in keys:
        for clock in clocks:
            cells = (key.distinct or 0) * (clock.distinct or 0)
            if rows * 2 >= cells and rows <= cells * 1.1:
                candidates.append(([key.name, clock.name], False))
    seen: list[list[str]] = []
    for names, declared in candidates:
        if names in seen or len(seen) >= GRAIN_CHECKS:
            continue
        seen.append(names)
        grouped: list[SqlExpr] = [own_column(name) for name in names]
        declared = declared or names in listing.declared_keys
        flags, support = [], []
        if declared:
            weight = _col("grain_groups", "row_count")
            flags.append(_field(boolean_chain("AND", [_not_null(k) for k in grouped]), "populated"))
            populated = _col("grain_groups", "populated")
            support.append(_field(_sum_when(build_negation(populated), weight), "null_source"))
            for alias, op in (("one_match", "="), ("multiple_matches", ">")):
                matches = boolean_chain("AND", [populated, SqlBinary(weight, op, SqlLiteral(1))])
                support.append(_field(_sum_when(matches, weight), alias))
        groups = SqlCte(
            "grain_groups",
            SqlSelect(
                select=[_field(_count_all(), "row_count"), *flags],
                from_table=source,
                group_by=grouped,
            ),
        )
        row = session.one(
            SqlSelect(
                select=[
                    _field(_count_all(), "group_count"),
                    _field(SqlCall("MAX", [_col("grain_groups", "row_count")]), "most"),
                    *support,
                ],
                from_table=SqlTableRef("grain_groups"),
                ctes=[*ctes, groups],
            ),
        )
        group_count = _int(row["group_count"], blank_is_zero=False)
        cells = 1
        for name in names:
            cells *= by_name[name].distinct or 0
        blank = sum(by_name[name].blank or 0 for name in names)
        checks.append(
            GrainCheck(
                columns=names,
                unique=group_count == rows and blank == 0,
                groups=group_count,
                most_rows_per_group=_int(row["most"]),
                cells=cells,
                declared=declared,
                matches=({"zero_matches": 0} | {f.alias: _int(row[f.alias]) for f in support})
                if declared
                else None,
            )
        )


def _snapshot(
    columns: list[_Column], grains: list[GrainCheck], rows: int, sampled: bool
) -> SnapshotGuess:
    """Unique on one key and one date column, with at least 90% of the key-by-date grid filled.
    Never claimed from a sample."""
    if sampled:
        return SnapshotGuess(looks_like=None, of=None, every=None, fill=None, missing_pairs=None)
    family = {c.name: c.family for c in columns}
    distinct = {c.name: c.distinct or 0 for c in columns}
    for grain in grains:
        clocks = [name for name in grain.columns if family.get(name) == "time"]
        keys = [name for name in grain.columns if name not in clocks]
        if len(clocks) != 1 or not keys or not grain.unique or not grain.cells:
            continue
        fill = rows / grain.cells
        return SnapshotGuess(
            looks_like=fill >= SNAPSHOT_FILL and distinct[clocks[0]] >= 2,
            of=keys,
            every=clocks[0],
            fill=fill,
            missing_pairs=grain.cells - rows,
        )
    return SnapshotGuess(looks_like=False, of=None, every=None, fill=None, missing_pairs=None)


def _column_profile(column: _Column, scope: ReadScope, counts_only: bool) -> ColumnProfile:
    rows = scope.rows or 0
    unique = (
        None
        if not scope.whole or rows == 0 or column.distinct is None
        else column.blank == 0 and column.distinct == rows
    )
    shows_range = column.family in ("time", "text") and not counts_only
    return ColumnProfile(
        name=column.name,
        type=column.type,
        blank=column.blank,
        distinct=column.distinct,
        unique=unique,
        values=None if counts_only else column.values,
        first=_cell(column.first) if shows_range else None,
        last=_cell(column.last) if shows_range else None,
    )


def _table_message(
    table: str,
    status: Status,
    scope: ReadScope,
    counted: int | None,
    columns: tuple[ColumnProfile, ...] | None,
    grains: list[GrainCheck],
    snapshot: SnapshotGuess | None,
) -> str:
    if status == "failed":
        return f"{table}: the warehouse refused a statement; nothing is claimed."
    if status == "stopped":
        return f"{table}: STOPPED at the time limit; the fields reached are filled, the rest null."
    if not scope.whole:
        return (
            f"{table}: a sample of {scope.rows or 0:,} of {counted or 0:,} rows; uniqueness and "
            "snapshot shape NOT MEASURED; pass full: true to read every row."
        )
    unique = [c.name for c in columns or () if c.unique]
    unique += [" + ".join(g.columns) for g in grains if g.unique and len(g.columns) > 1]
    found = "unique: " + ", ".join(unique) if unique else "no unique column or column set"
    if snapshot is not None and snapshot.looks_like:
        shape = f"looks like a snapshot of {', '.join(snapshot.of or [])} by {snapshot.every}"
    else:
        shape = "does not look like a snapshot"
    return f"{table}: {scope.rows or 0:,} rows, all read; {found}; {shape}."


def _unwrapped_type(type_name: str) -> str:
    head = type_name.strip().upper()
    wrapped = True
    while wrapped:  # ClickHouse nests these in either order
        wrapped = False
        for wrapper in ("NULLABLE(", "LOWCARDINALITY("):
            if head.startswith(wrapper) and head.endswith(")"):
                head = head[len(wrapper) : -1].strip()
                wrapped = True
    return head


def _family(type_name: str) -> Literal["time", "text", "number", "boolean", "uuid"] | None:
    """A catalog type's family, or None for a type with no order (lists, maps, JSON, blobs)."""
    head = _unwrapped_type(type_name)
    if head.endswith("[]") or head.startswith(("ARRAY", "MAP", "STRUCT", "TUPLE", "UNION")):
        return None
    if head.startswith(("DATE", "TIME", "INTERVAL")):
        return "time" if not head.startswith("INTERVAL") else None
    if head.startswith(
        ("VARCHAR", "CHAR", "TEXT", "STRING", "BPCHAR", "NVARCHAR", "NCHAR", "FIXEDSTRING")
    ):
        return "text"
    if head.startswith(("BOOL",)):
        return "boolean"
    if head == "UUID":
        return "uuid"
    if head.startswith(
        (
            "INT",
            "BIGINT",
            "SMALLINT",
            "TINYINT",
            "HUGEINT",
            "UINT",
            "UBIGINT",
            "USMALLINT",
            "UTINYINT",
            "UHUGEINT",
            "DECIMAL",
            "NUMERIC",
            "NUMBER",
            "DOUBLE",
            "FLOAT",
            "REAL",
            "BIGNUMERIC",
        )
    ):
        return "number"
    return None


def _key_like(name: str) -> bool:
    low = name.lower()
    return low == "id" or low.endswith(_KEY_SUFFIXES)


# ---------------------------------------------------------------- check_link


def _member_counts(
    name: str, lookup: MemberLookup, *, carry: Key = (), many: bool = False
) -> SqlCte:
    """Count physical matches per key, or each distinct any() membership once.
    A scalar carried value is used only when frequency is exactly one."""
    key = lookup.member_key
    fields = [_field(expr, f"m{i}") for i, expr in enumerate(key)]
    fields.extend(_field(e if many else SqlCall("MIN", [e]), f"e{i}") for i, e in enumerate(carry))
    fields.append(_field(SqlLiteral(1) if many else _count_all(), "frequency"))
    return SqlCte(
        name,
        SqlSelect(
            fields,
            lookup.table,
            where=[*(_not_null(expr) for expr in key), *_valid_at(lookup.as_of)],
            distinct=many,
            group_by=[] if many else list(key),
        ),
    )


def _link_totals(
    weight: SqlExpr, valued: SqlExpr, frequency: SqlExpr, first: SqlExpr, per_key: SqlExpr
) -> list[SqlField]:
    """Weight counts source rows, first counts each distinct source key once."""
    hit = _greater(frequency, SqlLiteral(0))
    most = SqlCase([SqlCaseWhen(hit, per_key)], SqlLiteral(0))
    return [
        _field(SqlCall("SUM", [weight]), "row_count"),
        _field(_sum_when(build_negation(valued), weight), "blank"),
        _field(_sum_when(hit, weight), "matched"),
        _field(_sum_when(_greater(frequency, SqlLiteral(1)), weight), "multiple"),
        _field(_sum_when(valued, first), "valued_keys"),
        _field(_sum_when(hit, first), "targets_reached"),
        _field(SqlCall("MAX", [most]), "most"),
    ]


def _bridge_counts(
    session: _Session,
    table: SqlTableRef,
    left: MemberLookup,
    right: MemberLookup,
    limit: int | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """At distinct resolved-pair grain, count the degree in each direction. A repeated
    bridge pair contributes its row weight to coverage and counts once towards overlap."""

    def refs(name: str, columns: Sequence[str]) -> list[SqlExpr]:
        return [_col(name, col) for col in columns]

    def project(name: str, columns: Sequence[str]) -> list[SqlField]:
        return [_field(_col(name, col), col) for col in columns]

    ends = (left, right)
    parts = [[f"k{i}_{j}" for j in range(len(end.source_key))] for i, end in enumerate(ends)]
    names = parts[0] + parts[1]
    source_keys = [*left.source_key, *right.source_key]
    fields = [_field(expr, col) for expr, col in zip(source_keys, names, strict=True)]
    source = SqlCte("bridge_rows", SqlSelect(fields, table, limit=limit))
    ctes = [source]
    joins = []
    unique = []
    for i, end in enumerate(ends):
        member = _member_counts(f"bridge_end{i}", end)
        on = [_eq(_col(source.name, c), _col(member.name, f"m{j}")) for j, c in enumerate(parts[i])]
        joins.append(SqlJoin("LEFT", SqlTableRef(member.name), boolean_chain("AND", on)))
        unique.append(_eq(_col(member.name, "frequency"), SqlLiteral(1)))
        ctes.append(member)
    resolved = SqlCase([SqlCaseWhen(boolean_chain("AND", unique), SqlLiteral(1))], SqlLiteral(0))
    frequency = SqlCall("COALESCE", [_col("bridge_end0", "frequency"), SqlLiteral(0)])
    fields = [
        *project(source.name, names),
        _field(_count_all(), "weight"),
        _field(resolved, "ok"),
        _field(frequency, "frequency"),
    ]
    pairs = SqlSelect(
        fields,
        SqlTableRef(source.name),
        joins=joins,
        group_by=[*refs(source.name, names), resolved, frequency],
    )
    ctes.append(SqlCte("bridge_pairs", pairs))

    degrees = project("bridge_pairs", [*names, "ok", "weight", "frequency"])
    left_rows = SqlWindow(
        SqlCall("SUM", [_col("bridge_pairs", "weight")]),
        partition_by=refs("bridge_pairs", parts[0]),
    )
    degrees.append(_field(left_rows, "per_key"))
    ranks = project(
        "bridge_degrees", [*parts[0], "ok", "weight", "frequency", "per_key", "degree0", "degree1"]
    )
    good = _eq(_col("bridge_ranked", "ok"), SqlLiteral(1))
    weight = _col("bridge_ranked", "weight")
    valued = boolean_chain("AND", [_not_null(col) for col in refs("bridge_ranked", parts[0])])
    first = SqlCase(
        [SqlCaseWhen(_eq(_col("bridge_ranked", "rank0"), SqlLiteral(1)), SqlLiteral(1))],
        SqlLiteral(0),
    )
    totals = _link_totals(
        weight, valued, _col("bridge_ranked", "frequency"), first, _col("bridge_ranked", "per_key")
    )
    totals.append(_field(_sum_when(good, weight), "both_resolved"))
    for i, columns in enumerate(parts):
        opposite = f"degree{1 - i}"
        degree = SqlWindow(
            SqlCall("SUM", [_col("bridge_pairs", "ok")]), partition_by=refs("bridge_pairs", columns)
        )
        degrees.append(_field(degree, f"degree{i}"))
        # One representative per entity. Prefer a resolved pair with the highest opposite
        # degree, so the representative also records whether any opposite entity overlaps.
        order = [SqlOrderTerm(col, "DESC") for col in refs("bridge_degrees", ["ok", opposite])]
        rank = SqlWindow(SqlCall("ROW_NUMBER", []), refs("bridge_degrees", columns), order)
        ranks.append(_field(rank, f"rank{i}"))
        once = boolean_chain("AND", [good, _eq(_col("bridge_ranked", f"rank{i}"), SqlLiteral(1))])
        totals.append(_field(_sum_when(once, SqlLiteral(1)), f"total{i}"))
        for label, col in (("overlap", f"degree{i}"), ("touch", opposite)):
            overlaps = _greater(_col("bridge_ranked", col), SqlLiteral(1))
            totals.append(
                _field(
                    _sum_when(boolean_chain("AND", [once, overlaps]), SqlLiteral(1)), f"{label}{i}"
                )
            )
    ctes.extend(
        [
            SqlCte("bridge_degrees", SqlSelect(degrees, SqlTableRef("bridge_pairs"))),
            SqlCte("bridge_ranked", SqlSelect(ranks, SqlTableRef("bridge_degrees"))),
        ]
    )
    row = session.one(SqlSelect(totals, SqlTableRef("bridge_ranked"), ctes=ctes))
    counts: dict[str, Any] = {
        "rows": _int(row["row_count"]),
        "both_resolved": _int(row["both_resolved"]),
    }
    for i, side in enumerate(("left", "right")):
        counts[side] = {
            "entities": _int(row[f"total{i}"]),
            "overlapping_entities": _int(row[f"overlap{i}"]),
            "groups": _int(row[f"total{1 - i}"]),
            "overlapping_groups": _int(row[f"touch{1 - i}"]),
        }
    return row, counts


def check_link(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    table: SqlTableRef,
    lookup: MemberLookup,
    peer: MemberLookup | None = None,
    counts_only: bool = False,
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> LinkCounts:
    """Of `table`'s rows, how many have a blank key, how many reach the member table's key and
    how many are orphans, on how many distinct keys, and how many rows each member key has at
    most (`link_orphans` and `key_orphans`).

    `key` and `member_key` are SQL-tree expressions of the same length, one per key column, in
    key-line order: a column, or a derived column's expression, over the `own_column`s of its
    own `table_read`. `table` may be read as a sample of its first `max_rows` rows unless
    `full`; the member table is always read whole. Unless `counts_only`, up to 3 orphan keys
    with their rows, each beside one key value of the member table."""
    key, member_key, member_table = lookup.source_key, lookup.member_key, lookup.table
    if not key or len(key) != len(member_key):
        raise ValueError("key and member_key hold one expression per key column, as many each")
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    reads: dict[SqlTableRef, list[SqlExpr]] = {table: []}
    for end in (lookup, peer):
        if end is not None:
            reads[table].extend(end.source_key)
            reads.setdefault(end.table, []).extend([*end.member_key, *(end.as_of or ())[:2]])
    tables_read = _tables_read(reads)
    counts: dict[str, int | None] = dict.fromkeys(LINK_COUNTS)
    scope = ReadScope(rows=None, whole=None, sampled_rows=None)
    examples: list[OrphanExample] = []

    bridge = None

    def result(status: Status, error: WarehouseError | None = None) -> LinkCounts:
        return LinkCounts(
            read=scope,
            bridge=bridge,
            examples=tuple(examples),
            tables_read=tables_read,
            counts=counts,
            **session.ended(status, error),
        )

    try:
        sampled = not full and _count(session, table) > max_rows
        width = range(len(key))
        source = SqlCte(
            "keyed",
            SqlSelect(
                select=[_field(expr, f"k{i}") for i, expr in zip(width, key, strict=True)],
                from_table=table,
                limit=max_rows if sampled else None,
            ),
        )
        grouped = SqlCte(
            "key_groups",
            SqlSelect(
                select=[
                    *[_field(_col("keyed", f"k{i}"), f"k{i}") for i in width],
                    _field(_count_all(), "row_count"),
                ],
                from_table=SqlTableRef("keyed"),
                group_by=[_col("keyed", f"k{i}") for i in width],
            ),
        )
        members = _member_counts("member_keys", lookup)
        ctes = [source, grouped, members]
        join = SqlJoin(
            "LEFT",
            SqlTableRef("member_keys"),
            boolean_chain(
                "AND",
                [_eq(_col("key_groups", f"k{i}"), _col("member_keys", f"m{i}")) for i in width],
            ),
        )
        group_rows = _col("key_groups", "row_count")
        valued = boolean_chain("AND", [_not_null(_col("key_groups", f"k{i}")) for i in width])
        frequency = SqlCall("COALESCE", [_col("member_keys", "frequency"), SqlLiteral(0)])
        hit = _greater(frequency, SqlLiteral(0))
        if peer is None:
            totals = _link_totals(group_rows, valued, frequency, SqlLiteral(1), group_rows)
            row = session.one(SqlSelect(totals, SqlTableRef("key_groups"), joins=[join], ctes=ctes))
        else:
            row, bridge = _bridge_counts(
                session, table, lookup, peer, max_rows if sampled else None
            )
        rows = _int(row["row_count"])
        scope = ReadScope(rows=rows, whole=not sampled, sampled_rows=rows if sampled else None)
        counts.update(
            rows=rows,
            blank=_int(row["blank"]),
            matched=_int(row["matched"]),
            multiple_matches=_int(row["multiple"]),
            targets_reached=_int(row["targets_reached"]),
            most_rows_per_target=_int(row["most"]),
        )
        counts["null_source"] = counts["blank"]
        counts["one_match"] = (counts["matched"] or 0) - (counts["multiple_matches"] or 0)
        counts["orphan_rows"] = counts["zero_matches"] = (
            rows - (counts["blank"] or 0) - (counts["matched"] or 0)
        )
        counts["orphan_keys"] = _int(row["valued_keys"]) - (counts["targets_reached"] or 0)
        if not counts_only and counts["orphan_keys"]:
            orphans = session.run(
                SqlSelect(
                    select=[
                        *[_field(_col("key_groups", f"k{i}"), f"k{i}") for i in width],
                        _field(group_rows, "row_count"),
                    ],
                    from_table=SqlTableRef("key_groups"),
                    joins=[join],
                    where=[valued, build_negation(hit)],
                    order_by=[
                        SqlOrder(group_rows, "DESC"),
                        *[SqlOrder(_col("key_groups", f"k{i}"), "ASC") for i in width],
                    ],
                    limit=EXAMPLES,
                    ctes=ctes,
                ),
                rows=EXAMPLES,
            )
            member_values = session.run(
                SqlSelect(
                    select=[
                        _field(expr, f"m{i}") for i, expr in zip(width, member_key, strict=True)
                    ],
                    from_table=member_table,
                    where=[*(_not_null(expr) for expr in member_key), *_valid_at(lookup.as_of)],
                    order_by=[SqlOrder(_col("", f"m{i}"), "ASC") for i in width],
                    limit=EXAMPLES,
                    distinct=True,
                ),
                rows=EXAMPLES,
            )
            for index, orphan in enumerate(orphans):
                beside = member_values[index] if index < len(member_values) else None
                examples.append(
                    OrphanExample(
                        key=_key_value(orphan, "k", len(key)),
                        rows=_int(orphan["row_count"]),
                        member_key=None if beside is None else _key_value(beside, "m", len(key)),
                    )
                )
    except _Stopped:
        return result("stopped")
    except _Failed as failed:
        return result("failed", failed.error)
    return result("ok")


# ---------------------------------------------------------------- compare_routes


def compare_routes(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    table: SqlTableRef,
    first: Route,
    second: Route,
    counts_only: bool = False,
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> RouteCounts:
    """For each row of `table`, which member each of two ways lands on: rows where both arrive
    and agree, where they disagree, where only one arrives, where neither does
    (`route_divergence`). Each hop table is read whole, as one row per hop key; a
    hop key that leads to two values does not arrive. `table` may be read as a sample of its
    first `max_rows` rows unless `full`. Unless `counts_only`, up to 3 of the largest
    disagreeing member pairs."""
    for route in (first, second):
        if not route.hops or not route.start:
            raise ValueError("a way starts from at least one value and takes at least one hop")
    if len(first.hops[-1].to) != len(second.hops[-1].to):
        raise ValueError("both ways land on the same member key")
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    reads: dict[SqlTableRef, list[SqlExpr]] = {table: [*first.start, *second.start]}
    for route in (first, second):
        for hop in route.hops:
            reads.setdefault(hop.table, []).extend([*hop.key, *hop.to, *(hop.as_of or ())[:2]])
    tables_read = _tables_read(reads)
    counts: dict[str, int | None] = dict.fromkeys(
        ("rows", "agree", "disagree", "only_first", "only_second", "neither")
    )
    scope = ReadScope(rows=None, whole=None, sampled_rows=None)
    examples: list[RoutePair] = []

    def result(status: Status, error: WarehouseError | None = None) -> RouteCounts:
        return RouteCounts(
            read=scope,
            examples=tuple(examples),
            tables_read=tables_read,
            **counts,  # type: ignore[arg-type]
            **session.ended(status, error),
        )

    try:
        sampled = not full and _count(session, table) > max_rows
        starts = [("a", expr) for expr in first.start] + [("b", expr) for expr in second.start]
        source = SqlCte(
            "routed",
            SqlSelect(
                select=[_field(expr, f"{way}s{i}") for i, (way, expr) in enumerate(starts)],
                from_table=table,
                limit=max_rows if sampled else None,
            ),
        )
        ctes = [source]
        joins: list[SqlJoin] = []
        ends: dict[str, str] = {}
        offset = 0
        for way, route in (("a", first), ("b", second)):
            carried = [_col("routed", f"{way}s{offset + i}") for i in range(len(route.start))]
            offset += len(route.start)
            for step, hop in enumerate(route.hops):
                if len(hop.key) != len(carried):
                    raise ValueError("each hop's key matches the values the way carries")
                name = f"{way}{step}"
                ctes.append(SqlCte(name, _hop_query(hop)))
                joins.append(
                    SqlJoin(
                        "LEFT",
                        SqlTableRef(name),
                        boolean_chain(
                            "AND",
                            [_eq(value, _col(name, f"k{i}")) for i, value in enumerate(carried)],
                        ),
                    )
                )
                carried = [_col(name, f"e{i}") for i in range(len(hop.to))]
            ends[way] = f"{way}{len(route.hops) - 1}"
        a, b = ends["a"], ends["b"]
        width = range(len(first.hops[-1].to))
        arrives_a = _eq(SqlCall("COALESCE", [_col(a, "hit"), SqlLiteral(0)]), SqlLiteral(1))
        arrives_b = _eq(SqlCall("COALESCE", [_col(b, "hit"), SqlLiteral(0)]), SqlLiteral(1))
        misses_a = build_negation(arrives_a)
        misses_b = build_negation(arrives_b)
        same = boolean_chain("AND", [_eq(_col(a, f"e{i}"), _col(b, f"e{i}")) for i in width])
        differ = boolean_chain(
            "OR", [SqlBinary(_col(a, f"e{i}"), "<>", _col(b, f"e{i}")) for i in width]
        )
        both_differ = boolean_chain("AND", [arrives_a, arrives_b, differ])
        one = SqlLiteral(1)
        row = session.one(
            SqlSelect(
                select=[
                    _field(_count_all(), "row_count"),
                    _field(
                        _sum_when(boolean_chain("AND", [arrives_a, arrives_b, same]), one), "agree"
                    ),
                    _field(_sum_when(both_differ, one), "disagree"),
                    _field(
                        _sum_when(boolean_chain("AND", [arrives_a, misses_b]), one), "only_first"
                    ),
                    _field(
                        _sum_when(boolean_chain("AND", [misses_a, arrives_b]), one), "only_second"
                    ),
                    _field(_sum_when(boolean_chain("AND", [misses_a, misses_b]), one), "neither"),
                ],
                from_table=SqlTableRef("routed"),
                joins=joins,
                ctes=ctes,
            ),
        )
        rows = _int(row["row_count"])
        scope = ReadScope(rows=rows, whole=not sampled, sampled_rows=rows if sampled else None)
        counts.update(
            rows=rows,
            agree=_int(row["agree"]),
            disagree=_int(row["disagree"]),
            only_first=_int(row["only_first"]),
            only_second=_int(row["only_second"]),
            neither=_int(row["neither"]),
        )
        if not counts_only and counts["disagree"]:
            pairs: list[SqlExpr] = [_col(way, f"e{i}") for way in (a, b) for i in width]
            aliases = [f"f{i}" for i in width] + [f"s{i}" for i in width]
            found = session.run(
                SqlSelect(
                    select=[
                        *[_field(expr, alias) for expr, alias in zip(pairs, aliases, strict=True)],
                        _field(_count_all(), "row_count"),
                    ],
                    from_table=SqlTableRef("routed"),
                    joins=joins,
                    where=[both_differ],
                    group_by=pairs,
                    order_by=[
                        SqlOrder(_col("", "row_count"), "DESC"),
                        *[SqlOrder(_col("", alias), "ASC") for alias in aliases],
                    ],
                    limit=EXAMPLES,
                    ctes=ctes,
                ),
                rows=EXAMPLES,
            )
            for pair in found:
                examples.append(
                    RoutePair(
                        first=_key_value(pair, "f", len(width)),
                        second=_key_value(pair, "s", len(width)),
                        rows=_int(pair["row_count"]),
                    )
                )
    except _Stopped:
        return result("stopped")
    except _Failed as failed:
        return result("failed", failed.error)
    return result("ok")


def _valid_at(as_of: tuple[SqlExpr, SqlExpr, SqlExpr] | None) -> list[SqlExpr]:
    current: list[SqlExpr] = []
    if as_of is not None:  # the version valid at the moment: a blank start or end is open
        start, end, moment = as_of
        current = [
            boolean_chain(
                "OR", [SqlBinary(start, "IS", SqlLiteral(None)), SqlBinary(start, "<=", moment)]
            ),
            boolean_chain(
                "OR", [SqlBinary(end, "IS", SqlLiteral(None)), SqlBinary(end, ">", moment)]
            ),
        ]
    return current


def _hop_query(hop: RouteHop) -> SqlSelect:
    """One row per hop key that leads to one value only: a key with two values does not
    arrive, and is never guessed."""
    lows = [SqlCall("MIN", [expr]) for expr in hop.to]
    highs = [SqlCall("MAX", [expr]) for expr in hop.to]
    return SqlSelect(
        select=[
            *[_field(expr, f"k{i}") for i, expr in enumerate(hop.key)],
            *[_field(low, f"e{i}") for i, low in enumerate(lows)],
            _field(SqlLiteral(1), "hit"),
        ],
        from_table=hop.table,
        where=[*(_not_null(expr) for expr in [*hop.key, *hop.to]), *_valid_at(hop.as_of)],
        group_by=list(hop.key),
        having=[_eq(low, high) for low, high in zip(lows, highs, strict=True)],
    )


# ---------------------------------------------------------------- check's whole-table statements


@dataclass(frozen=True, kw_only=True)
class TableCounts(StatementRun):
    """One of `check`'s whole-table statements: the counts of its check,
    each None when not reached, and its examples. `sampled` is true when the table holds more
    than `max_rows` rows and `full` was not given: then nothing was measured."""

    read: ReadScope
    sampled: bool
    counts: dict[str, Any]
    examples: tuple[dict[str, Any], ...]
    tables_read: dict[str, list[str]]


class _Sampled(Exception):
    """The table holds more rows than the call may read whole."""


def _whole_table(session: _Session, table: SqlTableRef, full: bool, max_rows: int) -> None:
    """Raise `_Sampled` when the table is above `max_rows` and `full` was not given."""
    if not full and _count(session, table) > max_rows:
        raise _Sampled


def _table_counts(
    session: _Session,
    names: Sequence[str],
    reads: Mapping[SqlTableRef, Sequence[SqlExpr]],
    run: Any,
) -> TableCounts:
    """Run `run(counts, examples)` in the session and turn its end into a `TableCounts`."""
    counts: dict[str, Any] = dict.fromkeys(names)
    examples: list[dict[str, Any]] = []
    scope = ReadScope(rows=None, whole=None, sampled_rows=None)
    sampled = False
    status: Status = "ok"
    error: WarehouseError | None = None
    try:
        rows = run(counts, examples)
        scope = ReadScope(rows=rows, whole=True, sampled_rows=None)
    except _Sampled:
        sampled = True
        scope = ReadScope(rows=None, whole=False, sampled_rows=None)
    except _Stopped:
        status = "stopped"
    except _Failed as failed:
        status, error = "failed", failed.error
    return TableCounts(
        read=scope,
        sampled=sampled,
        counts=counts,
        examples=tuple(examples),
        tables_read=_tables_read(reads),
        **session.ended(status, error),
    )


def _keyed(
    table: SqlTableRef,
    key: Key,
    extra: Sequence[tuple[SqlExpr, str]] = (),
    *,
    where: Sequence[SqlExpr] = (),
) -> SqlCte:
    """The table's key values as k0, k1, ... and any other expression under its alias."""
    return SqlCte(
        "check_keyed",
        SqlSelect(
            select=[
                *[_field(expr, f"k{i}") for i, expr in enumerate(key)],
                *[_field(expr, alias) for expr, alias in extra],
            ],
            from_table=table,
            where=list(where),
        ),
    )


def _keys(qualifier: str, width: int) -> list[SqlExpr]:
    return [_col(qualifier, f"k{i}") for i in range(width)]


def _valued(qualifier: str, width: int, *more: str) -> SqlExpr:
    """Every key column (and each of `more`) holds a value."""
    return boolean_chain(
        "AND",
        [
            _not_null(expr)
            for expr in [*_keys(qualifier, width), *(_col(qualifier, m) for m in more)]
        ],
    )


def _greater(left: SqlExpr, right: SqlExpr) -> SqlBinary:
    return SqlBinary(left, ">", right)


def _cross(*names: str) -> tuple[SqlTableRef, list[SqlJoin]]:
    """One-row tables side by side: the first, then each other joined across."""
    first, *rest = names
    return SqlTableRef(first), [SqlJoin("CROSS", SqlTableRef(name)) for name in rest]


def check_unique(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    table: SqlTableRef,
    key: Key,
    require_non_null: Key = (),
    as_of: tuple[SqlExpr, SqlExpr, SqlExpr] | None = None,
    counts_only: bool = False,
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> TableCounts:
    """`key_unique`: rows, distinct non-blank keys, rows with a blank in any
    key column, keys on more than one row and the rows beyond one per key; unless `counts_only`,
    up to 3 repeated keys with their rows. A key of several columns is one tuple. Read whole.
    For pair degree, count a side only where both keys are populated. The read limit
    still applies to the full table."""
    if not key:
        raise ValueError("key holds one expression per key column")
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    width = len(key)
    names = UNIQUE_COUNTS

    def run(counts: dict[str, Any], examples: list[dict[str, Any]]) -> int:
        _whole_table(session, table, full, max_rows)
        groups = SqlCte(
            "check_key_groups",
            SqlSelect(
                select=[
                    *[_field(expr, f"k{i}") for i, expr in enumerate(_keys("check_keyed", width))],
                    _field(_count_all(), "row_count"),
                ],
                from_table=SqlTableRef("check_keyed"),
                group_by=_keys("check_keyed", width),
            ),
        )
        where: list[SqlExpr] = [_not_null(expr) for expr in require_non_null]
        if as_of:
            # An advisory anchor must be non-null across its history. Test uniqueness
            # among current members, retaining every blank key as disqualifying evidence.
            blank = build_negation(boolean_chain("AND", [_not_null(expr) for expr in key]))
            active = boolean_chain("AND", _valid_at(as_of))
            where.append(boolean_chain("OR", [blank, active]))
        ctes = [_keyed(table, key, where=where), groups]
        group_rows = _col("check_key_groups", "row_count")
        valued = _valued("check_key_groups", width)
        repeated = boolean_chain("AND", [valued, _greater(group_rows, SqlLiteral(1))])
        row = session.one(
            SqlSelect(
                select=[
                    _field(SqlCall("SUM", [group_rows]), "row_total"),
                    _field(_sum_when(build_negation(valued), group_rows), "blank_total"),
                    _field(_sum_when(valued, SqlLiteral(1)), "key_total"),
                    _field(_sum_when(repeated, SqlLiteral(1)), "repeated_total"),
                    _field(
                        _sum_when(repeated, SqlBinary(group_rows, "-", SqlLiteral(1))),
                        "extra_total",
                    ),
                ],
                from_table=SqlTableRef("check_key_groups"),
                ctes=ctes,
            ),
        )
        rows = _int(row["row_total"])
        counts.update(
            rows=rows,
            distinct_keys=_int(row["key_total"]),
            blank_keys=_int(row["blank_total"]),
            repeated_keys=_int(row["repeated_total"]),
            extra_rows=_int(row["extra_total"]),
        )
        # A populated row matches its own non-null key at least once.
        counts.update(
            null_source=counts["blank_keys"],
            zero_matches=0,
            one_match=counts["distinct_keys"] - counts["repeated_keys"],
            multiple_matches=counts["extra_rows"] + counts["repeated_keys"],
        )
        if not counts_only and counts["repeated_keys"]:
            found = session.run(
                SqlSelect(
                    select=[
                        *[
                            _field(e, f"k{i}")
                            for i, e in enumerate(_keys("check_key_groups", width))
                        ],
                        _field(group_rows, "row_count"),
                    ],
                    from_table=SqlTableRef("check_key_groups"),
                    where=[repeated],
                    order_by=[
                        SqlOrder(group_rows, "DESC"),
                        *[SqlOrder(e, "ASC") for e in _keys("check_key_groups", width)],
                    ],
                    limit=EXAMPLES,
                    ctes=ctes,
                ),
                rows=EXAMPLES,
            )
            examples.extend(
                {"key": _key_value(r, "k", width), "rows": _int(r["row_count"])} for r in found
            )
        return rows

    return _table_counts(
        session, names, {table: [*key, *require_non_null, *(as_of or ())[:2]]}, run
    )


def _pairs_ctes(table: SqlTableRef, key: Key, date: SqlExpr) -> list[SqlCte]:
    """The snapshot's (key, date) pairs with their rows: `check_pairs` holds every pair, a blank
    one included; `check_held` only those with a key and a date."""
    width = len(key)
    keyed = _keyed(table, key, [(date, "d")])
    pairs = SqlCte(
        "check_pairs",
        SqlSelect(
            select=[
                *[_field(e, f"k{i}") for i, e in enumerate(_keys("check_keyed", width))],
                _field(_col("check_keyed", "d"), "d"),
                _field(_count_all(), "row_count"),
            ],
            from_table=SqlTableRef("check_keyed"),
            group_by=[*_keys("check_keyed", width), _col("check_keyed", "d")],
        ),
    )
    held = SqlCte(
        "check_held",
        SqlSelect(
            select=[
                *[_field(e, f"k{i}") for i, e in enumerate(_keys("check_pairs", width))],
                _field(_col("check_pairs", "d"), "d"),
                _field(_col("check_pairs", "row_count"), "row_count"),
            ],
            from_table=SqlTableRef("check_pairs"),
            where=[_valued("check_pairs", width, "d")],
        ),
    )
    dates = SqlCte(
        "check_dates",
        SqlSelect(
            select=[_field(_col("check_held", "d"), "d")],
            from_table=SqlTableRef("check_held"),
            group_by=[_col("check_held", "d")],
        ),
    )
    date_counts = SqlCte(
        "check_date_counts",
        SqlSelect(
            select=[
                _field(_count_all(), "date_total"),
                _field(SqlCall("MIN", [_col("check_dates", "d")]), "first_date"),
                _field(SqlCall("MAX", [_col("check_dates", "d")]), "last_date"),
            ],
            from_table=SqlTableRef("check_dates"),
        ),
    )
    return [keyed, pairs, held, dates, date_counts]


def check_snapshot_grain(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    table: SqlTableRef,
    key: Key,
    date: SqlExpr,
    counts_only: bool = False,
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> TableCounts:
    """`snapshot_grain`: rows, distinct (key, date) pairs, the pairs on
    more than one row, entities, dates, the first and last date; unless `counts_only`, up to 3
    repeated pairs with their rows. A pair with a blank key or date is no claim and is not
    counted as a pair. Read whole."""
    if not key:
        raise ValueError("key holds one expression per key column")
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    width = len(key)
    names = (
        "rows",
        "distinct_pairs",
        "repeated_pairs",
        "entities",
        "dates",
        "first_date",
        "last_date",
    )

    def run(counts: dict[str, Any], examples: list[dict[str, Any]]) -> int:
        _whole_table(session, table, full, max_rows)
        pairs = _pairs_ctes(table, key, date)
        held_rows = _col("check_held", "row_count")
        repeated = _greater(held_rows, SqlLiteral(1))
        pair_counts = SqlCte(
            "check_pair_counts",
            SqlSelect(
                select=[
                    _field(SqlCall("SUM", [_col("check_pairs", "row_count")]), "row_total"),
                ],
                from_table=SqlTableRef("check_pairs"),
            ),
        )
        held_counts = SqlCte(
            "check_held_counts",
            SqlSelect(
                select=[
                    _field(_count_all(), "pair_total"),
                    _field(_sum_when(repeated, SqlLiteral(1)), "repeated_total"),
                ],
                from_table=SqlTableRef("check_held"),
            ),
        )
        entities = SqlCte(
            "check_entities",
            SqlSelect(
                select=[_field(e, f"k{i}") for i, e in enumerate(_keys("check_held", width))],
                from_table=SqlTableRef("check_held"),
                group_by=_keys("check_held", width),
            ),
        )
        entity_counts = SqlCte(
            "check_entity_counts",
            SqlSelect(
                select=[_field(_count_all(), "entity_total")],
                from_table=SqlTableRef("check_entities"),
            ),
        )
        ctes = [*pairs, pair_counts, held_counts, entities, entity_counts]
        source, joins = _cross(
            "check_pair_counts", "check_held_counts", "check_entity_counts", "check_date_counts"
        )
        row = session.one(
            SqlSelect(
                select=[
                    _field(_col("check_pair_counts", "row_total"), "row_total"),
                    _field(_col("check_held_counts", "pair_total"), "pair_total"),
                    _field(_col("check_held_counts", "repeated_total"), "repeated_total"),
                    _field(_col("check_entity_counts", "entity_total"), "entity_total"),
                    _field(_col("check_date_counts", "date_total"), "date_total"),
                    _field(_col("check_date_counts", "first_date"), "first_date"),
                    _field(_col("check_date_counts", "last_date"), "last_date"),
                ],
                from_table=source,
                joins=joins,
                ctes=ctes,
            ),
        )
        rows = _int(row["row_total"])
        counts.update(
            rows=rows,
            distinct_pairs=_int(row["pair_total"]),
            repeated_pairs=_int(row["repeated_total"]),
            entities=_int(row["entity_total"]),
            dates=_int(row["date_total"]),
            first_date=_day(row["first_date"]),
            last_date=_day(row["last_date"]),
        )
        if not counts_only and counts["repeated_pairs"]:
            found = session.run(
                SqlSelect(
                    select=[
                        *[_field(e, f"k{i}") for i, e in enumerate(_keys("check_held", width))],
                        _field(_col("check_held", "d"), "d"),
                        _field(held_rows, "row_count"),
                    ],
                    from_table=SqlTableRef("check_held"),
                    where=[repeated],
                    order_by=[
                        SqlOrder(held_rows, "DESC"),
                        *[SqlOrder(e, "ASC") for e in _keys("check_held", width)],
                        SqlOrder(_col("check_held", "d"), "ASC"),
                    ],
                    limit=EXAMPLES,
                    ctes=pairs,
                ),
                rows=EXAMPLES,
            )
            examples.extend(
                {
                    "key": _key_value(r, "k", width),
                    "date": _day(r["d"]),
                    "rows": _int(r["row_count"]),
                }
                for r in found
            )
        return rows

    return _table_counts(session, names, {table: [*key, date]}, run)


def _missing_pairs(ctes: list[SqlCte], width: int) -> SqlSelect:
    """`EXAMPLES` missing pairs of a snapshot, from the dates with the most missing, over the
    `check_held` and `check_spans` of `ctes`. How many are missing on a date is counted without
    them: the entities whose span has begun by then, less those whose span ended before it, less
    those with a row on it. Each date with a missing pair gives one at least, so only the first
    `EXAMPLES` of those dates are compared with the entities."""

    def rows_on(name: str, source: str, date: str) -> SqlCte:
        day = _col(source, date)
        fields = [_field(day, "d"), _field(_count_all(), "n")]
        return SqlCte(name, SqlSelect(fields, SqlTableRef(source), group_by=[day]))

    held = rows_on("check_held_on", "check_held", "d")
    begun = rows_on("check_begun_on", "check_spans", "lo")
    ended = rows_on("check_ended_on", "check_spans", "hi")
    day = _col(held.name, "d")

    def on_day(name: str) -> SqlExpr:
        return SqlCall("COALESCE", [_col(name, "n"), SqlLiteral(0)])

    def up_to_day(name: str) -> SqlExpr:
        return SqlWindow(
            SqlCall("SUM", [on_day(name)]),
            order_by=[SqlOrderTerm(day)],
            frame="ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
        )

    dated = SqlCte(
        "check_dated_spans",
        SqlSelect(
            select=[
                _field(day, "d"),
                _field(_col(held.name, "n"), "held_n"),
                _field(up_to_day(begun.name), "begun_n"),
                _field(up_to_day(ended.name), "ended_n"),
                _field(on_day(ended.name), "ending_n"),
            ],
            from_table=SqlTableRef(held.name),
            joins=[
                SqlJoin("LEFT", SqlTableRef(name), _eq(_col(name, "d"), day))
                for name in (begun.name, ended.name)
            ],
        ),
    )
    open_n: SqlExpr = _col(dated.name, "begun_n")
    for operator, name in (("-", "ended_n"), ("+", "ending_n"), ("-", "held_n")):
        open_n = SqlBinary(open_n, operator, _col(dated.name, name))
    gap_dates = SqlCte(
        "check_gap_dates",
        SqlSelect(
            select=[_field(_col(dated.name, "d"), "d"), _field(open_n, "missing_n")],
            from_table=SqlTableRef(dated.name),
        ),
    )
    gap_day, missing_n = _col(gap_dates.name, "d"), _col(gap_dates.name, "missing_n")
    worst = SqlCte(
        "check_worst_dates",
        SqlSelect(
            select=[_field(gap_day, "d"), _field(missing_n, "missing_n")],
            from_table=SqlTableRef(gap_dates.name),
            where=[_greater(missing_n, SqlLiteral(0))],
            order_by=[SqlOrder(missing_n, "DESC"), SqlOrder(gap_day, "ASC")],
            limit=EXAMPLES,
        ),
    )
    worst_day = _col(worst.name, "d")
    due = SqlCte(
        "check_due",
        SqlSelect(
            select=[
                *[_field(e, f"k{i}") for i, e in enumerate(_keys("check_spans", width))],
                _field(worst_day, "d"),
                _field(_col(worst.name, "missing_n"), "missing_n"),
            ],
            from_table=SqlTableRef("check_spans"),
            joins=[SqlJoin("CROSS", SqlTableRef(worst.name))],
            where=[
                SqlBinary(worst_day, ">=", _col("check_spans", "lo")),
                SqlBinary(worst_day, "<=", _col("check_spans", "hi")),
            ],
        ),
    )
    present = SqlCte(
        "check_present",
        SqlSelect(
            select=[
                *[_field(e, f"k{i}") for i, e in enumerate(_keys("check_held", width))],
                _field(_col("check_held", "d"), "d"),
                _field(SqlLiteral(1), "hit"),
            ],
            from_table=SqlTableRef("check_held"),
            joins=[
                SqlJoin("INNER", SqlTableRef(worst.name), _eq(_col("check_held", "d"), worst_day))
            ],
        ),
    )
    due_keys, due_day = _keys(due.name, width), _col(due.name, "d")
    same_pair = [
        _eq(a, b)
        for a, b in zip(
            [*due_keys, due_day],
            [*_keys(present.name, width), _col(present.name, "d")],
            strict=True,
        )
    ]
    hit = SqlCall("COALESCE", [_col(present.name, "hit"), SqlLiteral(0)])
    return SqlSelect(
        select=[
            *[_field(e, f"k{i}") for i, e in enumerate(due_keys)],
            _field(due_day, "d"),
        ],
        from_table=SqlTableRef(due.name),
        joins=[SqlJoin("LEFT", SqlTableRef(present.name), boolean_chain("AND", same_pair))],
        where=[_eq(hit, SqlLiteral(0))],
        order_by=[
            SqlOrder(_col(due.name, "missing_n"), "DESC"),
            SqlOrder(due_day, "ASC"),
            *[SqlOrder(e, "ASC") for e in due_keys],
        ],
        limit=EXAMPLES,
        ctes=[*ctes, held, begun, ended, dated, gap_dates, worst, due, present],
    )


def check_snapshot_gaps(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    table: SqlTableRef,
    key: Key,
    date: SqlExpr,
    counts_only: bool = False,
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> TableCounts:
    """`snapshot_gaps`: for each entity, the dates the table holds between
    its own first and last date on which it has no row; and for each month its closing day,
    the last day of the month that has any row, with how many entities have
    a row earlier in that month and none on that day. `gap_rate` is
    `missing_pairs / expected_pairs`, from 0 to 1. Unless `counts_only`, up to 3
    missing pairs, from the dates with the most missing. `gap_setting` is the caller's to add.
    Read whole."""
    if not key:
        raise ValueError("key holds one expression per key column")
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    dialect = session.dialect
    width = len(key)
    names = (
        "expected_pairs",
        "missing_pairs",
        "gap_rate",
        "entities_with_gaps",
        "closing_days",
        "dates_held",
        "days_between_first_and_last",
    )

    def run(counts: dict[str, Any], examples: list[dict[str, Any]]) -> int:
        _whole_table(session, table, full, max_rows)
        pairs = _pairs_ctes(table, key, date)
        held_keys = _keys("check_held", width)
        spans = SqlCte(
            "check_spans",
            SqlSelect(
                select=[
                    *[_field(e, f"k{i}") for i, e in enumerate(held_keys)],
                    _field(SqlCall("MIN", [_col("check_held", "d")]), "lo"),
                    _field(SqlCall("MAX", [_col("check_held", "d")]), "hi"),
                    _field(_count_all(), "present_n"),
                ],
                from_table=SqlTableRef("check_held"),
                group_by=held_keys,
            ),
        )
        # The dates in order, numbered: an entity is expected on every date from the number of its
        # first to the number of its last, so no entity is ever paired with every date.
        numbered = SqlCte(
            "check_numbered",
            SqlSelect(
                select=[
                    _field(_col("check_dates", "d"), "d"),
                    _field(
                        SqlWindow(
                            SqlCall("ROW_NUMBER", []),
                            order_by=[SqlOrderTerm(_col("check_dates", "d"))],
                        ),
                        "date_n",
                    ),
                ],
                from_table=SqlTableRef("check_dates"),
            ),
        )
        date_span = SqlBinary(_col("check_last", "date_n"), "-", _col("check_first", "date_n"))
        expected = SqlCte(
            "check_expected",
            SqlSelect(
                select=[
                    _field(SqlBinary(date_span, "+", SqlLiteral(1)), "expected_n"),
                    _field(_col("check_spans", "present_n"), "present_n"),
                ],
                from_table=SqlTableRef("check_spans"),
                joins=[
                    SqlJoin(
                        "INNER",
                        SqlTableRef("check_numbered", alias),
                        _eq(_col(alias, "d"), _col("check_spans", end)),
                    )
                    for alias, end in (("check_first", "lo"), ("check_last", "hi"))
                ],
            ),
        )
        expected_n = _col("check_expected", "expected_n")
        present_n = _col("check_expected", "present_n")
        totals = SqlCte(
            "check_gap_totals",
            SqlSelect(
                select=[
                    _field(SqlCall("SUM", [expected_n]), "expected_total"),
                    _field(SqlCall("SUM", [present_n]), "present_total"),
                    _field(_sum_when(_greater(expected_n, present_n), SqlLiteral(1)), "gap_total"),
                ],
                from_table=SqlTableRef("check_expected"),
            ),
        )
        rows_total = SqlCte(
            "check_row_counts",
            SqlSelect(
                select=[_field(SqlCall("SUM", [_col("check_pairs", "row_count")]), "row_total")],
                from_table=SqlTableRef("check_pairs"),
            ),
        )
        ctes = [*pairs, spans, numbered, expected, totals, rows_total]
        source, joins = _cross("check_gap_totals", "check_date_counts", "check_row_counts")
        row = session.one(
            SqlSelect(
                select=[
                    _field(_col("check_gap_totals", "expected_total"), "expected_total"),
                    _field(_col("check_gap_totals", "present_total"), "present_total"),
                    _field(_col("check_gap_totals", "gap_total"), "gap_total"),
                    _field(_col("check_date_counts", "date_total"), "date_total"),
                    _field(_col("check_date_counts", "first_date"), "first_date"),
                    _field(_col("check_date_counts", "last_date"), "last_date"),
                    _field(_col("check_row_counts", "row_total"), "row_total"),
                ],
                from_table=source,
                joins=joins,
                ctes=ctes,
            ),
        )
        expected_pairs = _int(row["expected_total"])
        missing = expected_pairs - _int(row["present_total"])
        first, last = _as_date(row["first_date"]), _as_date(row["last_date"])
        counts.update(
            expected_pairs=expected_pairs,
            missing_pairs=missing,
            gap_rate=missing / expected_pairs if expected_pairs else 0.0,
            entities_with_gaps=_int(row["gap_total"]),
            dates_held=_int(row["date_total"]),
            days_between_first_and_last=(
                (last - first).days if first is not None and last is not None else None
            ),
        )
        # each month's closing day, and the entities seen earlier in the month but not on it; read
        # from the rows themselves, since a repeated pair changes neither
        keyed_keys, day = _keys("check_keyed", width), _col("check_keyed", "d")
        held_months = SqlCte(
            "check_held_months",
            SqlSelect(
                select=[
                    *[_field(e, f"k{i}") for i, e in enumerate(keyed_keys)],
                    _field(day, "d"),
                    _field(dialect.date_trunc("month", day), "month_start"),
                ],
                from_table=SqlTableRef("check_keyed"),
                where=[_valued("check_keyed", width, "d")],
            ),
        )
        months = SqlCte(
            "check_months",
            SqlSelect(
                select=[
                    _field(_col("check_held_months", "month_start"), "month_start"),
                    _field(SqlCall("MAX", [_col("check_held_months", "d")]), "closing"),
                ],
                from_table=SqlTableRef("check_held_months"),
                group_by=[_col("check_held_months", "month_start")],
            ),
        )
        on_close = SqlCase(
            [
                SqlCaseWhen(
                    _eq(_col("check_held_months", "d"), _col("check_months", "closing")),
                    SqlLiteral(1),
                )
            ],
            SqlLiteral(0),
        )
        per_entity = SqlCte(
            "check_month_entities",
            SqlSelect(
                select=[
                    _field(_col("check_months", "closing"), "closing"),
                    _field(SqlCall("MAX", [on_close]), "on_close"),
                ],
                from_table=SqlTableRef("check_held_months"),
                joins=[
                    SqlJoin(
                        "INNER",
                        SqlTableRef("check_months"),
                        _eq(
                            _col("check_held_months", "month_start"),
                            _col("check_months", "month_start"),
                        ),
                    )
                ],
                group_by=[*_keys("check_held_months", width), _col("check_months", "closing")],
            ),
        )
        closing = _col("check_month_entities", "closing")
        months_found = session.run(
            SqlSelect(
                select=[
                    _field(closing, "closing"),
                    _field(
                        _sum_when(
                            _eq(_col("check_month_entities", "on_close"), SqlLiteral(0)),
                            SqlLiteral(1),
                        ),
                        "missing_n",
                    ),
                ],
                from_table=SqlTableRef("check_month_entities"),
                group_by=[closing],
                order_by=[SqlOrder(closing, "ASC")],
                limit=MAX_MONTHS,
                ctes=[_keyed(table, key, [(date, "d")]), held_months, months, per_entity],
            ),
            rows=MAX_MONTHS,
        )
        counts["closing_days"] = [
            {"date": _day(r["closing"]), "missing": _int(r["missing_n"])} for r in months_found
        ]
        if not counts_only and missing:
            found = session.run(_missing_pairs([*pairs, spans], width), rows=EXAMPLES)
            examples.extend({"key": _key_value(r, "k", width), "date": _day(r["d"])} for r in found)
        return _int(row["row_total"])

    return _table_counts(session, names, {table: [*key, date]}, run)


_CLICKHOUSE_FIRST_DAY = dt.date(1900, 1, 1)  # the first day its dates hold
LOAD_DATE_COUNTS = (
    "entries",
    "usable",
    "first_day",
    "last_day",
    "rows",
    "rows_before",
    "rows_after",
)


def check_load_dates(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    loads: SqlTableRef,
    name: SqlExpr,
    first: SqlExpr | None,
    through: SqlExpr,
    written: str,
    today: dt.date,
    table: SqlTableRef,
    clocks: Mapping[str, SqlExpr],
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> TableCounts:
    """`load_dates` of one model: the entries the loads table has for the table as `written`,
    whether a query can use them, their first and last covered day and, when it can and the last
    day is not after today, the model's rows and, by clock, those dated before the first day and after the last one. Read whole."""
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    reads: dict[SqlTableRef, Sequence[SqlExpr]] = {
        loads: [name, through, *([] if first is None else [first])]
    }

    def day(value: dt.date) -> SqlLiteral:
        return SqlLiteral(value.isoformat(), temporal=True)

    def run(counts: dict[str, Any], examples: list[dict[str, Any]]) -> int | None:
        # The statement a query sends, its rows read as a query reads them, so that no entry
        # passes here that a query does not take.
        sent = entries_select(loads, name, first, through, [written])
        entries = entries_of(written, session.run(sent, rows=EXAMPLES))
        text_days = isinstance(adapter, ExecutorAdapter)
        days = covered_days(entries, warehouse, text_days=text_days)
        counts.update(
            entries=sum(_int(entry.rows) for entry in entries),
            usable=days is not None,
            first_day=_day(entries[0].first) if entries else None,
            last_day=_day(entries[0].through) if entries else None,
        )
        if days is None or days[1] > today or not clocks:
            return None
        _whole_table(session, table, full, max_rows)
        start, end = days
        if warehouse == "clickhouse" and start is not None and start < _CLICKHOUSE_FIRST_DAY:
            start = None  # it holds no day before that one
        reads[table] = list(clocks.values())
        fields = [_field(_count_all(), "row_total")]
        for index, clock in enumerate(clocks.values()):
            if start is not None:
                early = _sum_when(SqlBinary(clock, "<", day(start)), SqlLiteral(1))
                fields.append(_field(early, f"before_{index}"))
            late = SqlBinary(clock, ">=", day(end + dt.timedelta(days=1)))
            fields.append(_field(_sum_when(late, SqlLiteral(1)), f"after_{index}"))
        found = session.one(SqlSelect(select=fields, from_table=table))
        rows = _int(found["row_total"])
        counts.update(
            rows=rows,
            rows_before={c: _int(found.get(f"before_{i}")) for i, c in enumerate(clocks)},
            rows_after={c: _int(found[f"after_{i}"]) for i, c in enumerate(clocks)},
        )
        return rows

    return _table_counts(session, LOAD_DATE_COUNTS, reads, run)


def check_overlaps(
    adapter: WarehouseAdapter,
    warehouse: str,
    *,
    table: SqlTableRef,
    key: Key,
    valid_from: SqlExpr,
    valid_to: SqlExpr,
    counts_only: bool = False,
    full: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    time_zone: str | None = None,
) -> TableCounts:
    """`valid_overlaps`: rows, entities, pairs of rows of one key whose
    spans overlap (a span from `valid_from` included to `valid_to` not included, a blank start
    since the beginning, a blank end still valid), the entities with such a pair, and the rows
    whose start is not before their end (an empty span, which overlaps nothing). Unless
    `counts_only`, up to 3 keys, each with one overlapping pair's two spans. Read whole."""
    if not key:
        raise ValueError("key holds one expression per key column")
    session = _Session(adapter, dialect_for_warehouse(warehouse), timeout_s, time_zone)
    width = len(key)
    names = ("rows", "entities", "overlapping_pairs", "entities_with_overlap", "empty_spans")

    def run(counts: dict[str, Any], examples: list[dict[str, Any]]) -> int:
        _whole_table(session, table, full, max_rows)
        start, end = _col("check_keyed", "valid_start"), _col("check_keyed", "valid_end")
        empty = boolean_chain(
            "AND", [_not_null(start), _not_null(end), SqlBinary(start, ">=", end)]
        )
        keyed = _keyed(table, key, [(valid_from, "valid_start"), (valid_to, "valid_end")])
        keyed_keys = _keys("check_keyed", width)
        versions = SqlCte(
            "check_versions",
            SqlSelect(
                select=[
                    *[_field(e, f"k{i}") for i, e in enumerate(keyed_keys)],
                    _field(start, "valid_start"),
                    _field(end, "valid_end"),
                    _field(
                        SqlWindow(
                            SqlCall("ROW_NUMBER", []),
                            order_by=[
                                *[SqlOrderTerm(e) for e in keyed_keys],
                                SqlOrderTerm(start),
                                SqlOrderTerm(end),
                            ],
                        ),
                        "version_n",
                    ),
                ],
                from_table=SqlTableRef("check_keyed"),
                where=[_valued("check_keyed", width), build_negation(empty)],
            ),
        )

        def span(alias: str) -> tuple[SqlIdentifier, SqlIdentifier]:
            return _col(alias, "valid_start"), _col(alias, "valid_end")

        a_start, a_end = span("check_a")
        b_start, b_end = span("check_b")

        def before(start: SqlExpr, end: SqlExpr) -> SqlExpr:
            """`start` is before `end`, a blank start or end leaving the span open."""
            return boolean_chain(
                "OR",
                [
                    SqlBinary(start, "IS", SqlLiteral(None)),
                    SqlBinary(end, "IS", SqlLiteral(None)),
                    SqlBinary(start, "<", end),
                ],
            )

        a_keys, b_keys = _keys("check_a", width), _keys("check_b", width)
        pairs = SqlCte(
            "check_overlap_pairs",
            SqlSelect(
                select=[
                    *[_field(e, f"k{i}") for i, e in enumerate(a_keys)],
                    _field(a_start, "first_start"),
                    _field(a_end, "first_end"),
                    _field(b_start, "second_start"),
                    _field(b_end, "second_end"),
                    _field(_col("check_a", "version_n"), "first_n"),
                    _field(_col("check_b", "version_n"), "second_n"),
                ],
                from_table=SqlTableRef("check_versions", "check_a"),
                joins=[
                    SqlJoin(
                        "INNER",
                        SqlTableRef("check_versions", "check_b"),
                        boolean_chain(
                            "AND", [_eq(a, b) for a, b in zip(a_keys, b_keys, strict=True)]
                        ),
                    )
                ],
                where=[
                    SqlBinary(_col("check_a", "version_n"), "<", _col("check_b", "version_n")),
                    before(a_start, b_end),
                    before(b_start, a_end),
                ],
            ),
        )
        pair_keys = _keys("check_overlap_pairs", width)
        overlapping = SqlCte(
            "check_overlap_entities",
            SqlSelect(
                select=[_field(e, f"k{i}") for i, e in enumerate(pair_keys)],
                from_table=SqlTableRef("check_overlap_pairs"),
                group_by=pair_keys,
            ),
        )
        entities = SqlCte(
            "check_entities",
            SqlSelect(
                select=[_field(e, f"k{i}") for i, e in enumerate(keyed_keys)],
                from_table=SqlTableRef("check_keyed"),
                where=[_valued("check_keyed", width)],
                group_by=keyed_keys,
            ),
        )
        one_row = [
            SqlCte(
                "check_row_counts",
                SqlSelect(
                    select=[
                        _field(_count_all(), "row_total"),
                        _field(_sum_when(empty, SqlLiteral(1)), "empty_total"),
                    ],
                    from_table=SqlTableRef("check_keyed"),
                ),
            ),
            SqlCte(
                "check_entity_counts",
                SqlSelect(
                    select=[_field(_count_all(), "entity_total")],
                    from_table=SqlTableRef("check_entities"),
                ),
            ),
            SqlCte(
                "check_pair_counts",
                SqlSelect(
                    select=[_field(_count_all(), "pair_total")],
                    from_table=SqlTableRef("check_overlap_pairs"),
                ),
            ),
            SqlCte(
                "check_overlap_counts",
                SqlSelect(
                    select=[_field(_count_all(), "overlap_total")],
                    from_table=SqlTableRef("check_overlap_entities"),
                ),
            ),
        ]
        ctes = [keyed, versions, pairs, overlapping, entities, *one_row]
        source, joins = _cross(*(cte.name for cte in one_row))
        row = session.one(
            SqlSelect(
                select=[
                    _field(_col("check_row_counts", "row_total"), "row_total"),
                    _field(_col("check_row_counts", "empty_total"), "empty_total"),
                    _field(_col("check_entity_counts", "entity_total"), "entity_total"),
                    _field(_col("check_pair_counts", "pair_total"), "pair_total"),
                    _field(_col("check_overlap_counts", "overlap_total"), "overlap_total"),
                ],
                from_table=source,
                joins=joins,
                ctes=ctes,
            ),
        )
        rows = _int(row["row_total"])
        counts.update(
            rows=rows,
            entities=_int(row["entity_total"]),
            overlapping_pairs=_int(row["pair_total"]),
            entities_with_overlap=_int(row["overlap_total"]),
            empty_spans=_int(row["empty_total"]),
        )
        if not counts_only and counts["overlapping_pairs"]:
            ranked = SqlCte(
                "check_ranked",
                SqlSelect(
                    select=[
                        *[_field(e, f"k{i}") for i, e in enumerate(pair_keys)],
                        *[
                            _field(_col("check_overlap_pairs", name), name)
                            for name in ("first_start", "first_end", "second_start", "second_end")
                        ],
                        _field(
                            SqlWindow(
                                SqlCall("ROW_NUMBER", []),
                                partition_by=list(pair_keys),
                                order_by=[
                                    SqlOrderTerm(_col("check_overlap_pairs", "first_n")),
                                    SqlOrderTerm(_col("check_overlap_pairs", "second_n")),
                                ],
                            ),
                            "pick",
                        ),
                    ],
                    from_table=SqlTableRef("check_overlap_pairs"),
                ),
            )
            ranked_keys = _keys("check_ranked", width)
            found = session.run(
                SqlSelect(
                    select=[
                        *[_field(e, f"k{i}") for i, e in enumerate(ranked_keys)],
                        *[
                            _field(_col("check_ranked", name), name)
                            for name in ("first_start", "first_end", "second_start", "second_end")
                        ],
                    ],
                    from_table=SqlTableRef("check_ranked"),
                    where=[_eq(_col("check_ranked", "pick"), SqlLiteral(1))],
                    order_by=[SqlOrder(e, "ASC") for e in ranked_keys],
                    limit=EXAMPLES,
                    ctes=[keyed, versions, pairs, ranked],
                ),
                rows=EXAMPLES,
            )
            examples.extend(
                {
                    "key": _key_value(r, "k", width),
                    "first": [_cell(r["first_start"]), _cell(r["first_end"])],
                    "second": [_cell(r["second_start"]), _cell(r["second_end"])],
                }
                for r in found
            )
        return rows

    return _table_counts(session, names, {table: [*key, valid_from, valid_to]}, run)


MAX_MONTHS = 1_200  # closing days one snapshot_gaps item lists: a hundred years of months


# Text that starts with a calendar date written YYYY-MM-DD, alone or before a time.
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]|$)")


def _as_date(value: Any) -> dt.date | None:
    """A date or time value as its day; text that starts with a `YYYY-MM-DD` date as that day;
    None for anything else (a whole number such as 20260101, `2026-W01`, `01/30/2026`), which
    is never read as some other day."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str) and _ISO_DAY.match(value):
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _day(value: Any) -> str | None:
    """A snapshot date as ISO 8601 text: the day of a date or a time, else the value's text (a
    clock that holds no dates: the caller tells the two apart with `_as_date`)."""
    day = _as_date(value)
    if day is not None:
        return day.isoformat()
    found = _cell(value)
    return None if found is None else str(found)


# ---------------------------------------------------------------- profile: the public reply


@dataclass(frozen=True)
class PackageFacts:
    """The three facts `profile` reads from a package: the warehouse kind,
    `schema:` and the `connection:` map, with the package's name and folder. Its fields are those
    of the loaded package that the connection helper reads."""

    name: str
    root: str
    warehouse: str
    schema: str
    connection: Mapping[str, str | int | bool] | None


def package_facts(package: object) -> PackageFacts:
    """The facts of a loaded `Package`, or of a package folder's `package.yml` alone, so a
    profile works before any model is written and while other files have errors. A package.yml
    that is missing or cannot be read, and a path with no folder at it, raise `PackageInvalid`
    with the findings: no operating-system error leaves."""
    from semantic_rails.package_model import Package

    if isinstance(package, Package):
        # every public function refuses a Package rebuilt from its dump before it gets here, in
        # api._require_loaded, the one place that refusal is made
        return PackageFacts(
            name=package.name,
            root=package.root,
            warehouse=package.warehouse,
            schema=package._loaded.schema,
            connection=package._loaded.connection,
        )
    if not isinstance(package, str | Path):
        raise TypeError("package is a Package, or a package folder as a str or a Path")
    from pydantic import ValidationError

    from semantic_rails.findings import Finding, error, translate_validation_error
    from semantic_rails.loader import (
        folder_name,
        package_root,
        read_package_file,
        read_package_yaml,
    )
    from semantic_rails.package_files import PackageFile

    root = package_root(package)
    findings: list[Finding] = []
    text = read_package_file(package, "package.yml")
    if text is None:
        findings.append(
            error(
                "missing_key",
                "package.yml",
                1,
                "The package has no package.yml.",
                "add package.yml with warehouse: <warehouse> and schema: <schema>",
            )
        )
    else:
        read = read_package_yaml(text, file="package.yml")
        findings.extend(read.findings)
        if not findings:
            try:
                parsed = PackageFile.model_validate(read.data)
            except ValidationError as fault:
                findings.extend(
                    translate_validation_error(fault, file="package.yml", lines=read.lines)
                )
            else:
                return PackageFacts(
                    name=parsed.package or folder_name(root),
                    root=root,
                    warehouse=parsed.warehouse,
                    schema=parsed.schema_,
                    connection=None if parsed.connection is None else parsed.connection.root,
                )
    from semantic_rails.reports import CheckLive, CheckReport, CheckStatic, CheckSummary

    zero = CheckSummary(fail=0, warn=0, ok=0, not_measured=0, stopped=0, failed=0)
    live = CheckLive(ran=False, reason="package_error", seconds=0.0, items=[], warehouse_error=None)
    report = CheckReport(
        package=folder_name(root),
        revision=None,
        warehouse=None,
        static=CheckStatic(findings=findings),
        live=live,
        compare=None,
        tests=None,
        summary=zero,
    )
    raise PackageInvalid(report)


# The warehouses whose names keep their letter case. The live checks add PostgreSQL, where a call
# reads a name as the package writes it; a profile lists what the catalog holds.
_CASE_SENSITIVE_NAMES = frozenset({"clickhouse"})

NO_CONNECTION = (  # in words true on every surface, as _connection.NO_CONNECTION
    "No warehouse connection: package.yml has no connection: map, and no connection= was "
    "given to the engine."
)


def _shown(name: str) -> str:
    """A name as asked, at most 200 characters of it, cut in the middle (as a path is cut
    when shown)."""
    from semantic_rails.loader import shown_path

    return shown_path(name)


def profile_of(
    adapter: WarehouseAdapter | None,
    facts: PackageFacts,
    table: str | None,
    *,
    full: bool = False,
    counts_only: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    unreachable: BaseException | None = None,
) -> Profile:
    """The `Profile`, from the listing (no table) or the table's profile,
    on the one adapter the caller opened. With no adapter, the `failed` reply: no connection was
    found, or `unreachable` says why the connection could not be opened."""
    base: dict[str, Any] = {
        "package": facts.name,
        "warehouse": facts.warehouse,
        "schema": facts.schema,
        "table": table,
    }
    if adapter is None:
        error = (
            warehouse_error_of(unreachable, facts.warehouse)
            if unreachable is not None
            else WarehouseError(kind="warehouse_error", message=NO_CONNECTION, code=None)
        )
        return Profile.model_validate(
            {
                **base,
                "status": "failed",
                "read": ProfileRead(
                    rows=None,
                    whole=None,
                    sampled_rows=None,
                    row_estimate=None,
                    statements=0,
                    seconds=0.0,
                ),
                "tables": None,
                "rows": None,
                "columns": None,
                "not_profiled": [],
                "grain_checks": [],
                "snapshot": None,
                "message": (
                    "The warehouse could not be reached; nothing was read."
                    if unreachable is not None
                    else "No warehouse connection was found; nothing was read."
                ),
                "sql": [],
                "warehouse_error": error,
            }
        )
    # a dotted `schema:` names its catalog, `catalog.schema`: the listing
    # and the table are read in that catalog's schema, as the live checks read them
    catalog, _, schema = facts.schema.rpartition(".")
    # Names are matched ignoring letter case (`schema: SHOP.MAIN` names the file's `shop.main`),
    # except on ClickHouse, whose names keep their case.
    ignore_case = facts.warehouse not in _CASE_SENSITIVE_NAMES
    if table is None:
        listing = list_tables(
            adapter,
            facts.warehouse,
            schema,
            timeout_s=timeout_s,
            catalog=catalog or None,
            ignore_case=ignore_case,
        )
        return Profile.model_validate(
            {
                **base,
                "status": listing.status,
                "read": _profile_read(listing, None),
                "tables": None if listing.tables is None else list(listing.tables),
                "rows": None,
                "columns": None,
                "not_profiled": [],
                "grain_checks": [],
                "snapshot": None,
                "message": _listing_message(facts.schema, listing),
                "sql": list(listing.sql),
                "warehouse_error": listing.warehouse_error,
            }
        )
    found = profile_table(
        adapter,
        facts.warehouse,
        schema,
        table,
        full=full,
        counts_only=counts_only,
        timeout_s=timeout_s,
        max_rows=max_rows,
        catalog=catalog or None,
        ignore_case=ignore_case,
    )
    return Profile.model_validate(
        {
            **base,
            "status": found.status,
            "read": _profile_read(found, found.read),
            "tables": None,
            "rows": found.read.rows,
            "columns": None if found.columns is None else list(found.columns),
            "not_profiled": list(found.not_profiled),
            "grain_checks": list(found.grain_checks),
            "snapshot": found.snapshot,
            "message": found.message,
            "sql": list(found.sql),
            "warehouse_error": found.warehouse_error,
        }
    )


def _profile_read(run: StatementRun, scope: ReadScope | None) -> ProfileRead:
    return ProfileRead(
        rows=None if scope is None else scope.rows,
        whole=None if scope is None else scope.whole,
        sampled_rows=None if scope is None else scope.sampled_rows,
        row_estimate=None,
        statements=len(run.sql),
        seconds=run.seconds,
    )


def _listing_message(schema: str, listing: Listing) -> str:
    if listing.status == "failed":
        return f"{schema}: the warehouse refused a catalog statement; nothing is listed."
    if listing.status == "stopped":
        return f"{schema}: STOPPED at the time limit before the catalog was read."
    count = len(listing.tables or ())
    cut = (
        f"; the listing stops at {MAX_TABLES:,} tables or {MAX_CATALOG_COLUMNS:,} columns"
        if not listing.complete
        else ""
    )
    return f"{schema}: {count:,} tables and views, from the catalog; no table was scanned{cut}."


# ---------------------------------------------------------------- small helpers


def _col(qualifier: str, name: str, *, quoted: bool = False) -> SqlIdentifier:
    return SqlIdentifier([qualifier, name] if qualifier else [name], quoted=quoted)


_READ = "this_table"


def table_read(
    relation: str, distinct: tuple[str, ...] = (), *, quoted: bool = True
) -> SqlTableRef:
    """A table whose columns a statement reads, each as an `own_column`. Its name and columns are
    spelled as the catalog spells them (`quoted`), but for a CTE, which the statement names."""
    return SqlTableRef(relation, _READ, distinct, quoted=quoted)


def own_column(name: str) -> SqlIdentifier:
    """A column of the statement's `table_read`, by the catalog's spelling, with the table before
    it as in a call. A bare name may be read as something else: `user` is the login on PostgreSQL,
    `nan` a number on ClickHouse, and there an alias of the statement (`list`, `row_count`) hides
    the column."""
    return _col(_READ, name, quoted=True)


def _field(expr: SqlExpr, alias: str, *, quoted: bool = False) -> SqlField:
    return SqlField(expr, alias, quoted=quoted)


def _eq(left: SqlExpr, right: SqlExpr) -> SqlBinary:
    return SqlBinary(left, "=", right)


def _not_null(expr: SqlExpr) -> SqlBinary:
    return SqlBinary(expr, "IS NOT", SqlLiteral(None))


def _count_all() -> SqlCall:
    return SqlCall("COUNT", [SqlLiteral(1)])


def _sum_when(condition: SqlExpr, value: SqlExpr) -> SqlCall:
    return SqlCall("SUM", [SqlCase([SqlCaseWhen(condition, value)], SqlLiteral(0))])


def _int(value: Any, *, blank_is_zero: bool = True) -> int:
    """A count as a whole number: a SUM over no rows is NULL, which counts nothing (a COUNT is
    never blank: ``blank_is_zero=False``). A value that is no whole number, a count's text
    included (a driver may send a NUMERIC as text), is read strictly:
    from an executor it fails the statement where it is read, with a ``warehouse_error``, never a
    partial answer; from the engine's own driver it is the engine's fault, and raised as such."""
    whole: int | None = None
    if value is None:
        whole = 0 if blank_is_zero else None
    elif isinstance(value, int) and not isinstance(value, bool):
        whole = value
    elif isinstance(value, float | decimal.Decimal | str):
        try:
            number = decimal.Decimal(value)
        except (decimal.InvalidOperation, ValueError):
            number = None
        if number is not None and number.is_finite() and number == number.to_integral_value():
            whole = int(number)
    if whole is not None:
        return whole
    if not _FROM_EXECUTOR.get():
        raise TypeError(f"a count read from the warehouse is not a whole number: {value!r}")
    raise _Failed(
        WarehouseError(
            kind="warehouse_error",
            message="The executor returned a count that is not a whole number.",
            code=None,
        )
    )


def _key_value(row: Mapping[str, Any], prefix: str, width: int) -> Cell | list[Cell]:
    """A key's value, or a list of values in key-line order for a key of several columns."""
    values = [_cell(row[f"{prefix}{i}"]) for i in range(width)]
    return values[0] if width == 1 else values


def _cell(value: Any) -> Cell:
    """One warehouse value as a cell: dates and times in ISO 8601,
    exact decimals and anything else as text."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, decimal.Decimal | uuid.UUID):
        return str(value)
    if isinstance(value, bytes | bytearray):
        return value.hex()
    return str(value)


def _tables_read(reads: Mapping[SqlTableRef, Sequence[SqlExpr]]) -> dict[str, list[str]]:
    """Combine every model's dependencies, even when several read one physical table."""
    columns: dict[str, set[str]] = {}
    for table, expressions in reads.items():
        found = columns.setdefault(table.name, set())
        found.update(table.distinct)
        found.update(
            node.parts[-1]
            for node in sql_nodes(list(expressions))
            if isinstance(node, SqlIdentifier) and node.parts
        )
    return {name: sorted(cols) for name, cols in sorted(columns.items())}


__all__ = [
    "EXAMPLES",
    "LOAD_DATE_COUNTS",
    "SHORT_LIST",
    "LinkCounts",
    "Listing",
    "OrphanExample",
    "PackageFacts",
    "ReadScope",
    "Route",
    "RouteCounts",
    "RouteHop",
    "RoutePair",
    "StatementRun",
    "TableCounts",
    "TableProfile",
    "check_link",
    "check_load_dates",
    "check_overlaps",
    "check_snapshot_gaps",
    "check_snapshot_grain",
    "check_unique",
    "compare_routes",
    "list_tables",
    "package_facts",
    "profile_of",
    "profile_table",
    "relation",
    "warehouse_error_of",
]
