"""semantic_rails._live_checks: the live half of `check_package`.

Each check as one `CheckItem` per claim the package files make (`columns_exist`, `key_types`,
`key_unique`, `link_orphans`, `key_orphans`, `route_divergence`, `snapshot_grain`,
`snapshot_gaps`, `valid_overlaps`, `load_dates`), within the profiling tools' bounds. A key on a `derived:`
column is tested on its value, lowered by the statement builder's own `row_value`, so a check and
a call write it alike. The warning `column_never_read` of the `columns_exist` group comes from the
lineage of the walk `export_contract` makes. Each item has its own `timeout_s`; orphans are
counted for every key line as written; `snapshot_gaps` reports closing days and a `gap_rate`; a
new read-only session after an item its connection did not survive; a dated hop of
`route_divergence` read as of now; no gap or overlap counted from a sample. Days are taken in the
package's `timezone`: a clock is converted to that zone's wall time in the statement itself, a
time with no zone being stored in UTC, so no check leans on a session's zone that not every
warehouse's adapter sets.

Every statement is one of `_profiler.py`'s, built as an SQL tree; this module writes no SQL text and
opens no connection: it runs on the one adapter `check_package` opened.
Warehouse tables appear only under an item's `sql` and `tables_read`.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any, get_args
from zoneinfo import ZoneInfo

from semantic_rails import _profiler
from semantic_rails._comparison_types import column_family, column_pairs, mismatch
from semantic_rails._profiler import (
    LinkCounts,
    Listing,
    ReadScope,
    Route,
    RouteCounts,
    RouteHop,
    StatementRun,
    TableCounts,
)
from semantic_rails._report_text import out_of_memory
from semantic_rails._statements._context import Ctx, Unsupported, in_order_of, key_pairs, matched
from semantic_rails._statements._lower import Column, row_value
from semantic_rails.call import ParsedCall
from semantic_rails.dialects import (
    DatabricksDialect,
    SnowflakeDialect,
    SqlDialect,
    dialect_for_warehouse,
)
from semantic_rails.errors import SemanticLayerError
from semantic_rails.findings import read_yaml_text
from semantic_rails.grammar import CallNode, Reference
from semantic_rails.reports import (
    CheckExample,
    CheckItem,
    CheckName,
    CheckRead,
    CheckSubject,
    CheckSummary,
)
from semantic_rails.result import WarehouseError
from semantic_rails.routing import EntityWay, RoutedCall, plain_ways
from semantic_rails.sql_ast import (
    SqlCall,
    SqlCast,
    SqlExpr,
    SqlLiteral,
    SqlTableRef,
)

if TYPE_CHECKING:
    from semantic_rails._check_history import CheckHistory
    from semantic_rails.db_parts.base import WarehouseAdapter
    from semantic_rails.grammar import MeasureLine
    from semantic_rails.package_model import KeyLine, LinkDef, LoadedPackage, LoadsDef, ModelDef

CHECKS: tuple[str, ...] = get_args(CheckName)  # in the report's order of checks
# Warehouses whose catalog names are matched exactly, as a call reads them: ClickHouse's names are
# case-sensitive, and on PostgreSQL a call writes a name with a capital in quotes, and a bare one
# is read in lower case.
_EXACT_NAMES = frozenset({"clickhouse", "postgres"})


# ---------------------------------------------------------------- the entry function


def live_items(
    adapter: WarehouseAdapter,
    loaded: LoadedPackage,
    files: Mapping[str, str] | None,
    *,
    only: Sequence[str] | None,
    models: Sequence[str] | None,
    full: bool,
    counts_only: bool,
    timeout_s: float,
    max_rows: int,
    reopen: Callable[[], WarehouseAdapter | None] | None = None,
    history: CheckHistory | None = None,
) -> list[CheckItem]:
    """Every item of the checks in `only` (all when None), on the models in `models` (all when
    None), in the report's order of checks, then the package's order of models and
    lines. `files` holds the package's texts, for each subject's line as written.

    `reopen` opens a new read-only session with the call's options: after an item that stopped
    or failed on a connection that does not survive it (PostgreSQL through ADBC), the next item
    runs on a new one. It gives None when the new one cannot be opened."""
    run = _Run(
        adapter=adapter,
        loaded=loaded,
        dialect=dialect_for_warehouse(loaded.warehouse),
        lines=_Lines(files or {}),
        full=full,
        counts_only=counts_only,
        timeout_s=timeout_s,
        max_rows=max_rows,
        kept=None if models is None else frozenset(models),
        history=history,
    )
    makers: dict[str, Callable[[], Iterator[CheckItem]]] = {
        "columns_exist": run.columns_exist,
        "key_types": run.key_types,
        "key_unique": run.key_unique,
        "link_orphans": run.link_orphans,
        "key_orphans": run.key_orphans,
        "route_divergence": run.route_divergence,
        "snapshot_grain": lambda: run.snapshot("snapshot_grain"),
        "snapshot_gaps": lambda: run.snapshot("snapshot_gaps"),
        "valid_overlaps": run.valid_overlaps,
        "load_dates": run.load_dates,
    }
    wanted = set(CHECKS if only is None else only)
    items: list[CheckItem] = []
    for check in CHECKS:
        if check not in wanted:
            continue
        for item in makers[check]():
            items.append(item)
            if reopen is not None and item.status in ("stopped", "failed") and _lost(run.adapter):
                run.adapter = reopen() or run.adapter
    return items


def _lost(adapter: WarehouseAdapter) -> bool:
    """Whether the adapter closed its one connection after an error and will not dial again: the
    call's PostgreSQL adapter (`_conn`) and ClickHouse adapter (`_client`) mark that so."""
    if not getattr(adapter, "_dialed", False):
        return False
    return any(
        hasattr(adapter, name) and getattr(adapter, name) is None for name in ("_conn", "_client")
    )


def summary_of(items: Sequence[CheckItem]) -> CheckSummary:
    """How many items ended with each status."""
    count = {status: 0 for status in ("fail", "warn", "ok", "not_measured", "stopped", "failed")}
    for item in items:
        count[item.status] += 1
    return CheckSummary(**count)


# ---------------------------------------------------------------- the files' lines


@dataclass
class _Lines:
    """Each package file's lines, and its line map, read once."""

    files: Mapping[str, str]
    _maps: dict[str, Mapping[tuple[str | int, ...], int]] = field(default_factory=dict)

    def text(self, file: str, line: int | None) -> str | None:
        """The line as written, without its indentation and line break."""
        found = self.files.get(file)
        if found is None or line is None:
            return None
        lines = found.splitlines()
        return lines[line - 1].strip() if 0 < line <= len(lines) else None

    def line(self, file: str, *path: str | int) -> int | None:
        """The line of a key or list item of a file (the loader's line map)."""
        if file not in self._maps:
            found = self.files.get(file)
            self._maps[file] = (
                {} if found is None else dict(read_yaml_text(found, file=file).lines.lines)
            )
        return self._maps[file].get(tuple(path))


# ---------------------------------------------------------------- one table's catalog entry


@dataclass(frozen=True)
class _Table:
    """A model's table as the catalog read found it."""

    relation: str  # the table as a statement names it
    listing: Listing | None  # the catalog read; None when it was not reached
    found: bool | None  # None: the catalog read stopped or failed
    columns: Mapping[str, str]  # column as the catalog writes it -> its type
    exact: bool  # names matched exactly (ClickHouse) or ignoring letter case
    # Not found because two or more tables answer to the name ignoring letter case: their names.
    twins: tuple[str, ...] = ()
    folds_upper: bool = False  # Snowflake: double-quoted names require exact catalog letter case

    def spelling(self, name: str, *, quoted: bool = False) -> str | None:
        """The column's name as the catalog writes it; None when the table has no such column."""
        if name in self.columns:
            return name
        if self.exact or (quoted and self.folds_upper):
            return None
        low = name.lower()
        return next((c for c in self.columns if c.lower() == low), None)

    def type_of(self, name: str) -> str | None:
        spelled = self.spelling(name)
        return None if spelled is None else self.columns[spelled]


class _CheckCtx(Ctx):
    """The statement builder's context, with the value `date_trunc` puts in the package's zone
    read by what it holds as time. Only a time with a
    zone, or one with no zone taken to be stored in UTC, is moved into the zone; a date is a day
    already and has no zone. So the value's kind is that of the time it is made of: the real
    columns it reads, by their catalog types, and the periods an inner `date_trunc` gives, which
    are wall times of the zone already. A value made only of dates and periods (whatever wraps
    them: `coalesce`, `if`, `date_add`, a literal) is not moved; one made only of instants, or
    only of times with no zone, is shown in the zone; any other is put in the zone as the
    builder puts it."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.clocks: dict[int, tuple[SqlExpr, str]] = {}

    def clock_of(self, read: SqlExpr, kind: str | None) -> SqlExpr:
        if kind is not None:
            self.clocks[id(read)] = (read, kind)
        return read

    def local(self, clock: SqlExpr) -> SqlExpr:
        kinds = self._kinds(clock)
        if kinds and kinds <= {"date", "period"}:
            return clock
        if kinds in ({"instant"}, {"naive"}):
            return _wall_time(clock, next(iter(kinds)), self.zone, self.dialect)
        return super().local(clock)

    def bucket(self, grain: str, value: SqlExpr) -> SqlExpr:
        # the period holding a wall time of the zone is a wall time of the zone: not moved again
        return self.clock_of(super().bucket(grain, value), "period")

    def _kinds(self, expr: Any) -> set[str]:
        """The kinds of time the value is made of: each read of a real column or inner period it
        holds, not looked into further."""
        known = self.clocks.get(id(expr))
        if known is not None and known[0] is expr:
            return {known[1]}
        found: set[str] = set()
        if isinstance(expr, list | tuple):
            for item in expr:
                found |= self._kinds(item)
        elif is_dataclass(expr) and not isinstance(expr, type):
            for part in fields(expr):
                found |= self._kinds(getattr(expr, part.name))
        return found


class _NotLowered(Exception):
    """A derived value this dialect cannot write (a call it does not have)."""


# ---------------------------------------------------------------- the run


@dataclass
class _Run:
    adapter: WarehouseAdapter
    loaded: LoadedPackage
    dialect: SqlDialect
    lines: _Lines
    full: bool
    counts_only: bool
    timeout_s: float
    max_rows: int
    kept: frozenset[str] | None
    history: CheckHistory | None = None
    _tables: dict[str, _Table] = field(default_factory=dict)

    # ------------------------------------------------------------ helpers

    def wanted(self, model: str) -> bool:
        return self.kept is None or model in self.kept

    def model(self, name: str) -> ModelDef:
        return self.loaded.models[name]

    @cached_property
    def owners_by_file(self) -> dict[str, str | None]:
        return {model.file: model.technical_owner for model in self.loaded.models.values()}

    @cached_property
    def started(self) -> dt.datetime:
        """The call's start, to the second: the moment a dated hop is read at."""
        return dt.datetime.now(dt.UTC).replace(microsecond=0)

    @property
    def zone(self) -> str:
        """The package's `timezone`, the zone every statement's session takes days in."""
        return self.loaded.timezone

    def table(self, model: str) -> _Table:
        """The model's table from the catalog: one `list_tables` read per table
        (`columns_exist`), in the catalog a dotted `schema:` names. The name is matched
        exactly first, then ignoring letter case, except
        where a call reads them exactly (ClickHouse, PostgreSQL); the read is of that one table,
        so no cut of a large schema's listing can hide it."""
        if model not in self._tables:
            self._tables[model] = self._listed(self.model(model).table)
        return self._tables[model]

    def _listed(self, written: str) -> _Table:
        """The catalog's entry of a table named as the package writes it."""
        warehouse = self.loaded.warehouse
        catalog, schema, name = _place(written, self.loaded.schema)
        exact = warehouse in _EXACT_NAMES
        listing = _profiler.list_tables(
            self.adapter,
            warehouse,
            schema,
            table=name,
            timeout_s=self.timeout_s,
            catalog=catalog,
            ignore_case=not exact,
        )
        fallback = _profiler.relation(warehouse, catalog, schema, name)
        found: _Table
        folds_upper = self.dialect.folds_unquoted_to_upper
        if listing.tables is None:
            found = _Table(fallback, listing, None, {}, exact, folds_upper=folds_upper)
        else:
            low = name.lower()
            entry = next((t for t in listing.tables if t.name == name), None)
            if entry is None and not exact:
                # ignoring letter case, only one table may answer to the name: two whose names
                # differ only in case are never read as one
                alike = [t for t in listing.tables if t.name.lower() == low]
                entry = alike[0] if len(alike) == 1 else None
                twins = tuple(sorted(t.name for t in alike)) if len(alike) > 1 else ()
            if entry is None:
                found = _Table(
                    fallback,
                    listing,
                    False,
                    {},
                    exact,
                    twins if not exact else (),
                    folds_upper=folds_upper,
                )
            else:
                columns = {c.name: c.type for c in entry.columns}
                found = _Table(
                    listing.relations.get(entry.name, fallback),
                    listing,
                    True,
                    columns,
                    exact,
                    folds_upper=folds_upper,
                )
        return found

    def source(self, model: str) -> SqlTableRef:
        """Use the same projection as a call, with the catalog's spelling."""
        table = self.table(model)
        columns = tuple(table.spelling(c) or c for c in self.model(model).distinct)
        return _profiler.table_read(table.relation, columns)

    def unread(self, *models: str) -> Listing | None:
        """The catalog read of the first of the models' tables that stopped or failed: a check
        on that table ends as that read did, never on a guessed name."""
        for model in models:
            table = self.table(model)
            if table.found is None and table.listing is not None and table.listing.status != "ok":
                return table.listing
        return None

    def real_column_refs(self, model: str, name: str) -> list[tuple[str, bool]]:
        """The real (column, quoted) references a column name reads."""
        derived = self.model(model).derived.get(name)
        if derived is None:
            return [(name, False)]
        return sorted(_column_refs(derived.value))

    def real_columns(self, model: str, name: str) -> list[str]:
        """The real columns a column name reads: itself, or a derived value's columns."""
        return sorted({column for column, _ in self.real_column_refs(model, name)})

    def expr(self, model: str, name: str) -> SqlExpr:
        """A column of the model's table, or a derived column's value."""
        table = self.table(model)
        defn = self.model(model)

        derived = defn.derived.get(name)
        if derived is None:
            return _profiler.own_column(table.spelling(name) or name)

        def column(written: str, *, quoted: bool = False) -> SqlExpr:
            if (
                not quoted
                and self.dialect.folds_unquoted_to_upper
                and written.upper() in table.columns
            ):
                spelled = written.upper()
            else:
                spelled = table.spelling(written, quoted=quoted) or written
            read = _profiler.own_column(spelled)
            return self.ctx.clock_of(read, self.kind(model, written))

        return _lower(self.ctx, derived.value, Column(column))

    @cached_property
    def ctx(self) -> _CheckCtx:
        """The statement builder's context for this package, with no call: what its lowering of
        a row value reads (the dialect, the package's `timezone` and `week_start`)."""
        nothing = ParsedCall((), (), (), (), (), None, (), 1, 0, True)
        return _CheckCtx(self.loaded, RoutedCall(nothing, (), ()), self.started, None)

    def kind(self, model: str, name: str) -> str | None:
        """What a real column holds as time: `instant`, `naive`, `date`, or None (no time, or
        a derived name)."""
        if name in self.model(model).derived:
            return None
        return _clock_kind(self.table(model).type_of(name), self.loaded.warehouse)

    def clock(self, model: str, name: str) -> SqlExpr:
        """A clock read as the wall time of the package's `timezone`, in which days are taken,
        as a call's clock is before its grain: a time with a zone is shown
        in that zone, a time with no zone is taken to be stored in UTC,
        and a date is a day already. The statement does not lean on the session's zone, which
        not every warehouse's adapter sets."""
        expr = self.expr(model, name)
        return _wall_time(expr, self.kind(model, name), self.zone, self.dialect)

    def as_of(self, model: str, valid: tuple[str, str]) -> tuple[SqlExpr, SqlExpr, SqlExpr]:
        """A dated table's validity columns and the moment they are read at, now, each
        written so the comparison holds whatever the session's zone: columns
        of dates against today in the package's zone; else every column as UTC time against now
        in UTC (a date then starts at its midnight in the package's zone)."""
        kinds = [self.kind(model, column) for column in valid]
        exprs = [self.expr(model, column) for column in valid]
        if all(kind == "date" for kind in kinds):
            today = self.started.astimezone(ZoneInfo(self.zone)).date().isoformat()
            return exprs[0], exprs[1], SqlLiteral(today, temporal=True)
        moment = SqlLiteral(self.started.strftime("%Y-%m-%d %H:%M:%S"), temporal=True)
        # the builder's dialect: on ClickHouse its time type holds a blank, so an open end of a
        # date column is cast, not refused
        start, end = (
            _utc_time(expr, kind, self.zone, self.ctx.dialect)
            for expr, kind in zip(exprs, kinds, strict=True)
        )
        return start, end, moment

    def missing(self, model: str, names: Sequence[str]) -> bool:
        """Whether the table, or a real column the names read, is known to be missing."""
        table = self.table(model)
        if table.found is False:
            return True
        if table.found is None:
            return False
        return any(
            table.spelling(column, quoted=quoted) is None
            for name in (*names, *self.model(model).distinct)
            for column, quoted in self.real_column_refs(model, name)
        )

    def key_subject(self, model: str, key: KeyLine) -> CheckSubject:
        file = self.model(model).file
        return CheckSubject(
            file=file, line=key.line, text=self.lines.text(file, key.line) or _key_text(key)
        )

    def item(
        self,
        check: str,
        subject: CheckSubject,
        *,
        status: str,
        message: str,
        fix: str | None,
        reason: str | None = None,
        counts: Mapping[str, Any] | None = None,
        examples: Sequence[Mapping[str, Any]] = (),
        runs: Sequence[StatementRun] = (),
        scope: ReadScope | None = None,
        tables_read: Mapping[str, list[str]] | None = None,
        error: WarehouseError | None = None,
    ) -> CheckItem:
        sql = [text for run in runs for text in run.sql]
        read = scope or ReadScope(rows=None, whole=None, sampled_rows=None)
        return CheckItem(
            check=check,  # type: ignore[arg-type]
            subject=subject,
            status=status,  # type: ignore[arg-type]
            reason=reason,  # type: ignore[arg-type]
            read=CheckRead(
                rows=read.rows,
                whole=read.whole,
                sampled_rows=read.sampled_rows,
                statements=len(sql),
                seconds=round(sum(run.seconds for run in runs), 3),
            ),
            counts=dict(counts or {}),
            examples=[] if self.counts_only else [_example(e) for e in examples[:3]],
            message=message,
            fix=None if status == "ok" else fix,
            sql=sql,
            tables_read=dict(tables_read or {}),
            warehouse_error=self.withheld(error),
            technical_owner=self.owners_by_file.get(subject.file),
        )

    def withheld(self, error: WarehouseError | None) -> WarehouseError | None:
        """The warehouse's own error; under `counts_only` its message is withheld, since a
        warehouse quotes the value it could not read and the report holds no values then. DuckDB
        out of memory quotes sizes only, and the reply needs them."""
        if error is None or not self.counts_only or error.kind == "memory_limit_exceeded":
            return error
        return error.model_copy(
            update={
                "message": "The warehouse's message is withheld under counts_only, since it can "
                "quote a value of the data; run the check without counts_only to read it."
            }
        )

    def not_measured(
        self,
        check: str,
        subject: CheckSubject,
        reason: str,
        names: Sequence[str],
        why: str,
        *,
        files: Sequence[str] = (),
        counts: Mapping[str, Any] | None = None,
    ) -> CheckItem:
        """An item not measured, for `reason`; `files` are the model files whose columns_exist
        items say what is missing (the subject's own file when none is given)."""
        named = " and ".join(dict.fromkeys(files or [subject.file]))
        fixes = {
            "missing_column": f"make the columns_exist item of {named} pass first: correct the "
            "table or column the package names",
            "sampled": "pass full: true to read every row of the table",
            "no_member_table": "write a model whose key line holds the entity as primary, "
            "so its keys can be looked up",
            "derived_column": "nothing to change: the derived value's keys are tested by "
            "key_orphans and link_orphans",
            "clock_not_a_date": "point the snapshot's every: at a column of dates or timestamps, "
            "or leave snapshot_gaps out with only",
        }
        return self.item(
            check,
            subject,
            status="not_measured",
            reason=reason,
            counts=dict.fromkeys(names) | dict(counts or {}),
            message=why,
            fix=fixes[reason],
        )

    def ended(
        self,
        check: str,
        subject: CheckSubject,
        run: StatementRun,
        names: Sequence[str],
        counts: Mapping[str, Any],
        scope: ReadScope | None,
        tables_read: Mapping[str, list[str]],
    ) -> CheckItem | None:
        """The item of a statement that stopped or failed; None when it ended ok."""
        if run.status == "ok":
            return None
        reached = {name: counts.get(name) for name in names}
        if run.status == "stopped":
            return self.item(
                check,
                subject,
                status="stopped",
                counts=reached,
                runs=[run],
                scope=scope,
                tables_read=tables_read,
                message=f"Stopped at the time limit of {self.timeout_s:g} seconds: the counts "
                "reached are shown, the rest are null.",
                fix=f"pass a larger timeout_s, or run this check alone with only: [{check}]",
            )
        message = (
            "The warehouse refused a statement of this check; nothing is claimed. Its "
            "own error is in warehouse_error."
        )
        fix = "read warehouse_error, correct what it names, and run check again"
        if run.warehouse_error and run.warehouse_error.kind == "memory_limit_exceeded":
            what, helps = out_of_memory(run.warehouse_error)
            message = f"DuckDB ran out of {what} in this check; nothing is claimed."
            fix = f"{helps}, then run check again"
        return self.item(
            check,
            subject,
            status="failed",
            counts=reached,
            runs=[run],
            scope=scope,
            tables_read=tables_read,
            error=run.warehouse_error,
            message=message,
            fix=fix,
        )

    # ------------------------------------------------------------ columns_exist

    def columns_exist(self) -> Iterator[CheckItem]:
        for name, defn in self.loaded.models.items():
            if self.wanted(name):
                yield self._columns_exist(name, defn)

    def _columns_exist(self, name: str, defn: ModelDef) -> CheckItem:
        file = defn.file
        table_line = self.lines.line(file, "table") or 1
        table = self.table(name)
        names = ("table_found", "missing_columns", "derived_shadows", "never_read")
        runs = [table.listing] if table.listing is not None else []
        listing = table.listing
        if table.found is None and listing is not None:
            subject = CheckSubject(
                file=file, line=table_line, text=self.lines.text(file, table_line)
            )
            ended = self.ended("columns_exist", subject, listing, names, {}, None, {})
            if ended is not None:
                return ended
        if table.found is False:
            text = self.lines.text(file, table_line) or f"table: {defn.table}"
            message = (
                f"The table that {file} line {table_line} names does not exist in the "
                "warehouse, so no column of it can be read."
            )
            fix = (
                f"correct table: in {file} to a table of the package's schema, or create the table"
            )
            if table.twins:
                shown = ", ".join(table.twins)
                message = (
                    f"{len(table.twins)} tables answer to the name that {file} line {table_line} "
                    f"names, ignoring letter case ({shown}), and neither is read for the other."
                )
                fix = f"write table: in {file} as the warehouse writes the one meant ({shown})"
            return self.item(
                "columns_exist",
                CheckSubject(file=file, line=table_line, text=text),
                status="fail",
                counts={
                    "table_found": False,
                    "missing_columns": [],
                    "derived_shadows": [],
                    "never_read": [],
                },
                runs=runs,
                message=message,
                fix=fix,
            )
        named = self._named_columns(name, defn)
        missing: list[dict[str, Any]] = []
        case_mismatches: list[tuple[str, str]] = []
        for column, line, quoted in named:
            if table.spelling(column, quoted=quoted) is None:
                missing.append({"column": column, "line": line})
                if quoted and table.folds_upper:
                    other = table.spelling(column, quoted=False)
                    if other is not None and other != column:
                        case_mismatches.append((column, other))
        shadows: list[dict[str, Any]] = [
            {"name": derived.name, "line": derived.line}
            for derived in defn.derived.values()
            if table.spelling(derived.name) is not None
        ]
        never: list[dict[str, Any]] = [
            {"column": column, "line": line, "derived": derived}
            for column, line, derived in self._never_read(name, defn)
            if table.spelling(column) is not None
        ]
        counts = {
            "table_found": True,
            "missing_columns": missing,
            "derived_shadows": shadows,
            "never_read": [{"column": n["column"], "line": n["line"]} for n in never],
        }

        def at(line: int) -> CheckSubject:
            return CheckSubject(file=file, line=line, text=self.lines.text(file, line))

        # Every finding of the file in one item: a missing column, then a derived name that
        # shadows a real column (both fail), then a column no statement reads (a warning). The
        # subject is the line of the worst one.
        problems: list[str] = []
        fixes: list[str] = []
        lines: list[int] = []
        if missing:
            listed = ", ".join(f"{m['column']} (line {m['line']})" for m in missing)
            lines.append(min(m["line"] for m in missing))
            problems.append(
                f"{_count(len(missing), 'column')} that {file} names "
                f"{'does' if len(missing) == 1 else 'do'} not exist in its table: {listed}."
            )
            fixes.append(
                f"correct each name in {file} to a column of the table, or add the column: {listed}"
            )
            for written_col, catalog_col in case_mismatches:
                fixes.append(
                    f'on Snowflake double quotes keep exact letter case; write "{catalog_col}" '
                    f'instead of "{written_col}" to read {catalog_col}'
                )
        declarations = [(d.line, d.value) for d in defn.derived.values()]
        declarations.extend(
            (m.line, m.tree) for m in (self.loaded.measures[n] for n in defn.measures)
        )
        incompatible = False
        for line, expression in declarations:
            for left, right in column_pairs(expression):
                lhs, rhs = left.steps[0].name, right.steps[0].name
                problem = mismatch(
                    column_family(defn, lhs, table.type_of), column_family(defn, rhs, table.type_of)
                )
                if problem:
                    incompatible = True
                    lines.append(line)
                    problems.append(f"Line {line} compares {lhs} with {rhs}. {problem}")
                elif any(m["column"] == rhs for m in missing):
                    fixes.append(f"if {rhs} is text, write it as a single-quoted literal")
        if incompatible:
            fixes.append("compare compatible columns or cast a derived value to their common type")
        if shadows:
            first_shadow = min(shadows, key=lambda s: s["line"])
            derived = defn.derived[first_shadow["name"]]
            line_text = self.lines.text(file, derived.line) or derived.name
            other = _other_name(derived.name, defn, table)
            renamed = line_text.replace(derived.name, other, 1)
            lines.append(first_shadow["line"])
            problems.append(_shadow_problem(shadows, defn) + " (derived_shadows_column)")
            fixes.append(
                f"give the derived column another name, such as {other}: write "
                f"`{renamed}` in place of `{line_text}` in {file}, and use {other} wherever the "
                "derived value is meant"
            )
        if never:
            first_never = min(never, key=lambda n: n["line"])
            listed = ", ".join(
                f"{n['column']} (named only in the derived column {n['derived']}, line {n['line']})"
                if n["derived"] is not None
                else f"{n['column']} (line {n['line']})"
                for n in never
            )
            lines.append(first_never["line"])
            problems.append(
                f"No statement of the package reads {listed}: no key, dimension, clock or "
                "measure reads it (column_never_read)."
            )
            if first_never["derived"] is not None:
                fixes.append(
                    f"use {first_never['derived']} as a key, a dimension or in a measure so "
                    f"{first_never['column']} is read, or remove the derived column "
                    f"{first_never['derived']} from {file}"
                )
            else:
                fixes.append(
                    f"use {first_never['column']} as a key, a dimension or in a measure, or "
                    f"remove it from {file}"
                )
        if problems:
            return self.item(
                "columns_exist",
                at(lines[0]),
                status="fail" if missing or shadows or incompatible else "warn",
                counts=counts,
                runs=runs,
                message=" ".join(problems),
                fix="; and ".join(fixes),
            )
        return self.item(
            "columns_exist",
            at(table_line),
            status="ok",
            counts=counts,
            runs=runs,
            message=f"The table and every column {file} names exist "
            f"({_count(len({c for c, _, _ in named}), 'column')}).",
            fix=None,
        )

    def _named_columns(self, model: str, defn: ModelDef) -> list[tuple[str, int, bool]]:
        """Each real column the model's file names, with the line that names it and whether it was
        written in double quotes: key columns, the columns a derived value reads, its own clocks,
        dimensions, `valid:`, and the columns its measure lines read (`columns_exist`)."""
        file = defn.file
        found: dict[tuple[str, bool], int] = {}

        def add(column: str, line: int | None, *, quoted: bool = False) -> None:
            if column not in defn.derived:
                found.setdefault((column, quoted), line or 1)

        for key in defn.keys:
            for column in key.columns:
                add(column, key.line)
        for column in defn.unique:
            add(column, defn.unique_line)
        for index, column in enumerate(defn.distinct):
            add(column, self.lines.line(file, "distinct", index))
        for derived in defn.derived.values():
            for column, quoted in sorted(_column_refs(derived.value)):
                add(column, derived.line, quoted=quoted)
        for index, clock in enumerate(defn.clocks):
            if clock.borrowed is None:
                add(clock.name, self.lines.line(file, "clocks", index))
        for index, dimension in enumerate(defn.dimensions):
            add(dimension, self.lines.line(file, "dimensions", index))
        if defn.valid is not None:
            for index, column in enumerate(defn.valid):
                add(column, self.lines.line(file, "valid", index))
        for measure in defn.measures:
            found_measure = self.loaded.measures.get(measure)
            if found_measure is not None:
                for written, quoted in sorted(_measure_column_refs(found_measure.tree)):
                    add(written, found_measure.line, quoted=quoted)
        return sorted(
            ((column, line, quoted) for (column, quoted), line in found.items()),
            key=lambda item: (item[1], item[0], item[2]),
        )

    @cached_property
    def walk_reads(self) -> dict[str, frozenset[str]] | None:
        """Every column the contract's walk reads, by table as the SQL names it: the
        union of `physical_lineage` over one statement per definition and per way, the walk
        `export_contract` makes. None if the walk could not be made, so no column is called
        unread on a guess."""
        from semantic_rails.contracts._walk import walk_package
        from semantic_rails.lineage import physical_lineage

        try:
            reads: dict[str, set[str]] = {}
            for walked in walk_package(self.loaded):
                for table, columns in physical_lineage(walked.tree).items():
                    reads.setdefault(table, set()).update(columns)
        except Exception:
            return None
        return {table: frozenset(columns) for table, columns in reads.items()}

    def _never_read(self, model: str, defn: ModelDef) -> Iterator[tuple[str, int, str | None]]:
        """Each real column the model's file names that no statement of the walk reads, with
        the line that names it and, for a column named inside a derived value, that derived
        entry's name (`column_never_read`). The reads are the walk's lineage, not worked out
        again here."""
        from semantic_rails.contracts._walk import table_of

        reads = self.walk_reads
        if reads is None:
            return
        read = reads.get(table_of(self.loaded, model), frozenset())
        in_derived: set[str] = set()
        for derived in defn.derived.values():
            for column in sorted(_column_names(derived.value)):
                if column in defn.derived:
                    continue
                in_derived.add(column)
                if column not in read:
                    yield column, derived.line, derived.name
        for column, line, _quoted in self._named_columns(model, defn):
            if column not in in_derived and column not in read:
                yield column, line, None

    # ------------------------------------------------------------ key_types

    def key_types(self) -> Iterator[CheckItem]:
        names = ("type", "primary_type")
        for entity, entity_def in self.loaded.graph.entities.items():
            primary = entity_def.primary_model
            primary_key = self._primary_key(entity)
            for name, defn in self.loaded.models.items():
                for key in defn.keys:
                    if key.entity != entity or (name == primary and key is primary_key):
                        continue
                    if not self.wanted(name):
                        continue
                    subject = self.key_subject(name, key)
                    if primary is None or primary_key is None:
                        yield self.not_measured(
                            "key_types",
                            subject,
                            "no_member_table",
                            names,
                            f"Not measured: no model holds {entity} as primary, so there is no "
                            "primary key column to compare types with.",
                        )
                        continue
                    yield self._key_types(name, key, primary, primary_key, subject)

    def _key_types(
        self,
        model: str,
        key: KeyLine,
        primary: str,
        primary_key: KeyLine,
        subject: CheckSubject,
    ) -> CheckItem:
        names = ("type", "primary_type")
        pairs = key_pairs(key.columns, primary_key.columns)
        derived = [
            column
            for column, other in pairs
            if column in self.model(model).derived or other in self.model(primary).derived
        ]
        if derived or not pairs:
            return self.not_measured(
                "key_types",
                subject,
                "derived_column",
                names,
                "Not measured: a derived column has no type in the warehouse's catalog.",
            )
        runs = [
            run
            for run in (self.table(model).listing, self.table(primary).listing)
            if run is not None
        ]
        runs = list({id(run): run for run in runs}.values())
        for table in (self.table(model), self.table(primary)):
            if table.found is None and table.listing is not None:
                ended = self.ended("key_types", subject, table.listing, names, {}, None, {})
                if ended is not None:
                    return ended
        lacking = [
            m
            for m, columns in ((model, key.columns), (primary, primary_key.columns))
            if self.missing(m, columns)
        ]
        if lacking:
            return self._missing("key_types", subject, names, lacking)
        types = [self.table(model).type_of(column) or "" for column, _ in pairs]
        primary_types = [self.table(primary).type_of(other) or "" for _, other in pairs]
        same = [a.lower() == b.lower() for a, b in zip(types, primary_types, strict=True)]
        counts = {
            "type": types[0] if len(types) == 1 else types,
            "primary_type": primary_types[0] if len(primary_types) == 1 else primary_types,
        }
        primary_file = self.model(primary).file
        written = ", ".join(key.columns)
        if all(same):
            return self.item(
                "key_types",
                subject,
                status="ok",
                counts=counts,
                runs=runs,
                message=f"{written} has the type of {key.entity}'s primary key in "
                f"{primary_file}: {', '.join(types)}.",
                fix=None,
            )
        differ = ", ".join(
            f"{column} is {a} here and {other} is {b} in {primary_file}"
            for (column, other), a, b, ok in zip(pairs, types, primary_types, same, strict=True)
            if not ok
        )
        return self.item(
            "key_types",
            subject,
            status="warn",
            counts=counts,
            runs=runs,
            message=f"The key's type differs from {key.entity}'s primary key in "
            f"{primary_file}: {differ}. A join compares the two as the warehouse converts them.",
            fix=f"store {written} with the primary key's type, or point table: at a view that "
            "casts it",
        )

    def _primary_key(self, entity: str) -> KeyLine | None:
        primary = self.loaded.graph.entities[entity].primary_model
        if primary is None:
            return None
        return next(
            (
                k
                for k in self.model(primary).keys
                if k.kind == "primary" and k.entity == entity and k.role is None
            ),
            None,
        )

    # ------------------------------------------------------------ key_unique

    def _verify(
        self,
        check: str,
        subject: CheckSubject,
        names: Sequence[str],
        bindings: Sequence[tuple[str, Sequence[str]]],
        claim: Sequence[object],
        measure: Callable[[], CheckItem],
    ) -> CheckItem:
        """Describe the physical bindings a check relies on. Always remeasure dated lookups."""
        if self.history is None:
            return measure()
        dependencies = []
        for name, columns in bindings:
            model = self.model(name)
            table = self.table(name)
            derived = {c: model.derived[c].value for c in columns if c in model.derived}
            if (
                table.found is not True
                or model.valid
                or any(
                    isinstance(n, CallNode) and n.name == "now"
                    for v in derived.values()
                    for n in _walk(v)
                )
            ):
                self.history.forget(check, *claim)
                return measure()
            types = {
                col: (table.spelling(col), table.type_of(col))
                for column in (*columns, *model.distinct)
                for col in self.real_columns(name, column)
            }
            expressions = (self.loaded.week_start, repr(derived)) if derived else None
            dependencies.append((name, table.relation, columns, types, expressions, model.distinct))
        return self.history.verify(
            (check, *claim),
            dependencies,
            measure=measure,
            reuse=lambda: self.item(
                check,
                subject,
                status="ok",
                counts=dict.fromkeys(names),
                fix=None,
                message=(
                    "Reused a successful whole-table check. No rows read this time. "
                    "Use --recheck (recheck=True in Python) to verify current rows."
                ),
            ).model_copy(update={"reused": True}),
        )

    def key_unique(self) -> Iterator[CheckItem]:
        for name, defn in self.loaded.models.items():
            if not self.wanted(name):
                continue
            if defn.unique and not any(
                k.kind == "primary" and k.columns == defn.unique for k in defn.keys
            ):
                line = defn.unique_line
                subject = CheckSubject(
                    file=defn.file,
                    line=line,
                    text=self.lines.text(defn.file, line) or f"unique: [{', '.join(defn.unique)}]",
                )
                yield self._unique(name, None, subject)
            if defn.valid is not None:
                continue
            for key in defn.keys:
                if key.kind not in ("primary", "unique"):
                    continue
                subject = self.key_subject(name, key)
                yield self._unique(name, key, subject)

    def _unique(self, name: str, key: KeyLine | None, subject: CheckSubject) -> CheckItem:
        names = _profiler.UNIQUE_COUNTS
        columns = key.columns if key else self.model(name).unique
        claim = (name, key.entity, key.role, key.kind, columns) if key else (name, "row", columns)
        return self._verify(
            "key_unique",
            subject,
            names,
            [(name, columns)],
            claim,
            lambda: self._measure_unique(name, key, subject, names, columns),
        )

    def _measure_unique(
        self,
        name: str,
        key: KeyLine | None,
        subject: CheckSubject,
        names: Sequence[str],
        columns: Sequence[str],
    ) -> CheckItem:
        unread = self.unread(name)
        if unread is not None:
            return self._catalog_ended("key_unique", subject, unread, names)
        if self.missing(name, columns):
            return self._missing("key_unique", subject, names, [name])
        try:
            exprs = [self.expr(name, column) for column in columns]
        except _NotLowered as fault:
            return self._not_lowered("key_unique", subject, names, fault)
        found = _profiler.check_unique(
            self.adapter,
            self.loaded.warehouse,
            table=self.source(name),
            key=exprs,
            counts_only=self.counts_only,
            full=self.full,
            timeout_s=self.timeout_s,
            max_rows=self.max_rows,
            time_zone=self.zone,
        )
        return self._key_unique(subject, key, found, names)

    def _key_unique(
        self, subject: CheckSubject, key: KeyLine | None, found: TableCounts, names: Sequence[str]
    ) -> CheckItem:
        if found.sampled:
            return self._sampled("key_unique", subject, names, found)
        ended = self.ended(
            "key_unique", subject, found, names, found.counts, found.read, found.tables_read
        )
        if ended is not None:
            return ended
        c = found.counts
        common: dict[str, Any] = {
            "counts": c,
            "examples": found.examples,
            "runs": [found],
            "scope": found.read,
            "tables_read": found.tables_read,
        }
        if key is None:
            repeated, blank = c["repeated_keys"], c["blank_keys"]
            return self.item(
                "key_unique",
                subject,
                status="fail" if repeated else "warn" if blank else "ok",
                message=f"Checked {c['rows']:,} rows. Repeated row keys: {repeated:,}. "
                f"Rows with an incomplete key: {blank:,}.",
                fix="choose columns that identify one row together and check for missing values",
                **common,
            )
        entity = key.entity
        if c["repeated_keys"]:
            return self.item(
                "key_unique",
                subject,
                status="fail",
                message=f"{_count(c['repeated_keys'], 'key')} of {entity} "
                f"{'appears' if c['repeated_keys'] == 1 else 'appear'} on more than one row ({_count(c['extra_rows'], 'extra row')}), so this {key.kind} key is "
                "false on today's rows and a join through it repeats rows.",
                fix=f"remove the repeated rows, or point table: at a view with one row per "
                f"{entity}; if many rows per {entity} is right, write foreign",
                **common,
            )
        if c["blank_keys"] and key.kind == "primary":
            return self.item(
                "key_unique",
                subject,
                status="warn",
                message=f"Each {entity} key is on one row, but {_count(c['blank_keys'], 'row')} "
                f"of {c['rows']:,} {'has' if c['blank_keys'] == 1 else 'have'} no key: they are "
                "members that can never be reached.",
                fix=f"give those rows a key of {entity}, or point table: at a view without them",
                **common,
            )
        blanks = f"; {_count(c['blank_keys'], 'row')} with no key" if c["blank_keys"] else ""
        return self.item(
            "key_unique",
            subject,
            status="ok",
            message=f"Each of {_count(c['distinct_keys'], 'key')} of {entity} is on one row "
            f"({c['rows']:,} rows{blanks}).",
            fix=None,
            **common,
        )

    def _missing(
        self,
        check: str,
        subject: CheckSubject,
        names: Sequence[str],
        models: Sequence[str],
        counts: Mapping[str, Any] | None = None,
    ) -> CheckItem:
        """Not measured, `missing_column`: `models` are those whose table or column is missing,
        and the fix names their files, whose columns_exist items say what is missing."""
        files = list(dict.fromkeys(self.model(model).file for model in models))
        named = " and ".join(files)
        return self.not_measured(
            check,
            subject,
            "missing_column",
            names,
            "Not measured: the table or a column this check needs does not exist (see the "
            f"columns_exist item of {named}).",
            files=files,
            counts=counts,
        )

    def _not_lowered(
        self, check: str, subject: CheckSubject, names: Sequence[str], fault: _NotLowered
    ) -> CheckItem:
        return self.item(
            check,
            subject,
            status="not_measured",
            reason="derived_column",
            counts=dict.fromkeys(names),
            message=f"Not measured: the derived value cannot be written for this warehouse "
            f"({fault}).",
            fix="write the derived value with calls this warehouse has",
        )

    def _catalog_ended(
        self,
        check: str,
        subject: CheckSubject,
        listing: Listing,
        names: Sequence[str],
        counts: Mapping[str, Any] | None = None,
    ) -> CheckItem:
        """The item of a check whose table's catalog read stopped or failed: it ends the same
        way, and no statement is sent to a table whose name was not read."""
        ended = self.ended(check, subject, listing, names, dict(counts or {}), None, {})
        assert ended is not None  # the listing did not end ok
        return ended

    def _sampled(
        self,
        check: str,
        subject: CheckSubject,
        names: Sequence[str],
        found: StatementRun,
        counts: Mapping[str, Any] | None = None,
    ) -> CheckItem:
        item = self.not_measured(
            check,
            subject,
            "sampled",
            names,
            f"Not measured: the table holds more than max_rows ({self.max_rows:,}) rows, and "
            "this check is never claimed from a sample.",
            counts=counts,
        )
        return item.model_copy(
            update={
                "sql": list(found.sql),
                "read": CheckRead(
                    rows=None,
                    whole=False,
                    sampled_rows=None,
                    statements=len(found.sql),
                    seconds=found.seconds,
                ),
            }
        )

    # ------------------------------------------------------------ link_orphans, key_orphans

    def _member(self, entity: str) -> str | None:
        binding = self.loaded.graph.entities[entity]
        if binding.primary_model is not None:
            return binding.primary_model
        return binding.unique_models[0] if len(binding.unique_models) == 1 else None

    def _links(self) -> Iterator[tuple[Any, str, KeyLine]]:
        """Each link's key lines tested by `link_orphans`: `a -> b: t` tests t's key of b; a
        `<->` bridge tests each of its two keys."""
        for link in self.loaded.graph.links:
            holder = self.loaded.models.get(link.model)
            if holder is None:
                continue
            targets = [link.target] if link.arrow == "->" else [link.source, link.target]
            for target in targets:
                key = next((k for k in holder.keys if k.entity == target and k.role is None), None)
                if key is not None:
                    yield link, target, key

    def link_orphans(self) -> Iterator[CheckItem]:
        for link, target, key in self._links():
            if not self.wanted(link.model):
                continue
            text = self.lines.text("graph.yml", link.line) or (
                f"{link.source} {link.arrow} {link.target}: {link.model}"
            )
            subject = CheckSubject(file="graph.yml", line=link.line, text=text)
            peer = None
            if link.arrow == "<->" and target == link.source:
                keys = self.model(link.model).keys
                peer = next((k for k in keys if k.entity == link.target and k.role is None), None)
            item = self._orphans("link_orphans", link.model, key, subject, peer, link=link)
            holder = self.model(link.model)
            message = f"Inferred {holder.file}. {item.message}" if link.inferred else item.message
            yield item.model_copy(
                update={"technical_owner": holder.technical_owner, "message": message}
            )

    def key_orphans(self) -> Iterator[CheckItem]:
        linked = {(link.model, id(key)) for link, _, key in self._links()}
        for name, defn in self.loaded.models.items():
            if not self.wanted(name):
                continue
            for key in defn.keys:
                primary = self._member(key.entity)
                if key.kind == "primary" or primary in (None, name):
                    continue
                if (name, id(key)) in linked:
                    continue
                subject = self.key_subject(name, key)
                yield self._orphans("key_orphans", name, key, subject)

    def _lookup(
        self, model: str, key: KeyLine, check: str, subject: CheckSubject, names: Sequence[str]
    ) -> _profiler.MemberLookup | CheckItem:
        entity = key.entity
        member = self._member(entity)
        if member is None:
            return self.not_measured(
                check,
                subject,
                "no_member_table",
                names,
                f"No unambiguous member table holds {entity}.",
            )
        unread = self.unread(model, member)
        if unread is not None:
            return self._catalog_ended(check, subject, unread, names)
        target = self.ctx.entity_key(member, entity)
        assert target is not None
        pairs = key_pairs(key.columns, target)
        if not pairs:
            return self._missing(check, subject, names, [model, member])
        valid = self.model(member).valid
        columns = ((model, key.columns), (member, (*target, *(valid or ()))))
        lacking = [m for m, cols in columns if self.missing(m, cols)]
        if lacking:
            return self._missing(check, subject, names, lacking)
        try:
            return _profiler.MemberLookup(
                self.source(member),
                [self.expr(model, c) for c, _ in pairs],
                [self.expr(member, c) for _, c in pairs],
                self.as_of(member, valid) if valid else None,
            )
        except _NotLowered as fault:
            return self._not_lowered(check, subject, names, fault)

    def _orphans(
        self,
        check: str,
        model: str,
        key: KeyLine,
        subject: CheckSubject,
        peer_key: KeyLine | None = None,
        link: LinkDef | None = None,
    ) -> CheckItem:
        names = _profiler.LINK_COUNTS + (("bridge",) if peer_key is not None else ())
        bindings: list[tuple[str, Sequence[str]]] = []
        claim: tuple[object, ...] = (model, key.entity, key.role, key.kind)
        if link is not None:
            claim += (link.source, link.target, link.arrow, link.cardinality, link.optional)
            keys = {k.entity: k.columns for k in self.model(model).keys if k.role is None}
            bindings.extend((model, keys[e]) for e in (link.source, link.target))
        lookup = self._lookup(model, key, check, subject, names)
        if isinstance(lookup, CheckItem):
            if self.history is not None:
                self.history.forget(check, *claim)
            return lookup
        peer = None if peer_key is None else self._lookup(model, peer_key, check, subject, names)
        for binding in (key, peer_key):
            if binding is not None and (member := self._member(binding.entity)) is not None:
                if link is None:
                    bindings.append((model, binding.columns))
                bindings.append((member, self.ctx.entity_key(member, binding.entity) or ()))

        def measure() -> CheckItem:
            return self._measure_orphans(
                check,
                subject,
                model,
                key.entity,
                lookup,
                peer,
                names,
                optional=link is not None and link.optional,
            )

        return self._verify(check, subject, names, bindings, claim, measure)

    def _measure_orphans(
        self,
        check: str,
        subject: CheckSubject,
        model: str,
        entity: str,
        lookup: _profiler.MemberLookup,
        peer: _profiler.MemberLookup | CheckItem | None,
        names: Sequence[str],
        *,
        optional: bool,
    ) -> CheckItem:
        found = _profiler.check_link(
            self.adapter,
            self.loaded.warehouse,
            table=self.source(model),
            lookup=lookup,
            peer=peer if isinstance(peer, _profiler.MemberLookup) else None,
            counts_only=self.counts_only,
            full=self.full,
            timeout_s=self.timeout_s,
            max_rows=self.max_rows,
            time_zone=self.zone,
        )
        counts: dict[str, Any] = dict(found.counts)
        if peer is not None:
            counts["bridge"] = found.bridge
        ended = self.ended(check, subject, found, names, counts, found.read, found.tables_read)
        if ended is not None:
            return ended
        examples = [
            {"key": e.key, "rows": e.rows}
            | ({"member_key": e.member_key} if check == "key_orphans" else {})
            for e in found.examples
        ]
        member = self._member(entity)
        assert member is not None
        return self._orphan_item(check, subject, found, counts, examples, entity, member, optional)

    def _orphan_item(
        self,
        check: str,
        subject: CheckSubject,
        found: LinkCounts,
        counts: Mapping[str, Any],
        examples: Sequence[Mapping[str, Any]],
        entity: str,
        primary: str,
        optional: bool,
    ) -> CheckItem:
        about = "about " if not found.read.whole else ""
        sample = (
            f" (a sample of the table's first {found.read.sampled_rows or 0:,} rows)"
            if not found.read.whole
            else ""
        )
        rows, blank, orphans = counts["rows"] or 0, counts["blank"] or 0, counts["orphan_rows"]
        primary_file = self.model(primary).file
        common: dict[str, Any] = {
            "counts": counts,
            "examples": examples,
            "runs": [found],
            "scope": found.read,
            "tables_read": found.tables_read,
        }
        if counts["multiple_matches"]:
            return self.item(
                check,
                subject,
                status="fail",
                message=f"{_count(counts['multiple_matches'], 'row')} reached multiple {entity} records in {primary_file}.",
                fix="correct the duplicate member keys or overlapping versions",
                **common,
            )
        if optional and blank and not orphans:
            return self.item(
                check,
                subject,
                status="ok",
                message=f"Of {about}{_count(rows, 'row')}{sample}, {blank:,} have no {entity} key. "
                "This link permits missing keys. All populated keys matched.",
                fix=None,
                **common,
            )
        if orphans or blank:
            parts = []
            if orphans:
                parts.append(
                    f"{about}{_count(orphans, 'row')} {'has' if orphans == 1 else 'have'} "
                    f"a key of {entity} that no row of {primary_file} holds "
                    f"({_count(counts['orphan_keys'] or 0, 'key')})"
                )
            if blank and not optional:
                parts.append(
                    f"{about}{_count(blank, 'row')} {'has' if blank == 1 else 'have'} no "
                    f"{entity} key"
                )
            return self.item(
                check,
                subject,
                status="warn",
                message=f"Of {about}{_count(rows, 'row')}{sample}, "
                + " and ".join(parts)
                + ". Every "
                "reply keeps and counts such rows apart.",
                fix=f"find why those keys are missing from {primary_file}'s table: add the "
                f"members, or correct the keys; if the key is written differently from the "
                f"member's (such as a prefix before the id), write a derived: column that "
                f"reshapes it and key on that",
                **common,
            )
        return self.item(
            check,
            subject,
            status="ok",
            message=f"Each of {about}{_count(rows, 'row')}{sample} reaches a member of {entity} "
            f"that {primary_file} "
            f"holds: {_count(counts['targets_reached'] or 0, 'member')} reached, up to "
            f"{_count(counts['most_rows_per_target'], 'row')} each.",
            fix=None,
            **common,
        )

    # ------------------------------------------------------------ route_divergence

    def route_divergence(self) -> Iterator[CheckItem]:
        for name in self.loaded.models:
            if not self.wanted(name):
                continue
            for entity in self.loaded.graph.entities:
                ways = plain_ways(self.loaded, name, entity)
                if len(ways) > 1:
                    item = self._route_divergence(name, entity, ways)
                    yield item.model_copy(
                        update={"technical_owner": self.model(name).technical_owner}
                    )

    def _route_divergence(self, model: str, entity: str, ways: Sequence[EntityWay]) -> CheckItem:
        names = ("pairs", "picked")
        route = next(
            (r for r in self.loaded.graph.routes if r.model == model and r.entity == entity),
            None,
        )
        if route is not None:
            subject = CheckSubject(
                file="graph.yml",
                line=route.line,
                text=self.lines.text("graph.yml", route.line)
                or f"{model} -> {entity}: {_route_words(route.through, route.as_role)}",
                entity=entity,
            )
            picked: str | None = _route_words(route.through, route.as_role)
        else:
            subject = CheckSubject(file=self.model(model).file, line=None, text=None, entity=entity)
            picked = None
        written = [_way_words(way) for way in ways]
        chosen = next((i for i, words in enumerate(written) if words == picked), None)
        if chosen is not None:
            compared = [(chosen, i) for i in range(len(ways)) if i != chosen]
        else:
            compared = [(i, j) for i in range(len(ways)) for j in range(i + 1, len(ways))]
        tables = list(dict.fromkeys([model, *(hop.model for way in ways for hop in way.hops[1:])]))
        unread = self.unread(*tables)
        if unread is not None:
            return self._catalog_ended("route_divergence", subject, unread, names)
        lacking = [t for t in tables if self.missing(t, [])] + [
            hop.model for way in ways for hop in way.hops if self.missing(hop.model, hop.columns)
        ]
        if lacking:
            return self._missing("route_divergence", subject, names, lacking)
        try:
            routes = [self._route(model, way) for way in ways]
        except _NotLowered as fault:
            return self._not_lowered("route_divergence", subject, names, fault)
        started = time.monotonic()
        runs: list[RouteCounts] = []
        pairs: list[dict[str, Any]] = []
        examples: list[dict[str, Any]] = []
        for first, second in compared:
            left = self.timeout_s - (time.monotonic() - started)
            found = _profiler.compare_routes(
                self.adapter,
                self.loaded.warehouse,
                table=self.source(model),
                first=routes[first],
                second=routes[second],
                counts_only=self.counts_only,
                full=self.full,
                timeout_s=max(left, 0.0),
                max_rows=self.max_rows,
                time_zone=self.zone,
            )
            runs.append(found)
            pairs.append(
                {
                    "first": written[first],
                    "second": written[second],
                    **{
                        n: getattr(found, n)
                        for n in (
                            "rows",
                            "agree",
                            "disagree",
                            "only_first",
                            "only_second",
                            "neither",
                        )
                    },
                }
            )
            examples.extend(
                {"first": e.first, "second": e.second, "rows": e.rows} for e in found.examples
            )
            if found.status != "ok":
                break
        examples.sort(key=lambda e: -int(e["rows"]))
        counts = {"pairs": pairs, "picked": picked}
        tables_read = _merged([run.tables_read for run in runs])
        scope = _merged_scope([run.read for run in runs])
        last = runs[-1]
        if last.status != "ok":
            ended = self.ended("route_divergence", subject, last, names, counts, scope, tables_read)
            assert ended is not None
            return ended.model_copy(
                update={
                    "sql": [t for run in runs for t in run.sql],
                    "read": ended.read.model_copy(
                        update={
                            "statements": sum(len(run.sql) for run in runs),
                            "seconds": round(sum(run.seconds for run in runs), 3),
                        }
                    ),
                }
            )
        differ = sum(
            (p["disagree"] or 0) + (p["only_first"] or 0) + (p["only_second"] or 0) for p in pairs
        )
        rows = max((p["rows"] or 0) for p in pairs)
        about = "about " if not scope.whole else ""
        common: dict[str, Any] = {
            "counts": counts,
            "examples": examples[:3],
            "runs": runs,
            "scope": scope,
            "tables_read": tables_read,
        }
        model_file = self.model(model).file
        if differ == 0:
            agree = min((p["agree"] or 0) for p in pairs)
            neither = rows - agree
            unreached = (
                f"; on the other {about}{_count(neither, 'row')} no way arrives" if neither else ""
            )
            return self.item(
                "route_divergence",
                subject,
                status="ok",
                message=f"The {len(ways)} ways from {model_file} to {entity} land on the same "
                f"{entity} on each of {about}{_count(agree, 'row')} where they arrive"
                f"{unreached}: they are interchangeable on today's rows.",
                fix=None,
                **common,
            )
        detail = "; ".join(
            f"{p['first']} and {p['second']}: {p['agree'] or 0:,} agree, "
            f"{p['disagree'] or 0:,} disagree, {p['only_first'] or 0:,} reached by the first "
            f"only, {p['only_second'] or 0:,} by the second only, {p['neither'] or 0:,} by "
            "neither"
            for p in pairs
        )
        if picked is not None:
            return self.item(
                "route_divergence",
                subject,
                status="ok",
                message=f"Of {about}{rows:,} rows, the ways to {entity} differ ({detail}); the "
                f"package picks {picked} (graph.yml line {route.line if route else ''}), so "
                f"the other way would change the {entity} of those rows.",
                fix=None,
                **common,
            )
        lines = "; ".join(f"{model} -> {entity}: {words}" for words in written)
        return self.item(
            "route_divergence",
            subject,
            status="warn",
            message=f"Of {about}{rows:,} rows, the ways to {entity} differ ({detail}), and the "
            f"package picks none: questions that need {entity} will ask which way.",
            fix=f"pick one way with a line under routes: in graph.yml, one of: {lines}",
            **common,
        )

    def _route(self, model: str, way: EntityWay) -> Route:
        """A plain way as the profiler's `Route`: the model's own key values, then each hop's
        table, its key of the entity the way has reached, and the key it carries on. A hop's key
        columns meet the values carried through the entity's primary line (`matched`); the last
        hop's values are put in the order of the entity's primary key, so two ways compare
        column by column."""
        carried = list(way.hops[0].columns)
        start = [self.expr(model, column) for column in carried]
        hops: list[RouteHop] = []
        for before, hop in zip(way.hops, way.hops[1:], strict=False):
            holder = self.model(hop.model)
            key = next(
                (k for k in holder.keys if k.entity == before.entity and k.role is None), None
            )
            if key is None:
                raise _NotLowered(f"{hop.model} holds no plain key of {before.entity}")
            primary = self._primary_key(before.entity)
            met = matched(carried, key.columns, None if primary is None else primary.columns)
            if not met:
                raise _NotLowered(f"{hop.model}'s key of {before.entity} has another width")
            carried = list(hop.columns)
            if hop is way.hops[-1]:
                primary_key = self._primary_key(hop.entity)
                if primary_key is not None:
                    carried = in_order_of(carried, primary_key.columns)
            valid = holder.valid if hop.dated else None
            hops.append(
                RouteHop(
                    table=self.source(hop.model),
                    key=[self.expr(hop.model, column) for column in met],
                    to=[self.expr(hop.model, column) for column in carried],
                    as_of=None if valid is None else self.as_of(hop.model, valid),
                )
            )
        return Route(start=start, hops=hops)

    # ------------------------------------------------------------ snapshot_grain, snapshot_gaps

    def snapshot(self, check: str) -> Iterator[CheckItem]:
        for name, defn in self.loaded.models.items():
            if not self.wanted(name) or defn.snapshot is None:
                continue
            yield self._snapshot(check, name, defn)

    def _snapshot(self, check: str, name: str, defn: ModelDef) -> CheckItem:
        snapshot = defn.snapshot
        assert snapshot is not None
        file = defn.file
        member = f"of: {snapshot.of}, " if snapshot.of else ""
        subject = CheckSubject(
            file=file,
            line=snapshot.line,
            text=self.lines.text(file, snapshot.line)
            or f"snapshot: {{{member}every: {snapshot.every}}}",
        )
        grain_names = (
            "rows",
            "distinct_pairs",
            "repeated_pairs",
            "entities",
            "dates",
            "first_date",
            "last_date",
        )
        gap_names = (
            "expected_pairs",
            "missing_pairs",
            "gap_rate",
            "entities_with_gaps",
            "closing_days",
            "dates_held",
            "days_between_first_and_last",
            "gap_setting",
        )
        names = grain_names if check == "snapshot_grain" else gap_names
        key = next(
            (k for k in defn.keys if k.entity == snapshot.of and k.role is None),
            next((k for k in defn.keys if k.entity == snapshot.of), None),
        )
        setting = snapshot.gaps or self.loaded.snapshot_gaps
        facts = {"gap_setting": setting} if check == "snapshot_gaps" else {}
        unread = self.unread(name)
        if unread is not None:
            return self._catalog_ended(check, subject, unread, names, facts)
        columns = key.columns if key else ()
        if (snapshot.of is not None and not key) or self.missing(name, [*columns, snapshot.every]):
            return self._missing(check, subject, names, [name], facts)
        clock_type = self.table(name).type_of(snapshot.every)
        if (
            check == "snapshot_gaps"
            and snapshot.every not in defn.derived
            and clock_type is not None
            and self.kind(name, snapshot.every) is None
        ):  # gaps are counted in days: no statement on another clock
            return self.not_measured(
                check,
                subject,
                "clock_not_a_date",
                names,
                f"The snapshot's clock {snapshot.every} is of type {clock_type}, not a date or a "
                "timestamp, so snapshot_gaps cannot count days; nothing was sent.",
                counts=facts,
            )
        try:
            exprs = [self.expr(name, column) for column in columns] or [SqlLiteral(1)]
        except _NotLowered as fault:
            return self._not_lowered(check, subject, names, fault)
        date = self.clock(name, snapshot.every)
        if snapshot.of is None and self.kind(name, snapshot.every) in {"instant", "naive"}:
            date = SqlCast(date, self.dialect.date_type_name)
        statement = (
            _profiler.check_snapshot_grain
            if check == "snapshot_grain"
            else _profiler.check_snapshot_gaps
        )
        found = statement(
            self.adapter,
            self.loaded.warehouse,
            table=self.source(name),
            key=exprs,
            date=date,
            counts_only=self.counts_only,
            full=self.full,
            timeout_s=self.timeout_s,
            max_rows=self.max_rows,
            time_zone=self.zone,
        )
        if found.sampled:
            return self._sampled(check, subject, names, found, facts)
        counts = dict(found.counts) | facts
        ended = self.ended(check, subject, found, names, counts, found.read, found.tables_read)
        if ended is not None:
            return ended
        days = [counts.get("first_date"), counts.get("last_date")]
        days += [d["date"] for d in counts.get("closing_days") or []]
        dated = all(_calendar_day(day) for day in days if day is not None)
        if not dated and self.counts_only:  # the clock's own values: no values, only counts
            counts |= {
                name: None for name in ("first_date", "last_date", "closing_days") if name in counts
            }
        undated = (
            ""
            if dated
            else f" The column {snapshot.every} holds values that are not dates, so the "
            "examples show no date and snapshot_gaps cannot count days."
        )
        common: dict[str, Any] = {
            "counts": counts,
            "examples": found.examples,
            "runs": [found],
            "scope": found.read,
            "tables_read": found.tables_read,
        }
        entity, every = snapshot.of or "level", snapshot.every
        if check == "snapshot_grain":
            if counts["repeated_pairs"]:
                return self.item(
                    check,
                    subject,
                    status="fail",
                    message=f"{_count(counts['repeated_pairs'], 'pair')} of {entity} and {every} "
                    "have more than one row: the snapshot claims one row per "
                    f"{entity} per {every}, and a closing-day value would count twice.{undated}",
                    fix=f"remove the repeated rows, or point table: at a view with one row per "
                    f"{entity} per {every}",
                    **common,
                )
            if not counts["dates"]:
                span = f"; no row has both a key of {entity} and a {every}"
            elif counts["first_date"] is None:
                span = ""
            else:
                span = f", from {counts['first_date']} to {counts['last_date']}"
            return self.item(
                check,
                subject,
                status="ok",
                message=f"One row per {entity} per {every}: {_count(counts['rows'], 'row')}, "
                f"{_count(counts['entities'], 'member')} of {entity} on "
                f"{_count(counts['dates'], 'date')}{span}. A row with a blank key or "
                f"{every} is no pair and is not counted as one.{undated}",
                fix=None,
                **common,
            )
        short = [d for d in counts["closing_days"] or [] if d["missing"]]
        closing = (
            "; closing days with members missing: "
            + ", ".join(f"{d['date']} ({d['missing']:,})" for d in short[:6])
            + (" and more" if len(short) > 6 else "")
            if short
            else "; every closing day has all its members"
            if counts["closing_days"] is not None
            else ""
        )
        if counts["missing_pairs"]:
            return self.item(
                check,
                subject,
                status="warn",
                message=f"{counts['missing_pairs']:,} of {counts['expected_pairs']:,} pairs of "
                f"{entity} and {every} inside each member's own first and last date have no row "
                f"(gap rate {counts['gap_rate']:.6f}, "
                f"{_count(counts['entities_with_gaps'], 'member')} with gaps){closing}. "
                f"Queries count them; gaps: {setting} decides what a closing day does with them."
                f"{undated}",
                fix="fill the missing rows at the source"
                + (
                    "; gaps: carry_forward already reads a missing member's last row in the period"
                    if setting == "carry_forward"
                    else ", or keep them: write snapshot: {of: "
                    f"{entity}, every: {every}, gaps: carry_forward}} to read a missing "
                    "member's last row in the period"
                ),
                **common,
            )
        return self.item(
            check,
            subject,
            status="ok",
            message=f"No gaps: each member of {entity} has a row on every one of the "
            f"{counts['dates_held']:,} dates the table holds inside its own first and last "
            f"date{closing}.{undated}",
            fix=None,
            **common,
        )

    # ------------------------------------------------------------ valid_overlaps

    def valid_overlaps(self) -> Iterator[CheckItem]:
        names = ("rows", "entities", "overlapping_pairs", "entities_with_overlap", "empty_spans")
        for name, defn in self.loaded.models.items():
            if not self.wanted(name) or defn.valid is None:
                continue
            valid_from, valid_to = defn.valid
            for key in defn.keys:
                if key.kind != "unique":
                    continue
                subject = self.key_subject(name, key)
                unread = self.unread(name)
                if unread is not None:
                    yield self._catalog_ended("valid_overlaps", subject, unread, names)
                    continue
                if self.missing(name, [*key.columns, valid_from, valid_to]):
                    yield self._missing("valid_overlaps", subject, names, [name])
                    continue
                try:
                    exprs = [self.expr(name, column) for column in key.columns]
                except _NotLowered as fault:
                    yield self._not_lowered("valid_overlaps", subject, names, fault)
                    continue
                found = _profiler.check_overlaps(
                    self.adapter,
                    self.loaded.warehouse,
                    table=self.source(name),
                    key=exprs,
                    valid_from=self.expr(name, valid_from),
                    valid_to=self.expr(name, valid_to),
                    counts_only=self.counts_only,
                    full=self.full,
                    timeout_s=self.timeout_s,
                    max_rows=self.max_rows,
                    time_zone=self.zone,
                )
                yield self._overlaps(subject, key, found, names)

    def _overlaps(
        self, subject: CheckSubject, key: KeyLine, found: TableCounts, names: Sequence[str]
    ) -> CheckItem:
        if found.sampled:
            return self._sampled("valid_overlaps", subject, names, found)
        ended = self.ended(
            "valid_overlaps", subject, found, names, found.counts, found.read, found.tables_read
        )
        if ended is not None:
            return ended
        c = found.counts
        entity = key.entity
        common: dict[str, Any] = {
            "counts": c,
            "examples": found.examples,
            "runs": [found],
            "scope": found.read,
            "tables_read": found.tables_read,
        }
        empty = (
            f" {_count(c['empty_spans'], 'version')} "
            + (
                "starts on or after its end and is"
                if c["empty_spans"] == 1
                else "start on or after their end and are"
            )
            + " never valid."
            if c["empty_spans"]
            else ""
        )
        if c["overlapping_pairs"]:
            return self.item(
                "valid_overlaps",
                subject,
                status="fail",
                message=f"{_count(c['overlapping_pairs'], 'pair')} of versions of one {entity} "
                f"overlap ({_count(c['entities_with_overlap'], 'member')}): unique is false at "
                f"those moments, since two versions hold then.{empty}",
                fix="end each version where the next one begins: set valid_to of the earlier "
                "version to the later version's valid_from",
                **common,
            )
        if c["empty_spans"]:
            return self.item(
                "valid_overlaps",
                subject,
                status="warn",
                message=f"No two versions of one {entity} overlap.{empty}",
                fix="correct valid_from and valid_to of those rows, or remove them",
                **common,
            )
        return self.item(
            "valid_overlaps",
            subject,
            status="ok",
            message=f"No two versions of one {entity} overlap: {c['rows']:,} rows, "
            f"{_count(c['entities'], 'member')}.",
            fix=None,
            **common,
        )

    # ------------------------------------------------------------ load_dates

    def load_dates(self) -> Iterator[CheckItem]:
        """The loads table of package.yml, then the covered days of each model that reads them."""
        dated = [
            (name, defn)
            for name, defn in self.loaded.models.items()
            if defn.from_loads and self.wanted(name)
        ]
        if self.loaded.loads is None or (self.kept is not None and not dated):
            return
        table = self._listed(self.loaded.loads.table)
        item = self._loads_table(self.loaded.loads, table)
        yield item
        readable = item.counts.get("missing_columns") == item.counts.get("not_dates") == []
        for name, defn in dated:
            yield self._load_dates(name, defn, self.loaded.loads, table, readable=readable)

    def _loads_table(self, loads: LoadsDef, table: _Table) -> CheckItem:
        file = "package.yml"
        line = self.lines.line(file, "loads")
        subject = CheckSubject(
            file=file, line=line, text=self.lines.text(file, line) or f"loads: {loads.table}"
        )
        names = ("table_found", "missing_columns", "not_dates", "rows", "tables", "repeated_tables")
        listing = table.listing
        if table.found is None and listing is not None:
            return self._catalog_ended("load_dates", subject, listing, names)
        dates = [column for column in (loads.from_, loads.through) if column is not None]
        missing = [c for c in (loads.name, *dates) if table.spelling(c) is None]
        not_dates = [
            column
            for column in dates
            if column not in missing
            and _clock_kind(table.type_of(column), self.loaded.warehouse) != "date"
        ]
        counts = dict.fromkeys(names) | {"table_found": bool(table.found)}
        if not table.found:
            shown = ", ".join(table.twins)
            return self.item(
                "load_dates",
                subject,
                status="fail",
                counts=counts,
                runs=[] if listing is None else [listing],
                message="The table that loads: names does not exist in the warehouse, so no "
                "covered day can be read and nothing is filled."
                if not shown
                else f"More than one table answers to the name that loads: writes, ignoring "
                f"letter case ({shown}).",
                fix="correct table: under loads: in package.yml, or create the table"
                if not shown
                else f"write table: as the warehouse writes the one meant ({shown})",
            )
        counts |= {"missing_columns": missing, "not_dates": not_dates}
        if missing or not_dates:
            problems = [f"Columns that loads: names do not exist: {', '.join(missing)}."]
            problems = problems if missing else []
            if not_dates:
                kinds = ", ".join(f"{c} is {table.type_of(c)}" for c in not_dates)
                problems.append(f"from: and through: name DATE columns: {kinds}.")
            return self.item(
                "load_dates",
                subject,
                status="fail",
                counts=counts,
                runs=[] if listing is None else [listing],
                message=" ".join(problems) + " No covered day can be read and nothing is filled.",
                fix="name existing columns under loads: in package.yml, from: and through: of "
                "type DATE",
            )
        found = _profiler.check_unique(
            self.adapter,
            self.loaded.warehouse,
            table=_profiler.table_read(table.relation),
            key=[_profiler.own_column(table.spelling(loads.name) or loads.name)],
            counts_only=self.counts_only,
            full=self.full,
            timeout_s=self.timeout_s,
            max_rows=self.max_rows,
            time_zone=self.zone,
        )
        if found.sampled:
            return self._sampled("load_dates", subject, names, found, counts)
        counts |= {
            "rows": found.counts.get("rows"),
            "tables": found.counts.get("distinct_keys"),
            "repeated_tables": found.counts.get("repeated_keys"),
        }
        ended = self.ended(
            "load_dates", subject, found, names, counts, found.read, found.tables_read
        )
        if ended is not None:
            return ended
        repeated = counts["repeated_tables"]
        return self.item(
            "load_dates",
            subject,
            status="fail" if repeated else "ok",
            counts=counts,
            examples=found.examples,
            runs=[found],
            scope=found.read,
            tables_read=found.tables_read,
            message=f"{_count(repeated, 'table name')} in the loads table "
            f"{'has' if repeated == 1 else 'have'} more than one row, so the covered days of "
            "those tables are not known and nothing is filled for them."
            if repeated
            else f"The loads table has one row for each of {_count(counts['tables'], 'table')}.",
            fix="keep one row per table name in the loads table, or point table: at a view that does",
        )

    def _load_dates(
        self, name: str, defn: ModelDef, loads: LoadsDef, table: _Table, *, readable: bool
    ) -> CheckItem:
        line = self.lines.line(defn.file, "as_of")
        subject = CheckSubject(
            file=defn.file, line=line, text=self.lines.text(defn.file, line) or "as_of: loads"
        )
        names = _profiler.LOAD_DATE_COUNTS
        if not readable:
            return self.item(
                "load_dates",
                subject,
                status="not_measured",
                reason="missing_column",
                counts=dict.fromkeys(names),
                message="Not measured: the loads table or a column of it cannot be read (see the "
                "load_dates item of package.yml).",
                fix="make the load_dates item of package.yml pass first",
            )
        unread = self.unread(name)
        if unread is not None:
            return self._catalog_ended("load_dates", subject, unread, names)
        # A borrowed clock is a column of another table, with covered days of its own.
        own = [clock.name for clock in defn.clocks if clock.borrowed is None]
        if self.missing(name, own):
            return self._missing("load_dates", subject, names, [name])
        try:
            clocks = {
                clock: self.clock(name, clock)
                for clock in own
                if clock in defn.derived or self.kind(name, clock) is not None
            }
        except _NotLowered as fault:
            return self._not_lowered("load_dates", subject, names, fault)

        def column(written: str) -> SqlExpr:
            return _profiler.own_column(table.spelling(written) or written)

        today = self.started.astimezone(ZoneInfo(self.zone)).date()
        found = _profiler.check_load_dates(
            self.adapter,
            self.loaded.warehouse,
            loads=_profiler.table_read(table.relation),
            name=column(loads.name),
            first=None if loads.from_ is None else column(loads.from_),
            through=column(loads.through),
            written=defn.table,
            today=today,
            table=self.source(name),
            clocks=clocks,
            full=self.full,
            timeout_s=self.timeout_s,
            max_rows=self.max_rows,
            time_zone=self.zone,
        )
        c = found.counts
        if found.sampled:
            return self._sampled("load_dates", subject, names, found, c)
        ended = self.ended("load_dates", subject, found, names, c, found.read, found.tables_read)
        if ended is not None:
            return ended
        common: dict[str, Any] = {
            "counts": c,
            "runs": [found],
            "scope": found.read,
            "tables_read": found.tables_read,
        }
        first, last = c["first_day"], c["last_day"]
        if not c["usable"] or last > today.isoformat():
            if not c["entries"]:
                problem = f"The loads table has no row for {defn.table}, as table: writes it"
            elif c["entries"] > 1:
                problem = f"The loads table has {c['entries']:,} rows for {defn.table}"
            elif last is None:
                problem = f"The last covered day of {defn.table} is blank"
            elif first is not None and first > last:
                problem = (
                    f"The first covered day of {defn.table} ({first}) is after its last ({last})"
                )
            elif not c["usable"]:
                problem = f"The covered days of {defn.table} are not days a query can use"
            else:
                problem = f"The last covered day of {defn.table} ({last}) is after today ({today})"
            meant = (
                "a query takes today in its place"
                if c["usable"]
                else "its covered days are not known and a query fills nothing"
            )
            return self.item(
                "load_dates",
                subject,
                status="fail",
                message=f"{problem}: {meant}.",
                fix="write one row for the table, its first covered day on or before its last "
                "complete day and that day not after today",
                **common,
            )
        span = f"from {first} through {last}" if first else f"through {last}"
        outside = [
            f"{_count(n, 'row')} by {clock} {word}"
            for word, by_clock in (
                ("before the first covered day", c["rows_before"] or {}),
                ("after the last covered day", c["rows_after"] or {}),
            )
            for clock, n in by_clock.items()
            if n
        ]
        if outside:
            return self.item(
                "load_dates",
                subject,
                status="warn",
                message=f"{defn.table} is covered {span}, and holds {'; '.join(outside)}. A "
                "period that ends before the first covered day reads blank whatever it holds, and "
                "one that ends after the last is reported as incomplete.",
                fix="correct the days in the loads table, or remove the rows outside them; rows "
                "after the last covered day are expected while a day is loading",
                **common,
            )
        return self.item(
            "load_dates",
            subject,
            status="ok",
            message=f"{defn.table} is covered {span}"
            + (
                ", and holds no row outside those days." if clocks else "; it has no clock to test."
            ),
            fix=None,
            **common,
        )


# ---------------------------------------------------------------- a derived value, lowered


def _lower(ctx: Ctx, value: Any, column: Column) -> SqlExpr:
    """A derived value as an SQL tree, written by the statement builder's own lowering
    (`_statements._lower.row_value`), so a check reads a derived column
    exactly as a call does: `/` a fraction on every warehouse, `date_trunc` in the package's
    `timezone` and `week_start`, `not` keeping a blank row. A shape it refuses, or a call the
    dialect does not have, is `_NotLowered`."""
    try:
        return row_value(ctx, value, column)
    except Unsupported as fault:
        raise _NotLowered(fault.message) from fault
    except Exception as fault:  # the dialect has no such call
        raise _NotLowered(f"{type(fault).__name__} on {ctx.dialect.name}") from fault


# ---------------------------------------------------------------- clocks and zones

# Dialects whose `timezone(zone, x)` shows an instant as wall time in a zone, and reads a time with
# no zone as wall time there: DuckDB (with MotherDuck and DuckLake) and PostgreSQL.
_TIMEZONE_CALL = ("duckdb", "motherduck", "ducklake", "postgres")
# Types that hold an instant: a time with a zone (BigQuery's and Databricks' TIMESTAMP;
# ClickHouse's DateTime always holds one, shown in the column's or the server's zone).
_INSTANT_TYPES = re.compile(
    r"TIMESTAMP(?:\(\d+\))? WITH TIME ZONE|TIMESTAMPTZ|TIMESTAMP_TZ|TIMESTAMP_LTZ"
)


def _clock_kind(type_name: str | None, warehouse: str) -> str | None:
    """What a column of this catalog type holds as time: `instant` (a moment), `naive` (a time
    with no zone), `date`, or None (no time)."""
    if type_name is None:
        return None
    written = type_name.upper().strip()
    for wrapper in ("NULLABLE(", "LOWCARDINALITY("):
        while written.startswith(wrapper) and written.endswith(")"):
            written = written[len(wrapper) : -1].strip()
    if warehouse == "clickhouse":
        if written.startswith("DATETIME"):
            return "instant"
        return "date" if written.startswith("DATE") else None
    if _INSTANT_TYPES.fullmatch(written):
        return "instant"
    if warehouse in ("bigquery", "databricks") and written == "TIMESTAMP":
        return "instant"
    if written.startswith(("TIMESTAMP", "DATETIME")):
        return "naive"
    return "date" if written == "DATE" else None


def _wall_time(expr: SqlExpr, kind: str | None, zone: str, dialect: SqlDialect) -> SqlExpr:
    """A clock as the wall time of `zone`, a time with no zone being stored in UTC; a date, or a
    value that is no time, as it is. The result holds no zone, so a cast to a date or a
    truncation gives `zone`'s day whatever the session's zone."""
    if kind not in ("instant", "naive"):
        return expr
    if dialect.name == "clickhouse":  # the instant shown in the zone, as text, read back as time
        shown = SqlCast(SqlCall("TO_TIME_ZONE", [expr, SqlLiteral(zone)]), "Nullable(String)")
        return SqlCast(shown, "Nullable(DateTime64(6))")
    if dialect.name in _TIMEZONE_CALL and kind == "instant":
        return SqlCall("TIMEZONE", [SqlLiteral(zone), expr])
    if zone == "UTC":  # a TIMESTAMP_TZ is cut into days by its own offset, so it is put in UTC
        if kind == "instant" and isinstance(dialect, SnowflakeDialect):
            return dialect.replay_peer(expr)
        return expr
    try:
        return dialect.wall_time(expr, zone)
    except SemanticLayerError:  # a warehouse with no conversion: its session's zone stands
        return expr


def _utc_time(expr: SqlExpr, kind: str | None, zone: str, dialect: SqlDialect) -> SqlExpr:
    """A validity column as UTC time with no zone, to compare with now in UTC: an instant in UTC,
    a time with no zone as stored, a date as its midnight in `zone`."""
    if kind == "instant":
        if dialect.name == "clickhouse":
            return SqlCall("TO_TIME_ZONE", [expr, SqlLiteral("UTC")])
        if dialect.name in _TIMEZONE_CALL:
            return SqlCall("TIMEZONE", [SqlLiteral("UTC"), expr])
        # text is compared with an instant in session time
        if isinstance(dialect, SnowflakeDialect) or (
            zone != "UTC" and isinstance(dialect, DatabricksDialect)
        ):
            return dialect.replay_peer(expr)
        return expr
    if kind == "date":
        midnight = dialect.timestamp_cast(expr)
        if zone == "UTC":
            return midnight
        try:
            return dialect.convert_timezone(zone, "UTC", midnight)
        except SemanticLayerError:
            return midnight
    return expr


# The longest text of a value an example shows, in characters; a longer one is cut and ends "...".
_LONGEST_SHOWN = 200
# An ISO 8601 calendar date, as `_profiler._day` writes a day.
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _calendar_day(value: Any) -> bool:
    """Whether the value is a day of the calendar written YYYY-MM-DD: `2026-02-31` and
    `0000-01-01` have that shape and are no day."""
    if not (isinstance(value, str) and _ISO_DAY.fullmatch(value)):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _example(found: Mapping[str, Any]) -> CheckExample:
    """One example as the report holds it: a value that is no number JSON can hold (NaN, an
    infinity) as its text, a long text cut, and a date that is not a calendar date (a clock of
    whole numbers such as 20260101, or text such as 2026-02-31) left out rather than read as
    some other day."""
    shown = {name: _shown(value) for name, value in found.items()}
    date = shown.get("date")
    if date is not None and not _calendar_day(date):
        del shown["date"]
    return CheckExample(**shown)


def _shown(value: Any) -> Any:
    if isinstance(value, list):
        return [_shown(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str) and len(value) > _LONGEST_SHOWN:
        return value[:_LONGEST_SHOWN] + "..."
    return value


# ---------------------------------------------------------------- small helpers


def _walk(node: Any) -> Iterator[Any]:
    """Every node of a grammar tree, parents first."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, tuple | list):
            stack.extend(reversed(current))
        elif is_dataclass(current) and not isinstance(current, type):
            yield current
            stack.extend(reversed([getattr(current, f.name) for f in fields(current)]))


def _column_refs(value: Any) -> set[tuple[str, bool]]:
    """The columns a derived value reads: each one-step (name, quoted) in it."""
    return {
        (node.steps[0].name, node.steps[0].quoted)
        for node in _walk(value)
        if isinstance(node, Reference) and len(node.steps) == 1
    }


def _column_names(value: Any) -> set[str]:
    """The columns a derived value reads: each one-step name in it."""
    return {name for name, _ in _column_refs(value)}


def _measure_column_refs(tree: MeasureLine) -> set[tuple[str, bool]]:
    """The columns of its own table a measure line names, with whether each was quoted: every
    one-step name in its `where`, and in its argument unless the function is `count_distinct`,
    whose argument is an entity, a role, a chain or a listed dimension (the dimension is checked
    under `dimensions:`). Its clock (`by`) is checked under `clocks:`."""
    refs = _column_refs(tree.where) if tree.where is not None else set()
    if tree.function != "count_distinct" and tree.argument is not None:
        refs |= _column_refs(tree.argument)
    return refs


def _place(table: str, schema: str) -> tuple[str | None, str, str]:
    """A model's table as catalog, schema and name: a dotted `table:` wins over the package's
    `schema:`, and either may name its catalog as `catalog.schema`."""
    if "." in table:
        written, _, name = table.rpartition(".")
    else:
        written, name = schema, table
    catalog, _, bare = written.rpartition(".")
    return catalog or None, bare, name


def _key_text(key: KeyLine) -> str:
    role = f" as {key.role}" if key.role else ""
    return f"{', '.join(key.columns)}: {key.kind} {key.entity}{role}"


def _route_words(through: Sequence[str], as_role: str | None) -> str:
    """A way as a `routes` line writes it: `through user`, `through user as owner`."""
    words = []
    if through:
        words.append("through " + ".".join(through))
    if as_role:
        words.append(f"as {as_role}")
    return " ".join(words)


def _way_words(way: EntityWay) -> str:
    """A plain way written as a `routes` line: the names it goes through before its entity."""
    return _route_words([hop.name for hop in way.hops[:-1]], None)


def _count(n: int | None, noun: str) -> str:
    n = n or 0
    return f"{n:,} {noun}" + ("" if n == 1 else "s")


def _merged(maps: Sequence[Mapping[str, list[str]]]) -> dict[str, list[str]]:
    merged: dict[str, set[str]] = {}
    for found in maps:
        for table, columns in found.items():
            merged.setdefault(table, set()).update(columns)
    return {table: sorted(columns) for table, columns in sorted(merged.items())}


def _merged_scope(scopes: Sequence[ReadScope]) -> ReadScope:
    if not scopes or any(s.rows is None for s in scopes):
        return ReadScope(rows=None, whole=None, sampled_rows=None)
    whole = all(bool(s.whole) for s in scopes)
    rows = max(s.rows or 0 for s in scopes)
    return ReadScope(rows=rows, whole=whole, sampled_rows=None if whole else rows)


def _shadow_problem(shadows: Sequence[Mapping[str, Any]], defn: ModelDef) -> str:
    listed = ", ".join(f"{s['name']} (line {s['line']})" for s in shadows)
    return (
        f"The derived column {listed} of {defn.file} has the name of a real column of its "
        "table; a derived name may not equal a real column's."
    )


def _other_name(name: str, defn: ModelDef, table: _Table) -> str:
    """A name for a derived column that is neither a real column nor a name of the model."""
    taken = set(defn.derived) | set(defn.dimensions) | {c.name for c in defn.clocks}
    for suffix in ("_derived", "_value", "_2", "_3"):
        other = name + suffix
        if other not in taken and table.spelling(other) is None:
            return other
    return name + "_derived_value"


__all__ = ["CHECKS", "live_items", "summary_of"]
