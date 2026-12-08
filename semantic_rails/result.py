"""semantic_rails.result: the typed query result and verdict_for_code.

The result's class bodies, and the table of 0.3.8 reply codes behind `verdict_for_code`. Four
rules shape a result whatever its rows, for the assembler in `api.py` to call (how a result is put
together is private):

- `refusal_result`: a `Refusal`'s fields copied unchanged into a `QueryResult` on which nothing ran;
- `run_null_reasons`: the paths a dry run or a failed run leaves null;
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
    Refusal,
    RoutingEntry,
)
from semantic_rails.shapes import Cell, Gaps, Grain, Reason, Shape, Verdict

# Each 0.3.8 refusal code that has a query verdict, and that verdict and reason. The table is
# fixed and is not to be changed. Seven codes of that table have no query verdict and are absent:
# RESULT_TOO_LARGE leaves, and six are load findings.
_VERDICTS: tuple[tuple[Verdict, Reason | None, tuple[str, ...]], ...] = (
    (
        "more_than_one_meaning",
        None,
        (
            "AMBIGUOUS_ALIAS",
            "AMBIGUOUS_CHILD_SCOPE",
            "AMBIGUOUS_PATH",
            "MIXED_TIME_ROLES",
            "EMPTY_GROUPS_UNSETTLED",
            "ENTITY_FILTER_PERIOD_UNSTATED",
            "ROUTE_DECISION_NOT_RECORDED",
        ),
    ),
    ("not_available", "not_defined", ("OBJECT_NOT_FOUND", "NOT_FOUND", "NO_PLAN", "OUT_OF_SCOPE")),
    (
        "not_available",
        "no_route",
        ("PATH_NOT_FOUND", "FANOUT_UNSAFE", "PREDICATE_CONTEXT_ENTITY_INCOMPATIBLE"),
    ),
    (
        "not_available",
        "forbidden_by_rule",
        (
            "UNSUPPORTED_AGGREGATION",
            "ROLLUP_UNSAFE",
            "MEASURE_VALIDITY_BOUNDARY",
            "INCOMPATIBLE_TEMPORAL_ROLE",
            "PREDICATE_GRAIN_UNSAFE",
            "PREDICATE_SCOPE_UNSAFE",
        ),
    ),
    (
        "not_available",
        "unsupported",
        (
            "MIXED_GRAIN_INVALID",
            "ROW_GRAIN_UNSUPPORTED",
            "REWRITE_NOT_SUPPORTED",
            "CONVERSION_NOT_SUPPORTED",
            "CUMULATIVE_TIME_FILTER_UNSUPPORTED",
            "WINDOWED_TIME_FILTER_UNSUPPORTED",
            "WINDOW_TOTAL_UNSUPPORTED",
            "UNSUPPORTED_CONDITIONAL_AGGREGATE",
            "PREDICATE_NOT_SUPPORTED",
            "PREDICATE_FILTER_INCOMPATIBLE",
            "PATH_JOIN_CONFLICT",
            "RESULT_TYPE_UNSUPPORTED",
            "RESULT_VALUE_UNSUPPORTED",
            "NO_VALID_VALUES_SOURCE",
        ),
    ),
    (
        "not_available",
        "not_permitted",
        ("POLICY_DENIED", "NO_AUTHORIZED_PLAN", "RESOURCE_ACCESS_DENIED"),
    ),
    (
        "invalid_request",
        None,
        (
            "INVALID_QUERY",
            "INVALID_REQUEST",
            "INVALID_JSON",
            "INVALID_MCP_ARGUMENTS",
            "INVALID_EXPRESSION",
            "INVALID_EXPRESSION_AST",
            "INVALID_EXPRESSION_KEY",
            "INVALID_ORDER_BY",
            "INVALID_METRIC_FILTER",
            "INVALID_METRIC_PREDICATE",
            "INVALID_SEGMENT",
            "INVALID_TEMPORAL_BINDING",
            "INVALID_TEMPORAL_ROLE",
            "INVALID_ANCHOR_ROLE",
            "DUPLICATE_OUTPUT_ALIAS",
            "OUTPUT_NAME_GOVERNED",
            "STRUCTURAL_EMPTY_SELECT",
            "CONVERSION_ENTITY_REQUIRED",
            "CONVERSION_MATCHING_MODE_REQUIRED",
            "CONVERSION_WINDOW_REQUIRED",
            "PREDICATE_ENTITY_REQUIRED",
            "PREDICATE_INPUT_REQUIRED",
            "UNKNOWN_MCP_TOOL",
            "UNKNOWN_MCP_PROMPT",
            "UNKNOWN_MCP_RESOURCE",
        ),
    ),
    (
        "failed",
        None,
        (
            "QUERY_EXECUTION_ERROR",
            "INTERNAL_ERROR",
            "MISSING_DEPENDENCY",
            "SERVER_BUSY",
            "UNSUPPORTED_PLATFORM",
            "VALIDATE_EXCEPTION",
            "UNAUTHORIZED",
            "HOST_NOT_ALLOWED",
            "ORIGIN_NOT_ALLOWED",
            "IDENTITY_CLAIM_REFUSED",
        ),
    ),
)
_VERDICT_OF: dict[str, tuple[Verdict, Reason | None]] = {
    code: (verdict, reason) for verdict, reason, codes in _VERDICTS for code in codes
}

KNOWN_CODES: frozenset[str] = frozenset(_VERDICT_OF)  # the 72 codes with one


def verdict_for_code(code: str) -> tuple[Verdict, Reason | None]:
    """The one verdict and reason the table gives a 0.3.8 reply code.

    Raises KeyError for a code the table lacks or gives no query verdict.
    """
    return _VERDICT_OF[code]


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
    read_on: list[ReadOnDay] | None  # on a snapshot column
    marks: list[Literal["overlapping_groups", "window_not_applied", "snapshot"]]


ResultColumn = Annotated[TimeColumn | GroupColumn | ValueColumn, Field(discriminator="kind")]


class ColumnSummary(Shape):
    values: int | None  # count of distinct values; group and time columns
    min: int | float | str | None  # min, max and median of a decimal column are strings,
    max: int | float | str | None  # like the column's values
    median: int | float | str | None  # value columns


class PartialPeriod(Shape):
    period: dt.date
    why: Literal["data_not_through", "window_cuts_it"]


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
    clock: str | None
    clock_set_by: Literal["only_clock", "measure_pin", "call"] | None
    window_applied: bool | None
    data_through: dt.date | None
    data_through_from: Literal["last_row"] | None
    moments: list[Moment]


class ResultTime(Shape):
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


class DefinitionUsed(Shape):
    name: str
    kind: Literal["measure", "metric", "link"]
    expr: str | None
    internal: bool


class CallerViewEcho(Shape):
    row_conditions_applied: list[str]
    sees_sql: bool


class WarehouseError(Shape):
    # connection_failed: the connection could not be opened, so nothing was sent
    kind: Literal["warehouse_error", "timeout", "connection_failed"]
    message: str | None  # the warehouse's own text; null when withheld from the caller
    code: str | None


class OtherStatement(Shape):  # one sql_also entry
    for_: Literal["rows_total", "total", "data_through", "unmatched", "column_summaries"] = Field(
        alias="for"
    )
    sql: str  # its text, bound values kept as parameters, no query_tag comment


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
    caller_view: CallerViewEcho | None

    dry_run: bool
    null_reasons: dict[str, Literal["dry_run", "withheld_from_caller", "failed"]]


# ---------------------------------------------------------------- how a result is shaped

NullReason = Literal["dry_run", "withheld_from_caller", "failed"]

_WITHHELD = "withheld_from_caller"
_TABLE_NAMING = ("tables_read", "physical_lineage", "sql", "sql_also")  # with to_set_one and
# warehouse_error.message, the six table-naming fields


def refusal_result(
    refusal: Refusal,
    *,
    package: str,
    revision: str,
    computed: str | None,
    time: ResultTime | None,
    offset: int,
    limit: int,
    dry_run: bool,
    definitions_used: Sequence[DefinitionUsed] = (),
    caller_view: CallerViewEcho | None = None,
) -> QueryResult:
    """The reply on which nothing ran: the refusal's fields copied unchanged.

    Every key of the result is present; what does not apply to a refusal is null or an empty list,
    and is not listed in `null_reasons`. `sql` is null and `sql_also` is an empty list, since
    nothing compiled. `computed` and `time` are null only when the call could not be read. A
    caller whose view does not see SQL gets the table-naming fields withheld.
    """
    result = QueryResult.model_validate(
        {
            "verdict": refusal.verdict,
            "reason": refusal.reason,
            "message": refusal.message,
            "subject": refusal.subject,
            "computed": computed,
            "package": package,
            "revision": revision,
            "columns": [],
            "rows": None,
            "rows_total": None,
            "offset": offset,
            "limit": limit,
            "next_offset": None,
            "order": [],
            "column_summaries": None,
            "time": None if time is None else time.model_dump(mode="json"),
            "for": [],
            "unmatched": None,
            "routing": _dumped(refusal.routing),
            "composed_columns": [],
            "options": _dumped(refusal.options),
            "closest": _dumped(refusal.closest),
            "instead": _dumped(refusal.instead),
            "errors": _dumped(refusal.errors),
            "not_permitted": None
            if refusal.not_permitted is None
            else refusal.not_permitted.model_dump(mode="json"),
            "warehouse_error": None,
            "definitions_used": _dumped(definitions_used),
            "tables_read": None,
            "physical_lineage": None,
            "sql": None,
            "sql_also": [],
            "caller_view": None if caller_view is None else caller_view.model_dump(mode="json"),
            "dry_run": dry_run,
            "null_reasons": {},
        }
    )
    if caller_view is not None and not caller_view.sees_sql:
        return withhold_from_caller(result)
    return result


def run_null_reasons(
    columns: Sequence[TimeColumn | GroupColumn | ValueColumn],
    time: ResultTime | None,
    for_entries: Sequence[ForResult],
    why: Literal["dry_run", "failed"],
) -> dict[str, NullReason]:
    """The paths of every field that needs the warehouse, for a reply the warehouse did not fill.

    A path with `[]` covers every entry whose field is null; it is listed when one such entry can
    exist: a column whose type the definitions do not fix (null on the column the assembler
    passes), a value column's total, a `per` column's members, a measure with a clock. Fields that
    do not apply are left out: `data_through` and `partial_periods` with no window and no grain,
    the empty-period counts with no grain. A listing (no value column) checks no lookup, so its
    `unmatched` is `[]` with or without a run, and its own `time.measures` entry (`measure: ""`)
    has no `data_through`.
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
        if any(m.clock is not None and m.measure for m in time.measures):
            paths += ["time.measures[].data_through", "time.measures[].data_through_from"]
        if time.grain is not None:
            paths += ["time.empty_periods.omitted", "time.empty_periods.filled"]
    if for_entries:
        paths += ["for[].passing", "for[].of"]
    if values:
        paths.append("unmatched")
    return dict.fromkeys(paths, why)


def failed_result(dry_run_reply: QueryResult, error: WarehouseError) -> QueryResult:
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
                "connection_failed": "the connection could not be opened, so nothing was sent",
            }.get(error.kind, "the warehouse returned an error"),
            "subject": None,
            "warehouse_error": error.model_dump(mode="json"),
            "dry_run": False,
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
    """The six table-naming fields null, each with reason `withheld_from_caller`.

    `sql`, `sql_also`, `tables_read`, `physical_lineage`, every `routing[].to_set_one` and
    `warehouse_error.message`. The caller's `caller_view` echo is the assembler's to set.
    """
    data = result.model_dump(mode="json")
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
    data["null_reasons"] = reasons
    return QueryResult.model_validate(data)


def _dumped(models: Sequence[Shape]) -> list[dict[str, Any]]:
    return [m.model_dump(mode="json") for m in models]
