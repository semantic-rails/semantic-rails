"""The statements that count beside the answer: ``data_through`` and the unmatched rows.

``data_through`` is one small statement per table and clock: the latest value of the clock at or
before now, in the package's time zone, read through the caller's condition only, never the call's
filters. It is built only when the call has a window or a grain.

The unmatched counts are one statement of their own. For each measure it reads the rows the
measure counts (its own condition, the call's filters and ``for`` entries, the caller's condition;
the window kept as a mark, since a blank clock is counted outside it; a measure only a ``for``
entry counts is read with that entry's condition and scope) and groups those that agree on every
value a count can read, with how many they are (``weight``), so no row needs a number and a lookup
that finds two rows never counts one twice. It then follows each way the checks name, and
counts each case of ``routing.unmatched_checks`` in that order, as ``u<i>_rows`` and ``u<i>_keys``
for the i-th check. A step's key is looked up in the table the next step reads its key from, or,
at the last step, in the table an attribute is read from; ``no_member`` is counted on the step whose
key is looked up, so on a two-step way each lookup is counted on its own step. A count never
depends on the looked-up side reading blank: it tests the carried key against the looked-up
table's keys, joined once per table and never as a subquery inside an aggregate.
A filter or a ``for`` entry does not apply to the counts of the steps it
reads through; the rows that broke on its chain are counted once, as ``filter_untested``, and the
other cases of every step on that chain are counted over the rows every filter keeps, so a row
counted as untested is not counted again; no count is a literal 0. A snapshot's missing members
are a statement of their own per check, by period:
``u<i>_period``, ``u<i>_day`` (the closing day), ``u<i>_keys`` (members seen in the period with no
row that day) and ``u<i>_of`` (members seen in the period).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from semantic_rails._comparison_types import CERTAIN_YEARS
from semantic_rails.dialects import ClickHouseDialect, DuckDbDialect
from semantic_rails.grammar import And, ForEntry, NameRef
from semantic_rails.package_files import references_in
from semantic_rails.routing import (
    EntityWay,
    Hop,
    Reading,
    RoutedMeasure,
    UnmatchedCheck,
    answer_measures,
    unmatched_checks,
)
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCte,
    SqlExists,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlIsNull,
    SqlJoin,
    SqlLiteral,
    SqlOrder,
    SqlOrderTerm,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    SqlWindow,
    Statement,
    boolean_chain,
    build_negation,
)

from ._context import Ctx, Unsupported, Window, all_of, paired, reading_for, written
from ._formula import Converted, Leaf, PerStat, parts
from ._frame import Reader, Shape, clock_of, for_scope
from ._lower import condition
from ._source import Source, lookup_source, members_as_of_now


def coverage_sources(measures: Sequence[RoutedMeasure]) -> list[list[RoutedMeasure]]:
    """Measures sharing one read of the same caller-visible history."""
    groups: dict[tuple[str, str | None, bool | None], list[RoutedMeasure]] = {}
    for measure in measures:
        groups.setdefault((measure.model, measure.clock, measure.window_applied), []).append(
            measure
        )
    return list(groups.values())


def total_coverage(ctx: Ctx) -> list[SqlField]:
    """One mark per source in the summaries of an ungrouped total. An unwindowed
    call only probes for existence; call and measure conditions do not limit history."""
    fields = []
    for index, measures in enumerate(coverage_sources(answer_measures(ctx.package, ctx.routed))):
        measure = measures[0]
        source = Source(ctx, measure.model)
        clock = clock_of(ctx, source, measure)
        local = ctx.local(clock) if clock is not None else None
        source.apply_view(local)
        one = [SqlField(SqlLiteral(1), "one")]
        missing = SqlExists(source.select(one), negated=True)
        marks = [SqlCaseWhen(missing, SqlLiteral("empty_source"))]
        time = ctx.call.time
        if (
            time
            and time.end
            and time.end.last_day < dt.date.max
            and local is not None
            and measure.window_applied
        ):
            if isinstance(ctx.dialect, ClickHouseDialect):
                held = ctx.dialect.held_wall_time(local)
                if held is not None:
                    local = held[0]  # a clamped boundary remains outside the window
            earliest = SqlCall("MIN", [local])
            last = time.end.last_day
            after = ctx.from_day_after(earliest, ">=", last)
            # DuckDB 1.5 casts the boundary to TIMESTAMP_NS even for a NULL minimum.
            # With no visible clock there is no first row to compare it with.
            if (
                isinstance(ctx.dialect, DuckDbDialect)
                and (last + dt.timedelta(days=1)).year not in CERTAIN_YEARS
            ):
                after = SqlCase([SqlCaseWhen(SqlIsNull(earliest), SqlLiteral(None))], after)
            before_history = SqlExists(source.select(one, having=[after]))
            marks.append(SqlCaseWhen(before_history, SqlLiteral("before_first_row")))
        fields.append(SqlField(SqlCase(marks), f"coverage{index}"))
    return fields


# ---------------------------------------------------------------- data_through
def _dated(sources: Sequence[RoutedMeasure]) -> dict[tuple[str, str], list[RoutedMeasure]]:
    """The measures whose table has a clock, by table and clock."""
    groups: dict[tuple[str, str], list[RoutedMeasure]] = {}
    for measure in sources:
        if measure.clock is not None and measure.window_applied is not False:
            groups.setdefault((measure.model, measure.clock), []).append(measure)
    return groups


def _latest(ctx: Ctx, measure: RoutedMeasure, grain: str | None) -> SqlSelect:
    source = Source(ctx, measure.model)
    clock = clock_of(ctx, source, measure)
    assert clock is not None
    local = ctx.local(clock)
    source.apply_view(local)
    latest: SqlExpr = SqlCall("MAX", [local])
    held = ctx.dialect.held_wall_time(local) if isinstance(ctx.dialect, ClickHouseDialect) else None
    if held is not None:
        # A row ClickHouse cannot hold as a wall time is before 1900 (at or before now) or after
        # 2299 (after now): the latest is read over the rows it holds, and stops the statement
        # only when no held row is at or before now.
        local, held_test = held
        latest = SqlCall("MAX", [SqlCase([SqlCaseWhen(held_test, local)])])
        unheld = SqlCall(
            "COUNT", [SqlCase([SqlCaseWhen(held_test, SqlLiteral(None))], SqlLiteral(1))]
        )
        only_unheld = SqlBinary(
            SqlBinary(latest, "IS", SqlLiteral(None)), "AND", SqlBinary(unheld, ">", SqlLiteral(0))
        )
        latest = SqlBinary(latest, "+", ClickHouseDialect.refused_if(only_unheld))
    if grain is not None:
        latest = ctx.bucket(grain, latest)
    field_name = "data_through" if grain is None else "p"
    # Compared as a timestamp, so a clock that is a date meets now's time of day (ClickHouse
    # refuses to read '... 12:00:00' as a date).
    at_or_before = SqlBinary(ctx.dialect.timestamp_cast(local), "<=", ctx.now_literal())
    return source.select([SqlField(latest, field_name)], where=[at_or_before])


def data_through(ctx: Ctx) -> list[Statement]:
    """One statement per table and clock the call dates by, when it has a window or a grain."""
    time = ctx.call.time
    if time is None or (time.start is None and time.end is None and time.grain is None):
        return []
    return [
        Statement(
            frozenset({"data_through"}),
            _latest(ctx, measures[0], None),
            tuple(m.name for m in measures),
        )
        for measures in _dated(ctx.routed.measures).values()
    ]


def through_period(ctx: Ctx, grain: str, own: dt.date | None = None) -> tuple[list[SqlCte], str]:
    """The common coverage for filling periods, declared per model or read from its clock; or the
    period of ``own``, the last day a statistic's own periods are filled to."""
    if own is not None:
        name = ctx.name("data_through")
        period = SqlField(ctx.bucket(grain, ctx.day_literal(own)), "p")
        return [SqlCte(name, SqlSelect(select=[period]))], name
    reads: list[SqlSelect] = []
    models = [ctx.model(m.model) for m in ctx.routed.measures]
    if any(model.from_loads and model.as_of is None for model in models):
        # The covered days of a table the call reads, a cohort's or a conversion's among them, are
        # not known, so the last period to fill is not: a blank of a period's type.
        never = SqlBinary(SqlLiteral(1), "=", SqlLiteral(0))
        some = ctx.bucket(grain, ctx.day_literal(ctx.now_local().date()))
        blank = SqlField(SqlCase([SqlCaseWhen(never, some)]), "p")
        name = ctx.name("data_through")
        return [SqlCte(name, SqlSelect(select=[blank]))], name
    declared_coverage = any(model.as_of for model in models)
    dated = _dated(
        answer_measures(ctx.package, ctx.routed) if declared_coverage else ctx.routed.measures
    )
    for (model, _clock), measures in dated.items():
        declared = ctx.model(model).as_of
        if declared is None:
            reads.append(_latest(ctx, measures[0], grain))
        else:
            day = ctx.day_literal(min(declared, ctx.now_local().date()))
            reads.append(SqlSelect(select=[SqlField(ctx.bucket(grain, day), "p")]))
    if not reads:
        raise Unsupported("fill", "fill needs a table with a clock")
    if len(reads) == 1:
        name = ctx.name("data_through")
        return [SqlCte(name, reads[0])], name
    each = ctx.name("data_through_each")
    name = ctx.name("data_through")
    last = SqlIdentifier([each, "p"])
    bound: SqlExpr = SqlCall("MIN", [last])
    if declared_coverage:
        # With a declared horizon, an undeclared empty source cannot vouch for any period.
        known = SqlBinary(SqlCall("COUNT", [last]), "=", SqlLiteral(len(reads)))
        bound = SqlCase([SqlCaseWhen(known, bound)])
    earliest = SqlSelect(
        select=[SqlField(bound, "p")],
        from_table=SqlTableRef(each, each),
    )
    return [SqlCte(each, SqlSetQuery("UNION ALL", reads)), SqlCte(name, earliest)], name


# ---------------------------------------------------------------- unmatched
@dataclass(frozen=True)
class _Pick:
    """How one column chooses the days a snapshot is read on: the grain of the periods it closes
    (None: the whole window), and the flags of the conditions that hold before it chooses, the
    call's filters and the ``for`` entries. Any other condition is tested on the rows read."""

    grain: str | None
    before: frozenset[str]


@dataclass(frozen=True)
class _Rows:
    """The rows a measure's counts read: the conditions beside its own, the ``for`` entries
    they pass, and the window."""

    where: tuple[Any, ...]
    for_: tuple[ForEntry, ...]
    window: Window
    grouped: bool = True  # read by the call's grain (not a measure only a for entry counts)
    # Each column that counts the measure, as the flags of the conditions it applies (``f<j>`` for
    # ``where[j]``, ``g<j>`` for ``for_[j]``): a row is counted when one column counts it. None:
    # one column, every condition.
    columns: tuple[frozenset[str], ...] | None = None
    # The different picks of those columns. None: one, by the call's grain, every condition before.
    picks: tuple[_Pick, ...] | None = None


@dataclass(frozen=True)
class _Lookup:
    """The table a step's key is looked up in, on that table's own key for the step's entity."""

    model: str
    columns: tuple[str, ...]
    dated: bool


@dataclass
class _Step:
    """One step of a way: its index, the reading it serves, its lookup, and its columns."""

    chain: str
    way: EntityWay
    index: int
    reading: Reading
    lookup: _Lookup | None
    # the other tables this step's key is looked up in, by other readings (an attribute of the
    # entity's member table beside one of its dated side table): each is counted in no_member
    others: tuple[_Lookup, ...] = ()
    keys: tuple[str, ...] = ()  # the stage-2 columns of the key carried at this step
    # with a key of several columns that is looked up: a number for each different key, to count them
    rank: str = ""
    # per table looked up, the column that says whether a row was found there
    matched: dict[_Lookup, str] = field(default_factory=dict)
    versions: str = ""  # on a dated lookup: how many versions cover the row's moment
    # on an any() step, the columns that say whether the key before it has members, and whether
    # it has one whose own key is not blank
    has_members: str = ""
    named_member: str = ""


@dataclass(frozen=True)
class _Filter:
    """A filter or ``for`` entry of the counted rows: its flag column, the references it reads,
    and the chains whose break leaves it unable to test a row (its own lookups only)."""

    flag: str
    references: frozenset[str]
    breaks: frozenset[str]


@dataclass
class _Measure:
    """The checks of one measure, and the columns its grouped rows carry."""

    measure: RoutedMeasure
    checks: list[tuple[int, UnmatchedCheck]]
    steps: dict[str, _Step] = field(default_factory=dict)
    filters: list[_Filter] = field(default_factory=list)
    # a chain whose key the counted row itself carries -> the stage-1 columns of that key
    starts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    members: list[SqlExpr] = field(default_factory=list)  # what tells each any() step's members
    columns: tuple[frozenset[str], ...] = ()  # the flags each column counting the measure applies
    # every column of the grouped rows but their weight: together they name one group
    inputs: list[str] = field(default_factory=list)


def unmatched(ctx: Ctx) -> list[Statement]:
    """The counts the answer cannot take, as statements beside it."""
    checks = unmatched_checks(ctx.package, ctx.routed)
    by_measure: dict[str, _Measure] = {}
    statements: list[Statement] = []
    for index, check in enumerate(checks):
        if check.case == "snapshot_missing":
            statements.append(_snapshot_missing(ctx, index, check))
            continue
        item = by_measure.setdefault(check.measure, _Measure(ctx.measure(check.measure), []))
        item.checks.append((index, check))
    if by_measure:
        statements.insert(0, _counts(ctx, list(by_measure.values())))
    return statements


def _counts(ctx: Ctx, measures: list[_Measure]) -> Statement:
    plans = _plans(ctx)
    ctes: list[SqlCte] = []
    names: list[str] = []
    fields: list[SqlField] = []
    for item in measures:
        rows = plans.get(item.measure.name, _Rows(ctx.call.where, ctx.call.for_, ctx.call_window()))
        measure_ctes, columns = _measure_counts(ctx, item, rows)
        ctes += measure_ctes
        names.extend(dict.fromkeys(name for name, _ in columns))
        fields += [SqlField(SqlIdentifier([name, c]), c) for name, c in columns]
    joins = [SqlJoin("CROSS", SqlTableRef(n, n)) for n in names[1:]]
    query = SqlSelect(
        select=fields, from_table=SqlTableRef(names[0], names[0]), joins=joins, ctes=ctes
    )
    return Statement(frozenset({"unmatched"}), query)


# A measure a formula counts, and the grain it is read by.
_Read = tuple[Leaf, str | None]


def _leaves(
    ctx: Ctx,
    formula: Any,
    grain: str | None,
    where: tuple[Any, ...] = (),
    for_: tuple[ForEntry, ...] = (),
) -> list[_Read]:
    """Every measure a formula counts over its own rows, by ``grain``, and a per statistic's
    inner ones, by the statistic's own grain when it has one."""
    found: list[_Read] = []
    for atom in parts(ctx, formula, where, for_):
        if isinstance(atom, Leaf) and atom.distinct is None:
            found.append((atom, grain))
        elif isinstance(atom, PerStat):
            inner = atom.per if isinstance(atom.per, str) else grain
            found += _leaves(ctx, atom.input, inner, atom.where, atom.for_)
        elif isinstance(atom, Converted):
            found.append((Leaf(atom.node.base, atom.where, atom.for_), grain))
    return found


def _converted(ctx: Ctx) -> list[str]:
    """The measures a conversion matches its base events against: read with neither the call's
    filters nor its window, as the answer reads them."""
    return [
        atom.node.converted
        for metric in ctx.call.metrics
        for atom in parts(ctx, metric.formula)
        if isinstance(atom, Converted)
    ]


def _common(groups: list[tuple[Any, ...]]) -> tuple[Any, ...]:
    """The items every group holds, in the first group's order."""
    if not groups:
        return ()
    return tuple(item for item in groups[0] if all(item in g for g in groups[1:]))


def _every(groups: list[tuple[Any, ...]]) -> tuple[Any, ...]:
    """The items any group holds, each once, in order of first use."""
    found: list[Any] = []
    for group in groups:
        found += [item for item in group if item not in found]
    return tuple(found)


def _by_measure(leaves: list[_Read]) -> dict[str, list[_Read]]:
    out: dict[str, list[_Read]] = {}
    for leaf, grain in leaves:
        out.setdefault(leaf.measure, []).append((leaf, grain))
    return out


def _plans(ctx: Ctx) -> dict[str, _Rows]:
    """For each measure, the rows its counts read: a counted measure's rows pass the call's
    filters and ``for`` entries in the call's window; a measure only a ``for`` entry counts is
    read as that entry reads it, with the entry's own condition and scope.
    Where one measure is read under several conditions (a plain column beside one with a
    ``where``), each column's conditions are kept apart: a row is the measure's when one column
    counts it."""
    counted = _by_measure(
        [leaf for m in ctx.call.read_metrics for leaf in _leaves(ctx, m.formula, ctx.grain)]
    )
    plans: dict[str, _Rows] = {}
    for name, leaves in counted.items():
        where = _every([(*ctx.call.where, *leaf.where) for leaf, _ in leaves])
        for_ = _every([(*ctx.call.for_, *leaf.for_) for leaf, _ in leaves])
        columns: dict[frozenset[str], None] = {}
        picks: dict[_Pick, None] = {}
        for leaf, grain in leaves:
            before = frozenset(
                [f"f{where.index(w)}" for w in ctx.call.where]
                + [f"g{for_.index(e)}" for e in (*ctx.call.for_, *leaf.for_)]
            )
            columns[before | {f"f{where.index(w)}" for w in leaf.where}] = None
            picks[_Pick(grain, before)] = None
        plans[name] = _Rows(
            where, for_, ctx.call_window(), columns=tuple(columns), picks=tuple(picks)
        )
    for name in _converted(ctx):
        plans.setdefault(name, _Rows((), (), Window(None, None)))
    entries = [*ctx.call.for_, *(e for ls in counted.values() for leaf, _ in ls for e in leaf.for_)]
    shape = Shape((), ctx.call_window(), ctx.grain, ())
    for entry in entries:
        window, by_period = for_scope(ctx, shape, entry.scope)
        read_by = ctx.grain if by_period else None
        inner = _by_measure(_leaves(ctx, NameRef(entry.measure, entry.where), read_by))
        for name, leaves in inner.items():
            if name not in plans:
                for_ = _common([leaf.for_ for leaf, _ in leaves])
                before = frozenset(f"g{j}" for j in range(len(for_)))
                plans[name] = _Rows(
                    _common([leaf.where for leaf, _ in leaves]),
                    for_,
                    window,
                    grouped=False,
                    picks=tuple(dict.fromkeys(_Pick(grain, before) for _, grain in leaves)),
                )
    return plans


def _chains(way: EntityWay) -> list[str]:
    names = [hop.name for hop in way.hops]
    return [".".join(names[: i + 1]) for i in range(len(names))]


def _find_step(ctx: Ctx, measure: RoutedMeasure, chain: str) -> _Step:
    """The way a step lies on, and the table its key is looked up in."""
    found: _Step | None = None
    for reading in measure.readings:
        way = reading.way
        if way is None or chain not in _chains(way):
            continue
        index = _chains(way).index(chain)
        step = _Step(chain, way, index, reading, _lookup(ctx, way.hops, index, reading))
        if found is None or (found.lookup is None and step.lookup is not None):
            found = step
    if found is None:
        raise Unsupported(chain, f"{measure.name} reads no step {chain}")
    return found


def _lookup(ctx: Ctx, hops: tuple[Hop, ...], index: int, reading: Reading) -> _Lookup | None:
    """Where the key carried at a step is looked up: in the table the next step reads its key
    from, or, at the last step, in the table an attribute is read from; None when the row
    already carries what is read (a key-only read looks nothing up)."""
    hop = hops[index]
    if index + 1 < len(hops):
        after = hops[index + 1]
        if after.kind == "any" or after.model == hop.model:
            return None
        model = after.model
    elif reading.reads == "attribute" and reading.supplier != hop.model:
        model = reading.supplier
    else:
        return None
    columns = ctx.entity_key(model, hop.entity)
    if columns is None:
        raise Unsupported(hop.name, f"{hop.entity} is looked up on no key of its own")
    return _Lookup(model, columns, ctx.model(model).valid is not None)


def _all_lookups(ctx: Ctx, measure: RoutedMeasure, step: _Step) -> None:
    """Every table the step's key is looked up in, by any reading of the measure (each
    table looked up is counted). The one the next step reads its key from comes
    first, then a dated one, whose versions are counted; the step reads through that one's
    reading, so the moment is the dated table's own."""
    found: list[tuple[_Lookup, Reading]] = []
    chaining: list[tuple[_Lookup, Reading]] = []
    for reading in measure.readings:
        way = reading.way
        if way is None or step.chain not in _chains(way):
            continue
        index = _chains(way).index(step.chain)
        lookup = _lookup(ctx, way.hops, index, reading)
        if lookup is None:
            continue
        if index + 1 < len(way.hops):
            chaining.append((lookup, reading))
        if all(lookup != seen for seen, _ in found):
            found.append((lookup, reading))
    if not found:
        return
    dated = [pair for pair in found if pair[0].dated]
    first = (chaining or dated or found)[0]
    step.lookup, step.reading = first
    step.others = tuple(lookup for lookup, _ in found if lookup != first[0])
    if any(lookup.dated for lookup in step.others):
        raise Unsupported(step.chain, f"the counts of {measure.name} read one dated step")


def _measure_counts(
    ctx: Ctx, item: _Measure, rows_plan: _Rows
) -> tuple[list[SqlCte], list[tuple[str, str]]]:
    measure = item.measure
    for _, check in item.checks:
        if check.case == "blank_clock" or check.step in item.steps:
            continue
        step = _find_step(ctx, measure, check.step)
        for index, chain in enumerate(_chains(step.way)[: step.index + 1]):
            if chain not in item.steps:
                lookup = _lookup(ctx, step.way.hops, index, step.reading)
                item.steps[chain] = _Step(chain, step.way, index, step.reading, lookup)
    for step in item.steps.values():
        _all_lookups(ctx, measure, step)
    rows_ctes, rows = _grouped(ctx, item, rows_plan)
    per_row_ctes, per_row = _per_row(ctx, item, rows)
    ctes = [*rows_ctes, *per_row_ctes]
    counts = ctx.name(f"unmatched_{measure.model}")
    row_counts = ctx.name(f"unmatched_totals_{measure.model}") if item.members else counts
    fields: list[SqlField] = []
    weights: list[SqlField] = []
    columns: list[tuple[str, str]] = []
    for index, check in item.checks:
        rows_test, key = _case(ctx, item, check, per_row)
        name = f"u{index}_rows"
        weight = SqlCase([SqlCaseWhen(rows_test, SqlIdentifier([per_row, "weight"]))])
        if item.members:  # count a group once for each check, even if several members fail it
            weights.append(SqlField(SqlCall("MAX", [weight]), name))
        else:
            fields.append(SqlField(_total(ctx, weight), name))
        columns.append((row_counts, name))
        if check.case in {"no_member", "no_version", "two_versions"}:
            if key is None:
                raise Unsupported(check.step, f"{check.case} has no key to count")
            keys = SqlCall("COUNT", [SqlCase([SqlCaseWhen(rows_test, key)])], distinct=True)
            fields.append(SqlField(keys, f"u{index}_keys"))
            columns.append((counts, f"u{index}_keys"))
    source = SqlTableRef(per_row, per_row)
    if fields:  # Distinct missing keys are global across inputs.
        ctes.append(SqlCte(counts, SqlSelect(select=fields, from_table=source)))
    if weights:
        name = ctx.name(f"unmatched_weights_{measure.model}")
        group: list[SqlExpr] = [SqlIdentifier([per_row, column]) for column in item.inputs]
        ctes.append(SqlCte(name, SqlSelect(select=weights, from_table=source, group_by=group)))
        sums = [SqlField(_total(ctx, SqlIdentifier([name, w.alias])), w.alias) for w in weights]
        ctes.append(SqlCte(row_counts, SqlSelect(select=sums, from_table=SqlTableRef(name, name))))
    return ctes, columns


def _total(ctx: Ctx, weight: SqlExpr) -> SqlExpr:
    """The rows behind the groups whose ``weight`` is not blank; 0 when there are none."""
    return SqlCall("COALESCE", [ctx.dialect.whole_sum(SqlCall("SUM", [weight])), SqlLiteral(0)])


def _looked_up(item: _Measure) -> set[str]:
    """The chains whose key is compared with another table's. Every other key the counted row
    carries is only tested for a blank, so its value is not read."""
    found = {chain for chain, step in item.steps.items() if step.lookup is not None}
    for step in item.steps.values():
        chains = _chains(step.way)[: step.index + 1]
        found |= {
            before
            for before, chain in zip(chains, chains[1:], strict=False)
            if chain not in item.starts
        }
    return found


def _grouped(ctx: Ctx, item: _Measure, plan: _Rows) -> tuple[list[SqlCte], str]:
    """Stage one: one row per different set of values the counted rows hold (``_inputs``), and
    its ``weight``, how many rows hold them. No later join or count can tell those rows apart,
    so each group is followed as one row and counted as many times as it weighs."""
    ctes, name, kept = _inputs(ctx, item, plan)
    keys: list[SqlExpr] = [SqlIdentifier([name, column]) for column in item.inputs]
    fields = [SqlField(key, column) for key, column in zip(keys, item.inputs, strict=True)]
    fields.append(SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "weight"))
    rows = ctx.name(f"unmatched_rows_{item.measure.model}")
    query = SqlSelect(fields, SqlTableRef(name, name), where=kept, group_by=keys)
    return [*ctes, SqlCte(rows, query)], rows


def _inputs(ctx: Ctx, item: _Measure, plan: _Rows) -> tuple[list[SqlCte], str, list[SqlExpr]]:
    """Each row the measure counts, with its clock, a mark for the window, a mark per filter and
    ``for`` entry, and the key of every step the counted row carries itself. A snapshot measure
    counts the rows it reads (``_read_on_day``), its own condition tested on them, as the answer
    tests it: the condition is returned, to be applied after the days are chosen."""
    measure = item.measure
    reader = Reader(ctx, Shape((), plan.window, ctx.grain, (), filters=False), measure)
    source = reader.source
    definition = ctx.package.measures.get(measure.name)
    snapshot = ctx.model(measure.model).snapshot if reader.local is not None else None
    own_test = None
    if definition is not None and definition.tree.where is not None:
        own_test = reader.own_condition(definition.tree.where)
        if snapshot is None:
            source.where.append(own_test)
    source.apply_view(reader.local)
    moment = reader.local
    held = None if moment is None else ctx.held_in(moment, plan.window)
    if held is not None and snapshot is None:
        # a row ClickHouse cannot hold is outside the window: its time is read only as blank or
        # not, and never stops the statement
        moment = held[0]
    # The clock is read only where a count needs it: as the row's wall time where a dated lookup
    # is read at it, else as blank or not, so that rows of different times stay one group.
    fields: list[SqlField] = []
    if moment is not None and any(s.lookup and s.lookup.dated for s in item.steps.values()):
        fields.append(SqlField(moment, "t"))
        at = None if reader.local is None else ctx.utc_of(reader.local)
        if at is not None:  # the same moment in UTC, which a version's dates are compared with
            fields.append(SqlField(at, "tu"))
    elif moment is not None and any(check.case == "blank_clock" for _, check in item.checks):
        fields.append(SqlField(_known(moment), "t"))
    inside = None
    if reader.local is not None and measure.window_applied is not False:
        inside = all_of(ctx.window_conditions(reader.local, plan.window))
        if inside is None and ctx.grain is not None and plan.grouped:
            inside = SqlBinary(reader.local, "IS NOT", SqlLiteral(None))
    fields.append(SqlField(_flag(inside), "w"))
    for j, entry in enumerate(plan.where):
        test = reader.filter(entry, measure)
        fields.append(SqlField(_flag(test), f"f{j}"))
        names = frozenset(written(r) for r in references_in(entry))
        breaks = {
            chain
            for name in names
            for chain in _breaks(ctx, reading_for(measure, name, ("where",)), "where")
        }
        item.filters.append(_Filter(f"f{j}", names, frozenset(breaks)))
    for j, for_entry in enumerate(plan.for_):
        test = reader.for_test(for_entry, j)
        fields.append(SqlField(_flag(test), f"g{j}"))
        reading = reading_for(measure, for_entry.entity, ("for",))
        entry_breaks = frozenset(_breaks(ctx, reading, "for"))
        item.filters.append(_Filter(f"g{j}", frozenset({for_entry.entity}), entry_breaks))
    item.columns = plan.columns or (frozenset(f.flag for f in item.filters),)
    own: dict[str, tuple[str, ...]] = {}
    for step in item.steps.values():
        for chain, columns in _own_steps(ctx, measure, step.way):
            own.setdefault(chain, columns)
    for i, (chain, columns) in enumerate(own.items()):
        item.starts[chain] = tuple(f"h{i}_{j}" for j in range(len(columns)))
    looked_up = _looked_up(item)
    for chain, columns in own.items():
        for column, name in zip(columns, item.starts[chain], strict=True):
            value = source.column(column)
            fields.append(SqlField(value if chain in looked_up else _known(value), name))
    item.inputs = [f.alias for f in fields]
    rows = ctx.name(f"unmatched_inputs_{measure.model}")
    if snapshot is None or reader.local is None:
        return [SqlCte(rows, source.select(fields))], rows, []
    picks = plan.picks or (_Pick(ctx.grain, frozenset(f.flag for f in item.filters)),)
    # Only a part of the call's where that reads nothing but the snapshot's clock moves the
    # closing day; its other filters choose among that day's rows.
    on_clock = [
        reader.condition(part, measure, ("where",))
        for j, entry in enumerate(plan.where)
        if all(f"f{j}" in pick.before for pick in picks)
        for part in (entry.args if isinstance(entry, And) else (entry,))
        if (read := {written(r) for r in references_in(part)}) and read <= {measure.clock}
    ]
    grains = list(dict.fromkeys(pick.grain for pick in picks))
    periods = [SqlLiteral(1) if g is None else ctx.bucket(g, reader.local) for g in grains]
    fields += [
        SqlField(ctx.bucket("day", reader.local), "sd"),
        *(SqlField(period, f"sp{i}") for i, period in enumerate(periods)),
        SqlField(source.snapshot_member(snapshot.of, measure.name), "sm"),
        SqlField(_flag(all_of(on_clock)), "sc"),
        SqlField(_flag(own_test), "so"),
    ]
    first = _pick_of(ctx, measure) == "first"
    gaps = (definition.gaps if definition is not None else None) or snapshot.gaps
    gaps = gaps or ctx.package.snapshot_gaps
    days = [(f"sp{grains.index(pick.grain)}", pick.before) for pick in picks]
    return _read_on_day(ctx, rows, source.select(fields), item, days, first, gaps == "none")


def _own_steps(
    ctx: Ctx, measure: RoutedMeasure, way: EntityWay
) -> list[tuple[str, tuple[str, ...]]]:
    """The steps of a way whose key the counted row itself carries: the first, and each next one
    read from the same row (nothing is looked up for them)."""
    hops = way.hops
    chains = _chains(way)
    found = [(chains[0], hops[0].columns)]
    for i in range(1, len(hops)):
        hop = hops[i]
        on = ctx.entity_key(hop.model, hops[i - 1].entity)
        same = hop.kind != "any" and hop.model == measure.model and on is not None
        if not same or set(on or ()) != set(hops[i - 1].columns):
            break
        found.append((chains[i], hop.columns))
    return found


def _pick_of(ctx: Ctx, measure: RoutedMeasure) -> str:
    definition = ctx.package.measures.get(measure.name)
    return "first" if definition is not None and definition.tree.function == "first" else "last"


def _read_on_day(
    ctx: Ctx,
    rows: str,
    query: SqlSelect,
    item: _Measure,
    picks: list[tuple[str, frozenset[str]]],
    first: bool,
    on_day: bool,
) -> tuple[list[SqlCte], str, list[SqlExpr]]:
    """The rows a snapshot measure reads, marked in ``w``: every row of each period's closing day
    (opening day for ``first()``), the last (first) day of the window's rows that the call's
    where on the snapshot's clock keeps, whatever its other filters keep; or with
    ``carry_forward`` every row of each member's own last (first) day in the period, among the
    rows that pass what is applied before the day is chosen. A member none of whose rows pass is
    read on its last day in the window, where a filter that could not test it is counted. Each of
    ``picks`` is a column's period and what it applies before; a row is read when one reads it.
    The measure's own condition is returned, to keep the rows that pass it once the days are
    chosen: it never moves a day, as in the answer."""

    def col(name: str) -> SqlExpr:
        return SqlIdentifier([rows, name])

    def one(name: str) -> SqlExpr:
        return SqlBinary(col(name), "=", SqlLiteral(1))

    def edge(tests: list[str], *partition: str) -> SqlExpr:
        passing = boolean_chain("AND", [one(name) for name in tests])
        day = SqlCase([SqlCaseWhen(passing, col("sd"))])
        return SqlWindow(SqlCall("MIN" if first else "MAX", [day]), [col(p) for p in partition])

    chosen: list[SqlExpr] = []
    for period, before in picks:
        if on_day:
            day = edge(["w", "sc"], period)
        else:
            day = edge(["w", *sorted(before)], period, "sm")
            if before:
                day = SqlCall("COALESCE", [day, edge(["w"], period, "sm")])
        test = SqlBinary(col("sd"), "=", day)
        if test not in chosen:
            chosen.append(test)
    read = SqlCase([SqlCaseWhen(boolean_chain("OR", chosen), col("w"))], SqlLiteral(0))
    kept = [SqlField(read if c == "w" else col(c), c) for c in (*item.inputs, "so")]
    name = ctx.name(f"unmatched_read_{item.measure.model}")
    marked = SqlSelect(select=kept, from_table=SqlTableRef(rows, rows))
    own = SqlBinary(SqlIdentifier([name, "so"]), "=", SqlLiteral(1))
    return [SqlCte(rows, query), SqlCte(name, marked)], name, [own]


def _any_column(
    columns: Sequence[frozenset[str]],
    one: Callable[[str], SqlExpr],
    left_out: frozenset[str] = frozenset(),
) -> SqlExpr:
    """A row one of the columns counts: each column's flags all 1, but those ``left_out``."""
    tests = []
    for flags in columns:
        kept = sorted(flags - left_out)
        if not kept:
            return SqlLiteral(True)
        tests.append(boolean_chain("AND", [one(flag) for flag in kept]))
    return boolean_chain("OR", tests) if tests else SqlLiteral(True)


def _flag(test: SqlExpr | None) -> SqlExpr:
    if test is None:
        return SqlLiteral(1)
    return SqlCase([SqlCaseWhen(test, SqlLiteral(1))], SqlLiteral(0))


def _known(value: SqlExpr) -> SqlExpr:
    """1 where ``value`` is known, else blank: all that is read of a value only tested for one."""
    return SqlCase([SqlCaseWhen(SqlBinary(value, "IS NOT", SqlLiteral(None)), SqlLiteral(1))])


def _breaks(ctx: Ctx, reading: Reading | None, place: str) -> list[str]:
    """The chains at which a broken row leaves a filter's reading unable to test it: every step
    of a ``for`` entry's way or of an attribute's (the attribute is read past them); for a key,
    the steps up to the last table looked up for it. A key the row carries itself is always
    there to test."""
    if reading is None or reading.way is None:
        return []
    chains = _chains(reading.way)
    if place == "for" or reading.reads == "attribute":
        return chains
    hops = reading.way.hops
    looked = [i for i in range(len(hops)) if _lookup(ctx, hops, i, reading) is not None]
    return chains[: looked[-1] + 1] if looked else []


def _read_plainly(measure: RoutedMeasure, chain: str) -> bool:
    """Whether a reading other than a filter or a for entry reads the step ``chain``: a group, a
    per, a clock or the measure itself, which every column counting the measure reads."""
    return any(
        reading.place not in {"where", "for"}
        and reading.way is not None
        and chain in _chains(reading.way)
        for reading in measure.readings
    )


def _moment(
    ctx: Ctx, measure: RoutedMeasure, step: _Step, row_time: SqlExpr, member: SqlExpr | None
) -> SqlExpr:
    """The moment a dated lookup is read at for the counts: past an any()
    step, the member's own clock (``member``)."""
    reads = [m.moment for m in measure.moments if m.reads == step.reading.reference]
    if "member_time" in reads:
        if member is None:
            raise Unsupported(step.chain, "the members of any() have no clock to read it at")
        return member
    if measure.clock is None or "now" in reads:
        return ctx.now_literal()
    # A snapshot's rows counted are those read on the closing day, so each is read at its own
    # time, which is that day.
    if any(moment not in {"row_time", "period_closing_day"} for moment in reads):
        raise Unsupported(step.chain, f"the counts of {step.chain} read it at each row's time only")
    return row_time


def _per_row(ctx: Ctx, item: _Measure, rows: str) -> tuple[list[SqlCte], str]:
    """Stage two: one row per grouped row, each step's key and, on a dated lookup, how many
    versions cover the row's moment. One dated table is read per measure, so the versions are
    not multiplied by another's. A key of several columns is paired with the table it is looked
    up in through the entity's primary line (``paired``), and whether it was found there is read from a join on all its columns."""
    measure = item.measure
    own: list[SqlExpr] = [SqlIdentifier([rows, name]) for name in (*item.inputs, "weight")]
    fields = [SqlField(e, n) for e, n in zip(own, (*item.inputs, "weight"), strict=True)]
    joins: list[SqlJoin] = []
    lookup_ctes: list[SqlCte] = []
    walked: dict[str, tuple[SqlExpr, ...]] = {}  # chain -> the key carried there
    versions: dict[str, str] = {}  # chain of a dated join -> its versions column
    clocks: dict[str, SqlExpr | None] = {}  # chain of an any() step -> the member's own clock
    moments: dict[str, str] = {}  # a members' table read with its clock -> its moment's column
    row_time: SqlExpr = SqlIdentifier([rows, "t"])
    if "tu" in item.inputs:
        row_time = ctx.carries(row_time, SqlIdentifier([rows, "tu"]), True)
    dated = any(step.lookup is not None and step.lookup.dated for step in item.steps.values())
    # the chains of what is read at the moment of a member of an any() step
    at_member = {m.reads for m in measure.moments if m.moment == "member_time"}
    ways = [r.way for r in measure.readings if r.reference in at_member and r.way is not None]
    timed = {chain for way in ways for chain in _chains(way)}
    for chain, names in item.starts.items():
        walked[chain] = tuple(SqlIdentifier([rows, n]) for n in names)

    def member_clock(step: _Step, upto: int) -> SqlExpr | None:
        chains = _chains(step.way)[: upto + 1]
        passed = [chain for chain in chains if chain in clocks]
        return clocks[passed[-1]] if passed else None

    def lookup_table(
        model: str,
        columns: Sequence[str],
        visible_on: Sequence[str],
        *,
        distinct: bool = False,
        clocks: Sequence[str] = (),
    ) -> tuple[SqlTableRef, list[SqlExpr]]:
        """Project derived keys before the left join so a missing row leaves every part NULL.
        A membership lookup needs one row per complete key, however many versions it has. One with
        ``clocks`` holds their wall times, each with its moment in UTC where that is known apart
        from it (``moments``), and is read by its own name."""
        alias = ctx.alias(model)
        if not distinct and not any(column in ctx.model(model).derived for column in columns):
            return lookup_source(ctx, alias, model, visible_on, lookup_ctes)
        source = Source(ctx, model)
        in_quotes = ctx.model(model).valid_in_quotes
        read = {column: source.column(column, quoted=column in in_quotes) for column in columns}
        name = ctx.name(f"lookup_{model}")
        for clock in clocks:
            read[clock] = ctx.local(read[clock])
            at = ctx.utc_of(read[clock])
            if at is not None:
                taken = {column.casefold() for column in read}
                moments[name] = f"{clock}_utc"
                while moments[name].casefold() in taken:
                    moments[name] += "_"
                read[moments[name]] = at
        projected = [SqlField(v, column, quoted=column in in_quotes) for column, v in read.items()]
        source.apply_view(None)
        query = source.select(projected, distinct=distinct)
        lookup_ctes.append(SqlCte(name, query))
        return SqlTableRef(name, name if clocks else alias), []

    def count_versions(alias: str, column: str) -> str:
        if versions:
            raise Unsupported(measure.name, f"the counts of {measure.name} read one dated step")
        name = f"n{len(fields)}"
        fields.append(SqlField(SqlCall("COUNT", [SqlIdentifier([alias, column])]), name))
        return name

    def equal(
        alias: str,
        on: tuple[str, ...],
        names: tuple[str, ...],
        key: tuple[SqlExpr, ...],
        entity: str,
    ):
        pairs = paired(on, names, key, ctx.primary_line(entity))
        return [
            SqlBinary(SqlIdentifier([alias, column]), "=", value)
            for column, value in zip(on, pairs, strict=True)
        ]

    def walk(step: _Step, upto: int) -> tuple[SqlExpr, ...]:
        hops = step.way.hops
        chains = _chains(step.way)
        carried = walked[chains[0]]
        for i in range(1, upto + 1):
            chain = chains[i]
            if chain in walked:
                carried = walked[chain]
                continue
            hop, before = hops[i], hops[i - 1]
            if hop.kind == "any":
                carried = any_step(chain, before, hop, carried, step, i)
                continue
            on = ctx.entity_key(hop.model, before.entity)
            if on is None:
                raise Unsupported(chain, f"{before.entity} is looked up on no key of its own")
            valid = ctx.model(hop.model).valid or ()
            table, visibility = lookup_table(hop.model, (*on, *hop.columns, *valid), on)
            alias = table.alias
            tests: list[SqlExpr] = equal(alias, on, before_columns(step, i), carried, before.entity)
            if hop.dated:
                moment = _moment(ctx, measure, step, row_time, member_clock(step, i - 1))
                tests += Source(ctx, hop.model).covers(alias, hop.model, moment)
                versions[chain] = count_versions(alias, on[0])
            joins.append(SqlJoin("LEFT", table, boolean_chain("AND", [*tests, *visibility])))
            carried = tuple(SqlIdentifier([alias, c]) for c in hop.columns)
            walked[chain] = carried
        return carried

    def before_columns(step: _Step, i: int) -> tuple[str, ...]:
        return step.way.hops[i - 1].columns

    def any_step(
        chain: str, before: Hop, hop: Hop, carried: tuple[SqlExpr, ...], step: _Step, i: int
    ) -> tuple[SqlExpr, ...]:
        """Each member of the entity before the step, one row each. Beside a dated lookup its
        table is read as the query reads it, each different row once and in a group of its own: a
        member listed twice would count each version twice."""
        link = ctx.foreign_key(hop.model, before.entity)
        if link is None:
            raise Unsupported(chain, f"no member of {hop.entity} names its {before.entity}")
        model = ctx.model(hop.model)
        own = [c.name for c in model.clocks if c.borrowed is None][:1]
        if dated and chain not in timed:
            own = []
        columns = (*link, *hop.columns, *(model.valid or ()), *own)
        table, visibility = lookup_table(
            hop.model, columns, hop.columns, distinct=dated, clocks=own if dated else ()
        )
        alias = table.alias
        tests: list[SqlExpr] = equal(alias, link, before_columns(step, i), carried, before.entity)
        if hop.dated:
            read_at = [m.moment for m in measure.moments if m.reads == step.reading.reference]
            if any(moment != "now" for moment in read_at):
                raise Unsupported(chain, members_as_of_now(hop))
            tests += Source(ctx, hop.model).covers(alias, hop.model, ctx.now_literal())
        joins.append(SqlJoin("LEFT", table, boolean_chain("AND", [*tests, *visibility])))
        key = tuple(SqlIdentifier([alias, c]) for c in hop.columns)
        # Two moments can show one wall time, so a member's moment tells its rows apart too.
        at = [moments[alias]] if alias in moments else []
        told_by = dict.fromkeys((*columns, *at)) if dated else hop.columns
        item.members.extend(
            SqlIdentifier([alias, c], quoted=c in model.valid_in_quotes) for c in told_by
        )
        clock: SqlExpr | None = SqlIdentifier([alias, own[0]]) if own else None
        if clock is not None and not dated:
            clock = ctx.local(clock)
        elif clock is not None and at:
            clock = ctx.carries(clock, SqlIdentifier([alias, at[0]]), True)
        clocks[chain] = clock
        walked[chain] = key
        return key

    def found_in(step: _Step, lookup: _Lookup, key: tuple[SqlExpr, ...]) -> None:
        """For a key of several columns: whether a row of ``lookup`` has it, by a join."""
        table, visibility = lookup_table(
            lookup.model, lookup.columns, lookup.columns, distinct=True
        )
        alias = table.alias
        hop = step.way.hops[step.index]
        on = equal(alias, lookup.columns, hop.columns, key, hop.entity)
        joins.append(SqlJoin("LEFT", table, boolean_chain("AND", [*on, *visibility])))
        hit = SqlCase(
            [SqlCaseWhen(SqlIsNull(SqlIdentifier([alias, lookup.columns[0]])), SqlLiteral(0))],
            SqlLiteral(1),
        )
        name = f"m{len(fields)}"
        fields.append(SqlField(SqlCall("MAX", [hit]), name))
        step.matched[lookup] = name

    # a step's key column -> the key each joined row reads, and the one the grouped row holds
    values: dict[str, tuple[SqlExpr, SqlExpr]] = {}
    # (key column, table, its key columns, a column that must not be blank, whether only the
    # versions that hold now are read) -> the mark's column
    tested: dict[tuple[str, str, tuple[str, ...], str | None, bool], str] = {}

    def known_key(
        step: _Step,
        model: str,
        columns: tuple[str, ...],
        known: str | None = None,
        *,
        held: bool = False,
    ) -> str:
        """The mark that says whether the step's key is among ``model``'s keys; with ``held``,
        among those of its versions that hold now."""
        return tested.setdefault((step.keys[0], model, columns, known, held), f"i{len(tested)}")

    def test_keys(
        values: dict[str, tuple[SqlExpr, SqlExpr]],
        fields: list[SqlField],
        joins: list[SqlJoin],
        ctes: list[SqlCte],
    ) -> None:
        """Add the mark of each tested key, from one join to the different keys of its table. A
        grouped row that reads several keys holds the lowest: it is known when it is also the
        lowest of those found."""
        for (column, model, columns, known, now), mark in tested.items():
            keys = ctx.name(f"known_{model}")
            ctes.append(SqlCte(keys, _keys_of(ctx, model, columns, known, now)))
            read, held = values[column]
            listed = SqlIdentifier([keys, "k"])
            joins.append(SqlJoin("LEFT", SqlTableRef(keys, keys), SqlBinary(listed, "=", read)))
            found = SqlBinary(listed, "IS NOT", SqlLiteral(None))
            if held is read:
                test: SqlExpr = SqlCall("MAX", [_flag(found)])
            else:
                lowest = _lowest(ctx, SqlCase([SqlCaseWhen(found, read)]))
                test = _flag(SqlBinary(lowest, "=", held))
            fields.append(SqlField(test, mark))

    for step in sorted(item.steps.values(), key=lambda s: s.index):
        key = walk(step, step.index)
        stem = f"k{len(fields)}_{_safe(step.chain)}"  # numbered: a.b and a_b are two steps
        hop = step.way.hops[step.index]
        # The counted row's own key and a member's are grouped by: one value for a grouped row.
        # Any other key may be read from several rows, and the lowest is held.
        grouped = step.chain in item.starts or hop.kind == "any"
        held = key if grouped else tuple(_lowest(ctx, k) for k in key)
        if step.chain in item.starts:
            step.keys = item.starts[step.chain]
        else:
            step.keys = tuple(f"{stem}_{j}" for j in range(len(key))) if len(key) > 1 else (stem,)
            fields += [SqlField(k, n) for k, n in zip(held, step.keys, strict=True)]
        values[step.keys[0]] = key[0], held[0]
        if hop.kind == "any":
            before = item.steps[_chains(step.way)[step.index - 1]]
            if len(before.keys) != 1:
                raise Unsupported(step.chain, "any() is read over a key of one column")
            link = ctx.foreign_key(hop.model, before.way.hops[before.index].entity)
            assert link is not None and len(link) == 1  # any_step joined the members on it
            step.has_members = known_key(before, hop.model, link, held=hop.dated)
            step.named_member = known_key(before, hop.model, link, hop.columns[0], held=hop.dated)
        lookup = step.lookup
        if lookup is None:
            continue
        if len(key) > 1:
            step.rank = f"{stem}_n"
            order = [SqlOrderTerm(k) for k in held]
            fields.append(SqlField(SqlWindow(SqlCall("DENSE_RANK", []), [], order), step.rank))
        for table_read in (lookup, *step.others):
            if len(key) > 1:
                found_in(step, table_read, key)
            else:
                step.matched[table_read] = known_key(step, table_read.model, table_read.columns)
        if not lookup.dated:
            continue
        hops = step.way.hops
        if step.index + 1 < len(hops):
            walk(step, step.index + 1)
            step.versions = versions[_chains(step.way)[step.index + 1]]
        else:
            valid = ctx.model(lookup.model).valid or ()
            table, visibility = lookup_table(
                lookup.model, (*lookup.columns, *valid), lookup.columns
            )
            alias = table.alias
            moment = _moment(ctx, measure, step, row_time, member_clock(step, step.index))
            carrier = hops[step.index]
            on = equal(alias, lookup.columns, carrier.columns, key, carrier.entity)
            on += Source(ctx, lookup.model).covers(alias, lookup.model, moment)
            step.versions = count_versions(alias, lookup.columns[0])
            versions[step.chain + "#supplier"] = step.versions
            joins.append(SqlJoin("LEFT", table, boolean_chain("AND", [*on, *visibility])))
    each = ctx.name(f"unmatched_each_{measure.model}")
    if not versions:
        test_keys(values, fields, joins, lookup_ctes)
    group: list[SqlExpr] = [*own, *item.members] if joins else []
    first = SqlSelect(fields, SqlTableRef(rows, rows), joins, group_by=group, ctes=lookup_ctes)
    if not versions or not tested:
        return [SqlCte(each, first)], each
    # On a dated lookup the keys are tested after the versions are counted: a key equal to two
    # of a table's keys (1 to '1' and to '01') would double the count.
    columns: dict[str, SqlExpr] = {f.alias: SqlIdentifier([each, f.alias]) for f in fields}
    kept = [SqlField(column, name) for name, column in columns.items()]
    group = list(columns.values())
    joins, lookup_ctes = [], []
    test_keys({n: (c, c) for n, c in columns.items()}, kept, joins, lookup_ctes)
    query = SqlSelect(kept, SqlTableRef(each, each), joins, group_by=group, ctes=lookup_ctes)
    name = ctx.name(f"unmatched_tested_{measure.model}")
    return [SqlCte(each, first), SqlCte(name, query)], name


def _safe(chain: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in chain)


def _keys_of(
    ctx: Ctx, model: str, columns: tuple[str, ...], known: str | None, held: bool
) -> SqlSelect:
    """The different keys of ``model`` (with ``known`` not blank, when named; with ``held``, of
    the versions that hold now), as ``k``: a carried key is tested against them, never by a
    looked-up side reading blank."""
    source = Source(ctx, model)
    source.apply_view(ctx.now_literal())
    # A blank in the looked-up column is no key.
    names = [columns[0]] if known is None else [columns[0], known]
    where: list[SqlExpr] = [
        SqlBinary(source.column(name), "IS NOT", SqlLiteral(None)) for name in names
    ]
    if held:
        where += source.covers(source.alias, model, ctx.now_literal())
    key = SqlField(source.column(columns[0]), "k")
    return source.select([key], where=where, distinct=True)


def _case(
    ctx: Ctx, item: _Measure, check: UnmatchedCheck, per_row: str
) -> tuple[SqlExpr, SqlExpr | None]:
    """The rows a check counts, over the per-row CTE, and the key whose values it counts."""

    def col(name: str) -> SqlExpr:
        return SqlIdentifier([per_row, name])

    def known(expr: SqlExpr) -> SqlExpr:
        return SqlBinary(expr, "IS NOT", SqlLiteral(None))

    def one(flag: str) -> SqlExpr:
        return SqlBinary(col(flag), "=", SqlLiteral(1))

    def chain_step(index: int, of: _Step) -> _Step:
        return item.steps[_chains(of.way)[index]]

    def present(step: _Step) -> SqlExpr:
        """The step's key is whole: no part of it blank."""
        return boolean_chain("AND", [known(col(k)) for k in step.keys])

    def absent(step: _Step) -> SqlExpr:
        """The step's key is blank: a part of it is (no row can be looked up on it)."""
        return boolean_chain("OR", [SqlIsNull(col(k)) for k in step.keys])

    def key_of(step: _Step) -> SqlExpr:
        """One value per different key, to count them."""
        return col(step.rank) if step.rank else col(step.keys[0])

    def in_table(step: _Step, lookup: _Lookup) -> SqlExpr:
        return one(step.matched[lookup])

    def listed(step: _Step) -> SqlExpr:
        assert step.lookup is not None
        return in_table(step, step.lookup)

    def found(step: _Step) -> SqlExpr:
        tests = [present(step)]
        if step.lookup is not None:
            tests.append(listed(step))
            if step.lookup.dated:
                tests.append(SqlBinary(col(step.versions), ">=", SqlLiteral(1)))
        return boolean_chain("AND", tests)

    def blank(step: _Step) -> SqlExpr:
        if step.index == 0:
            return absent(step)
        return SqlBinary(found(chain_step(step.index - 1, step)), "AND", absent(step))

    def missing_in(step: _Step, lookup: _Lookup) -> SqlExpr:
        return SqlBinary(present(step), "AND", build_negation(in_table(step, lookup)))

    def beside(step: _Step) -> bool:
        """The step reads a dated side table beside an undated one (the entity's member
        table): each is counted on its own."""
        lookups = () if step.lookup is None else (step.lookup, *step.others)
        return any(lk.dated for lk in lookups) and any(not lk.dated for lk in lookups)

    def missing(step: _Step) -> SqlExpr | None:
        if step.lookup is None:
            return None
        # a key with no row in a table it is looked up in (any one, when there are several);
        # beside an undated table, a key the dated table lacks is no_version, not no_member
        lookups = [lk for lk in (step.lookup, *step.others) if not (beside(step) and lk.dated)]
        tests = [build_negation(in_table(step, lookup)) for lookup in lookups]
        return SqlBinary(present(step), "AND", boolean_chain("OR", tests))

    def no_version(step: _Step) -> SqlExpr | None:
        if step.lookup is None or not step.lookup.dated:
            return None
        zero = SqlBinary(col(step.versions), "=", SqlLiteral(0))
        if beside(step):  # no version at that moment, or no row at all
            return boolean_chain("AND", [present(step), zero])
        return boolean_chain("AND", [present(step), listed(step), zero])

    if check.case == "blank_clock":
        return SqlBinary(SqlIsNull(col("t")), "AND", _any_column(item.columns, one)), None
    step = item.steps[check.step]
    # Every filter and for entry applies to a step's counts: a row one of them could not test
    # fails it, so it is counted once, as filter_untested, and not again here. A filter's own
    # untested count leaves out the filters that broke on the same step, which could not test the
    # row either. Where the measure is counted by several columns, a row is counted at a step for
    # a column that reads the step: by a group, a per or the measure itself every column does;
    # else only one whose filter reads it.
    if check.case == "filter_untested":
        own_flags = {f.flag for f in item.filters if check.filter in f.references}
        counting = [c for c in item.columns if c & own_flags] or list(item.columns)
        left_out = frozenset(
            f.flag for f in item.filters if check.filter in f.references or check.step in f.breaks
        )
        kept = [one("w"), _any_column(counting, one, left_out)]
    else:
        breaking = {f.flag for f in item.filters if check.step in f.breaks}
        counting = list(item.columns)
        if not _read_plainly(item.measure, check.step):
            counting = [c for c in item.columns if c & breaking] or counting
        kept = [one("w"), _any_column(counting, one)]
    hops = step.way.hops
    hop = hops[step.index]
    test: SqlExpr | None
    counted: SqlExpr | None = None
    if hop.kind == "any":
        before = col(chain_step(step.index - 1, step).keys[0])
        if check.case == "no_member":  # a member whose key has no row where it is looked up
            test = missing(step)
            counted = key_of(step)
        elif check.case == "no_any_member":
            test = SqlBinary(known(before), "AND", build_negation(one(step.has_members)))
        elif check.case == "blank_key":
            test = SqlBinary(one(step.has_members), "AND", build_negation(one(step.named_member)))
        else:
            raise Unsupported(step.chain, f"{check.case} is not counted at an any() step")
    elif check.case == "blank_key":
        test = blank(step)
    elif check.case == "no_member":
        test = missing(step)
        counted = key_of(step)
    elif check.case in {"no_version", "two_versions"}:
        target = chain_step(step.index - 1, step) if hop.dated and step.index > 0 else step
        if target.lookup is None or not target.lookup.dated:
            raise Unsupported(step.chain, f"{step.chain} reads no dated table")
        test = (
            no_version(target)
            if check.case == "no_version"
            else SqlBinary(col(target.versions), ">=", SqlLiteral(2))
        )
        counted = key_of(target)
    elif check.case == "filter_untested":
        # The breaks of the filter's own reading: its own lookups, never another reading's.
        reading = reading_for(item.measure, check.filter or "", ("where", "for"))
        if reading is None or reading.way is None:
            raise Unsupported(check.step, f"{item.measure.name} reads no {check.filter}")
        broke: list[SqlExpr] = []
        for index in range(step.index + 1):
            each = chain_step(index, step)
            if each.way.hops[index].kind == "any":
                raise Unsupported(check.step, "a filter does not read through an any() step")
            broke.append(blank(each))
            own = _lookup(ctx, reading.way.hops, index, reading)
            if own is None:
                continue
            broke.append(missing_in(each, own))
            if own.dated:
                if own != each.lookup:
                    raise Unsupported(check.step, f"{check.filter} reads a second dated table")
                version = no_version(each)
                assert version is not None
                broke.append(version)
        test = boolean_chain("OR", broke)
    else:
        raise Unsupported(step.chain, f"{check.case} is not counted on a step")
    if test is None:
        raise Unsupported(step.chain, f"{check.case} is not counted at {step.chain}")
    return boolean_chain("AND", [*kept, test]), counted


def _snapshot_missing(ctx: Ctx, index: int, check: UnmatchedCheck) -> Statement:
    """By period: the members seen with no row on the closing day, and the members seen. With no
    window, no grain and no condition on the clock, the moment of the last row too."""
    measure = ctx.measure(check.measure)
    model = ctx.model(measure.model)
    assert model.snapshot is not None
    source = Source(ctx, measure.model)
    clock = clock_of(ctx, source, measure)
    if clock is None:
        raise Unsupported(measure.name, "a snapshot is read by its clock")
    local = ctx.local(clock)
    source.where.extend(ctx.window_conditions(local, ctx.call_window()))
    # A where on the snapshot's own clock is a filter on rows: it cuts the days a period can
    # close on, as it cuts the answer's read; a where on anything else does not move the closing
    # day.
    days_cut = ctx.call_window() != Window(None, None)
    for item in ctx.call.where:
        for part in item.args if isinstance(item, And) else (item,):
            names = {written(r) for r in references_in(part)}
            if names and names <= {measure.clock}:
                days_cut = True
                source.where.append(condition(ctx, part, lambda _: (local, True), None))
    source.apply_view(local)
    member = source.snapshot_member(model.snapshot.of, measure.name)
    grain = ctx.grain
    fields = [SqlField(member, "mk"), SqlField(ctx.bucket("day", local), "d")]
    if grain is not None:
        fields.insert(0, SqlField(ctx.bucket(grain, local), "p"))
    rows = ctx.name("snapshot_seen")
    days = ctx.name("snapshot_closing")

    def col(table: str, name: str) -> SqlExpr:
        return SqlIdentifier([table, name])

    period = [col(rows, "p")] if grain is not None else []
    # The closing day, or for first() the opening day.
    definition = ctx.package.measures.get(measure.name)
    opening = definition is not None and definition.tree.function == "first"
    closing = SqlSelect(
        select=[
            *(SqlField(p, "p") for p in period),
            SqlField(SqlCall("MIN" if opening else "MAX", [col(rows, "d")]), "d"),
        ],
        from_table=SqlTableRef(rows, rows),
        group_by=period,
    )
    on: list[SqlExpr] = (
        [SqlLiteral(True)]
        if grain is None
        else [ctx.dialect.null_safe_eq(col(days, "p"), col(rows, "p"))]
    )
    present = SqlCall(
        "COUNT",
        [SqlCase([SqlCaseWhen(SqlBinary(col(rows, "d"), "=", col(days, "d")), col(rows, "mk"))])],
        distinct=True,
    )
    seen = SqlCall("COUNT", [col(rows, "mk")], distinct=True)
    select = [
        SqlField(SqlCall("MAX", [col(days, "d")]), f"u{index}_day"),
        SqlField(SqlBinary(seen, "-", present), f"u{index}_keys"),
        SqlField(seen, f"u{index}_of"),
    ]
    if grain is not None:
        select.insert(0, SqlField(col(rows, "p"), f"u{index}_period"))
    elif not days_cut:
        # These are all the rows the caller sees, and no data_through statement reads the last one.
        fields.append(SqlField(local, "t"))
        select.append(SqlField(SqlCall("MAX", [col(rows, "t")]), f"u{index}_last"))
    join_type = "CROSS" if grain is None else "INNER"
    query = SqlSelect(
        select=select,
        from_table=SqlTableRef(rows, rows),
        joins=[
            SqlJoin(
                join_type,
                SqlTableRef(days, days),
                None if grain is None else boolean_chain("AND", on),
            )
        ],
        group_by=period,
        order_by=[SqlOrder(p, "ASC", True) for p in period],
        ctes=[SqlCte(rows, source.select(fields)), SqlCte(days, closing)],
    )
    return Statement(frozenset({"unmatched"}), query)


def _lowest(ctx: Ctx, key: SqlExpr) -> SqlExpr:
    """The lowest of a key's values over a counted row's copies. PostgreSQL has no MIN of a
    UUID (nor of a boolean), and a package holds no column types, so there it is the first of
    the known values in order, which every ordered type has (a UUID
    key is held on real warehouses)."""
    if ctx.package.warehouse == "postgres":
        return ctx.dialect.first_value(key, key)
    return SqlCall("MIN", [key])
