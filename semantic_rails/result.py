"""semantic_rails.result: the typed query result.

The result's class bodies, and four rules that shape a result whatever its rows, for the
assembler in `api.py` to call (how a result is put together is private):

- `run_null_reasons`: the paths a dry run or a failed run leaves null;
- `unmeasured_null_reasons`: the paths an answer leaves null for the checks it could not measure;
- `failed_result`: the reply of a run the warehouse refused or that ran past its time limit, from
  the reply a dry run of the same call gives;
- `withhold_from_caller`: the six table-naming fields nulled for a caller whose view has
  `sees_sql: false`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import (
    Field,
)

from semantic_rails.refusal import (
    CallError,
    Closest,
    Instead,
    NotPermitted,
    Option,
    RoutingEntry,
)
from semantic_rails.shapes import Cell, DeclaredMetadata, Gaps, Grain, Reason, Shape, Verdict


class MayBeAddedUp(Shape):  # the one form everywhere, the catalog included
    across_groups: bool | None  # null when the answer has no such axis
    across_periods: bool | None


class ReadOnDay(Shape):
    period: dt.date  # the period's first day
    day: dt.date  # the day the snapshot was read


class PerMembers(Shape):
    of: str  # the entity (or role or chain) or the grain word after per
    members: int | None  # how many members, or periods, with rows the statistic ran
    # over, across the whole answer, taken in the ungrouped total
    # statement; null on a dry run and on failed


ColumnType = Literal["integer", "decimal", "float", "string", "boolean", "date", "timestamp"]


class TimeColumn(Shape):
    name: str  # the grain word
    kind: Literal["time"]
    type: ColumnType | None
    grain: Grain


class GroupColumn(Shape):
    name: str  # the reference as written in by; any() in its long form
    kind: Literal["group"]
    type: ColumnType | None  # null on a dry run when the definitions do not fix it


class ValueColumn(Shape):
    name: str  # the measure's, metric's or composition's name
    kind: Literal["value"]
    basis: Literal["defined", "composed"]
    definition: str | None  # null for a composition
    type: ColumnType | None
    unit: str | None
    clock: str | None  # the clock that dated it, by its own name
    computed_over: Literal["period", "window", "to_date", "all_time", "earlier_period"]
    # all_time: running(m over all time)
    per: PerMembers | None  # on a per statistic's column; null on every other column
    may_be_added_up: MayBeAddedUp
    total: int | float | str | None  # the measure with by, grain, having, order and limit removed,
    # from the ungrouped total statement; a decimal as a string;
    # null for a column that needs a grain (previous, rolling, ytd,
    # qtd, mtd, running) and for share
    read_on: list[ReadOnDay] | None  # on a snapshot column; null when it reads only previous(...)
    marks: list[Literal["overlapping_groups", "window_not_applied", "snapshot"]]


ResultColumn = Annotated[TimeColumn | GroupColumn | ValueColumn, Field(discriminator="kind")]


class ColumnSummary(Shape):
    values: int | None  # count of distinct values; group and time columns
    min: int | float | str | None  # min, max and median of a decimal column are strings,
    max: int | float | str | None  # like the column's values
    median: int | float | str | None  # value columns


class PartialPeriod(Shape):
    period: dt.date | None  # no period on an unwindowed total over an empty source
    why: Literal[
        "data_not_through",
        "window_cuts_it",
        "empty_source",
        "before_first_row",
        "before_coverage",  # it holds days before the first covered day of a measure
    ]
    measures: list[str] = Field(default_factory=list, exclude_if=lambda names: not names)


class EmptyPeriods(Shape):
    fill: Literal["none", "zero"]
    set_by: Literal["call", "package", "default"]
    omitted: int | None
    filled: int | None


class Moment(Shape):
    reads: str
    moment: Literal["row_time", "now", "period_closing_day", "member_time"]
    clock: str | None
    text: str  # "as of each row's sent_at", "as of now"


class MeasureTime(Shape):
    measure: str
    declared_through: dt.date | None = Field(default=None, exclude_if=lambda v: v is None)
    # The first covered day, from the package's loads table: blank before it, never 0.
    declared_from: dt.date | None = Field(default=None, exclude_if=lambda v: v is None)
    coverage_model: str | None = Field(default=None, exclude_if=lambda v: v is None)
    clock: str | None
    clock_set_by: Literal["only_clock", "measure_pin", "call"] | None
    window_applied: bool | None
    data_through: dt.date | None
    data_through_from: Literal["last_row"] | None
    moments: list[Moment]

    def effective_through(self, today: dt.date) -> dt.date | None:
        """Last day covered for this measure at the call's local day; None when it was to be read
        from the loads table and is not known, whatever the last row says."""
        if self.coverage_model is not None and self.declared_through is None:
            return None
        return min(self.declared_through, today) if self.declared_through else self.data_through


class ResultTime(Shape):
    as_of: dt.date | None = Field(default=None, exclude_if=lambda v: v is None)
    coverage_through: dt.date | None = Field(default=None, exclude_if=lambda v: v is None)
    # The latest `declared_from` of the measures the answer reads in its window or periods.
    coverage_from: dt.date | None = Field(default=None, exclude_if=lambda v: v is None)
    from_: str | None = Field(alias="from")
    to: str | None
    grain: Grain | None
    clock: str | None
    fill: Literal["none", "zero"] | None
    first_day: dt.date | None
    last_day: dt.date | None
    timezone: str
    now: dt.datetime  # always present; in UTC, dumped with a trailing Z
    data_through: dt.date | None
    partial_periods: list[PartialPeriod] | None
    empty_periods: EmptyPeriods
    measures: list[MeasureTime]


class ForPassing(Shape):
    period: dt.date | None  # null when the scope is not per period
    entities: int


class ForResult(Shape):
    entry: str  # the entry as sent
    entity: str
    measure: str
    measure_where: str | None
    comparison: str  # "> 1"
    scope: str  # "period", "window", "all_time", or the period literal after "over"
    scope_text: str
    clock: str | None
    passing: list[ForPassing] | None
    of: int | None


class Unmatched(Shape):
    measure: str
    step: str  # a chain as a call writes it, or a clock; never a table or a column
    case: Literal[
        "blank_key",
        "no_member",
        "no_version",
        "two_versions",
        "no_any_member",
        "filter_untested",
        "blank_clock",
        "snapshot_missing",
    ]
    rows: int | None
    keys: int | None
    filter: str | None
    period: dt.date | None
    day: dt.date | None
    of: int | None
    gaps: Gaps | None


class ComposedColumn(Shape):
    name: str
    expr: str  # print_tree of the composition
    base_definitions: list[str]  # names_in of it
    same_as_metric: str | None


class DefinitionUsed(DeclaredMetadata):
    name: str
    kind: Literal["measure", "metric", "link"]
    expr: str | None
    internal: bool
    business_owner: str | None = None
    technical_owner: str | None = None


class CallerViewEcho(Shape):
    row_conditions_applied: list[str]
    sees_sql: bool


WarehouseErrorKind = Literal[
    "warehouse_error", "timeout", "connection_failed", "memory_limit_exceeded"
]


class WarehouseError(Shape):
    # connection_failed: the connection could not be opened, so nothing was sent
    kind: WarehouseErrorKind
    message: str | None  # the warehouse's own text; null when withheld from the caller
    code: str | None


# A statement run beside the answer, by the reply's field it fills; `for` is `for[].passing` and
# `for[].of`, and `coverage` the covered days of the models written `as_of: loads`.
Check = Literal[
    "unmatched", "rows_total", "data_through", "for", "total", "column_summaries", "coverage"
]


# A kind of `warehouse_error` (`connection_failed`: the connection closed after an earlier check
# failed, so this one was not sent), `out_of_time`: the time the checks share ran out, or, for
# `coverage`, `unusable_dates`: the loads table was read and does not give a model one usable pair
# of days.
NotMeasuredReason = WarehouseErrorKind | Literal["out_of_time", "unusable_dates"]


class NotMeasured(Shape):  # a check that gave nothing: its field is null, never empty or 0
    check: Check
    reason: NotMeasuredReason


class OtherStatement(Shape):  # one sql_also or sql_remembered entry
    for_: Literal[
        "rows_total",
        "total",
        "data_through",
        "unmatched",
        "column_summaries",
        "comparison_types",
        "computed_values",
        "coverage",
    ] = Field(alias="for")
    sql: str  # its text, bound values kept as parameters, no comment


class QueryResult(Shape):
    verdict: Verdict
    reason: Reason | None
    message: str
    subject: str | None
    computed: str | None  # null when the call could not be read
    package: str
    revision: str

    columns: list[ResultColumn]
    rows: list[list[Cell]] | None
    rows_total: int | None
    offset: int
    limit: int
    next_offset: int | None
    order: list[str]
    column_summaries: dict[str, ColumnSummary] | None

    time: ResultTime | None  # null when the call could not be read
    for_: list[ForResult] = Field(alias="for")
    unmatched: list[Unmatched] | None
    # the checks an answer came back without; empty when all were measured, and on every reply
    # that is no answer. A reply written before this key existed reads as [].
    not_measured: list[NotMeasured] = Field(default_factory=list)
    routing: list[RoutingEntry]
    composed_columns: list[ComposedColumn]

    options: list[Option]
    closest: list[Closest]
    instead: list[Instead]
    errors: list[CallError]
    not_permitted: NotPermitted | None
    warehouse_error: WarehouseError | None

    definitions_used: list[DefinitionUsed]
    tables_read: dict[str, list[str]] | None
    physical_lineage: dict[str, dict[str, list[str]]] | None
    sql: str | None
    sql_also: (
        list[OtherStatement] | None
    )  # the other statements the call ran or would run; null when
    # withheld with sql
    # the statements this call did not send, since it held their rows from an earlier call that did
    # (`SEMANTIC_RAILS_READ_ONCE`); the key is there only when there is one, and never when `sql` is
    # withheld
    sql_remembered: list[OtherStatement] = Field(
        default_factory=list, exclude_if=lambda statements: not statements
    )
    caller_view: CallerViewEcho | None

    dry_run: bool
    # whether a statement of the call went to the warehouse, whatever came of it. Null only in a
    # reply written before this key existed.
    statement_sent: bool | None = None
    null_reasons: dict[str, Literal["dry_run", "withheld_from_caller", "failed"]]


# ---------------------------------------------------------------- how a result is shaped

NullReason = Literal["dry_run", "withheld_from_caller", "failed"]

_WITHHELD = "withheld_from_caller"
_TABLE_NAMING = ("tables_read", "physical_lineage", "sql", "sql_also")  # with to_set_one and
# warehouse_error.message, the six table-naming fields


def run_null_reasons(
    columns: Sequence[TimeColumn | GroupColumn | ValueColumn],
    time: ResultTime | None,
    for_entries: Sequence[ForResult],
    why: Literal["dry_run", "failed"],
    *,
    ungrouped_total: bool,
    balance_days: bool = False,
    coverage: Sequence[str] = (),
) -> dict[str, NullReason]:
    """The paths of every field that needs the warehouse, for a reply the warehouse did not fill.

    A path with `[]` covers every entry whose field is null; it is listed when one such entry can
    exist: a column whose type the definitions do not fix (null on the column the assembler
    passes), a value column's total, a `per` column's members, a measure with a clock. Fields that
    do not apply are left out: `data_through` with no window or grain (but for balances alone,
    `balance_days`), and empty-period counts
    with no grain. An unwindowed total can report an empty source under `partial_periods`. A listing (no value column) checks no lookup, so its
    `unmatched` is `[]` with or without a run, and its own `time.measures` entry (`measure: ""`)
    has no `data_through`. `coverage` names the fields the loads table fills, for a call that
    reads it.
    """
    values = [c for c in columns if isinstance(c, ValueColumn)]
    paths = ["rows", "rows_total", "next_offset", "column_summaries"]
    if any(c.type is None for c in columns):
        paths.append("columns[].type")
    if values:
        paths.append("columns[].total")
    if any(c.per is not None for c in values):
        paths.append("columns[].per.members")
    if time is not None:
        if time.first_day is not None or time.grain is not None:
            paths += ["time.data_through", "time.partial_periods"]
        elif ungrouped_total:
            paths.append("time.partial_periods")
        if balance_days:
            paths.append("time.data_through")
        if any(m.clock is not None and m.measure for m in time.measures):
            paths += ["time.measures[].data_through", "time.measures[].data_through_from"]
        if time.grain is not None:
            paths += ["time.empty_periods.omitted", "time.empty_periods.filled"]
    if for_entries:
        paths += ["for[].passing", "for[].of"]
    if values:
        paths.append("unmatched")
    paths += coverage
    return dict.fromkeys(paths, why)


# The fields each check fills, by the path `null_reasons` names. `time.data_through` and the
# summaries also decide what the reply says of its periods.
_PERIODS = ("time.partial_periods", "time.empty_periods.omitted", "time.empty_periods.filled")
_LAST_DAY = (
    "time.data_through",
    "time.measures[].data_through",
    "time.measures[].data_through_from",
)
COVERAGE_THROUGH = ("time.measures[].declared_through", "time.coverage_through")
COVERAGE_FROM = ("time.measures[].declared_from", "time.coverage_from")
_FILLED_BY: dict[Check, tuple[str, ...]] = {
    "unmatched": ("unmatched", "columns[].read_on"),
    "rows_total": ("rows_total", "next_offset"),
    "data_through": (
        *_LAST_DAY,
        *_PERIODS,
        "for[].passing",
    ),
    "for": ("for[].passing", "for[].of"),
    "total": ("columns[].total", "columns[].per.members"),
    "column_summaries": ("column_summaries", "columns[].type", *_PERIODS, "for[].passing"),
    "coverage": (*COVERAGE_THROUGH, *COVERAGE_FROM, *_PERIODS, "for[].passing"),
}


def unmeasured_null_reasons(
    result: QueryResult,
    *,
    ungrouped_total: bool,
    balance_days: bool = False,
    coverage: Sequence[str] = (),
) -> QueryResult:
    """An answer with each field an unmeasured check left null listed in `null_reasons` as
    `failed`, the word for a field the warehouse did not fill."""
    applicable = run_null_reasons(
        result.columns,
        result.time,
        result.for_,
        "failed",
        ungrouped_total=ungrouped_total,
        balance_days=balance_days,
        coverage=coverage,
    )
    values = [c for c in result.columns if isinstance(c, ValueColumn)]
    if any("snapshot" in c.marks and c.read_on is None for c in values):
        applicable["columns[].read_on"] = "failed"
    filled = {path for entry in result.not_measured for path in _FILLED_BY[entry.check]}
    if balance_days and "unmatched" in filled:  # it reads their last day too
        filled |= set(_LAST_DAY)
    data = result.model_dump(mode="json")
    reasons = {
        path: why
        for path, why in applicable.items()
        # a day of the loads table that is not known has no key in the reply at all
        if path in filled and (path in coverage or _holds_null(data, path.split(".")))
    }
    return result.model_copy(update={"null_reasons": {**reasons, **result.null_reasons}})


def _holds_null(value: Any, path: Sequence[str]) -> bool:
    """Whether the field at a `null_reasons` path is null; under `[]`, in any entry with it."""
    if not path:
        return value is None
    if value is None or path[0].removesuffix("[]") not in value:
        return False
    held = value[path[0].removesuffix("[]")]
    if path[0].endswith("[]"):
        return any(_holds_null(entry, path[1:]) for entry in held or ())
    return _holds_null(held, path[1:])


def failed_result(
    dry_run_reply: QueryResult, error: WarehouseError, *, statement_sent: bool
) -> QueryResult:
    """The reply when the warehouse refused a statement or the call ran past its time limit.

    It takes the reply a dry run of the same call gives, which holds every field that does not
    need the warehouse (routing, definitions, the SQL and the tables read, the window's
    days and `now`) and leaves null, with reason `dry_run`, every field that does. The verdict
    becomes `failed`, each `dry_run` reason becomes `failed`, and nothing partial is returned. The
    warehouse's own text is withheld from a caller whose view does not see SQL.
    """
    data = dry_run_reply.model_dump(mode="json")
    data.update(
        {
            "verdict": "failed",
            "reason": None,
            "message": {
                "timeout": "the call ran past its time limit",
                "memory_limit_exceeded": "DuckDB ran out of memory",
                "connection_failed": "the connection could not be opened, so nothing was sent",
            }.get(error.kind, "the warehouse returned an error"),
            "subject": None,
            "warehouse_error": error.model_dump(mode="json"),
            "dry_run": False,
            "statement_sent": statement_sent,
            "null_reasons": {
                path: "failed" if why == "dry_run" else why
                for path, why in data["null_reasons"].items()
            },
        }
    )
    result = QueryResult.model_validate(data)
    view = dry_run_reply.caller_view
    if view is not None and not view.sees_sql:
        return withhold_from_caller(result)
    return result


def withhold_from_caller(result: QueryResult) -> QueryResult:
    """Withhold table names, including the model that supplied an optional coverage date.

    `sql`, `sql_also`, `tables_read`, `physical_lineage`, every `routing[].to_set_one` and
    `warehouse_error.message`. The caller's `caller_view` echo is the assembler's to set. A caller
    with `sees_sql` false reads no definition's line either, as in the catalog: a line writes the
    columns of its table and values they hold.
    """
    data = result.model_dump(mode="json")
    data.pop("sql_remembered", None)  # with no word of it: it would say what another call asked
    reasons: dict[str, Any] = dict(data["null_reasons"])
    for key in _TABLE_NAMING:
        data[key] = None
        reasons[key] = _WITHHELD
    # All six paths are listed on every reply, whether or not it holds
    # a routing entry or a warehouse error, so the reply tells nothing of what was built.
    for entry in data["routing"]:
        entry["to_set_one"] = None
    reasons["routing[].to_set_one"] = _WITHHELD
    if data["warehouse_error"] is not None:
        data["warehouse_error"]["message"] = None
    reasons["warehouse_error.message"] = _WITHHELD
    if result.caller_view is not None and not result.caller_view.sees_sql:
        for definition in (*data["definitions_used"], *data["closest"]):
            definition["expr"] = None
    if data["time"] is not None:
        for measure in data["time"]["measures"]:
            if measure.pop("coverage_model", None) is not None:
                reasons["time.measures[].coverage_model"] = _WITHHELD
    data["null_reasons"] = reasons
    return QueryResult.model_validate(data)


def _dumped(models: Sequence[Shape]) -> list[dict[str, Any]]:
    return [m.model_dump(mode="json") for m in models]
