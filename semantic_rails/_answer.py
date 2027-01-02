"""semantic_rails._answer: a routed call's statements, run on one connection, and its reply.

Implements, for `query`: `build_statements`, then, on a run, every statement of the call in order
on the call's one connection, then the `QueryResult`, put together from the statement set and the
warehouse's rows. A dry run opens no connection and fills every field that needs none. A warehouse
error or a timeout of the page, and a connection that cannot be opened, is `failed`, with nothing
partial. Every other statement is a check beside the answer: one that fails, or that the checks'
time does not reach, leaves its own field null and is listed in `not_measured`, and the rows come
back. For api.py only.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cached_property, wraps
from typing import TYPE_CHECKING, Any, Literal, ParamSpec, TypeVar, get_args
from zoneinfo import ZoneInfo

from semantic_rails import _kept_checks
from semantic_rails._literal_faults import LiteralFaults
from semantic_rails._load_dates import (
    LoadDates,
    dated_by_loads,
    loads_statement,
    read_load_dates,
    table_of_a_model,
    with_load_dates,
)
from semantic_rails._local_summaries import local_summaries
from semantic_rails._statements._counts import coverage_sources
from semantic_rails._statements._for_counts import (
    FAILING,
    FOR_COLUMNS,
    MEMBERS,
    for_entries,
)
from semantic_rails.call import Call, ParsedCall, ParsedMetric
from semantic_rails.caller_view import CallerView
from semantic_rails.compiler import build_statements
from semantic_rails.dialects import CLICKHOUSE_OUT_OF_DAYS
from semantic_rails.grammar import (
    AnyEntry,
    Arithmetic,
    At,
    Conversion,
    DistinctCount,
    Extremum,
    Lit,
    MetricLine,
    NameRef,
    Negative,
    Rank,
    Share,
    Statistic,
    TimeFunction,
    _children,
    names_in,
    print_tree,
)
from semantic_rails.lineage import call_lineage
from semantic_rails.package_files import references_in
from semantic_rails.package_model import LoadedPackage, Package
from semantic_rails.refusal import Refusal
from semantic_rails.renderer import render_statement
from semantic_rails.result import (
    COVERAGE_FROM,
    COVERAGE_THROUGH,
    Check,
    ColumnSummary,
    ComposedColumn,
    DefinitionUsed,
    EmptyPeriods,
    ForPassing,
    ForResult,
    GroupColumn,
    MayBeAddedUp,
    MeasureTime,
    Moment,
    NotMeasured,
    NotMeasuredReason,
    PartialPeriod,
    PerMembers,
    QueryResult,
    ReadOnDay,
    ResultTime,
    TimeColumn,
    Unmatched,
    ValueColumn,
    WarehouseError,
    failed_result,
    run_null_reasons,
    unmeasured_null_reasons,
    withhold_from_caller,
)
from semantic_rails.routing import (
    RoutedCall,
    RoutedMeasure,
    UnmatchedCheck,
    answer_measures,
    unmatched_checks,
)
from semantic_rails.seam import BoundView, not_permitted_message, verify_statement
from semantic_rails.sql_ast import Statement, StatementSet

if TYPE_CHECKING:
    from semantic_rails._connection import WarehouseConnection

_MESSAGES = {
    "defined": "every name in the query is one governed definition",
    "composed": "built in this query from governed definitions",
}
# The order of sql_also.
_ALSO: tuple[
    Literal[
        "rows_total",
        "total",
        "data_through",
        "unmatched",
        "column_summaries",
        "comparison_types",
        "computed_values",
        "coverage",
    ],
    ...,
] = (
    "rows_total",
    "total",
    "data_through",
    "unmatched",
    "column_summaries",
    "comparison_types",
    "computed_values",
    "coverage",
)
# The most warehouse time a call's checks take together, in seconds, when the page took less: they
# get as long as the page took when that was longer, and never more than the call has left.
_CHECKS_S = 10.0
_ATHENA_CHECKS = 2  # times as long there: Athena takes a second or two to start each statement
_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_CANNOT = "This call cannot be built on this warehouse."
_LOADS_NOT_APART = (
    "The loads table must be a separate table from model tables, so no covered day is read from it."
)
_DATES_NOT_READ = (
    "; the loads table was not read, so the covered days are not known and the SQL of a run is "
    "written with them"
)
_UNBOUND = (
    "A row condition needs a connection that binds parameters, and this one binds none, so "
    "nothing ran."
)

# PostgreSQL's words for a MIN or MAX of a type it has none for, a boolean among them: SQLSTATE
# 42883, or an executor's text, which has no code. Only the message's own line names the function;
# the next ones quote the statement.
_NO_BOUND = re.compile(r"\A[^\n]*\b(?:min|max)\(")

# What an export is handed instead of a run: the call, its statements, the literal checks, and
# the checks its own reads left out.
PrepareExport = Callable[[Call, Any, LiteralFaults, dict[Check, NotMeasuredReason]], None]
ColumnType = Literal["integer", "decimal", "float", "string", "boolean", "date", "timestamp"]
Column = TimeColumn | GroupColumn | ValueColumn


class _Unbound(Exception):
    """A statement with placeholders on a connection that binds nothing: nothing of the call
    is sent."""


class _OutOfDays(Exception):
    """A row ClickHouse cannot hold as a moment or a period start (before 1900-01-01 or after
    2299-12-31): the statement stopped where the engine's own guard met it, and the call is
    refused, never answered with a day wrapped or clamped."""


class _Refused(Exception):
    """The call is refused for what a statement sent before the page found."""

    def __init__(self, refusal: Refusal) -> None:
        self.refusal = refusal


class _UnreadableCheck(Exception):
    """A value of a check's statement cannot be read, or a count the reply needs is not among its
    columns: the check is not measured, and the value is never read as 0."""

    def __init__(self, check: Check) -> None:
        super().__init__(check)
        self.check = check


class _Failed(Exception):
    """A statement the warehouse refused, a timeout, or no connection: the call is `failed`.
    `conditioned`: the statement that failed reads a table under a row condition of the caller's
    view, so the warehouse's words, which can quote a row's value, are withheld."""

    def __init__(self, error: WarehouseError, *, conditioned: bool = False) -> None:
        super().__init__(error.message)
        self.error = error
        self.conditioned = conditioned


class _NoBound(_Failed):
    """PostgreSQL has no MIN or MAX of a type the call reads (``no_bound``)."""


def no_bound(loaded: LoadedPackage, error: WarehouseError) -> bool:
    """Whether the warehouse refused a statement since it has no MIN or MAX of a column's type,
    and the call is not written for such a type yet. It is known from the types alone, before a
    row is read, and a column's type is not known when the call is first written."""
    if loaded.warehouse != "postgres" or loaded.bounds_of_any_type:
        return False
    if error.kind != "warehouse_error" or error.code not in {"42883", None}:
        return False
    return _NO_BOUND.match(error.message or "") is not None


def bounds_of_any_type(package: Package) -> Package:
    """A copy of the package for one call, whose measures take the least and the greatest value of
    any type; the package given is not changed."""
    copied = package.model_copy()
    copied._loaded = replace(package._loaded, bounds_of_any_type=True)
    return copied


# ---------------------------------------------------------------- the entry point
def answer(
    package: Package,
    call: Call,
    routed: RoutedCall,
    *,
    dry_run: bool,
    view_echo: dict[str, Any] | None,
    connection: object,
    timeout_s: float | None,
    query_tag: str | None,
    view: CallerView | None = None,
    bound: BoundView | None = None,
    prepare_export: PrepareExport | None = None,
) -> QueryResult | Refusal:
    """The reply to a routed call: a dry run's, a run's, or `failed`; a `Refusal` when the
    statement builder cannot build the call.

    Under a caller's view the statements are built through the
    bound view, every statement of the call is checked on its tree before anything is sent (a
    statement that fails, or a tree the check cannot read, refuses the whole call as
    `unchecked_read`), and each statement's values are bound apart from its text, in the order of
    its placeholders."""
    now = now_of(routed.call)
    shape = _compiled(package, call, routed, now, bound, view_echo)
    if isinstance(shape, Refusal):
        return shape
    dry = shape.reply(None)
    ran = _Ran()
    if prepare_export is not None and not dry_run and shape.loads is not None:
        # The export's statement is written with the covered days, so they are read before it.
        try:
            shape = _dated_for_export(ran, shape, connection, timeout_s, query_tag, bound)
        except _Refused as fault:
            return replace(fault.refusal, statement_sent=ran.reached)
        except _Failed as fault:
            return failed_result(dry, fault.error, statement_sent=ran.reached)
        dry = shape.reply(None)
    if prepare_export is not None:
        faults = LiteralFaults(shape.loaded, routed, now, view, bound)
        prepare_export(call, shape.built, faults, dict(ran.missed))
    if dry_run or prepare_export is not None:
        # a dry run gives the verdict a run would: an executor that binds nothing is read for
        # it, and `execute` is never called
        if _unbound_executor(connection) and any(
            render_statement(s.tree, shape.loaded.warehouse).parameters
            for s in shape.built.statements
        ):
            return Refusal("not_available", "unsupported", None, _UNBOUND)
        return dry
    try:
        shape = _run(ran, shape, timeout_s, query_tag, connection, view, bound)
    except _Refused as fault:
        return replace(fault.refusal, statement_sent=ran.reached)
    except _Unbound:
        return Refusal("not_available", "unsupported", None, _UNBOUND, statement_sent=ran.reached)
    except _OutOfDays:
        said = CLICKHOUSE_OUT_OF_DAYS + "."
        return Refusal("not_available", "unsupported", None, said, statement_sent=ran.reached)
    except _Failed as fault:
        # with the covered days read, the reply shows the statements written with them
        said_dry = dry if ran.shape is None else ran.shape.reply(None)
        failed = failed_result(said_dry, fault.error, statement_sent=ran.reached)
        return message_withheld(failed) if fault.conditioned else failed
    while True:
        try:
            reply = shape.reply(ran)
            for index, kept in ran.to_keep.items():
                if index in ran.rows:
                    _kept_checks.keep(kept, ran.rows[index][1])
            return reply
        except _UnreadableCheck as fault:  # its rows are dropped, so no check comes here twice
            ran.drop(fault.check, shape.built)
        except Unreadable:
            error = WarehouseError(kind="warehouse_error", message=UNREADABLE_VALUE, code=None)
            unread = shape.reply(None, remembered=frozenset(ran.remembered))
            return failed_result(unread, error, statement_sent=ran.reached)


def _compiled(
    package: Package,
    call: Call,
    routed: RoutedCall,
    now: dt.datetime,
    bound: BoundView | None,
    view_echo: dict[str, Any] | None,
) -> _Shape | Refusal:
    """The call's statements for a package, each checked against the caller's view, and what the
    reply is put together from. With models dated by loads it is made twice on a run: as written,
    before anything is sent, and with the covered days read."""
    loaded: LoadedPackage = package._loaded
    built = build_statements(loaded, routed, now=now, view=bound)
    if isinstance(built, Refusal):
        return built
    if bound is not None:
        trees = [built.answer, *(statement.tree for statement in built.statements)]
        for tree in trees:
            found = verify_statement(loaded, tree, bound)
            if found is not None:
                return Refusal(
                    "not_available",
                    "not_permitted",
                    None,
                    not_permitted_message(found),
                    not_permitted=found,
                )
    models = dated_by_loads(loaded, routed)
    if models and table_of_a_model(loaded) is not None:  # no package loads so; nor is it read
        return Refusal("not_available", "unsupported", None, _LOADS_NOT_APART)
    loads = loads_statement(loaded, models) if models else None
    try:  # the loads table is among the tables read, and decides what every column shows
        read = built if loads is None else replace(built, statements=(*built.statements, loads))
        lineage = call_lineage(read)
    except ValueError:
        return Refusal("not_available", "unsupported", None, _CANNOT)
    return _Shape(package, loaded, call, routed, built, now, lineage, view_echo, loads)


def _unbound_executor(connection: object) -> bool:
    from semantic_rails._connection_executor import binds, is_executor

    return is_executor(connection) and not binds(connection)


def now_of(call: ParsedCall) -> dt.datetime:
    """The moment taken as now: the call's, or the engine's clock, in UTC."""
    if call.time is not None and call.time.now is not None:
        return call.time.now.astimezone(dt.UTC)
    return dt.datetime.now(dt.UTC)


def computed_text(call: ParsedCall) -> str:
    """What a refused call asked for, in call words: the metrics, then
    the grain and each by entry as written; a call with no metric lists `distinct` keys, its by
    entries only (a listing has no grain)."""
    grain = None if call.time is None or not call.metrics else call.time.grain
    keys: list[str] = [] if grain is None else [grain]
    keys += [print_tree(reference) for reference in call.by]
    return _what_computed(call, keys)


def _what_computed(call: ParsedCall, keys: list[str]) -> str:
    """`emails_sent by account.plan`, with `, empty groups included` under `include_empty`; with
    no metric, `distinct account.plan`."""
    names = ", ".join(m.name for m in call.metrics)
    if not names:
        grain = "distinct" if call.distinct else "observations of"
        return f"{grain} {', '.join(keys)}" if keys else ""
    if not keys:
        return names
    empty = ", empty groups included" if call.include_empty else ""
    return f"{names} by {', '.join(keys)}{empty}"


def refusal_time(loaded: LoadedPackage, call: ParsedCall) -> ResultTime:
    """The time block of a call that was read and refused before anything ran: the call's own
    keys, the window's days, the time zone and now; nothing that needs the warehouse
    (`time` is null only when the call could not be read)."""
    time = call.time
    asked = None if time is None else time.fill
    return ResultTime.model_validate(
        {
            "from": None if time is None or time.start is None else time.start.text,
            "to": None if time is None or time.end is None else time.end.text,
            "grain": None if time is None else time.grain,
            "clock": None if time is None or time.clock is None else print_tree(time.clock),
            "fill": asked,
            "first_day": None if time is None or time.start is None else time.start.first_day,
            "last_day": None if time is None or time.end is None else time.end.last_day,
            "timezone": loaded.timezone,
            "now": now_of(call),
            "data_through": None,
            "partial_periods": None,
            "empty_periods": {
                "fill": asked or loaded.empty_periods,
                "set_by": "call" if asked is not None else loaded.empty_periods_set_by,
                "omitted": None,
                "filled": None,
            },
            "measures": [],
        }
    )


# ---------------------------------------------------------------- the run
_Rows = tuple[tuple[str, ...], tuple[tuple[Any, ...], ...]]  # a statement's columns and rows


@dataclass
class _Ran:
    """What the warehouse returned, statement by statement, and the statements that ran."""

    rows: dict[int, _Rows] = field(default_factory=dict)
    connection: WarehouseConnection | None = None
    loads_sent: bool = False  # the statement that reads the loads table went to the warehouse
    sent: set[int] = field(default_factory=set)
    ended: bool = False  # every statement was run or listed in `missed`
    dates: LoadDates | None = None  # the covered days read, once they were asked for
    shape: _Shape | None = None  # the call as written with them
    # the checks with a statement that gave nothing, and why the first of them did not
    missed: dict[Check, NotMeasuredReason] = field(default_factory=dict)
    # the statements that were not sent: their rows were held from an earlier call
    remembered: set[int] = field(default_factory=set)
    # the statements whose rows are kept for a later call, once the reply has read them
    to_keep: dict[int, _kept_checks.Check] = field(default_factory=dict)

    @property
    def reached(self) -> bool:
        """Whether a statement of the call went to the warehouse."""
        return self.loads_sent or (self.connection is not None and self.connection.sent)

    def drop(self, check: Check, built: StatementSet) -> None:
        """A check with a value that cannot be read: not measured, and none of its rows kept."""
        self.missed.setdefault(check, "warehouse_error")
        for index, statement in enumerate(built.statements):
            if _check(statement) == check:
                self.rows.pop(index, None)
                self.remembered.discard(index)


def _names(tree: Any) -> tuple[str, ...]:
    """The output names of a statement, in order: rows are read by position."""
    select = getattr(tree, "select", None)
    if select is not None:
        return tuple(f.alias for f in select)
    queries = getattr(tree, "queries", None) or getattr(tree, "selects", None)
    if queries:
        return _names(queries[0])
    return ()


def _checks_s(warehouse: str) -> float:
    return _CHECKS_S * _ATHENA_CHECKS if warehouse == "athena" else _CHECKS_S


def _run(
    ran: _Ran,
    shape: _Shape,
    timeout_s: float | None,
    query_tag: str | None,
    connection: object,
    view: CallerView | None,
    bound: BoundView | None,
) -> _Shape:
    """Every statement of the call in order, on one connection, and the shape its reply is read
    by. A call with models dated by loads reads their days first and is then written with them;
    where that read cost the call its connection, a second one runs the rest in the time left."""
    from semantic_rails._connection import no_connection_error, opened
    from semantic_rails._warehouse_errors import ConnectionFailed, StatementFailed

    waiting = shape.loads is not None
    while True:
        try:
            with opened(
                shape.package,
                connection,
                timeout_s=timeout_s,
                query_tag=query_tag,
                time_zone=shape.loaded.timezone,
            ) as conn:
                if conn is None:
                    raise _Failed(no_connection_error())
                if waiting:
                    # Refused before anything is sent, as without a loads table.
                    _check_binding(conn, shape)
                    waiting = False
                    fault = _read_loads(ran, conn, shape)
                    shape = ran.shape = _with_days(ran, shape, bound)
                    if fault is not None and not conn.usable:
                        if conn.time_left <= 0:
                            raise _Failed(fault)
                        timeout_s = None if timeout_s is None else conn.time_left
                        continue
                ran.connection = conn
                try:
                    _run_statements(ran, conn, shape, view, bound)
                except _NoBound as first:
                    if not conn.usable:
                        raise
                    shape = ran.shape = _of_any_type(ran, shape, bound)
                    try:
                        _run_statements(ran, conn, shape, view, bound)
                    except _Failed:
                        if conn.is_executor:  # its transaction may have ended with the first
                            raise first from None
                        raise
                ran.ended = True
        except (ConnectionFailed, StatementFailed) as fault:
            if not ran.ended:  # else the close outlasted the call's deadline: the rows are read
                raise _Failed(fault.error) from None
        if ran.ended:
            return shape


def _check_binding(conn: WarehouseConnection, shape: _Shape) -> None:
    rendered = (render_statement(s.tree, shape.loaded.warehouse) for s in shape.built.statements)
    if not conn.binds_parameters and any(r.parameters for r in rendered):
        raise _Unbound


def _read_loads(ran: _Ran, conn: WarehouseConnection, shape: _Shape) -> WarehouseError | None:
    """The covered days of the call's models, read into ``ran.dates``. A read that fails leaves
    every one of them unknown, is listed in ``missed`` and gives its error."""
    from semantic_rails._warehouse_errors import StatementFailed

    loaded, loads = shape.loaded, shape.loads
    assert loads is not None
    models = dated_by_loads(loaded, shape.routed)
    names = _names(loads.tree)
    ran.loads_sent = True
    try:
        got = conn.run(
            render_statement(loads.tree, loaded.warehouse),
            purpose="coverage",
            column_count=len(names),
            columns=names,
        )
    except StatementFailed as fault:
        ran.dates = read_load_dates(loaded, models, names, (), text_days=False)
        ran.missed["coverage"] = fault.error.kind
        return fault.error
    ran.dates = read_load_dates(loaded, models, names, got.rows, text_days=conn.is_executor)
    if ran.dates.unknown:
        ran.missed["coverage"] = "unusable_dates"
    return None


def _with_days(ran: _Ran, shape: _Shape, bound: BoundView | None) -> _Shape:
    """The call written again with the covered days read; the package itself is not changed."""
    assert ran.dates is not None
    if not ran.dates.covered:
        return shape
    dated = _compiled(
        with_load_dates(shape.package, ran.dates),
        shape.raw,
        shape.routed,
        shape.now,
        bound,
        shape.view_echo,
    )
    if isinstance(dated, Refusal):
        raise _Refused(dated)
    return dated


def _of_any_type(ran: _Ran, shape: _Shape, bound: BoundView | None) -> _Shape:
    """The call written again with ``bounds_of_any_type``, and nothing of its first run kept."""
    ran.rows.clear()
    ran.sent.clear()
    again = _compiled(
        bounds_of_any_type(shape.package),
        shape.raw,
        shape.routed,
        shape.now,
        bound,
        shape.view_echo,
    )
    if isinstance(again, Refusal):
        raise _Refused(again)
    return again


def _dated_for_export(
    ran: _Ran,
    shape: _Shape,
    connection: object,
    timeout_s: float | None,
    query_tag: str | None,
    bound: BoundView | None,
) -> _Shape:
    """An export's call written with the covered days, read on a connection of their own."""
    from semantic_rails._connection import no_connection_error, opened
    from semantic_rails._warehouse_errors import ConnectionFailed, StatementFailed

    try:
        with opened(
            shape.package,
            connection,
            timeout_s=timeout_s,
            query_tag=query_tag,
            time_zone=shape.loaded.timezone,
        ) as conn:
            if conn is None:
                raise _Failed(no_connection_error())
            _read_loads(ran, conn, shape)
    except (ConnectionFailed, StatementFailed) as fault:
        if ran.dates is None:
            raise _Failed(fault.error) from None
    return replace(_with_days(ran, shape, bound), loads_read=True)


def _run_statements(
    ran: _Ran,
    conn: WarehouseConnection,
    shape: _Shape,
    view: CallerView | None,
    bound: BoundView | None,
) -> None:
    """Every statement in order. The row count runs only when the page does not hold every row. A
    statement's values are its placeholders' values, from the view, sent apart from its text; on
    a connection that binds nothing no statement of the call is sent. Once the page is read, a
    statement that fails is a check not measured, and so is each one the checks' time, or the
    connection, does not last for."""
    from semantic_rails._view_slots import values_for, written_values
    from semantic_rails._warehouse_errors import StatementFailed, StatementLimited

    loaded, built, call = shape.loaded, shape.built, shape.call
    faults = LiteralFaults(loaded, shape.routed, shape.now, view, bound)
    rendered_all = [render_statement(s.tree, loaded.warehouse) for s in built.statements]
    if not conn.binds_parameters and any(r.parameters for r in rendered_all):
        raise _Unbound
    try:
        bound_values = [
            () if view is None else values_for(view, rendered.parameters)
            for rendered in rendered_all
        ]
    except Exception:  # noqa: BLE001 - a slot the view cannot fill: nothing is sent
        raise _Unbound from None
    try:
        refusal = faults.before(conn)
    except StatementFailed as fault:
        raise _Failed(fault.error, conditioned=True) from None
    if refusal is not None:
        raise _Refused(refusal)
    conn.numbers = {}  # a call written again reads its types again
    page_rows = 0
    until = 0.0  # the warehouse time of the call at which its checks stop
    for index, statement in enumerate(built.statements):
        check = _check(statement)
        if check == "rows_total" and not _needs_count(call, page_rows):
            continue
        if check == "column_summaries" and (
            read := None if conn.is_executor else _read_summaries(loaded, call, built, ran)
        ):
            ran.rows[index] = read
            continue
        if check and (reason := _not_sent(conn, until)):
            ran.missed.setdefault(check, reason)
            continue
        names = _names(statement.tree)
        kept = None
        if "unmatched" in statement.purposes:
            kept = _kept_checks.look_up(
                conn, rendered_all[index], bound_values[index], loaded.timezone
            )
            if kept is not None and kept.rows is not None:
                ran.remembered.add(index)
                ran.rows[index] = (names, kept.rows)
                continue
        ran.sent.add(index)
        try:
            got = conn.run(
                rendered_all[index],
                bound_values[index],
                purpose=_purpose(statement) or "answer",
                column_count=len(names) or None,
                columns=names or None,
                limit_s=until - conn.seconds if check else None,
            )
        except StatementFailed as fault:
            if loaded.warehouse == "clickhouse" and CLICKHOUSE_OUT_OF_DAYS in (
                fault.error.message or ""
            ):
                raise _OutOfDays from None
            if check:
                limited = isinstance(fault, StatementLimited)
                ran.missed.setdefault(check, "out_of_time" if limited else fault.error.kind)
                continue
            conditioned = reads_conditioned(loaded, statement.tree, bound)
            if no_bound(loaded, fault.error):
                raise _NoBound(fault.error, conditioned=conditioned) from None
            if refusal := faults.of_error(conn, fault.error):
                raise _Refused(refusal) from None
            raise _Failed(fault.error, conditioned=conditioned) from None
        if "comparison_types" in statement.purposes:
            from semantic_rails._comparison_types import beside_numbers, probe_problem

            try:
                problem = probe_problem(got.rows, names, written_values(view, statement))
            except ValueError:
                raise _Failed(
                    WarehouseError(kind="warehouse_error", message=UNREADABLE_VALUE, code=None)
                ) from None
            if problem:
                raise _Refused(problem)
            conn.numbers = beside_numbers(names, got.rows[0], statement.written)
        ran.rows[index] = (names, got.rows)
        if kept is not None and _kept_checks.steady(conn, kept, statement.tree):
            ran.to_keep[index] = kept
        if "page" in statement.purposes:
            page_rows = len(got.rows)
            until = conn.seconds + max(_checks_s(loaded.warehouse), got.seconds)


def _read_summaries(
    loaded: LoadedPackage, call: ParsedCall, built: StatementSet, ran: _Ran
) -> _Rows | None:
    """The one row of ``column_summaries`` read from the page, when the page holds every row of
    the answer and the statement would say nothing more: with a grain it counts the periods with
    no rows, for a total it asks whether the source has any, and under ``show`` it reads columns
    the page leaves out. None when the statement has to run."""
    keys = len(built.governed_names) - len(call.metrics)
    if not keys or call.show is not None or (call.time and call.time.grain):
        return None
    page = next(i for i, s in enumerate(built.statements) if "page" in s.purposes)
    rows = ran.rows[page][1]
    if call.offset or len(rows) >= call.limit:
        return None
    row = local_summaries(loaded.warehouse, rows, keys, len(built.governed_names))
    return None if row is None else (tuple(row), (tuple(row.values()),))


def _not_sent(conn: WarehouseConnection, until: float) -> NotMeasuredReason | None:
    """Why a check cannot be sent any more, or None: the call's time or the checks' own is over,
    or the connection closed after an earlier check failed."""
    if conn.time_left <= 0:
        return "timeout"
    if conn.seconds >= until:
        return "out_of_time"
    return None if conn.usable else "connection_failed"


def reads_conditioned(loaded: LoadedPackage, tree: Any, bound: BoundView | None) -> bool:
    """Whether a statement reads a table that a row condition of the caller's view restricts.
    A tree whose tables cannot be read is taken to read one."""
    if bound is None or not bound.conditions:
        return False
    from semantic_rails.lineage import physical_lineage

    def qualified(table: str) -> str:
        return table if "." in table else f"{loaded.schema}.{table}"

    restricted = {qualified(loaded.models[c.model].table) for c in bound.conditions}
    try:
        return bool(restricted & set(physical_lineage(tree)))
    except Exception:  # noqa: BLE001 - when in doubt, the warehouse's words are withheld
        return True


def message_withheld(result: QueryResult) -> QueryResult:
    """`warehouse_error.message` null with the reason `withheld_from_caller`, exactly as under
    `sees_sql` false, the other fields as they are."""
    error = result.warehouse_error
    if error is None or error.message is None:
        return result
    reasons = {**result.null_reasons, "warehouse_error.message": "withheld_from_caller"}
    return result.model_copy(
        update={
            "warehouse_error": error.model_copy(update={"message": None}),
            "null_reasons": reasons,
        }
    )


def _needs_count(call: ParsedCall, page_rows: int) -> bool:
    """Whether the page leaves rows_total unknown: it is full, or empty past the first row."""
    if page_rows >= call.limit:
        return True
    return page_rows == 0 and call.offset > 0


# ---------------------------------------------------------------- the reply
@dataclass
class _Shape:
    package: Package
    loaded: LoadedPackage
    raw: Call
    routed: RoutedCall
    built: StatementSet
    now: dt.datetime
    lineage: Any
    view_echo: dict[str, Any] | None
    loads: Statement | None = None  # what reads the covered days of the models dated by loads
    loads_read: bool = False  # it was run, whatever it gave

    @cached_property
    def _undated(self) -> frozenset[str]:
        """The models whose covered days are in the loads table and not known: on a dry run, or
        when the table gave none that can be used."""
        models = self.loaded.models
        read = dated_by_loads(self.loaded, self.routed)
        return frozenset(name for name in read if models[name].as_of is None)

    @cached_property
    def _coverage_paths(self) -> tuple[str, ...]:
        """The reply's fields the loads table would have filled."""
        if not self._undated:
            return ()
        loads = self.loaded.loads
        paths = COVERAGE_THROUGH + (COVERAGE_FROM if loads and loads.from_ else ())
        if self._asked_by_time:
            return paths
        models = [self.loaded.models[m.model] for m in answer_measures(self.loaded, self.routed)]
        every = bool(models) and all(model.as_of or model.from_loads for model in models)
        unread = (
            {"time.coverage_from"} if every else {"time.coverage_from", "time.coverage_through"}
        )
        return tuple(p for p in paths if p not in unread)

    @cached_property
    def _reads_balance_days(self) -> bool:
        """Whether a run tells the last day of every measure of the call by its closing day
        (``last_balance_day``)."""
        read = {
            each.alias
            for statement in self.built.statements
            if "unmatched" in statement.purposes
            for each in getattr(statement.tree, "select", ())
        }
        checks = enumerate(unmatched_checks(self.loaded, self.routed))
        found = {check.measure for index, check in checks if f"u{index}_last" in read}
        return bool(found) and found == {m.name for m in self.routed.measures}

    def _declares_coverage(self) -> bool:
        """Whether a model of the call states its covered days, known or not: they then say how
        far the answer is filled, and the last row does not."""
        routed = (*self.routed.measures, *((self.routed.listing,) if self.routed.listing else ()))
        models = [self.loaded.models[measure.model] for measure in routed]
        return any(model.as_of is not None or model.from_loads for model in models)

    def may_read_no_coverage(self, formula: Any, period: dt.date | None = None) -> bool:
        """Whether a count can be blank because the days it reads are not covered: those of one
        ``period`` of the answer, or else of the whole window. They are not when they end before
        its table's first covered day, or start after the last one that the loads table gives; when
        the window starts after a last day of any kind and ``include_empty`` lists a group with no
        row; or, for a table the call reads anywhere, when its covered days are not known. A count
        that is blank anywhere else cannot be read."""
        time = self.call.time
        if self._undated or time is None:
            return bool(self._undated)
        opens = time.start.first_day if time.start else dt.date.min
        closes = time.end.last_day if time.end else dt.date.max

        def first_day(day: dt.date) -> dt.date:
            """That of the answer's period that holds ``day``."""
            return _period_start(time.grain or "day", day, self.loaded.week_start)

        for measure in self._measures_of(formula):
            if measure.clock is None or measure.window_applied is False:
                continue
            model = self.loaded.models[measure.model]
            begins, ends = model.covered_from, model.as_of
            before = begins is not None and (
                closes < begins or (period is not None and period < first_day(begins))
            )
            after = ends is not None and opens > ends and self.routed.members is not None
            late = (ends is not None and model.from_loads) and (
                opens > ends or (period is not None and period > first_day(ends))
            )
            if before or after or late:
                return True
        return False

    @property
    def call(self) -> ParsedCall:
        return self.routed.call

    @cached_property
    def _asked_by_time(self) -> bool:
        time = self.call.time
        return time is not None and (time.start is not None or time.grain is not None)

    def _past(self, moment: Any) -> bool:
        """Whether a clock's value, a day or a wall time in the package's `timezone`, is at or
        before now."""
        now = self.now.astimezone(ZoneInfo(self.loaded.timezone))
        if isinstance(moment, str):
            try:
                moment = dt.datetime.fromisoformat(moment)
            except ValueError:
                return False
        if not isinstance(moment, dt.datetime):
            return isinstance(moment, dt.date) and moment <= now.date()
        wall = moment if moment.tzinfo is None else moment.astimezone(now.tzinfo)
        return wall.replace(tzinfo=None) <= now.replace(tzinfo=None)

    @cached_property
    def _routed_by_name(self) -> dict[str, RoutedMeasure]:
        return {m.name: m for m in self.routed.measures}

    @cached_property
    def _metric_trees(self) -> dict[str, Any]:
        return {name: metric.tree for name, metric in self.loaded.metrics.items()}

    # ------------------------------------------------------------ the whole reply
    def reply(self, ran: _Ran | None, remembered: frozenset[int] = frozenset()) -> QueryResult:
        """The reply of a run, or of none. `remembered` are the statements a run that failed had
        answered from held rows; a run's own are in `ran`."""
        remembered = remembered if ran is None else frozenset(ran.remembered)
        call = self.call
        loaded = self.loaded
        verdict = "composed" if any(m.composed for m in call.metrics) else "defined"
        statements = self.built.statements
        got = _Read(self, ran)
        time = self._time(got)
        columns = self._columns(got, time)
        for_entries = self._for(got, time)
        rows = got.page_rows(columns)
        rows_total = got.rows_total()
        next_offset = None
        if rows is not None:
            # A full page whose rows could not be counted may have more after it.
            following = call.offset + call.limit
            more = bool(rows) if rows_total is None else following < rows_total
            next_offset = following if more else None
        sql = render_statement(self.built.answer, loaded.warehouse).sql
        also = []
        sql_remembered = []
        for index, statement in enumerate(statements):
            purpose = _purpose(statement)
            if purpose is None:
                continue
            if ran is not None and index not in ran.sent | remembered:
                continue
            text = render_statement(statement.tree, loaded.warehouse).sql
            if index in remembered:  # not sent by this call, so never among those that ran
                sql_remembered.append({"for": purpose, "sql": text})
                continue
            also.append((_ALSO.index(purpose), index, {"for": purpose, "sql": text}))
        sql_also = [entry for _, _, entry in sorted(also, key=lambda item: item[:2])]
        if self.loads is not None and (ran is None or ran.loads_sent):
            text = render_statement(self.loads.tree, loaded.warehouse).sql
            sql_also.append({"for": "coverage", "sql": text})
        null_reasons: dict[str, str] = {}
        if ran is None:
            null_reasons = dict(
                run_null_reasons(
                    columns,
                    time,
                    for_entries,
                    "dry_run",
                    ungrouped_total=bool(call.metrics and not call.by),
                    balance_days=self._reads_balance_days,
                    coverage=self._coverage_paths,
                )
            )
        result = QueryResult.model_validate(
            {
                "verdict": verdict,
                "reason": None,
                "message": _MESSAGES[verdict]
                + (
                    _DATES_NOT_READ if ran is None and self._undated and not self.loads_read else ""
                ),
                "subject": None,
                "computed": self._computed(),
                "package": self.package.name,
                "revision": self.package.revision,
                "columns": [c.model_dump(mode="json") for c in columns],
                "rows": rows,
                "rows_total": rows_total,
                "offset": call.offset,
                "limit": call.limit,
                "next_offset": next_offset,
                "order": self._order(),
                "column_summaries": got.summaries(columns),
                "time": time.model_dump(mode="json", by_alias=True),
                "for": [f.model_dump(mode="json") for f in for_entries],
                "unmatched": got.unmatched(),
                "not_measured": got.not_measured(),
                "routing": [entry.model_dump(mode="json") for entry in self.routed.routing],
                "composed_columns": [c.model_dump(mode="json") for c in self._composed()],
                "options": [],
                "closest": [],
                "instead": [],
                "errors": [],
                "not_permitted": None,
                "warehouse_error": None,
                "definitions_used": [d.model_dump(mode="json") for d in self._definitions()],
                "tables_read": self.lineage.tables_read,
                "physical_lineage": self._lineage(),
                "sql": sql,
                "sql_also": sql_also,
                "sql_remembered": sql_remembered,
                "caller_view": self.view_echo,
                "dry_run": ran is None,
                "statement_sent": ran is not None,
                "null_reasons": null_reasons,
            }
        )
        if result.not_measured:
            total = bool(call.metrics and not call.by)
            result = unmeasured_null_reasons(
                result,
                ungrouped_total=total,
                balance_days=self._reads_balance_days,
                coverage=self._coverage_paths,
            )
        if self.view_echo is not None and not self.view_echo["sees_sql"]:
            return withhold_from_caller(result)
        return result

    def _computed(self) -> str:
        """What was computed, in call words: `emails_sent by account.plan`; a listing,
        `distinct account.plan`."""
        return _what_computed(self.call, self._key_names())

    def _key_names(self) -> list[str]:
        call = self.call
        names: list[str] = [] if call.time is None or call.time.grain is None else [call.time.grain]
        count = len(names)
        names += list(self.built.governed_names[count : count + len(call.by)])
        return names

    def _order(self) -> list[str]:
        """The order applied: the call's entries as `<column> asc|desc`; with no order in the
        call, the grouping columns."""
        keys = self._key_names()
        written = {
            print_tree(r): name
            for r, name in zip(
                self.call.by, keys[-len(self.call.by) :] if self.call.by else [], strict=False
            )
        }
        out: list[str] = []
        for entry in self.call.order:
            column = written.get(entry.column, entry.column)
            out.append(f"{column} {'desc' if entry.descending else 'asc'}")
        if not out:
            out = [f"{name} asc" for name in keys]
        return out

    # ------------------------------------------------------------ columns
    def _columns(self, got: _Read, time: ResultTime) -> list[Column]:
        call = self.call
        out: list[Column] = []
        keys = self._key_names()
        grain = None if call.time is None else call.time.grain
        earlier = self._lists_earlier_rows(got, time)
        for index, name in enumerate(keys):
            if grain is not None and index == 0:
                out.append(TimeColumn(name=name, kind="time", type="date", grain=grain))
            else:
                kind = got.type_of(index) or got.named_type(index)
                out.append(GroupColumn(name=name, kind="group", type=kind))
        for offset, metric in enumerate(call.metrics):
            out.append(self._value_column(metric, len(keys) + offset, got, earlier))
        if call.show is not None:
            by_name = {column.name: column for column in out}
            return [by_name[name] for name in self.built.column_names]
        return out

    def _value_column(
        self,
        metric: ParsedMetric,
        index: int,
        got: _Read,
        earlier: tuple[bool, bool],
    ) -> ValueColumn:
        formula = metric.formula
        measures = self._measures_of(formula)
        call = self.call
        grain = None if call.time is None else call.time.grain
        fixed = self._fixed_type(formula)
        kind = got.type_of(index) or fixed or got.type_of_input(formula) or got.named_type(index)
        addable = self._addable(formula, earlier)
        if any(addable) and self._one_side_blank(metric, got):
            addable = (False, False)
        marks: list[Literal["overlapping_groups", "window_not_applied", "snapshot"]] = []
        if any(self._overlapping(r) for m in measures for r in m.readings if r.place == "by"):
            marks.append("overlapping_groups")
        if any(m.window_applied is False for m in measures if m.name not in self._converted_only):
            marks.append("window_not_applied")
        snapshot = self._snapshot_measure(formula)
        own_balance = self._own_balance(formula)
        if snapshot is not None:
            marks.append("snapshot")
        across_groups = None if not call.by else addable[0] and "overlapping_groups" not in marks
        across_periods = None if grain is None else addable[1] and not self._blank_before(formula)
        per = self._per(formula)
        per_value = None
        if per is not None:
            per_value = PerMembers(of=per, members=got.members(metric.name))
        clock = next((m.clock for m in measures if m.clock is not None), None)
        return ValueColumn(
            name=metric.name,
            kind="value",
            basis="composed" if metric.composed else "defined",
            definition=None if metric.composed else metric.name,
            type=kind,
            unit=self._formula_unit(formula),
            clock=clock,
            computed_over=self._computed_over(formula),
            per=per_value,
            may_be_added_up=MayBeAddedUp(
                across_groups=across_groups, across_periods=across_periods
            ),
            total=got.total(metric.name, kind),
            read_on=None if own_balance is None else got.read_on(own_balance),
            marks=marks,
        )

    def _unit(self, name: str) -> str | None:
        if name in self.loaded.measures:
            return self.loaded.measures[name].unit
        metric = self.loaded.metrics.get(name)
        return None if metric is None else metric.unit

    def _overlapping(self, reading: Any) -> bool:
        """Whether one counted row may stand in more than one group of this reading: an any()
        step, or a dated table looked up on the way, where two versions may cover one moment
        (`overlapping_groups`)."""
        if reading.overlapping:
            return True
        hops = () if reading.way is None else reading.way.hops
        if any(h.dated for h in hops):
            return True
        supplier = self.loaded.models.get(reading.supplier)
        return reading.reads == "attribute" and supplier is not None and supplier.valid is not None

    def _lineage(self) -> dict[str, dict[str, list[str]]]:
        """Physical lineage with, for each value column, the keys on the way to each group column:
        a group column that reads an entity's or a role's key is itself
        such a key, so every value column is fed by what feeds it."""
        lineage = {name: dict(tables) for name, tables in self.lineage.physical_lineage.items()}
        keys = self._key_names()
        by = list(self.call.by)
        names = set(self.loaded.graph.entities)
        names |= {k.role for d in self.loaded.models.values() for k in d.keys if k.role}
        group_keys = [
            column
            for reference, column in zip(by, keys[len(keys) - len(by) :], strict=True)
            if not reference.steps[-1].any and reference.steps[-1].name in names
        ]
        for metric in self.call.metrics:
            fed = lineage.get(metric.name)
            if fed is None:
                continue
            for column in group_keys:
                for table, read in lineage.get(column, {}).items():
                    fed[table] = sorted(set(fed.get(table, [])) | set(read))
        return lineage

    def _formula_unit(self, node: Any, _seen: frozenset[str] = frozenset()) -> str | None:
        """A formula's unit: the definition's own label, and with none what its formula gives. A
        unit carries through a `where`, a statistic, a time function and `at`, and through `+`
        and `-` of operands with the same unit, never through `*`, `/`, a share, a rank or a
        conversion."""
        if isinstance(node, MetricLine):
            return node.unit or self._formula_unit(node.formula, _seen)
        if isinstance(node, NameRef):
            unit = self._unit(node.name)
            if unit is None and node.name in self.loaded.metrics and node.name not in _seen:
                return self._formula_unit(self.loaded.metrics[node.name].tree, _seen | {node.name})
            return unit
        if isinstance(node, Statistic | TimeFunction | At):
            return self._formula_unit(node.input, _seen)
        if isinstance(node, Negative):
            return self._formula_unit(node.operand, _seen)
        if isinstance(node, Arithmetic) and node.op in ("+", "-"):
            left = self._formula_unit(node.left, _seen)
            return left if left == self._formula_unit(node.right, _seen) else None
        return None

    def _expanded(self, formula: Any) -> Any:
        """A metric read through its own formula, until a formula that is not a metric's name."""
        seen: set[str] = set()
        while (
            isinstance(formula, NameRef)
            and formula.name in self.loaded.metrics
            and formula.name not in seen
        ):
            seen.add(formula.name)
            formula = self.loaded.metrics[formula.name].tree
            if isinstance(formula, MetricLine):
                formula = formula.formula
        return formula

    def _measures_of(self, formula: Any) -> list[RoutedMeasure]:
        """The routed measures a column reads, in order: its measures, and a composed count's own."""
        routed = self._routed_by_name
        names = [n for n in self._names_in(formula) if n in routed]
        for node in _walk(formula, self.loaded):
            if isinstance(node, DistinctCount):
                name = print_tree(node)
                if name in routed and name not in names:
                    names.append(name)
                anchor = self._anchor(name)
                if anchor is not None and anchor not in names:
                    names.append(anchor)
        return [routed[n] for n in names]

    @cached_property
    def _anchors_by_model(self) -> dict[str, str]:
        anchors: dict[str, str] = {}
        for measure in self.routed.measures:
            if measure.name in self.loaded.measures:
                anchors.setdefault(measure.model, measure.name)
        return anchors

    def _anchor(self, composed: str) -> str | None:
        """The listed measure whose table anchors a composed count."""
        own = self._routed_by_name.get(composed)
        return self._anchors_by_model.get(own.model) if own is not None else None

    def _names_in(self, formula: Any) -> list[str]:
        metrics = self._metric_trees
        return [n for n in names_in(formula, metrics) if n in self.loaded.measures]

    @cached_property
    def _converted_only(self) -> set[str]:
        """Measures read only as the converted side of a conversion."""
        converted: set[str] = set()
        plain: set[str] = set()
        for metric in self.call.metrics:
            for node in _walk(metric.formula, self.loaded):
                if isinstance(node, Conversion):
                    converted.add(node.converted)
                    plain.add(node.base)
                elif isinstance(node, NameRef) and node.name in self.loaded.measures:
                    plain.add(node.name)
        return converted - plain

    def _fixed_type(self, formula: Any) -> ColumnType | None:
        """The type a definition fixes with no warehouse: a count is an integer; a quotient, a
        share and a conversion a float."""
        node = self._expanded(formula)
        if isinstance(node, NameRef):
            measure = self.loaded.measures.get(node.name)
            if measure is None:
                return None
            return "integer" if measure.tree.function in ("count", "count_distinct") else None
        if isinstance(node, Extremum):
            return None
        if isinstance(node, DistinctCount | Rank):
            return "integer"
        if isinstance(node, Conversion | Share):
            return "float"
        if isinstance(node, Arithmetic):
            if node.op == "/":
                return "float"
            left, right = self._fixed_type(node.left), self._fixed_type(node.right)
            if node.op in ("+", "-") and left == right == "integer":
                return "integer"
            return None
        if isinstance(node, Negative):
            return self._fixed_type(node.operand)
        if isinstance(node, TimeFunction | At):
            return self._fixed_type(node.input)
        return None

    def _lists_earlier_rows(self, got: _Read, time: ResultTime) -> tuple[bool, bool]:
        """Whether the answer lists each group, and each period, that `previous` finds rows for.
        A fill with zero lists them up to the last day its tables are known to hold: past it the
        fill stops, and can drop a group or a period with earlier rows only. Without a fill a
        period needs rows of its own. On a dry run, whether it can."""
        filled = time.empty_periods.fill == "zero"
        if got.ran is None:
            return filled, filled or not self.call.by
        grain = None if self.call.time is None else self.call.time.grain
        if grain is None:
            return False, False
        window = got.window_periods(grain)
        if not filled:
            return False, not self.call.by and bool(window) and got.lists_all(window)
        through = time.coverage_through if self._declares_coverage() else time.data_through
        if through is None:
            return False, False
        end = _period_start(grain, through, self.loaded.week_start)
        last = got.latest_period()
        groups = got.answer_empty() if last is None else last <= end
        return groups, bool(window) and window[-1] <= end

    def _addable(self, formula: Any, earlier: tuple[bool, bool]) -> tuple[bool, bool]:
        """Whether a column may be added up across groups and across periods, from its
        definition and, for `previous`, from the groups and periods the answer lists
        (``earlier``, of ``_lists_earlier_rows``)."""
        node = self._expanded(formula)
        if isinstance(node, NameRef):
            measure = self.loaded.measures.get(node.name)
            if measure is None:
                return False, False
            return measure.governance.across_groups, measure.governance.across_periods
        if isinstance(node, Negative):
            return self._addable(node.operand, earlier)
        if isinstance(node, Arithmetic):
            left = self._addable(node.left, earlier)
            right = self._addable(node.right, earlier)
            if node.op in ("+", "-"):
                # A side that is blank for a group blanks the row, while the total keeps the other.
                whole = not self._may_read_blank(node)
                return whole and left[0] and right[0], whole and left[1] and right[1]
            if isinstance(node.right, Lit):
                return left if node.op in ("*", "/") else (False, False)
            if isinstance(node.left, Lit) and node.op == "*":
                return right
            return False, False
        if isinstance(node, TimeFunction):
            inner = self._addable(node.input, earlier)
            if node.function == "previous":
                return inner[0] and earlier[0], inner[1] and earlier[1]
            return inner[0], False
        return False, False

    def _may_read_blank(self, formula: Any) -> bool:
        """Whether a measure under a formula reads blank, not 0, where no row of it matched."""
        measures = [self.loaded.measures[name] for name in self._names_in(formula)]
        if any(m.model in self._undated for m in measures):
            return True
        return any(
            m.empty == "blank" or (m.empty is None and m.tree.function in ("last", "first"))
            for m in measures
        )

    def _blank_before(self, formula: Any) -> bool:
        """Whether an answer period can lie before the first covered day of one of its measures.
        It is blank there, while the total counts every row of the window: those of a measure
        beside it that is covered, and any the table holds of days before its coverage."""
        time = self.call.time
        if time is None or time.grain is None:
            return False
        starts = [self.loaded.models[m.model].covered_from for m in self._measures_of(formula)]
        latest = max((day for day in starts if day is not None), default=None)
        if latest is None:
            return False
        if time.start is None:
            return True
        week_start = self.loaded.week_start
        return _period_start(time.grain, time.start.first_day, week_start) < _period_start(
            time.grain, latest, week_start
        )

    def _one_side_blank(self, metric: ParsedMetric, got: _Read) -> bool:
        """Whether a row of a sum or a difference may be blank for one of its sides, whose other
        side the total still counts. The definitions do not say where a stored amount is blank,
        so the rows are read; where not all of them can be, a row may be."""
        nodes = [self._expanded(node) for node in _walk(metric.formula, self.loaded)]
        if got.ran is None or not any(
            isinstance(node, Arithmetic) and node.op in ("+", "-") for node in nodes
        ):
            return False
        measures = [self.loaded.measures[name] for name in self._names_in(metric.formula)]
        earlier = any(isinstance(n, TimeFunction) and n.function == "previous" for n in nodes)
        if not earlier and all(m.tree.function in ("count", "count_distinct") for m in measures):
            return False  # a count is never blank, but there may be no earlier one
        sides = self._sides(metric.formula)
        if len(sides) == 1 and not isinstance(next(iter(sides)), TimeFunction):
            return False  # one measure, blank on both sides at once
        columns = {self._expanded(m.formula): m.name for m in self.call.metrics}
        return got.one_side_blank(metric.name, [columns.get(side) for side in sides])

    def _sides(self, formula: Any) -> set[Any]:
        """What a formula adds, subtracts and scales, each once."""
        node = self._expanded(formula)
        if isinstance(node, Negative):
            return self._sides(node.operand)
        if isinstance(node, Arithmetic):
            return self._sides(node.left) | self._sides(node.right)
        return set() if isinstance(node, Lit) else {node}

    def _computed_over(
        self, formula: Any
    ) -> Literal["period", "window", "to_date", "all_time", "earlier_period"]:
        for node in _walk(formula, self.loaded):
            if isinstance(node, Share | At | Rank):
                return "window"
            if isinstance(node, TimeFunction):
                if node.function == "previous":
                    return "earlier_period"
                if node.function == "running" and node.over_all_time:
                    return "all_time"
                return "to_date"
        time = self.call.time
        return "period" if time is not None and time.grain is not None else "window"

    def _per(self, formula: Any) -> str | None:
        node = self._expanded(formula)
        if isinstance(node, Statistic) and node.per is not None:
            return node.per if isinstance(node.per, str) else print_tree(node.per)
        return None

    def _snapshot_measure(self, formula: Any) -> RoutedMeasure | None:
        """The snapshot measure a column reads on each period's closing day, if any."""
        for measure in self._measures_of(formula):
            if self.loaded.models[measure.model].snapshot is not None:
                return measure
        return None

    def _own_balance(self, formula: Any) -> RoutedMeasure | None:
        """The snapshot measure a column reads in the period of its row, if any. What `previous`
        reads is left out: its closing days are an earlier period's, and are not measured."""
        node = self._expanded(formula)
        if isinstance(node, TimeFunction) and node.function == "previous":
            return None
        below = _children(node)
        if not below:
            return self._snapshot_measure(node)
        return next((m for m in map(self._own_balance, below) if m is not None), None)

    # ------------------------------------------------------------ time
    def _time(self, got: _Read) -> ResultTime:
        call = self.call
        raw = self.raw.time
        time = call.time
        first = None if time is None or time.start is None else time.start.first_day
        last = None if time is None or time.end is None else time.end.last_day
        grain = None if time is None else time.grain
        fill = (time.fill if time is not None else None) or self.loaded.empty_periods
        set_by: Literal["call", "package", "default"] = (
            "call"
            if time is not None and time.fill is not None
            else self.loaded.empty_periods_set_by
        )
        asked = self._asked_by_time
        balances = (
            {} if asked else {m.name: got.last_balance_day(m.name) for m in self.routed.measures}
        )
        if None in balances.values():  # a day for some of them would read as the call's
            balances = {}
        measures = [self._measure_time(m, got, balances.get(m.name)) for m in self.routed.measures]
        listed = self.routed.listing
        if listed is not None and (
            listed.moments
            or self.loaded.models[listed.model].as_of
            or self.loaded.models[listed.model].from_loads
        ):
            measures.append(self._measure_time(listed, got))
        dated = [m.data_through for m in measures if m.data_through is not None]
        # with one source's day not measured, the earliest of the others could be too late
        data_through = min(dated) if dated and not got.missed("data_through") else None
        declarations = {m.declared_through for m in measures}
        as_of = None
        if not asked:
            if listed is not None:
                as_of = self.loaded.models[listed.model].as_of
            elif len(declarations) == 1:
                as_of = next(iter(declarations))
        coverage = covered_from = None
        through = data_through
        names = {m.name for m in answer_measures(self.loaded, self.routed) if m.clock}
        today = self.now.astimezone(ZoneInfo(self.loaded.timezone)).date()

        def through_of(chosen: set[str]) -> dict[str, dt.date | None]:
            return {
                m.measure: m.effective_through(today)
                for route, m in zip(self.routed.measures, measures, strict=False)
                if route.name in chosen and route.clock and route.window_applied is not False
            }

        bounds = marked = through_of(names)
        if grain is None:
            # A total's mark also covers a conversion's matches and a cohort counted over
            # the window.
            also = {m.name for m in answer_measures(self.loaded, self.routed, converted=True)}
            for entry in for_entries(self.loaded, call):
                if entry.scope in (None, "window"):
                    # its own name too: an any() entry's count is no measure of the package
                    also.update((entry.measure, *self._names_in(NameRef(entry.measure))))
            marked = through_of(names | also)
        if asked and self._declares_coverage():
            if bounds and None not in bounds.values() and not self._undated:
                coverage = min(day for day in bounds.values() if day is not None)
            through = coverage
        elif self._declares_coverage() and not self._undated:
            # every row counts, whatever its clock, so each table's own day does
            counted = {m.name for m in answer_measures(self.loaded, self.routed)}
            days = [
                m.effective_through(today)
                for route, m in zip(self.routed.measures, measures, strict=False)
                if route.name in counted
            ]
            coverage = None if None in days else min(filter(None, days), default=None)
        read = {m.name for m in answer_measures(self.loaded, self.routed, converted=True)}
        starts = {
            m.measure: m.declared_from
            for route, m in zip(self.routed.measures, measures, strict=False)
            if route.name in read
            and route.clock
            and route.window_applied is not False
            and m.declared_from is not None
        }
        if asked:
            covered_from = max(starts.values(), default=None)
        late = {m.measure: _row_not_covered(m, last) for m in measures if m.measure in bounds}
        if grain is not None and through is not None and through not in marked.values():
            # a table that only a cohort reads ends first
            marked = marked | {m.measure: through for m in measures if m.data_through == through}
        partial = got.partial_periods(first, last, grain, through, marked, starts, late)
        omitted, filled = got.empty_periods(fill, first, last, grain, through)
        return ResultTime.model_validate(
            {
                "from": None if raw is None else raw.from_,
                "to": None if raw is None else raw.to,
                "grain": grain,
                "clock": None if raw is None else raw.clock,
                "fill": None if raw is None else raw.fill,
                "first_day": first,
                "last_day": last,
                "timezone": self.loaded.timezone,
                "now": self.now,
                "data_through": data_through,
                "as_of": as_of,
                "coverage_through": coverage,
                "coverage_from": covered_from,
                "partial_periods": partial,
                "empty_periods": EmptyPeriods(
                    fill=fill, set_by=set_by, omitted=omitted, filled=filled
                ),
                "measures": measures,
            }
        )

    def _measure_time(
        self, measure: RoutedMeasure, got: _Read, balance_day: dt.date | None = None
    ) -> MeasureTime:
        window_applied = measure.window_applied
        if window_applied is not None and measure.name in self._converted_only:
            window_applied = False  # the converted side is read past it
        # a listing (no measure name) counts nothing, so no statement reads its last row
        dated = measure.clock is not None and bool(measure.name)
        through = got.data_through(measure.name) or balance_day if dated else None
        model = self.loaded.models[measure.model]
        declared = model.as_of
        # A listing can carry its model's declaration without using a clock to read its rows.
        clock = measure.clock if measure.name or measure.moments else None
        return MeasureTime(
            measure=self._shown(measure.name),
            declared_through=declared,
            declared_from=model.covered_from,
            coverage_model=measure.model if declared is not None or model.from_loads else None,
            clock=clock,
            clock_set_by=measure.clock_set_by if clock else None,
            window_applied=window_applied,
            data_through=through,
            data_through_from=None if through is None else "last_row",
            moments=[
                Moment(reads=m.reads, moment=m.moment, clock=m.clock, text=_moment_text(m))
                for m in measure.moments
            ],
        )

    def _shown(self, name: str) -> str:
        """A composed count, min or max is reported under its column's own name, or by what it counts where
        a measure the call reads has that name (an internal one, which leaves its name free)."""
        if not name.startswith(("count_distinct(", "min(", "max(")):
            return name
        read = {measure.name for measure in self.routed.measures}
        for metric in self.call.metrics:
            for node in _walk(metric.formula, self.loaded):
                if isinstance(node, DistinctCount) and print_tree(node) == name:
                    return name if metric.name in read else metric.name
        return name

    # ------------------------------------------------------------ for
    def _for(self, got: _Read, result_time: ResultTime) -> list[ForResult]:
        """The call's entries, then each for: entry of a metric the call reads, which states its
        scope as the call's form does, in the order of the statement that counts them."""
        out = []
        call = self.call
        time = call.time
        has_window = time is not None and time.start is not None
        grain = None if time is None else time.grain
        raw = self.raw.for_
        routed = self._routed_by_name
        for index, entry in enumerate(for_entries(self.loaded, call)):
            sent = raw[index] if index < len(call.for_) and index < len(raw) else None
            scope_word, text = _scope(entry.scope, time, has_window)
            names = self._names_in(NameRef(entry.measure))
            if isinstance(entry, AnyEntry):
                names = [entry.measure]
            clock = next((routed[n].clock for n in names if n in routed and routed[n].clock), None)
            per_period = entry.scope is None and grain is not None
            known = not any(n in routed and routed[n].model in self._undated for n in names)
            out.append(
                ForResult(
                    entry=sent if sent is not None else print_tree(entry),
                    entity=entry.entity,
                    measure=entry.measure,
                    measure_where=None if entry.where is None else print_tree(entry.where),
                    comparison=f"{entry.op} {entry.number}",
                    scope=scope_word,
                    scope_text=text,
                    clock=clock,
                    passing=got.passing(index, per_period, result_time, known=known),
                    of=got.for_of(index),
                )
            )
        return out

    # ------------------------------------------------------------ composed columns, definitions
    def _composed(self) -> list[ComposedColumn]:
        metrics = self._metric_trees
        texts: dict[str, str] = {}
        for name, defined in self.loaded.metrics.items():
            texts.setdefault(defined.text, name)
        out = []
        for metric in self.call.metrics:
            if not metric.composed:
                continue
            expr = print_tree(metric.formula)
            out.append(
                ComposedColumn(
                    name=metric.name,
                    expr=expr,
                    base_definitions=list(names_in(metric.formula, metrics)),
                    same_as_metric=texts.get(expr),
                )
            )
        return out

    def _definitions(self) -> list[DefinitionUsed]:
        """Every definition the answer read, in the order the call names them, each followed by
        its inputs; then each for entry's measure; then each link travelled."""
        loaded = self.loaded
        metrics = self._metric_trees
        names: dict[str, None] = {}
        for metric in (*self.call.metrics, *self.call.order_metrics):
            if not metric.composed:
                names.setdefault(metric.name)
            for name in names_in(metric.formula, metrics):
                names.setdefault(name)
            for name in self._metric_for_measures(metric.formula):
                names.setdefault(name)
        for entry in self.call.for_:
            names.setdefault(entry.measure)
            for name in names_in(NameRef(entry.measure), metrics):
                names.setdefault(name)
        out: list[DefinitionUsed] = []
        for name in names:
            if name in loaded.measures:
                m = loaded.measures[name]
                out.append(
                    DefinitionUsed(
                        name=name,
                        kind="measure",
                        expr=m.text,
                        internal=m.internal,
                        business_owner=m.business_owner,
                        technical_owner=m.technical_owner,
                    )
                )
            elif name in loaded.metrics:
                defined = loaded.metrics[name]
                expr = defined.text if defined.unit is None else f"{defined.text} as {defined.unit}"
                out.append(
                    DefinitionUsed(
                        name=name,
                        kind="metric",
                        expr=expr,
                        internal=defined.internal,
                        business_owner=defined.business_owner,
                        technical_owner=defined.technical_owner,
                    )
                )
        for link in self._links():
            out.append(DefinitionUsed(name=link, kind="link", expr=None, internal=False))
        return out

    def _metric_for_measures(self, formula: Any) -> list[str]:
        out: list[str] = []
        metrics = self._metric_trees
        for name in names_in(formula, metrics):
            metric = self.loaded.metrics.get(name)
            if metric is None:
                continue
            for entry in metric.for_:
                out.append(entry.measure)
                out += list(names_in(NameRef(entry.measure), metrics))
        return out

    def _links(self) -> list[str]:
        found: dict[str, None] = {}
        listed = self.routed.listing
        for measure in (*self.routed.measures, *(() if listed is None else (listed,))):
            for reading in measure.readings:
                if reading.way is None:
                    continue
                hops = reading.way.hops
                for before, hop in zip(hops, hops[1:], strict=False):
                    if hop.kind not in ("many_to_one", "one_to_one", "any"):
                        continue
                    for link in self.loaded.graph.links:
                        if link.model == hop.model and {link.source, link.target} == {
                            before.entity,
                            hop.entity,
                        }:
                            found.setdefault(f"{link.source} {link.arrow} {link.target}")
                            break
        for entry in self.call.for_:  # the link by which an any() entry finds the members
            if isinstance(entry, AnyEntry):
                pair = {entry.entity, entry.member}
                for link in self.loaded.graph.links:
                    if link.model == entry.model and {link.source, link.target} == pair:
                        found.setdefault(f"{link.source} {link.arrow} {link.target}")
        return list(found)


def _one_per_filter(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One filter_untested entry per filter and step: two references of one entry that break on
    one step count the same rows once. The merged entry keeps the
    larger count, which is right because a row is untested on a step when the chain broke
    there, whichever reference of the entry reads through it: both references break on the same
    rows, so both counts are of one set of rows and are equal unless a count is blank."""
    out: list[dict[str, Any]] = []
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for entry in entries:
        if entry["case"] != "filter_untested":
            out.append(entry)
            continue
        key = (entry["measure"], entry["step"], entry["filter"])
        if key in seen:
            kept = seen[key]
            kept["rows"] = max(kept["rows"] or 0, entry["rows"] or 0)
            continue
        seen[key] = entry
        out.append(entry)
    return out


def _purpose(
    statement: Statement,
) -> (
    Literal[
        "rows_total",
        "total",
        "data_through",
        "unmatched",
        "column_summaries",
        "comparison_types",
        "computed_values",
        "coverage",
    ]
    | None
):
    if "page" in statement.purposes or "answer" in statement.purposes:
        return None
    for purpose in _ALSO:
        if purpose in statement.purposes:
            return purpose
    return None


def _check(statement: Statement) -> Check | None:
    """The check a statement is, or None for the page and for the statements run before it, which
    the call cannot answer without."""
    if _names(statement.tree) == FOR_COLUMNS:
        return "for"
    purpose = _purpose(statement)
    if purpose == "comparison_types" or purpose == "computed_values":
        return None
    return purpose


def _walk(formula: Any, loaded: LoadedPackage, opened: tuple[str, ...] = ()) -> Iterator[Any]:
    """Every node of a formula, a metric read through its own formula."""
    yield formula
    if isinstance(formula, MetricLine):
        yield from _walk(formula.formula, loaded, opened)
    elif isinstance(formula, NameRef):
        metric = loaded.metrics.get(formula.name)
        if metric is not None and formula.name not in opened:
            yield from _walk(metric.tree, loaded, (*opened, formula.name))
    elif isinstance(formula, Statistic | TimeFunction | Share | At | Rank):
        yield from _walk(formula.input, loaded, opened)
    elif isinstance(formula, Arithmetic):
        yield from _walk(formula.left, loaded, opened)
        yield from _walk(formula.right, loaded, opened)
    elif isinstance(formula, Negative):
        yield from _walk(formula.operand, loaded, opened)


def _moment_text(moment: Any) -> str:
    if moment.moment == "row_time":
        return f"as of each row's {moment.clock}"
    if moment.moment == "period_closing_day":
        return "as of each period's closing day"
    if moment.moment == "member_time":
        return f"as of each member's {moment.clock}"
    return "as of now"


def _scope(scope: Any, time: Any, has_window: bool) -> tuple[str, str]:
    """A for entry's scope and the words the reply prints for it."""
    if scope == "all_time":
        return "all_time", "counted over all time"
    if scope == "window":
        if has_window:
            return (
                "window",
                f"counted across the window, {time.start.first_day} to {time.end.last_day}",
            )
        return "window", "counted across the window (the call has no window)"
    if scope is not None:  # a period of its own
        return scope.text, f"counted over {scope.first_day} to {scope.last_day}"
    if not has_window:
        if time is not None and time.grain is not None:
            return "period", f"counted in each row's own {time.grain}"
        return "all_time", "counted over all time (the call has no window)"
    if time.grain is not None:
        return "period", f"counted in each row's own {time.grain}"
    return "period", (f"counted across the window, {time.start.first_day} to {time.end.last_day}")


# ---------------------------------------------------------------- reading the warehouse's rows
def _cell(value: Any, *, period: bool = False) -> Any:
    """One value as the reply holds it: a decimal as a string, a float JSON cannot hold (NaN, an
    infinity) as its name, a date in ISO form, a time column's value as its period's first day."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, float | Decimal):
        return format(Decimal(value), "f")
    if isinstance(value, dt.datetime):
        if period:
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(value)


def _kind(value: Any) -> ColumnType | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, Decimal):
        return "decimal"
    if isinstance(value, float):
        return "float"
    if isinstance(value, dt.datetime):
        return "timestamp"
    if isinstance(value, dt.date):
        return "date"
    return "string"


def _day(value: Any) -> dt.date | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            raise Unreadable from None
    return None


def _int(value: Any) -> int | None:
    return None if value is None else whole(value)


class Unreadable(Exception):
    """A value a statement returned that the engine cannot read as the count or the day it
    stands for: never a crash. The page's fails the call; a check's costs that check."""


UNREADABLE_VALUE = (
    "A value the warehouse returned could not be read: a count is a whole number and a day a "
    "date, a timestamp or ISO text."
)


def whole(value: Any) -> int:
    """A count as returned: a whole number, or a finite number or text that is one; anything
    else is `Unreadable`, never truncated."""
    if isinstance(value, bool) or value is None:
        raise Unreadable
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    digits = value.strip().removeprefix("-") if isinstance(value, str) else ""
    if digits.isascii() and digits.isdigit():
        return int(value)
    raise Unreadable


def _counted(found: Mapping[str, Any], name: str) -> int:
    """A count of the unmatched statement: a blank (a sum over no rows) is 0; a column the
    statement does not have is a fault, never read as 0."""
    if name not in found:
        raise Unreadable
    return _int(found[name]) or 0


# A warehouse's name of a type, read in lower case with Nullable(...) and LowCardinality(...)
# taken off, to one of the seven words of ``ColumnType``; any other type is text.
_TYPE_WORDS: tuple[tuple[tuple[str, ...], ColumnType], ...] = (
    (("bool",), "boolean"),
    (("decimal", "numeric", "money"), "decimal"),
    (("double", "float", "real"), "float"),
    (("timestamp", "datetime"), "timestamp"),
    (("date",), "date"),
    (
        (
            "int", "bigint", "smallint", "tinyint", "hugeint", "uint", "ubigint", "usmallint",
            "utinyint", "uhugeint", "oid",
        ),
        "integer",
    ),
)  # fmt: skip


def _type_word(name: str) -> ColumnType:
    """The word for a warehouse's name of a type. A list, an array, a map, a struct, a tuple and
    an interval are text, whatever they hold."""
    word = name.strip().lower()
    unwrapped = None
    while unwrapped != word:  # Nullable and LowCardinality, in either order
        unwrapped = word
        for wrapper in ("nullable(", "lowcardinality("):
            if word.startswith(wrapper) and word.endswith(")"):
                word = word[len(wrapper) : -1].strip()
    base = word.split("(")[0].strip()
    if "[" in word or base.startswith("interval"):
        return "string"
    for starts, kind in _TYPE_WORDS:
        if base.startswith(starts):
            return kind
    return "string"


P = ParamSpec("P")
R = TypeVar("R")


def _reads(check: Check) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Mark a reading of a check's rows, so a value it cannot read costs that check alone."""

    def marked(read: Callable[P, R]) -> Callable[P, R]:
        @wraps(read)
        def reading(*args: P.args, **kwargs: P.kwargs) -> R:
            try:
                return read(*args, **kwargs)
            except Unreadable:
                raise _UnreadableCheck(check) from None

        return reading

    return marked


@dataclass
class _Read:
    """The rows of the statements that ran, read by purpose; on a dry run every reading is
    null."""

    shape: _Shape
    ran: _Ran | None

    def missed(self, *checks: Check) -> bool:
        """Whether one of the checks has a statement that gave nothing."""
        return self.ran is not None and any(check in self.ran.missed for check in checks)

    def not_measured(self) -> list[dict[str, Any]]:
        missed = {} if self.ran is None else self.ran.missed
        return [
            NotMeasured(check=check, reason=missed[check]).model_dump(mode="json")
            for check in get_args(Check)
            if check in missed
        ]

    def _of(self, purpose: str) -> list[tuple[Statement, tuple[str, ...], Sequence[Any]]]:
        if self.ran is None:
            return []
        out: list[tuple[Statement, tuple[str, ...], Sequence[Any]]] = []
        for index, statement in enumerate(self.shape.built.statements):
            if purpose in statement.purposes and index in self.ran.rows:
                names, rows = self.ran.rows[index]
                out.append((statement, names, rows))
        return out

    def _page(self) -> Sequence[tuple[Any, ...]] | None:
        found = self._of("page")
        return None if not found else found[0][2]

    def page_rows(self, columns: Sequence[Column]) -> list[list[Any]] | None:
        rows = self._page()
        if rows is None:
            return None
        periods = [isinstance(c, TimeColumn) for c in columns]
        width = len(columns)
        counts = {i for i, c in enumerate(columns) if self._counted_column(c.name, composed=True)}
        formulas = self._formulas_by_name

        def may_be_blank(index: int, row: tuple[Any, ...]) -> bool:
            period = _day(row[periods.index(True)]) if True in periods else None
            return self.shape.may_read_no_coverage(formulas[columns[index].name], period)

        return [
            [
                whole(v)
                if i in counts and not (v is None and may_be_blank(i, row))
                else _cell(v, period=periods[i])
                for i, v in enumerate(row[:width])
            ]
            for row in rows
        ]

    @cached_property
    def _formulas_by_name(self) -> dict[str, Any]:
        formulas: dict[str, Any] = {}
        for metric in self.shape.call.metrics:
            formulas.setdefault(metric.name, metric.formula)
        return formulas

    def _counted_column(self, name: str, *, composed: bool = False) -> bool:
        """A value column that is a count or a distinct count measure as defined (with
        ``composed``, a composed ``count_distinct(x)`` too): a COUNT, which reads 0 over no rows
        and is never blank, so a blank one is a value the engine cannot read and fails the call."""
        formula = self._formulas_by_name.get(name)
        if composed and isinstance(formula, DistinctCount):
            return not isinstance(formula, Extremum)
        if not isinstance(formula, NameRef):
            return False
        measure = self.shape.loaded.measures.get(formula.name)
        return measure is not None and measure.tree.function in ("count", "count_distinct")

    @cached_property
    def _page_positions(self) -> dict[str, int]:
        return {name: i for i, name in enumerate(self.shape.built.column_names)}

    def type_of(self, index: int) -> ColumnType | None:
        """A column's type, from its values; when every value is blank, from the name the
        warehouse gives its type (one of seven words on a run)."""
        rows = self._page()
        if rows is None:
            return None
        position = self._page_positions.get(self.shape.built.governed_names[index])
        if position is not None:
            for row in rows:
                if position < len(row) and row[position] is not None:
                    return _kind(row[position])
        summary = self._summary_row
        if summary is not None:
            for key in (f"c{index}_min", f"c{index}_max"):
                if summary.get(key) is not None:
                    return _kind(summary[key])
        return None

    @cached_property
    def _input_types(self) -> dict[Any, ColumnType]:
        """First observed type per expanded formula, in the order its columns were requested."""
        types: dict[Any, ColumnType] = {}
        if self.ran is not None:
            start = len(self.shape._key_names())
            for index, metric in enumerate(self.shape.call.metrics, start):
                kind = self.type_of(index)
                if kind is not None:
                    types.setdefault(self.shape._expanded(metric.formula), kind)
        return types

    def type_of_input(self, formula: Any) -> ColumnType | None:
        """A blank time-function column can take its input's type from another result column."""
        node = self.shape._expanded(formula)
        while isinstance(node, TimeFunction | Negative):
            node = node.input if isinstance(node, TimeFunction) else node.operand
        return self._input_types.get(node)

    def named_type(self, index: int) -> ColumnType | None:
        """A column's type from the name the warehouse gives the column's type, read with no
        row: for an answer with no row or a column whose every value is
        blank."""
        if self._page() is None:
            return None
        summary = self._summary_row
        named = None if summary is None else summary.get(f"c{index}_type")
        return _type_word(named) if isinstance(named, str) else None

    @_reads("rows_total")
    def rows_total(self) -> int | None:
        rows = self._page()
        if rows is None or self.missed("rows_total"):
            return None
        counted = self._of("rows_total")
        if counted:
            return whole(counted[0][2][0][0]) if counted[0][2] else 0
        call = self.shape.call
        return call.offset + len(rows) if rows else 0

    def _one_row(self, purpose: str) -> dict[str, Any] | None:
        found = self._of(purpose)
        if not found:
            return None
        _, names, rows = found[0]
        if not rows:
            return {}
        return dict(zip(names, rows[0], strict=False))

    @cached_property
    def _summary_row(self) -> dict[str, Any] | None:
        return self._one_row("column_summaries")

    @_reads("column_summaries")
    def latest_period(self) -> dt.date | None:
        """The latest period across the whole answer (from column_summaries), if measured."""
        row = self._summary_row
        if row is None or self.missed("column_summaries"):
            return None
        return _day(row.get("c0_max"))

    @_reads("column_summaries")
    def answer_empty(self) -> bool:
        """Whether column_summaries confirmed that the answer has zero rows."""
        row = self._summary_row
        if row is None or self.missed("column_summaries") or row.get("c0_values") is None:
            return False
        return whole(row.get("c0_values")) == 0

    @_reads("column_summaries")
    def summaries(self, columns: Sequence[Column]) -> dict[str, Any] | None:
        row = self._summary_row
        if row is None:
            return None
        out: dict[str, Any] = {}
        positions = {name: i for i, name in enumerate(self.shape.built.governed_names)}
        for column in columns:
            i = positions[column.name]
            ordered = column.type in ("integer", "decimal", "float", "date", "timestamp")
            is_value = isinstance(column, ValueColumn)
            values = None if is_value else whole(row.get(f"c{i}_values"))
            low = row.get(f"c{i}_min") if ordered else None
            high = row.get(f"c{i}_max") if ordered else None
            numeric = column.type in ("integer", "decimal", "float")
            median = row.get(f"c{i}_median") if is_value and numeric else None
            if is_value and column.type == "decimal" and median is not None:
                median = Decimal(str(median))
            period = isinstance(column, TimeColumn)
            out[column.name] = ColumnSummary(
                values=values,
                min=_cell(low, period=period),
                max=_cell(high, period=period),
                median=_cell(median),
            ).model_dump(mode="json")
        return out

    @cached_property
    def _total_rows(self) -> list[tuple[set[str], dict[str, Any]]]:
        return [
            (set(statement.about), dict(zip(names, rows[0], strict=False)))
            for statement, names, rows in self._of("total")
            if rows
        ]

    @_reads("total")
    def total(self, name: str, kind: ColumnType | None) -> Any:
        for about, row in self._total_rows:
            if name in about:
                value = row.get(name)
                if self._counted_column(name):
                    if value is None and self.shape.may_read_no_coverage(
                        self._formulas_by_name[name]
                    ):
                        return None
                    return whole(value)
                if kind == "decimal" and isinstance(value, float):
                    value = Decimal(str(value))
                return _cell(value)
        return None

    @_reads("total")
    def members(self, name: str) -> int | None:
        for _, row in self._total_rows:
            key = f"{name}#members"
            if key in row:
                return _int(row[key]) or 0
        return None

    @_reads("data_through")
    def data_through(self, measure: str) -> dt.date | None:
        for statement, names, rows in self._of("data_through"):
            if measure in statement.about:
                if not rows:
                    return None
                return _day(dict(zip(names, rows[0], strict=False)).get("data_through"))
        return None

    @_reads("unmatched")
    def last_balance_day(self, measure: str) -> dt.date | None:
        """The day of the last row of a snapshot's table, in a call with no window and no grain:
        the count of its closing day reads every row the caller sees. None when a condition on
        the clock left rows out, or when a row is dated after now: the last one before now was
        then not read."""
        for index, check in enumerate(self._checks()):
            if check.case == "snapshot_missing" and check.measure == measure:
                for _, names, rows in self._of("unmatched"):
                    if f"u{index}_last" in names and rows:
                        last = dict(zip(names, rows[0], strict=False))[f"u{index}_last"]
                        return _day(last) if self.shape._past(last) else None
        return None

    # ------------------------------------------------------------ unmatched
    def _checks(self) -> tuple[UnmatchedCheck, ...]:
        return unmatched_checks(self.shape.loaded, self.shape.routed)

    @_reads("unmatched")
    def unmatched(self) -> list[dict[str, Any]] | None:
        if self.ran is None:  # a listing checks no lookup: its list is empty, run or not
            return [] if self.shape.routed.listing is not None else None
        if self.missed("unmatched"):  # the counts that did come back would read as all of them
            return None
        found: dict[str, Any] = {}
        snapshots: dict[int, list[dict[str, Any]]] = {}
        for _, names, rows in self._of("unmatched"):
            if names == FOR_COLUMNS:
                continue
            snapshot_index = next(
                (
                    int(n[1:].split("_")[0])
                    for n in names
                    if n.endswith("_period") or n.endswith("_of")
                ),
                None,
            )
            if snapshot_index is not None and any(n.endswith("_of") for n in names):
                snapshots[snapshot_index] = [dict(zip(names, row, strict=False)) for row in rows]
                continue
            if rows:
                found.update(dict(zip(names, rows[0], strict=False)))
        out: list[dict[str, Any]] = []
        shape = self.shape
        grain = shape.call.time.grain if shape.call.time is not None else None
        for index, check in enumerate(self._checks()):
            measure = shape._shown(check.measure)
            if check.case == "snapshot_missing":
                gaps = self._gaps(check.measure)
                entries: dict[dt.date | None, dict[str, Any]] = {}
                for row in snapshots.get(index, []):
                    period = _day(row.get(f"u{index}_period")) if grain is not None else None
                    entries[period] = Unmatched(
                        measure=measure,
                        step=check.step,
                        case=check.case,
                        rows=None,
                        keys=_int(row.get(f"u{index}_keys")) or 0,
                        filter=None,
                        period=period,
                        day=_day(row.get(f"u{index}_day")),
                        of=_int(row.get(f"u{index}_of")) or 0,
                        gaps=gaps,
                    ).model_dump(mode="json")
                # a period of the window in which the snapshot's table has no row (none at all,
                # or none a where on its clock keeps) has its entry too, with no closing day
                # and nothing to find: one entry per period
                for period in self.window_periods(grain):
                    entries.setdefault(
                        period,
                        Unmatched(
                            measure=measure,
                            step=check.step,
                            case=check.case,
                            rows=None,
                            keys=0,
                            filter=None,
                            period=period,
                            day=None,
                            of=0,
                            gaps=gaps,
                        ).model_dump(mode="json"),
                    )
                out += [entries[p] for p in sorted(entries, key=lambda p: (p is None, p))]
                continue
            keyed = check.case in ("no_member", "no_version", "two_versions")
            out.append(
                Unmatched(
                    measure=measure,
                    step=check.step,
                    case=check.case,
                    rows=_counted(found, f"u{index}_rows"),
                    keys=_counted(found, f"u{index}_keys") if keyed else None,
                    filter=None if check.filter is None else self._sent(check.filter),
                    period=None,
                    day=None,
                    of=None,
                    gaps=None,
                ).model_dump(mode="json")
            )
        return _one_per_filter(out)

    def window_periods(self, grain: str | None) -> list[dt.date]:
        """The periods of a grouped call's named window (none when it is not grouped by time or
        either end of the window is open)."""
        time = self.shape.call.time
        if grain is None or time is None or time.start is None or time.end is None:
            return []
        first, last = time.start.first_day, time.end.last_day
        return _periods(grain, first, last, self.shape.loaded.week_start)

    def lists_all(self, periods: Sequence[dt.date]) -> bool:
        """Whether each of these periods has a row in the answer."""
        listed = self._pairs()
        return all(period in listed for period in periods)

    def one_side_blank(self, name: str, sides: Sequence[str | None]) -> bool:
        """Whether a row of the value column ``name`` may be blank where not all of its ``sides``
        are: columns beside it, None for a side with no column. Yes when the page does not hold
        every row, or `having` may have hidden one."""
        call, page = self.shape.call, self._page()
        if page is None or call.having or call.offset or self.rows_total() != len(page):
            return True
        at = self._page_positions.get(name)
        if at is None:
            return False  # `show` leaves the column out of the reply
        blank = [row for row in page if row[at] is None]
        if not blank:
            return False
        totals = [row[name] for about, row in self._total_rows if name in about and name in row]
        if len(blank) == len(page):
            return totals != [None]  # blank in every row and in all: nothing is left out
        # With periods and groups the total of one period may be blank beside its rows.
        one_axis = not call.by or call.time is None or call.time.grain is None
        beside = [None if side is None else self._page_positions.get(side) for side in sides]
        if not one_axis or not totals or totals[0] is None:
            return True
        return any(i is None or row[i] is not None for i in beside for row in blank)

    def _sent(self, reference: str) -> str:
        """The `where` or `for` entry, as the call sent it, that reads a reference (a
        filter_untested entry names the filter as sent)."""
        call, raw = self.shape.call, self.shape.raw
        for condition, text in zip(call.where, raw.where, strict=True):
            if any(print_tree(r) == reference for r in references_in(condition)):
                return text
        for entry, text in zip(call.for_, raw.for_, strict=True):
            inside = [] if entry.where is None else references_in(entry.where)
            if entry.entity == reference or any(print_tree(r) == reference for r in inside):
                return text
        return reference

    def _gaps(self, measure: str) -> Literal["none", "carry_forward"]:
        loaded = self.shape.loaded
        defn = loaded.measures.get(measure)
        if defn is not None and defn.gaps is not None:
            return defn.gaps
        routed = next((m for m in self.shape.routed.measures if m.name == measure), None)
        if routed is not None:
            snapshot = loaded.models[routed.model].snapshot
            if snapshot is not None and snapshot.gaps is not None:
                return snapshot.gaps
        return loaded.snapshot_gaps

    @_reads("unmatched")
    def read_on(self, measure: RoutedMeasure) -> list[ReadOnDay] | None:
        shape = self.shape
        time = shape.call.time
        grain = None if time is None else time.grain
        first = None if time is None or time.start is None else time.start.first_day
        last = None if time is None or time.end is None else time.end.last_day
        if self.ran is None:
            if first is None or last is None:
                return None
            if grain is None:
                return [ReadOnDay(period=first, day=last)]
            return [
                ReadOnDay(period=p, day=min(_period_end(grain, p), last))
                for p in _periods(grain, first, last, shape.loaded.week_start)
            ]
        for index, check in enumerate(self._checks()):
            if check.case == "snapshot_missing" and check.measure == measure.name:
                rows = None
                for _, names, found in self._of("unmatched"):
                    if f"u{index}_of" in names:
                        rows = [dict(zip(names, row, strict=False)) for row in found]
                if rows is None:  # not measured
                    return None
                out = []
                for row in rows:
                    day = _day(row.get(f"u{index}_day"))
                    if day is None:
                        continue
                    period = (
                        _day(row.get(f"u{index}_period")) if grain is not None else (first or day)
                    )
                    if period is not None:
                        out.append(ReadOnDay(period=period, day=day))
                return out
        return None

    # ------------------------------------------------------------ time
    def partial_periods(
        self,
        first: dt.date | None,
        last: dt.date | None,
        grain: str | None,
        data_through: dt.date | None,
        bounds: Mapping[str, dt.date | None],
        starts: Mapping[str, dt.date],
        late: Mapping[str, dt.date | None],
    ) -> list[PartialPeriod] | None:
        """The periods not wholly covered: cut by the window, past the last covered day of a measure
        (``bounds``), holding a last row that is not covered (``late``), or begun before the first
        covered day of a measure (``starts``). Null when a check they rest on is not measured: a
        list would read as every such period."""
        if self.ran is None:
            return None
        if (first is not None or grain is not None) and self.missed("data_through", "coverage"):
            return None
        sources = not self.shape.call.by if grain is None else first is None
        if sources and self.missed("column_summaries"):
            return None
        week_start = self.shape.loaded.week_start
        out: list[PartialPeriod] = []
        if grain is None:
            summary = self._summary_row or {}
            groups = coverage_sources(answer_measures(self.shape.loaded, self.shape.routed))
            for reason in ("empty_source", "before_first_row"):
                affected = [
                    self.shape._shown(m.name)
                    for index, measures in enumerate(groups)
                    if summary.get(f"coverage{index}") == reason
                    for m in measures
                ]
                if affected:
                    out.append(PartialPeriod(period=first, why=reason, measures=affected))
            if first is not None or last is not None:
                begun = [name for name, day in starts.items() if first is None or first < day]
                if begun:
                    out.append(PartialPeriod(period=first, why="before_coverage", measures=begun))
            if first is None:
                return out or None
            if last is not None:
                affected = [name for name, day in bounds.items() if day is not None and day < last]
                if affected:
                    out.append(
                        PartialPeriod(period=first, why="data_not_through", measures=affected)
                    )
            return out
        # The period that holds the first covered day of a measure is partial, and so is that of its
        # last. With no window they may come after data_through, which another table ends: the
        # answer then has them if they have rows.
        days = [day for day in (*starts.values(), *bounds.values(), *late.values()) if day]
        edges = {day: _period_start(grain, day, week_start) for day in days}
        with_rows = self._pairs() if edges and first is None else {}
        candidates = {period for period in edges.values() if period in with_rows}
        span = self._answer_span(first, last, grain, data_through)
        if span is not None:
            start, end_day = span
            # Beside them, only the first period and the last can be.
            candidates |= {start, _period_start(grain, end_day, week_start)}
            candidates |= {period for day, period in edges.items() if start <= day <= end_day}
        for period in sorted(candidates):
            end = _period_end(grain, period)
            # a Sunday week read from 0001-01-01 began the day before (see _period_start)
            early = grain == "week" and week_start == "sunday" and period == dt.date.min
            short = [
                name
                for name, day in bounds.items()
                if (day and period <= day < end)
                or ((row := late.get(name)) and period <= row <= end)
            ]
            if (first is not None and (period < first or early)) or (
                last is not None and end > last
            ):
                out.append(PartialPeriod(period=period, why="window_cuts_it"))
            elif short:
                affected = short if len(short) < len(bounds) else []  # none named: every measure
                out.append(PartialPeriod(period=period, why="data_not_through", measures=affected))
            opens = period if first is None else max(period, first)
            closes = end if last is None else min(end, last)
            begun = [name for name, day in starts.items() if opens < day <= closes]
            if begun:
                out.append(PartialPeriod(period=period, why="before_coverage", measures=begun))
        return out

    @_reads("column_summaries")
    def _pairs(self) -> dict[dt.date, int]:
        """The (group, period) pairs that have rows, counted per period, from the summaries."""
        found = self._of("column_summaries")
        if not found:
            return {}
        _, names, rows = found[0]
        out: dict[dt.date, int] = {}
        for row in rows:
            values = dict(zip(names, row, strict=False))
            period = _day(values.get("e_period"))
            if period is not None:
                out[period] = out.get(period, 0) + (_int(values.get("e_rows")) or 0)
        return out

    def _answer_span(
        self, first: dt.date | None, last: dt.date | None, grain: str, data_through: dt.date | None
    ) -> tuple[dt.date, dt.date] | None:
        """The periods the answer counts over, as the first day of the first and the last day
        the last one holds: the window's, or with no window, from the first period that has a
        row to the period of data_through."""
        week_start = self.shape.loaded.week_start
        if first is not None and last is not None:
            return _period_start(grain, first, week_start), last
        pairs = self._pairs()
        if not pairs or data_through is None:
            return None
        return _period_start(grain, min(pairs), week_start), data_through

    def _answer_periods(
        self, first: dt.date | None, last: dt.date | None, grain: str, data_through: dt.date | None
    ) -> list[dt.date] | None:
        """Every period of ``_answer_span``, in order."""
        span = self._answer_span(first, last, grain, data_through)
        if span is None:
            return None
        return _periods(grain, span[0], span[1], self.shape.loaded.week_start)

    @_reads("column_summaries")
    def empty_periods(
        self,
        fill: str,
        first: dt.date | None,
        last: dt.date | None,
        grain: str | None,
        data_through: dt.date | None,
    ) -> tuple[int | None, int | None]:
        """How many empty periods (or group and period pairs) were omitted and how many filled.
        Each count is over its own range, less the pairs that have rows in that range: under none
        every period the answer counts over; under zero, filled up to data_through's period and
        omitted after it."""
        if self.ran is None or grain is None or self.missed("column_summaries"):
            return None, None
        if self.missed("data_through") and (fill == "zero" or first is None):
            return None, None  # the range counted over ends at that day
        if self.missed("coverage") and first is None:
            return None, None  # nor is it known where declared coverage ends
        summary = self._summary_row or {}
        grouped = len(self.shape.call.by) > 0
        groups = (_int(summary.get("e_groups")) or 0) if grouped else 1
        span = self._answer_span(first, last, grain, data_through)
        if span is None:
            return 0, 0
        start, end_day = span
        pairs = self._pairs()
        week_start = self.shape.loaded.week_start
        end = _period_start(grain, end_day, week_start)
        through = None if data_through is None else _period_start(grain, data_through, week_start)

        def empty(low: dt.date | None, high: dt.date | None) -> int:
            # the empty pairs of the periods from low to high, both held; none when low is None
            if low is None or high is None or low > high:
                return 0
            had = sum(n for p, n in pairs.items() if low <= p <= high)
            return max(groups * _period_count(grain, low, high) - had, 0)

        if fill == "zero":
            following = None if through is None else _following(grain, through, week_start)
            after = (
                start if through is None else None if following is None else max(start, following)
            )
            # the filled rows the answer shows, counted after having
            shown = _int(summary.get("e_filled"))
            if shown is None:
                upto = None if through is None else min(through, end)
                shown = empty(start, upto)
            return empty(after, end), shown
        return empty(start, end), 0

    # ------------------------------------------------------------ for
    def _for_rows(self, index: int) -> list[dict[str, Any]]:
        """The rows of the statement that counts the for entries, for one entry."""
        out: list[dict[str, Any]] = []
        for _, names, rows in self._of("unmatched"):
            if names == FOR_COLUMNS:
                found = [dict(zip(names, row, strict=True)) for row in rows]
                out += [row for row in found if _int(row["for_entry"]) == index]
        return out

    @_reads("for")
    def for_of(self, index: int) -> int | None:
        """How many entities there are to pass: the members, null with no member table."""
        for row in self._for_rows(index):
            if _int(row["for_part"]) == MEMBERS:
                return _int(row["for_count"]) or 0
        return None

    @_reads("for")
    def passing(
        self, index: int, per_period: bool, time: ResultTime, *, known: bool
    ) -> list[ForPassing] | None:
        """How many entities pass, per period of the window in order, or once with period
        null; where an entity with no row passes, the members less those that fail. ``known``:
        the covered days of the tables the entry counts are; else a 0 may be rows not loaded."""
        rows = self._for_rows(index)
        whole = next(
            (r for r in rows if r["for_start"] is None and _int(r["for_part"]) != MEMBERS), None
        )
        if whole is None:
            return None
        part = _int(whole["for_part"])
        of = self.for_of(index)
        if part == FAILING and of is None:
            return None
        if (
            per_period
            and time.first_day is None
            and self.missed("data_through", "column_summaries", "coverage")
        ):
            return None  # the periods with nobody to pass are not known
        if not known and (per_period or (part != FAILING and not _int(whole["for_count"]))):
            return None

        def passed(count: Any) -> int:
            counted = _int(count) or 0
            return max((of or 0) - counted, 0) if part == FAILING else counted

        if not per_period:
            return [ForPassing(period=None, entities=passed(whole["for_count"]))]
        counts: dict[dt.date, Any] = {}
        for row in rows:
            day = _day(row["for_start"])
            if day is not None and _int(row["for_part"]) == part:
                counts[day] = row["for_count"]
        assert time.grain is not None
        declares = self.shape._declares_coverage()
        through = time.coverage_through if declares else time.data_through
        periods = self._answer_periods(
            time.first_day, time.last_day, time.grain, through
        ) or sorted(counts)
        return [ForPassing(period=p, entities=passed(counts.get(p))) for p in periods]


# ---------------------------------------------------------------- the calendar
def _row_not_covered(m: MeasureTime, last: dt.date | None) -> dt.date | None:
    """The day of a measure's last row up to ``last``, if it comes after the last day declared: one
    that is still loading, or whose load is not recorded yet."""
    if m.declared_through is None or m.data_through is None:
        return None
    day = m.data_through if last is None else min(m.data_through, last)
    return day if day > m.declared_through else None


def _period_start(grain: str, day: dt.date, week_start: str) -> dt.date:
    """The first day of the period of ``grain`` that holds ``day``. A week that begins before
    the first day a date can hold (a Sunday week holding 0001-01-01) is read from that day."""
    if grain == "day":
        return day
    if grain == "week":
        back = day.weekday() if week_start == "monday" else (day.weekday() + 1) % 7
        return max(day - dt.timedelta(days=min(back, (day - dt.date.min).days)), dt.date.min)
    months = _MONTHS[grain]
    return dt.date(day.year, (day.month - 1) // months * months + 1, 1)


def _next_period(grain: str, day: dt.date) -> dt.date:
    if grain == "day":
        return day + dt.timedelta(days=1)
    if grain == "week":
        return day + dt.timedelta(days=7)
    months = day.year * 12 + day.month - 1 + _MONTHS[grain]
    year, month = divmod(months, 12)
    return dt.date(year, month + 1, 1)


def _period_end(grain: str, start: dt.date) -> dt.date:
    try:
        return _next_period(grain, start) - dt.timedelta(days=1)
    except (OverflowError, ValueError):
        return dt.date.max


def _following(grain: str, start: dt.date, week_start: str) -> dt.date | None:
    """The first day of the period after the one that starts on ``start``; None after the last
    day a date can hold."""
    try:
        return _period_start(grain, _next_period(grain, start), week_start)
    except (OverflowError, ValueError):
        return None


def _period_count(grain: str, low: dt.date, high: dt.date) -> int:
    """How many periods of ``grain`` run from the one starting on ``low`` to the one starting on
    ``high``, both held, counted without listing them."""
    if grain == "day":
        return (high - low).days + 1
    if grain == "week":
        return (high - low).days // 7 + 1 + (1 if (high - low).days % 7 else 0)
    months = _MONTHS[grain]
    apart = (high.year * 12 + high.month) - (low.year * 12 + low.month)
    return apart // months + 1


def _periods(grain: str, first: dt.date, last: dt.date, week_start: str) -> list[dt.date]:
    """The first day of every period of ``grain`` from the one holding ``first`` to the one
    holding ``last``."""
    out: list[dt.date] = []
    day = _period_start(grain, first, week_start)
    while day <= last:
        out.append(day)
        following = _following(grain, day, week_start)
        if following is None:
            break
        day = following
    return out


__all__ = ["answer"]
