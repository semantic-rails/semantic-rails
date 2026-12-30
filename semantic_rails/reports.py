"""semantic_rails.reports: the catalog, values, the check report, the profile, and PackageInvalid.

The report types' class bodies, and `PackageInvalid`, whose message is the report's text. The
text itself is `_report_text`'s, which `render_text` uses too, so this module never imports
`_render_text.py`.
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from pydantic import (
    Field,
    model_serializer,
)

from semantic_rails._report_text import check_text
from semantic_rails.findings import Finding
from semantic_rails.refusal import CallError, NotPermitted
from semantic_rails.result import MayBeAddedUp, NotMeasured, WarehouseError
from semantic_rails.shapes import Cell, DeclaredMetadata, MeasureClass, Reason, Shape, Verdict


class ExportColumn(Shape):
    name: str
    type: str | None


class ExportReport(Shape):
    verdict: Verdict
    message: str
    reason: Reason | None
    errors: list[CallError]
    package_revision: str
    dry_run: bool
    sql: str | None = Field(default=None, exclude_if=lambda value: value is None)
    format: Literal["csv", "parquet"]
    path: str | None = None
    rows: int = 0
    bytes: int = 0
    sha256: str | None = None
    # `coverage`, when the covered days of a model written `as_of: loads` are not known: the file
    # then holds no filled period. Left out when there is nothing to say.
    not_measured: list[NotMeasured] = Field(default_factory=list, exclude_if=lambda v: not v)
    columns: list[ExportColumn]
    preview: list[list[Cell]] = Field(default_factory=list)
    seconds: float = 0.0


class ListRefusal(Shape):
    code: Literal[
        "unknown_kind",
        "not_defined",
        "not_an_attribute",
        "two_baselines",
        "baseline_invalid",
        "base_ref_not_found",
        "not_permitted",
        "unsupported",
    ]  # not_permitted and unsupported: values under a caller's view
    message: str
    fix: str
    not_permitted: NotPermitted | None = None  # filled with code not_permitted only


class _CatalogEntry(DeclaredMetadata):
    # Only present on an exact inspection or a source-column match.
    details: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)
    # Only present when asked for: the `tables_read` of a dry run that names the entry alone. None
    # where no call can, or where that reply would withhold it from the caller.
    tables_read: dict[str, list[str]] | None = Field(default=None, exclude_if=lambda v: v is None)


class CatalogEntry(_CatalogEntry):  # every kind but a measure and a metric
    name: str
    kind: Literal["dimension", "attribute", "entity", "role", "clock"]
    # with measure and metric, the seven kinds (a metric's entry is
    # MetricEntry); dimension: a column of a table's own rows; attribute: of
    # an entity
    description: str | None
    tags: list[str]  # always empty in 0.4.0: only a measure or a metric carries tags
    cannot_reach: list[str]  # the filtered entities of the caller's view that the definition's
    # table cannot reach; empty when no view is passed or nothing is
    # filtered
    business_owner: str | None = None
    technical_owner: str | None = None


class MeasureEntry(_CatalogEntry):
    name: str
    kind: Literal["measure"]
    description: str | None
    tags: list[str]
    class_: MeasureClass = Field(alias="class")
    allows: list[str]  # the operation names it allows, after its class and its allow:,
    # in the order Operation lists them
    may_be_added_up: MayBeAddedUp
    clocks: list[str]
    entities: dict[str, str]  # entity -> how its table reaches it
    dimensions: list[str]  # the names `by` takes for it with no
    # ask-back and no refusal, sorted
    cannot_reach: list[str]
    business_owner: str | None = None
    technical_owner: str | None = None
    label: str | None = None


class MetricEntry(_CatalogEntry):
    name: str
    kind: Literal["metric"]
    description: str | None
    tags: list[str]
    dimensions: list[str]  # the names every measure it reads, at any depth, has in its own list:
    # the intersection, sorted
    clocks: list[str]  # the clocks its measures are dated by: the union, sorted
    cannot_reach: list[str]
    business_owner: str | None = None
    technical_owner: str | None = None
    label: str | None = None


class LoadsTable(Shape):
    """Where the covered days of the models written `as_of: loads` are read: `loads:` of
    package.yml. No condition of a caller's view applies to it."""

    table: str  # as the SQL names it
    name: str  # the column that holds a model's table
    from_: str | None = Field(alias="from")  # the column of the first covered day
    through: str  # the column of the last complete day


class Catalog(Shape):
    package: str
    revision: str
    # Left out when the package declares none, or a caller's view does not see SQL.
    loads: LoadsTable | None = Field(default=None, exclude_if=lambda v: v is None)
    entries: list[Annotated[MeasureEntry | MetricEntry | CatalogEntry, Field(discriminator="kind")]]
    total: int
    refusal: ListRefusal | None


class ValueCount(Shape):
    value: Cell
    count: int


class Values(Shape):
    name: str  # the attribute as asked
    count_of: str | None  # the entity whose members are counted; null on a refusal
    as_of: Literal["now"] | None  # "now" when the attribute comes from a dated table
    values: list[ValueCount]
    total: int
    offset: int
    limit: int
    refusal: ListRefusal | None
    warehouse_error: WarehouseError | None


class CheckSubject(Shape):
    file: str
    line: int | None
    text: str | None  # the line as written
    entity: str | None = None  # on route_divergence only

    @model_serializer(mode="wrap")
    def _entity_only_when_set(self, handler):
        out = handler(self)
        if out.get("entity") is None:
            out.pop("entity", None)
        return out


class CheckRead(Shape):
    rows: int | None
    whole: bool | None  # true when every row was read
    sampled_rows: int | None  # the block sample's size; null when whole
    statements: int
    seconds: float


class CheckExample(Shape):  # at most three per item; only the keys its check gives
    key: Cell | list[Cell] = None
    date: dt.date | None = None
    rows: int | None = None
    first: Cell | list[Cell] = None
    second: Cell | list[Cell] = None
    member_key: Cell | list[Cell] = (
        None  # key_orphans only: a key value of the member table's primary
    )
    # key beside each orphan; null when it has fewer key values
    # than there are examples

    @model_serializer(mode="wrap")
    def _only_keys_given(self, handler):
        return {k: v for k, v in handler(self).items() if k in self.model_fields_set}


CheckName = Literal[
    "columns_exist",
    "key_types",
    "key_unique",
    "link_orphans",
    "key_orphans",
    "route_divergence",
    "snapshot_grain",
    "snapshot_gaps",
    "valid_overlaps",
    "load_dates",
]


class CheckItem(DeclaredMetadata):
    check: CheckName
    reused: bool = Field(default=False, exclude_if=lambda value: not value)
    subject: CheckSubject
    status: Literal["ok", "warn", "fail", "not_measured", "stopped", "failed"]
    reason: (
        Literal[
            "sampled",
            "package_error",
            "missing_column",
            "no_member_table",
            "derived_column",
            "clock_not_a_date",
        ]
        | None
    )
    read: CheckRead
    counts: dict[str, Any]  # the count fields of that check, and no others
    examples: list[CheckExample]
    message: str
    fix: str | None
    sql: list[str]
    tables_read: dict[str, list[str]]
    warehouse_error: WarehouseError | None
    technical_owner: str | None = None


class Reachability(Shape):
    measures: int
    dimensions: int
    reachable_pairs: int
    possible_pairs: int
    isolated_models: list[str]
    unreachable_models: list[str]
    entityless_models: list[str] = Field(default_factory=list)
    models_without_measures: list[str] = Field(default_factory=list)


class CheckStatic(Shape):
    reachability: Reachability | None = Field(default=None, exclude_if=lambda v: v is None)
    findings: list[Finding]


class CheckLive(Shape):
    suggestions: dict[str, Any] | None = Field(default=None, exclude_if=lambda v: v is None)
    snapshot_id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    ran: bool
    reason: Literal["static", "package_error", "no_connection", "connection_failed"] | None
    seconds: float
    items: list[CheckItem]
    warehouse_error: WarehouseError | None


class CheckSummary(Shape):
    fail: int
    warn: int
    ok: int
    not_measured: int
    stopped: int
    failed: int


class CompareBaseline(Shape):  # of `compare`, which nothing in 0.4.0 fills
    compare_to: str | None
    base_ref: str | None
    revision: str | None


class DefinitionChange(Shape):
    change: Literal["added", "removed", "changed"]
    kind: Literal[
        "package",
        "entity",
        "link",
        "route",
        "model",
        "rollup",
        "key",
        "derived",
        "clock",
        "dimension",
        "measure",
        "metric",
    ]
    name: str
    file: str
    line: int | None
    before: str | None
    after: str | None
    used_by: list[str]


class WayChange(Shape):
    file: str
    entity: str
    before: str | None
    after: str | None
    measures: list[str]


class CompareSummary(Shape):
    added: int
    removed: int
    changed: int
    ways_changed: int


class Compare(Shape):
    baseline: CompareBaseline
    definitions: list[DefinitionChange]
    ways: list[WayChange]
    summary: CompareSummary
    refusal: ListRefusal | None


class TestOutcome(Shape):  # of `tests`, which nothing in 0.4.0 fills
    __test__ = False
    verdict: Verdict
    reason: Reason | None
    rows: int | None  # the row count


class TestItem(Shape):
    __test__ = False
    name: str
    file: str
    line: int
    status: Literal["pass", "fail", "failed", "not_run"]
    reason: Literal["no_connection", "static"] | None
    expected: TestOutcome
    got: TestOutcome | None
    difference: str | None
    fix: str | None
    warehouse_error: WarehouseError | None


class TestsSummary(Shape):
    __test__ = False
    pass_: int = Field(alias="pass")
    fail: int
    failed: int
    not_run: int


class PackageTests(Shape):
    ran: bool
    reason: Literal["no_tests", "package_error"] | None
    items: list[TestItem]
    summary: TestsSummary


class CompatibilityChange(Shape):
    selector: str
    kind: Literal[
        "broken", "ambiguous", "physical_route_changed", "newly_enabled", "verdict_changed"
    ]
    before: dict[str, Any]
    after: dict[str, Any]
    data_evidence: str | None = Field(default=None, exclude_if=lambda v: v is None)


class RoutePatch(Shape):
    routes: dict[str, str]
    repaired: list[str]
    remaining: list[str]
    introduced: list[str]


class Compatibility(Shape):
    baseline_revision: str
    candidate_revision: str
    compared: int
    changes: list[CompatibilityChange]
    patch: RoutePatch
    data: list[dict[str, Any]] | None = None


class CheckReport(Shape):
    package: str
    revision: str | None  # null when the package did not load
    warehouse: str | None  # null when package.yml could not be read
    static: CheckStatic
    live: CheckLive
    compare: Compatibility | Compare | None
    tests: PackageTests | None  # always null in 0.4.0: no package test is run
    summary: CheckSummary


class PackageInvalid(Exception):  # the one public value that is not a model
    report: CheckReport

    def __init__(self, report: CheckReport) -> None:
        super().__init__(check_text(report))  # its message is render_text(report)
        self.report = report


class ProfileRead(Shape):
    rows: int | None
    whole: bool | None
    sampled_rows: int | None
    row_estimate: int | None
    statements: int
    seconds: float


class ColumnTypeOf(Shape):  # one column of a listed table
    name: str
    type: str  # as the warehouse's catalog writes it


class TableListing(Shape):
    name: str
    kind: Literal["table", "view"]
    row_estimate: int | None
    declared_keys: list[list[str]]
    columns: list[ColumnTypeOf]


class ColumnProfile(Shape):
    name: str
    type: str
    blank: int | None
    distinct: int | None
    unique: bool | None  # null when not measured (a sample)
    values: (
        list[ValueCount] | None
    )  # for a column with at most 8 values; null otherwise or under counts_only
    first: Cell  # date and time columns: the first and last value; text columns,
    last: Cell  # unless counts_only: the smallest and largest value, whatever its
    # number of values, by code point


class GrainCheck(Shape):
    matches: dict[str, int] | None = Field(default=None, exclude_if=lambda v: v is None)
    columns: list[str]
    unique: bool | None
    groups: int | None
    most_rows_per_group: int | None
    cells: int | None
    declared: bool


class SnapshotGuess(Shape):
    looks_like: bool | None  # null on a sample
    of: list[str] | None
    every: str | None
    fill: float | None
    missing_pairs: int | None


class Profile(Shape):
    package: str
    warehouse: str
    schema_: str = Field(alias="schema")
    table: str | None
    status: Literal["ok", "stopped", "failed"]
    read: ProfileRead
    tables: list[TableListing] | None
    rows: int | None
    columns: list[ColumnProfile] | None
    not_profiled: list[str]
    grain_checks: list[GrainCheck]
    snapshot: SnapshotGuess | None
    message: str
    sql: list[str]
    warehouse_error: WarehouseError | None
