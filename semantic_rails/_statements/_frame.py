"""The grouped read of a call's atoms: one grouped SELECT per table and clock, side by side.

Every atom of one table, clock and ``for`` set is read by one grouped SELECT over that table and its
lookups, a measure's own condition kept inside its aggregate. When the atoms come from more than
one SELECT, each is a CTE, the CTEs are stacked with UNION ALL and grouped once more by the group
columns: a group one table has no rows for reads 0 for its counts and sums and blank for its other
measures, and a blank group meets the blank group of the other table. One SELECT
alone is the answer's own SELECT, so a one-table call is one SELECT with no CTE.

A snapshot measure reads each period's closing day (or, for ``first()``, its opening day): with
``gaps: none`` the rows of that day, with ``carry_forward`` those of each member's own last day inside
the period.
A ``per`` statistic groups once more by its member or period, leaves out the blank member, and takes
the statistic over those values. A ``for`` entry is a grouped CTE of the entities that pass, read
through a LEFT join on the counted row's key for that entity.
"""

from __future__ import annotations

import datetime as dt
import operator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any, Literal

from semantic_rails.dialects import BigQueryDialect
from semantic_rails.grammar import And, ForEntry, NameRef, Period, Reference
from semantic_rails.package_files import references_in
from semantic_rails.routing import Reading, RoutedMeasure, answer_measures, resolve_reference
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlIsNull,
    SqlJoin,
    SqlLiteral,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    SqlWindow,
    boolean_chain,
)

from ._comparison import check_pairs
from ._context import (
    Ctx,
    ReplayTimestamp,
    Unsupported,
    Window,
    all_of,
    divide,
    number,
    reading_for,
    whole_row_value,
    whole_valued,
    written,
)
from ._coverage import (
    Covering,
    _dated,
    _measures,
    cohort_unknown,
    has_data_from,
    past_coverage,
    past_ungrained_coverage,
    unknown,
    unread,
)
from ._formula import (
    Atom,
    Calc,
    Converted,
    Known,
    Leaf,
    Members,
    PerStat,
    bound_of_any_type,
    evaluate,
    of_a_dimension,
    over_no_rows,
    parts,
    require_numeric,
)
from ._lower import condition
from ._shown import Shown
from ._source import Source

_STATS = {"sum": "SUM", "avg": "AVG", "min": "MIN", "max": "MAX"}


@dataclass(frozen=True)
class Key:
    """One group column: the period, a ``by`` entry, a ``per`` member or period, a ``for`` entity."""

    name: str  # the result column's name
    kind: Literal["period", "by", "per", "for"]
    reference: str | None = None  # as written, to find each measure's reading
    grain: str | None = None  # the period's, or a per-grain statistic's
    # What is known of the column's type, for its order on PostgreSQL:
    # "text", "unknown" (a plain column: the package holds no types), or None (not text).
    text: Literal["text", "unknown"] | None = None


@dataclass(frozen=True)
class Shape:
    """What one grouped read is asked: its group columns, its window and the call's grain."""

    keys: tuple[Key, ...]
    window: Window
    grain: str | None
    for_: tuple[ForEntry, ...]
    filters: bool = True  # whether the call's where entries apply (not to a for entry's measure)
    fill_members: bool = True  # false for the count of observed period/group pairs
    keep_empty_periods: bool = False  # the inner grain of a per-period statistic counts zeros
    every_member: bool = False  # whether a filled inner period is filled for each member too
    # the where entries of a read that takes some of the call's; None takes them all
    where: tuple[Any, ...] | None = None


@dataclass
class Grouped:
    """A grouped read before its SELECT list: FROM, joins and WHERE, the group columns'
    expressions and each atom's aggregate."""

    base: SqlSelect
    keys: list[SqlExpr]
    atoms: dict[Atom, SqlExpr]
    additive: dict[Atom, bool] = field(default_factory=dict)
    # The additive atoms that are sums: they read blank where their rows' values are all blank,
    # so a 0 of theirs needs a group they have no row in.
    summed: frozenset[Atom] = frozenset()
    # Optional coverage guard per summed atom: a missing row reads 0 only when the guard holds.
    summed_guards: dict[Atom, SqlExpr] = field(default_factory=dict)

    periods_filled: bool = False
    # What shows a row of the table read, under a row condition; and whether a group column is
    # worked out for the shown rows only, so that a condition or an order reads the grouped rows.
    shown: Shown | None = None
    guarded: bool = False

    def select(self, fields: list[SqlField], **changes: Any) -> SqlSelect:
        made = replace(self.base, select=fields, group_by=list(self.keys), **changes)
        return made if self.shown is None else self.shown.fields(made)


@dataclass(frozen=True)
class Relation:
    """A CTE with the group columns ``k0..`` and one column per atom."""

    name: str
    keys: list[SqlExpr]
    atoms: dict[Atom, SqlExpr]
    additive: dict[Atom, bool]
    summed: frozenset[Atom] = frozenset()
    has_row: SqlExpr | None = None  # 1 for a row the read gave, 0 for one a period was added for
    filled: SqlExpr | None = None  # 1 for a row that ``fill`` added, shown whatever it holds

    @classmethod
    def projected(cls, name: str, source: Grouped | Relation) -> Relation:
        """References to the projected keys and atoms retain their temporal type."""

        def column(alias: str, value: SqlExpr) -> SqlExpr:
            return ReplayTimestamp.result(SqlIdentifier([name, alias]), value)

        return cls(
            name,
            [column(f"k{i}", key) for i, key in enumerate(source.keys)],
            {atom: column(f"a{j}", value) for j, (atom, value) in enumerate(source.atoms.items())},
            dict(source.additive),
            source.summed,
            None
            if isinstance(source, Grouped) or source.has_row is None
            else column("h", source.has_row),
            None
            if isinstance(source, Grouped) or source.filled is None
            else column("f", source.filled),
        )


def materialize(ctx: Ctx, grouped: Grouped, stem: str) -> tuple[list[SqlCte], Relation]:
    """The grouped read as a CTE of its own; its inner CTEs are listed before it."""
    name = ctx.name(stem)
    order = list(grouped.atoms)
    fields = [SqlField(expr, f"k{i}") for i, expr in enumerate(grouped.keys)]
    fields += [SqlField(grouped.atoms[atom], f"a{j}") for j, atom in enumerate(order)]
    query = grouped.select(fields, ctes=[])
    return [*grouped.base.ctes, SqlCte(name, query)], Relation.projected(name, grouped)


def grouped(ctx: Ctx, shape: Shape, atoms: list[Atom]) -> Grouped:
    """The atoms read by the shape's group columns, one SELECT if they share one table."""
    built = [_part(ctx, shape, group) for group in _groups(ctx, atoms)]
    if len(built) == 1:
        return built[0]
    return side_by_side(ctx, shape, built)


def zero_where_no_row(ctx: Ctx, value: SqlExpr, none: SqlExpr) -> SqlExpr:
    """A sum that may be added up, read 0 exactly where its measure counted no row (``none``
    holds there) and its own value elsewhere, blank where every value of its rows is blank. The one
    rule for every place a group, a period or a whole answer may hold no row of the measure."""
    return SqlCase([SqlCaseWhen(none, SqlLiteral(ctx.dialect.zero_sum))], value)


def _last_day(ctx: Ctx, atom: Atom | Calc) -> dt.date | None:
    """The last day the loads table covers of an atom's tables (``as_of: loads``), the earliest of
    them; None when it gives none."""
    models = [ctx.model(ctx.measure(n).model) for n in _measures(ctx, atom) if _dated(ctx, n)]
    return min((m.as_of for m in models if m.from_loads and m.as_of is not None), default=None)


def _opens_late(ctx: Ctx, window: Window, atom: Atom) -> bool:
    """Whether a window starts after the last covered day of an atom's tables."""
    last = _last_day(ctx, atom)
    return last is not None and window.start is not None and window.start > last


def after_last_day(
    ctx: Ctx, window: Window, grain: str | None, atom: Atom | Calc, period: SqlExpr | None
) -> SqlExpr | None:
    """The test of a period that starts after the last covered day of an atom's tables; None when
    the window holds none."""
    last = None if period is None or grain is None else _last_day(ctx, atom)
    if last is None or (window.end is not None and window.end <= last):
        return None
    assert period is not None and grain is not None
    return SqlBinary(period, ">", ctx.bucket(grain, ctx.day_literal(last)))


def unless_late(value: SqlExpr, none: SqlExpr, late: SqlExpr | None) -> SqlExpr:
    """A value that reads 0 where no row was read (``none`` holds there), blank instead in a
    ``late`` period: its rows are not loaded yet, so nobody knows that it holds none."""
    if late is None:
        return value
    return SqlCase([SqlCaseWhen(SqlBinary(late, "AND", none), SqlLiteral(None))], value)


def no_row(rows: SqlExpr) -> SqlExpr:
    """``rows`` (a count of the rows a measure counts) is 0."""
    return SqlBinary(rows, "=", SqlLiteral(0))


def _known(value: SqlExpr, rows: SqlExpr) -> SqlExpr:
    """What a ``Known`` reads beside a sum's ``value`` over ``rows`` rows."""
    some = SqlBinary(rows, ">", SqlLiteral(0))
    return SqlCase(
        [
            SqlCaseWhen(SqlBinary(value, "IS NOT", SqlLiteral(None)), SqlLiteral(1)),
            SqlCaseWhen(some, SqlLiteral(0)),
        ]
    )


def blank_where_unknown(value: SqlExpr, known: SqlExpr) -> SqlExpr:
    """A sum's ``value``, blank where ``known`` (the highest ``Known`` of what it adds up) says
    that it read rows and that each of their values is blank."""
    unknown = SqlBinary(known, "=", SqlLiteral(0))
    return SqlCase([SqlCaseWhen(unknown, SqlLiteral(None))], value)


def _empty(ctx: Ctx, leaf: Leaf) -> str | None:
    """What a measure's ``empty:`` says its own value reads where no row of its matched. A
    statistic of its rows and a sort attribute are not that value, and are never set by it."""
    definition = ctx.package.measures.get(leaf.measure)
    if definition is None or leaf.stat is not None or leaf.sort_attribute is not None:
        return None
    return definition.empty


def _not_known(ctx: Ctx, shape: Shape, leaf: Leaf) -> bool:
    """Whether a dated read of a measure cannot tell no rows from rows not loaded, of its own table
    or of one that picks the entities it counts. What a ``for`` entry counts is read as the table
    holds it. A window that starts after the last day the loads table covers holds rows of no load
    that has ended. With ``include_empty`` a read with no days is asked the same: it lists the
    members that have no rows, and such a window holds none for any, whatever declares the day."""
    if not shape.filters:
        return False
    members = ctx.routed.members is not None
    if _asks_days(shape) or members:
        lost = unread(ctx, leaf.measure) if members else unknown(ctx, leaf.measure)
        if lost or cohort_unknown(ctx, (*shape.for_, *leaf.for_)):
            return True
    if _opens_late(ctx, shape.window, leaf):
        return True
    return members and past_coverage(ctx, leaf.measure, shape.window)


def _asks_days(shape: Shape) -> bool:
    """Whether a read is one of the call's own, over a window or by period."""
    dated = shape.window != Window(None, None) or any(key.grain for key in shape.keys)
    return shape.filters and dated


def _period(shape: Shape, keys: list[SqlExpr]) -> SqlExpr | None:
    """The period a read of the call's own groups by; none for a read that takes none of the
    call's filters, or that reads the members or the periods of a statistic one by one."""
    if not shape.filters or any(key.kind == "per" for key in shape.keys):
        return None
    return keys[0] if shape.keys and shape.keys[0].kind == "period" else None


def _blank_over_no_rows(value: SqlExpr, counted: SqlExpr) -> SqlExpr:
    """A count that reads blank over no rows, as a sum does as it is. ``counted`` has a value in
    each row the count reads: a row whose own value is blank is a row, and counts 0."""
    if not _is_count(value):
        return value
    some = SqlBinary(SqlCall("COUNT", [counted]), ">", SqlLiteral(0))
    return SqlCase([SqlCaseWhen(some, value)])


def _each_row(test: SqlExpr | None) -> SqlExpr:
    """1 in each row that passes a measure's own condition, and blank in the others."""
    return SqlLiteral(1) if test is None else SqlCase([SqlCaseWhen(test, SqlLiteral(1))])


def _is_count(value: SqlExpr) -> bool:
    """A COUNT reads 0 over no rows as it is, and is never blank."""
    return isinstance(value, SqlCall) and value.name.upper() == "COUNT"


def _groups(ctx: Ctx, atoms: list[Atom]) -> list[list[Atom]]:
    """The atoms cut by the SELECT that reads them: table, clock, snapshot day, a measure's own
    ``gaps:`` and for set."""
    groups: dict[tuple[object, ...], list[Atom]] = {}
    for atom in atoms:
        if isinstance(atom, Known):  # read with the sum it tells of
            next(group for group in groups.values() if atom.of in group).append(atom)
            continue
        if isinstance(atom, PerStat | Members):
            per = atom if isinstance(atom, PerStat) else atom.of
            groups.setdefault(("per", per), []).append(atom)
            continue
        if isinstance(atom, Converted):
            groups.setdefault(("conversion", atom), []).append(atom)
            continue
        assert isinstance(atom, Leaf)
        measure = ctx.measure(atom.measure)
        own = ctx.package.measures.get(atom.measure)
        cut = (measure.model, measure.clock, _pick(ctx, atom), own and own.gaps, atom.for_)
        groups.setdefault(cut, []).append(atom)
    return list(groups.values())


def _pick(ctx: Ctx, leaf: Leaf) -> str | None:
    measure = ctx.package.measures.get(leaf.measure)
    if measure is None or ctx.model(measure.model).snapshot is None:
        return None
    return "first" if measure.tree.function == "first" else "last"


# ---------------------------------------------------------------- one SELECT
def _part(ctx: Ctx, shape: Shape, atoms: list[Atom]) -> Grouped:
    first = atoms[0]
    if isinstance(first, PerStat | Members):
        return _per_part(ctx, shape, atoms)
    if isinstance(first, Converted):
        return _conversion_part(ctx, shape, first)
    assert isinstance(first, Leaf)
    lead = ctx.measure(first.measure)
    if ctx.model(lead.model).snapshot is not None:
        return _snapshot_part(ctx, shape, lead, [a for a in atoms if isinstance(a, Leaf)])
    reader = Reader(ctx, shape, lead)
    reader.prepare(first.for_)
    leaves = [a for a in atoms if isinstance(a, Leaf)]
    conditions = leaf_conditions(reader, leaves)
    aggregates = {leaf: reader.aggregate(leaf, conditions[leaf]) for leaf in leaves}
    for leaf, (value, additive) in aggregates.items():
        if additive and (
            _not_known(ctx, shape, leaf)
            or (
                _empty(ctx, leaf) == "zero"
                and shape.filters
                and past_ungrained_coverage(ctx, leaf.measure, shape.window, shape.grain)
            )
        ):  # no row says nothing: blank, never 0
            aggregates[leaf] = _blank_over_no_rows(value, _each_row(conditions[leaf])), False
    # A statistic over periods must see an observed period in which only the measure's
    # own condition failed when that period contributes zero.
    keep_periods = shape.keep_empty_periods and any(additive for _, additive in aggregates.values())
    if not keep_periods and all(c is not None for c in conditions.values()) and conditions:
        either = [c for c in conditions.values() if c is not None]
        reader.source.where.append(boolean_chain("OR", either))
    base = reader.source.select([])
    values: dict[Atom, SqlExpr] = {}
    known: dict[Atom, SqlExpr] = {}
    summed: set[Atom] = set()
    summed_guards: dict[Atom, SqlExpr] = {}
    period = _period(shape, reader.keys)
    for leaf, (value, additive) in aggregates.items():
        if additive and not _is_count(value):
            summed.add(leaf)
            guard = (
                has_data_from(ctx, leaf.measure, shape.window, shape.grain)
                if _empty(ctx, leaf) == "zero" and shape.filters
                else None
            )
            if guard is not None:
                summed_guards[leaf] = guard
            # The rows this measure counts: the statement's own, unless the measure keeps fewer
            # of them than its neighbours in this SELECT (its own condition, or a metric's).
            test = conditions[leaf] if keep_periods or len(leaves) > 1 else None
            rows = SqlCall("COUNT", [_each_row(test)])
            if Known(leaf) in atoms:
                known[Known(leaf)] = _known(value, rows)
            if test is not None or not reader.keys:
                none: SqlExpr = no_row(rows)
                if guard is not None:
                    none = SqlBinary(none, "AND", guard)
                value = zero_where_no_row(ctx, value, none)
        if additive and conditions[leaf] is not None:
            late = after_last_day(ctx, shape.window, shape.grain, leaf, period)
            value = unless_late(
                value, no_row(SqlCall("COUNT", [_each_row(conditions[leaf])])), late
            )
        values[leaf] = value
    return Grouped(
        base,
        reader.keys,
        values | known,
        {leaf: add for leaf, (_, add) in aggregates.items()},
        frozenset(summed),
        summed_guards,
        shown=reader.source.shown(),
        guarded=reader.guarded,
    )


def leaf_conditions(reader: Reader, leaves: list[Leaf]) -> dict[Leaf, SqlExpr | None]:
    """The rows each leaf of one read counts beyond the read's own. A composed count_distinct
    counts among the rows the measures it stands beside count: its own
    condition, and the rows that pass any of theirs; none of theirs when one counts every row."""
    found = {leaf: reader.leaf_condition(leaf) for leaf in leaves}
    beside = [found[leaf] for leaf in leaves if leaf.distinct is None]
    if not beside or any(c is None for c in beside):
        return found
    anchored = boolean_chain("OR", [c for c in beside if c is not None])
    for leaf in leaves:
        if leaf.distinct is not None:
            own = found[leaf]
            found[leaf] = anchored if own is None else boolean_chain("AND", [own, anchored])
    return found


class Reader:
    """The rows one measure's table gives a grouped read: its lookups, window, filters, the
    caller's condition and the call's ``for`` entries, and the group columns over them."""

    def __init__(self, ctx: Ctx, shape: Shape, lead: RoutedMeasure) -> None:
        self.ctx = ctx
        self.shape = shape
        self.lead = lead
        self.source = Source(ctx, lead.model)
        self.clock = clock_of(ctx, self.source, lead)
        self.local = None if self.clock is None else ctx.local(self.clock)
        self.keys: list[SqlExpr] = []
        self.guarded = False  # whether a group column is worked out for the shown rows only

    def prepare(self, extra_for: tuple[ForEntry, ...]) -> None:
        """The group columns, the window, the call's filters, the view and the for entries."""
        ctx, shape, lead = self.ctx, self.shape, self.lead
        self.keys = [self.key(key) for key in shape.keys]
        if self.local is not None and lead.window_applied is not False:
            inside = ctx.window_conditions(self.local, shape.window)
            self.source.where.extend(inside)
            if not inside and shape.filters and ctx.grain is not None:
                # Asked by grain, a row with a blank clock is left out, of the total too, and
                # counted as blank_clock.
                self.source.where.append(SqlBinary(self.local, "IS NOT", SqlLiteral(None)))
        if lead.member is not None and ctx.model(lead.model).valid is not None:
            now = self.source.covers(self.source.alias, lead.model, ctx.now_literal())
            self.source.where.extend(now)
        if shape.filters:
            for item in ctx.call.where if shape.where is None else shape.where:
                self.source.where.append(self.filter(item, lead))
        self.source.apply_view(self.local)
        self._show_keys()
        for index, entry in enumerate((*shape.for_, *extra_for)):
            self._for(entry, index)

    def _show_keys(self) -> None:
        """Under a row condition, a group column that a row's value could stop, or that a
        ``having`` of the call reads, is worked out for the shown rows only. A period is the
        clock's own, which the view's tests are read at."""
        shown = self.source.shown()
        if shown is None:
            return
        read = {written(r) for item in self.ctx.call.having for r in references_in(item)}
        if read <= {metric.name for metric in self.ctx.call.metrics}:
            read = set()
        kept = [
            shown.only(key) if read else key if column.grain is not None else shown.value(key)
            for key, column in zip(self.keys, self.shape.keys, strict=True)
        ]
        self.guarded = kept != self.keys
        self.keys = kept

    def moment(self, measure: RoutedMeasure, reference: str) -> SqlExpr:
        """The moment a dated table is read at for a reading."""
        for read in measure.moments:
            if read.reads == reference and read.moment == "now":
                return self.ctx.now_literal()
        # the clock as its wall time, as the dated table's validity is read
        return self.local if self.local is not None else self.ctx.now_literal()

    def read(self, measure: RoutedMeasure, reference: str, places: tuple[str, ...]) -> SqlExpr:
        reading = reading_for(measure, reference, places)
        if reading is None:
            raise Unsupported(reference, f"{measure.name} has no reading of {reference}")
        return self.source.reading(reading, self.moment(measure, reference))

    def key(self, key: Key) -> SqlExpr:
        if key.kind == "period" or (key.kind == "per" and key.grain is not None):
            if self.local is None:
                rows = self.lead.name or "the table that lists these groups"
                raise Unsupported(self.lead.name or None, f"{rows} has no clock to group by")
            assert key.grain is not None
            return self.ctx.bucket(key.grain, self.local)
        assert key.reference is not None
        places = {"by": ("by",), "per": ("per",), "for": ("for",)}[key.kind]
        return self.read(self.lead, key.reference, places)

    def condition(self, node: Any, measure: RoutedMeasure, places: tuple[str, ...]) -> SqlExpr:
        """A row condition over the measure's rows. A row whose chain broke before an attribute
        the condition reads is left out, whatever the condition says of blanks: the condition
        could not test it, and it is counted as filter_untested."""
        found: list[SqlExpr] = []

        def resolve(reference: Reference) -> tuple[SqlExpr, bool]:
            name = written(reference)
            reading = reading_for(measure, name, places)
            if reading is not None:
                moment = self.moment(measure, name)
                unbroken = self.source.found(reading, moment)
                if unbroken is not None and unbroken not in found:
                    found.append(unbroken)
                return self.source.reading(reading, moment), (reading.reads == "clock")
            if len(reference.steps) == 1:
                clocks = {c.name for c in self.ctx.model(measure.model).clocks}
                if name == measure.clock and self.local is not None:
                    return self.local, True
                return self.source.column(name), name in clocks
            raise Unsupported(name, f"{measure.name} has no reading of {name}")

        def operand(reference: Reference) -> tuple[str, str]:
            name = written(reference)
            reading = reading_for(measure, name, places)
            return (reading.supplier, reading.columns[0]) if reading else (measure.model, name)

        check_pairs(self.ctx, node, operand)
        test = condition(self.ctx, node, resolve, None)
        return boolean_chain("AND", [test, *found]) if found else test

    def filter(self, node: Any, measure: RoutedMeasure) -> SqlExpr:
        """A where entry of the call over the measure's rows. Where it reads an attribute through
        a dated table, a row that meets two versions at its moment would stand once per version
        in the lookup; it is kept or dropped once, kept when a version it meets passes. Read
        through a dated table the group columns already join, each copy is the row in the group
        that version gives, and is tested as it is."""
        places = ("where",)
        dated = [r for r in self._readings(node, measure, places) if self.dated_at(r) is not None]
        if (
            not dated
            or self._grouped_through_dated(measure)
            or any(hop.kind == "any" for r in dated if r.way is not None for hop in r.way.hops)
        ):
            return self.condition(node, measure, places)
        decider = Reader(self.ctx, Shape((), self.shape.window, self.shape.grain, ()), measure)
        decider.source.apply_view(decider.local)
        test = decider.condition(node, measure, places)
        inner = decider._pieces(node, measure, places)
        if (shown := decider.source.shown()) is not None:
            inner = [shown.value(piece) for piece in inner]
        outer = self._pieces(node, measure, places)
        passes = SqlCall("MAX", [SqlCase([SqlCaseWhen(test, SqlLiteral(1))], SqlLiteral(0))])
        fields = [SqlField(piece, f"k{i}") for i, piece in enumerate(inner)]
        query = decider.source.select([*fields, SqlField(passes, "pass")], group_by=inner)
        name = self.ctx.name("kept")
        self.source.ctes.extend(query.ctes)
        self.source.ctes.append(SqlCte(name, replace(query, ctes=[])))
        alias = self.ctx.name("kept_rows")
        on = [
            self.ctx.dialect.null_safe_eq(SqlIdentifier([alias, f"k{i}"]), piece)
            for i, piece in enumerate(outer)
        ]
        self.source.joins_after.append(
            SqlJoin("LEFT", SqlTableRef(name, alias), boolean_chain("AND", on))
        )
        return SqlBinary(SqlIdentifier([alias, "pass"]), "=", SqlLiteral(1))

    def _readings(
        self, node: Any, measure: RoutedMeasure, places: tuple[str, ...]
    ) -> list[Reading]:
        found = [reading_for(measure, written(r), places) for r in references_in(node)]
        return [r for r in found if r is not None]

    def dated_at(self, reading: Reading) -> int | None:
        """Where a reading first meets a dated table: the index of its first dated step, or the
        number of its steps when only the table it reads the attribute from is dated."""
        if reading.way is None:
            return None
        for index, hop in enumerate(reading.way.hops):
            if index > 0 and self.ctx.model(hop.model).valid is not None:
                return index
        if reading.reads == "attribute" and self.ctx.model(reading.supplier).valid is not None:
            return len(reading.way.hops)
        return None

    def _grouped_through_dated(self, measure: RoutedMeasure) -> bool:
        for key in self.shape.keys:
            if key.reference is None:
                continue
            places = {"by": ("by",), "per": ("per",), "for": ("for",)}.get(key.kind, ())
            reading = reading_for(measure, key.reference, places)
            if reading is None or (dated := self.dated_at(reading)) is None:
                continue
            # What any() reads is read inside its members' table: the row is joined to no version.
            if reading.way is None or all(h.kind != "any" for h in reading.way.hops[: dated + 1]):
                return True
        return False

    def _pieces(self, node: Any, measure: RoutedMeasure, places: tuple[str, ...]) -> list[SqlExpr]:
        """What a where entry's test depends on for one row, read without any dated table: the
        value of each reading that meets none, and for one that does, the key the row carries
        to the first dated table and the moment it is read at."""
        pieces: list[SqlExpr] = []
        for reference in references_in(node):
            name = written(reference)
            reading = reading_for(measure, name, places)
            if reading is None:
                if name == measure.clock and self.local is not None:
                    pieces.append(self.local)
                else:
                    pieces.append(self.source.column(name))
                continue
            moment = self.moment(measure, name)
            at_index = self.dated_at(reading)
            if at_index is None:
                pieces.append(self.source.reading(reading, moment))
                continue
            assert reading.way is not None
            hops = reading.way.hops
            at = self.source.walk(reading.way, moment, upto=at_index)
            if at_index < len(hops):
                entity = hops[at_index - 1].entity
                on = self.ctx.entity_key(hops[at_index].model, entity)
            else:
                entity = reading.entity or reading.way.entity
                on = self.ctx.entity_key(reading.supplier, entity)
            if on is None:
                raise Unsupported(name, f"{name} is read on no key")
            pieces.extend(self.source.key_on(at, on, entity))
            if self.local is not None and moment is self.local:
                pieces.append(moment)  # a moment of "now" is the same for every row
        return pieces

    def own_condition(self, node: Any) -> SqlExpr:
        check_pairs(
            self.ctx,
            node,
            lambda ref: (self.lead.model, ref.steps[0].name, ref.steps[0].quoted),
        )

        def resolve(reference: Reference) -> tuple[SqlExpr, bool]:
            name = written(reference)
            quoted = len(reference.steps) == 1 and reference.steps[0].quoted
            clocks = {c.name for c in self.ctx.model(self.lead.model).clocks}
            return self.source.column(name, quoted=quoted), name in clocks

        return condition(self.ctx, node, resolve, None)

    def leaf_condition(self, leaf: Leaf) -> SqlExpr | None:
        """The rows a leaf reads beyond the call's: its measure's where and the extra ones."""
        measure = self.ctx.measure(leaf.measure)
        tests: list[SqlExpr] = []
        definition = self.ctx.package.measures.get(leaf.measure)
        if definition is not None and definition.tree.where is not None:
            tests.append(self.own_condition(definition.tree.where))
        tests.extend(self.condition(item, measure, ("where",)) for item in leaf.where)
        return all_of(tests)

    def value(self, leaf: Leaf) -> tuple[str, SqlExpr | None]:
        """A leaf's function and the row value it aggregates (None for count())."""
        measure = self.ctx.measure(leaf.measure)
        if leaf.sort_attribute is not None:
            reading = reading_for(measure, leaf.sort_attribute, ("by",))
            if reading is None or self.dated_at(reading) is not None:
                raise Unsupported(
                    leaf.sort_attribute,
                    "an unprojected sort cannot multiply a measure by matching several versions",
                )
            return leaf.stat or "min", self.read(measure, leaf.sort_attribute, ("by",))
        if leaf.distinct is not None:
            function = leaf.extremum or "count_distinct"
            reading = reading_for(measure, leaf.distinct, ("measure",))
            if reading is not None:  # read as `by` reads the same name, at the same moment
                moment = self.moment(measure, leaf.distinct)
                return function, self.source.reading(reading, moment)
            return function, self.source.column(leaf.distinct.rsplit(".", 1)[-1])
        if measure.member is not None:  # a row with a blank key holds no member
            key = self.ctx.entity_key(measure.model, measure.member)
            key = key or self.ctx.foreign_key(measure.model, measure.member)
            assert key is not None
            columns = [self.source.column(k) for k in key]
            if len(columns) == 1:
                return "count", columns[0]
            held = [SqlBinary(column, "IS NOT", SqlLiteral(None)) for column in columns]
            return "count", SqlCase([SqlCaseWhen(boolean_chain("AND", held), SqlLiteral(1))])
        definition = self.ctx.package.measures.get(leaf.measure)
        if definition is None:
            raise Unsupported(leaf.measure, f"{leaf.measure} is not a measure")
        line = definition.tree
        if line.function == "count":
            return "count", None
        if line.function == "count_distinct":
            name = written(line.argument)
            reading = reading_for(measure, name, ("measure",))
            if reading is None:
                quoted = len(line.argument.steps) == 1 and line.argument.steps[0].quoted
                return "count_distinct", self.source.column(name, quoted=quoted)
            return "count_distinct", self.source.reading(reading, self.moment(measure, name))
        check_pairs(
            self.ctx,
            line.argument,
            lambda ref: (measure.model, ref.steps[0].name, ref.steps[0].quoted),
        )
        return line.function, self.source.value(line.argument)

    def aggregate(self, leaf: Leaf, test: SqlExpr | None) -> tuple[SqlExpr, bool]:
        """A leaf's aggregate over the rows ``test`` keeps of the group's, and whether a missing
        group reads 0."""
        function, value = self.value(leaf)
        if leaf.extremum is not None:
            assert value is not None
            kept = value if test is None else SqlCase([SqlCaseWhen(test, value)])
            result = self.ctx.dialect.extremum(function, kept)
            return ReplayTimestamp.result(result, value), False
        if leaf.sort_attribute is not None:
            assert value is not None
            if test is not None:
                value = SqlCase([SqlCaseWhen(test, value)])
            bound = self.ctx.dialect.greatest if function == "max" else self.ctx.dialect.least
            return bound(value), False
        definition = self.ctx.package.measures.get(leaf.measure)
        p = leaf.p
        any_type = bound_of_any_type(self.ctx, leaf)
        if leaf.stat is not None:
            if function == "count" and leaf.stat == "sum":
                # The row-level sum of an event count is the count.
                return aggregate(self.ctx, "count", value, test), True
            if function not in {"sum", "avg", "min", "max", "median", "percentile"}:
                raise Unsupported(leaf.stat, f"a statistic of {leaf.measure}'s rows")
            whole = definition is not None and whole_row_value(definition.tree.argument)
            made = aggregate(self.ctx, leaf.stat, value, test, p, whole=whole, any_type=any_type)
            return made, False
        if function == "percentile" and definition is not None:
            p = definition.tree.p  # a measure line's own p
        additive = function in {"count", "count_distinct"} or (
            function == "sum" and definition is not None and "sum" in definition.governance.allows
        )
        # Only a count, a sum that may be added up and a distinct count read 0 where a group has
        # no rows of theirs; a non-additive sum and a statistic read blank. A sum's own empty:
        # decides for it instead.
        if function == "sum" and _empty(self.ctx, leaf) is not None:
            additive = _empty(self.ctx, leaf) == "zero"
        whole = definition is not None and whole_row_value(definition.tree.argument)
        made = aggregate(self.ctx, function, value, test, p, whole=whole, any_type=any_type)
        return made, additive

    def _for(self, entry: ForEntry, index: int) -> None:
        """Keep the rows whose entity passes the entry."""
        self.source.where.append(self.for_test(entry, index, keep=True))

    def for_test(self, entry: ForEntry, index: int, *, keep: bool = False) -> SqlExpr:
        """The test a counted row passes when its entity passes the entry; the entry's entities
        are joined beside the row's lookups. With ``keep`` the test only keeps rows (it is not
        read as a flag), so the entities that pass are joined inner: the same rows as the left
        join and its test, which some warehouses plan far worse when several entries are
        joined."""
        ctx = self.ctx
        counted = self.read(self.lead, entry.entity, ("for",))
        cte, passing, by_period = for_cte(ctx, self.shape, entry)
        alias = ctx.name(f"for_{index}")
        tests = [SqlBinary(SqlIdentifier([alias, "k0"]), "=", counted)]
        if by_period:
            assert self.local is not None and ctx.grain is not None
            period = ctx.bucket(ctx.grain, self.local)
            tests.append(SqlBinary(SqlIdentifier([alias, "k1"]), "=", period))
        self.source.ctes.append(cte)
        inner = keep and passing
        self.source.joins_after.append(
            SqlJoin(
                "INNER" if inner else "LEFT",
                SqlTableRef(cte.name, alias),
                boolean_chain("AND", tests),
            )
        )
        found = SqlIdentifier([alias, "k0"])
        if passing:
            return SqlBinary(found, "IS NOT", SqlLiteral(None))
        return SqlBinary(SqlIsNull(found), "AND", SqlBinary(counted, "IS NOT", SqlLiteral(None)))


def clock_of(ctx: Ctx, source: Source, measure: RoutedMeasure) -> SqlExpr | None:
    """The clock that dates a measure's rows: its table's own column, or a borrowed one."""
    if measure.clock is None:
        return None
    for clock in ctx.model(measure.model).clocks:
        if clock.name == measure.clock and clock.borrowed is not None:
            reading = reading_for(measure, measure.clock, ("clock",))
            if reading is not None:
                return source.reading(reading, ctx.now_literal())
            return _borrowed(ctx, source, measure.clock, clock.borrowed)
    return source.column(measure.clock)


def _borrowed(ctx: Ctx, source: Source, name: str, borrowed: Reference) -> SqlExpr:
    """A borrowed clock, ``<chain>.<clock>``: the chain is a plain way to an entity, and the
    clock a column of that entity's primary table, looked up on its key. A row whose way breaks
    reads a blank clock."""
    chain = Reference(borrowed.steps[:-1])
    got = resolve_reference(ctx.package, source.model, chain, place="by")
    if not isinstance(got, Reading) or got.way is None or got.entity is None:
        raise Unsupported(name, f"{name} is reached by no plain way")
    entity = ctx.package.graph.entities.get(got.entity)
    if entity is None or entity.primary_model is None:
        raise Unsupported(name, f"{got.entity} has no primary table to read {name} from")
    moment = ctx.now_literal()
    at = source.walk(got.way, moment)
    column = (borrowed.steps[-1].name,)
    return source.attribute(at, got.entity, entity.primary_model, column, moment, name)


def aggregate(
    ctx: Ctx,
    function: str,
    value: SqlExpr | None,
    test: SqlExpr | None,
    p: Any = None,
    *,
    whole: bool = False,
    any_type: bool = False,
) -> SqlExpr:
    """One aggregate over the rows ``test`` keeps (all rows when it is None). ``whole`` says the
    values are whole numbers, so their sum is one on every warehouse; an average is a float on
    every warehouse. ``any_type`` says that the warehouse may have no MIN or MAX of them: the
    least and the greatest are then picked in the same order."""
    input_value = value
    if test is not None:
        value = SqlCase([SqlCaseWhen(test, value if value is not None else SqlLiteral(1))])
    if function == "count":
        return SqlCall("COUNT", [value if value is not None else SqlLiteral(1)])
    assert value is not None
    if function == "count_distinct":
        return SqlCall("COUNT", [value], distinct=True)
    if function == "sum" and whole:
        return ctx.dialect.whole_sum(SqlCall("SUM", [value]))
    if function == "avg":
        return ctx.dialect.mean(SqlCall("AVG", [value]))
    if function in ("min", "max"):  # a text by code point, as it sorts
        if any_type:
            result = ctx.dialect.greatest(value) if function == "max" else ctx.dialect.least(value)
        else:
            result = SqlCall(_STATS[function], [ctx.dialect.orderable(value)])
        return ReplayTimestamp.result(result, input_value)
    if function in _STATS:
        return SqlCall(_STATS[function], [value])
    if function == "median":
        return ctx.dialect.median(as_double(ctx, value))
    if function == "percentile":
        return ctx.dialect.percentile_cont(as_double(ctx, value), float(p))
    raise Unsupported(function, f"{function}() is not an aggregate here")


def as_double(ctx: Ctx, value: SqlExpr) -> SqlExpr:
    """A value read as a float, so a median or a percentile between two decimals keeps every
    digit on every warehouse, and ClickHouse takes a decimal at all."""
    return ctx.dialect.scalar_call("CAST", [value, SqlLiteral("double")])


# ---------------------------------------------------------------- conversion
def _conversion_part(ctx: Ctx, shape: Shape, atom: Converted) -> Grouped:
    """The base events of the call's groups, window and filters, each once, and of them the
    ones whose keys match a converted event at or after the base event and before it plus the
    window. A conversion is grouped and filtered by its base side: converted
    events keep their own measure's condition and the caller's condition, but not the call's
    filters or window, which pick base events only. Every
    lookup is a LEFT join, so a base event with no match stays counted."""
    node = atom.node
    base = ctx.measure(node.base)
    reader = Reader(ctx, shape, base)
    reader.prepare(atom.for_)
    test = reader.leaf_condition(Leaf(node.base, atom.where))
    if test is not None:
        reader.source.where.append(test)
    if reader.clock is None:
        raise Unsupported(node.base, f"{node.base} has no clock to start a conversion window")
    if node.count * _DAYS_IN[node.unit] > _LONGEST_DAYS:
        # A window past every date a warehouse holds would fail there, not here.
        raise Unsupported(node.base, "a conversion window is at most 1,000 years long")
    keys = [(key, f"k{i}" if i else "k") for i, key in enumerate(node.per)]
    events = _conversion_events(ctx, shape, node.converted, keys)
    reader.source.ctes.append(events)
    alias = ctx.name("converted")
    at = SqlIdentifier([alias, "t"])
    starts = _event_time(ctx, reader.clock)
    count = SqlLiteral(node.count)
    ends = ctx.dialect.later(node.unit, count, starts, ctx.zone, compared=True)
    # Joined on every key, the time test inside the count: ClickHouse takes no inequality
    # between two tables in a join's ON under join_use_nulls.
    on = boolean_chain(
        "AND",
        [
            SqlBinary(SqlIdentifier([alias, column]), "=", reader.read(base, key, ("per",)))
            for key, column in keys
        ],
    )
    reader.source.joins_after.append(SqlJoin("LEFT", SqlTableRef(events.name, alias), on))
    own = _primary(ctx, base)
    event = reader.source.column(own)
    inside = boolean_chain("AND", [SqlBinary(at, ">=", starts), SqlBinary(at, "<", ends)])
    converted: SqlExpr = SqlCall("COUNT", [SqlCase([SqlCaseWhen(inside, event)])], distinct=True)
    match = Leaf(node.converted)
    lost = _asks_days(shape) and unknown(ctx, node.converted)
    if lost or _opens_late(ctx, shape.window, match):  # no match says nothing: blank, never 0
        converted = SqlCase([SqlCaseWhen(SqlBinary(converted, ">", SqlLiteral(0)), converted)])
    else:
        late = after_last_day(ctx, shape.window, shape.grain, match, _period(shape, reader.keys))
        converted = unless_late(converted, no_row(converted), late)
    value = divide(ctx.dialect, converted, SqlCall("COUNT", [event], distinct=True))
    return Grouped(
        reader.source.select([]),
        reader.keys,
        {atom: value},
        {atom: False},
        shown=reader.source.shown(),
        guarded=reader.guarded,
    )


# The most days one unit of a conversion window can hold, and the longest window built.
_DAYS_IN = {
    "minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 31, "quarter": 92, "year": 366,
}  # fmt: skip
_LONGEST_DAYS = 366_000


def _event_time(ctx: Ctx, clock: SqlExpr) -> SqlExpr:
    """The moment of an event, compared with one of another table. BigQuery compares no DATETIME
    with a TIMESTAMP, so there each is a DATETIME."""
    return ctx.dialect.timestamp_cast(clock) if isinstance(ctx.dialect, BigQueryDialect) else clock


def _primary(ctx: Ctx, measure: RoutedMeasure) -> str:
    """The column that keys each event of a conversion operand's table."""
    for key in ctx.model(measure.model).keys:
        if key.kind == "primary" and len(key.columns) == 1:
            return key.columns[0]
    raise Unsupported(measure.name, f"{measure.name}'s events are keyed by no primary key line")


def _conversion_events(ctx: Ctx, shape: Shape, name: str, keys: list[tuple[str, str]]) -> SqlCte:
    """The converted measure's distinct combinations of matching keys and clock."""
    measure = ctx.measure(name)
    reader = Reader(ctx, Shape((), Window(None, None), shape.grain, (), filters=False), measure)
    reader.prepare(())
    _primary(ctx, measure)
    if reader.clock is None:
        raise Unsupported(name, f"{name} has no clock to match a conversion window")
    test = reader.leaf_condition(Leaf(name))
    if test is not None:
        reader.source.where.append(test)
    fields = []
    for key, column in keys:
        value = reader.read(measure, key, ("per",))
        reader.source.where.append(SqlBinary(value, "IS NOT", SqlLiteral(None)))
        fields.append(SqlField(value, column))
    reader.source.where.append(SqlBinary(reader.clock, "IS NOT", SqlLiteral(None)))
    at = SqlField(_event_time(ctx, reader.clock), "t")
    query = reader.source.select([*fields, at], distinct=True)
    return SqlCte(ctx.name("conversion_events"), query)


# ---------------------------------------------------------------- for
def for_cte(ctx: Ctx, shape: Shape, entry: ForEntry) -> tuple[SqlCte, bool, bool]:
    """The entities an entry keeps (or, when an entity with no rows passes, the ones it drops),
    by period when the entry is counted in each row's own period."""
    window, by_period = for_scope(ctx, shape, entry.scope)
    keys: tuple[Key, ...] = (Key(entry.entity, "for", entry.entity),)
    if by_period:
        keys += (Key("period", "period", grain=ctx.grain),)
    formula = NameRef(entry.measure, entry.where)
    require_numeric(ctx, formula)
    atoms = list(parts(ctx, formula))
    leaves = [a for a in atoms if isinstance(a, Leaf)]
    if len(leaves) != len(atoms):
        raise Unsupported(entry.measure, "a for entry counts a measure or a metric of measures")
    inner = grouped(ctx, Shape(keys, window, shape.grain, (), filters=False), list(leaves))
    value = evaluate(ctx, formula, lambda atom: inner.atoms[atom])
    test = SqlBinary(value, entry.op, SqlLiteral(_number(entry.number)))
    # An entity with no rows reads as a group with no rows: a count, a sum that may be added up
    # and a distinct count read 0, anything else reads blank, and a metric reads what its formula
    # makes of those. A blank passes no test. Where the value passes, the members pass less the
    # ones that fail.
    passing = not _passes(over_no_rows(ctx, formula, inner.additive), entry)
    if not passing:
        test = SqlBinary(SqlLiteral(False), "=", test)
        test = SqlBinary(test, "OR", SqlIsNull(value))
    fields = [SqlField(expr, f"k{i}") for i, expr in enumerate(inner.keys)]
    query = inner.select(fields, having=[test])
    return SqlCte(ctx.name("for_entities"), query), passing, by_period


def for_scope(ctx: Ctx, shape: Shape, scope: Any) -> tuple[Window, bool]:
    if isinstance(scope, Period):
        return Window(scope.first_day, scope.last_day), False
    if scope == "all_time":
        return Window(None, None), False
    if scope == "window":
        return ctx.call_window(), False
    # Per period by default: each row's own period of the call's grain, in every statement that
    # reads the call's rows, the ungrouped total among them, so an additive column's total is
    # the sum of its rows.
    return shape.window, ctx.grain is not None


def _passes(value: Fraction | None, entry: ForEntry) -> bool:
    return value is not None and _COMPARED[entry.op](value, Fraction(entry.number))


_COMPARED = {
    "=": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt,
    ">=": operator.ge,
}  # fmt: skip


def _number(value: Any) -> int | float:
    checked = number(value)
    return checked if isinstance(value, int) or isinstance(checked, float) else float(checked)


# ---------------------------------------------------------------- snapshots
def _snapshot_part(ctx: Ctx, shape: Shape, lead: RoutedMeasure, leaves: list[Leaf]) -> Grouped:
    """Each period's closing-day (or opening-day) rows of a snapshot table."""
    model = ctx.model(lead.model)
    snapshot = model.snapshot
    assert snapshot is not None
    reader = Reader(ctx, shape, lead)
    reader.prepare(leaves[0].for_)
    if reader.local is None:
        raise Unsupported(lead.name, "a snapshot is read by its clock")
    member = reader.source.snapshot_member(snapshot.of, lead.name)
    day = ctx.bucket("day", reader.local)
    # The closing day is the last day of the finest period read: a per-grain statistic's own
    # period, else the call's.
    timed = [i for i, k in enumerate(shape.keys) if k.kind == "period" or k.grain is not None]
    period_index = timed[-1] if timed else None
    fields = [SqlField(expr, f"k{i}") for i, expr in enumerate(reader.keys)]
    fields += [SqlField(member, "mk"), SqlField(day, "d")]
    conditions = leaf_conditions(reader, leaves)
    picks = {leaf: _snapshot_value(reader, leaf, member, conditions[leaf]) for leaf in leaves}
    fields += [SqlField(value, f"v{j}") for j, (value, _) in enumerate(picks.values())]
    # A balance with empty: zero counts the rows its own condition keeps on the day read.
    not_known = {leaf for leaf in leaves if _not_known(ctx, shape, leaf)}
    past = {
        leaf
        for leaf in leaves
        if _empty(ctx, leaf) == "zero"
        and shape.filters
        and past_ungrained_coverage(ctx, leaf.measure, shape.window, shape.grain)
    }
    zero = {
        leaf
        for leaf in leaves
        if _empty(ctx, leaf) == "zero" and leaf not in not_known and leaf not in past
    }
    # Nor does a period after the last covered day count them as 0.
    period = _period(shape, reader.keys)
    late = {
        leaf
        for leaf in leaves
        if after_last_day(ctx, shape.window, shape.grain, leaf, period) is not None
    }
    fields += [
        SqlField(_each_row(test), f"c{leaves.index(leaf)}")
        for leaf, test in conditions.items()
        if test is not None and (leaf in zero or leaf in not_known or leaf in late)
    ]
    rows = ctx.name("snapshot_rows")
    dated = SqlBinary(day, "IS NOT", SqlLiteral(None))
    ctes = [SqlCte(rows, reader.source.select(fields, where=[dated]))]
    pick = _pick(ctx, leaves[0]) or "last"
    gaps = _gaps(ctx, leaves, snapshot.gaps)

    def col(table: str, name: str) -> SqlExpr:
        return SqlIdentifier([table, name])

    if gaps == "none":
        days = ctx.name("snapshot_days")
        ctes.append(SqlCte(days, _snapshot_days(ctx, shape, lead, period_index, pick)))
        on = [SqlBinary(col(days, "d"), "=", col(rows, "d"))]
        if period_index is not None:
            on.append(ctx.dialect.null_safe_eq(col(days, "p"), col(rows, f"k{period_index}")))
        base = SqlSelect(
            select=[],
            from_table=SqlTableRef(rows, rows),
            joins=[SqlJoin("INNER", SqlTableRef(days, days), boolean_chain("AND", on))],
        )
        source = rows
    else:
        # Each member's own closing day in the period, and every row of it, as ``gaps: none`` reads
        # every row of the period's: the lookups have run, so one row of an ``any()`` call stands
        # here once per group it reaches, and picking one of them would drop the other groups.
        carried = ctx.name("snapshot_carried")
        partition = [col(rows, "mk")]
        if period_index is not None:
            partition.insert(0, col(rows, f"k{period_index}"))
        closing = SqlWindow(
            SqlCall("MAX" if pick == "last" else "MIN", [col(rows, "d")]), partition
        )
        kept = [SqlField(col(rows, f.alias), f.alias) for f in fields]
        query = SqlSelect([*kept, SqlField(closing, "md")], SqlTableRef(rows, rows))
        ctes.append(SqlCte(carried, query))
        base = SqlSelect(
            select=[],
            from_table=SqlTableRef(carried, carried),
            where=[SqlBinary(col(carried, "d"), "=", col(carried, "md"))],
        )
        source = carried
    keys = [ReplayTimestamp.result(col(source, f"k{i}"), k) for i, k in enumerate(reader.keys)]
    atoms: dict[Atom, SqlExpr] = {}
    additive: dict[Atom, bool] = {}
    summed_guards: dict[Atom, SqlExpr] = {}
    for j, (leaf, (_, function)) in enumerate(picks.items()):
        value = col(source, f"v{j}")
        counted = SqlLiteral(1) if conditions[leaf] is None else col(source, f"c{j}")
        if leaf.extremum is not None:
            atoms[leaf] = ctx.dialect.extremum(function, value)
        elif leaf.sort_attribute is not None:
            bound = ctx.dialect.greatest if function == "max" else ctx.dialect.least
            atoms[leaf] = bound(value)
        elif function == "count_distinct":
            atoms[leaf] = SqlCall("COUNT", [value], distinct=True)
        else:
            atoms[leaf] = SqlCall("SUM", [value])
            if leaf in zero:
                rows_read = SqlCall("COUNT", [counted])
                none: SqlExpr = no_row(rows_read)
                guard = (
                    has_data_from(ctx, leaf.measure, shape.window, shape.grain)
                    if shape.filters
                    else None
                )
                if guard is not None:
                    none = SqlBinary(none, "AND", guard)
                    summed_guards[leaf] = guard
                atoms[leaf] = zero_where_no_row(ctx, atoms[leaf], none)
        # A balance reads blank where it has no rows, unless its empty: says 0; a distinct count
        # reads 0.
        additive[leaf] = function == "count_distinct" or leaf in zero
        if additive[leaf] and leaf in late and conditions[leaf] is not None:
            after = after_last_day(ctx, shape.window, shape.grain, leaf, _period(shape, keys))
            atoms[leaf] = unless_late(atoms[leaf], no_row(SqlCall("COUNT", [counted])), after)
        if leaf in not_known:
            atoms[leaf], additive[leaf] = _blank_over_no_rows(atoms[leaf], counted), False
    return Grouped(replace(base, ctes=ctes), keys, atoms, additive, frozenset(zero), summed_guards)


def _snapshot_days(
    ctx: Ctx, shape: Shape, lead: RoutedMeasure, period_index: int | None, pick: str
) -> SqlSelect:
    """Each period's closing day (for ``first()`` its opening day): the last (first) day of the
    period that has any row of the table, read under the window and the caller's condition. The
    call's other filters choose the rows read on that day and never move it: a member they keep
    with no row that day adds nothing; only a where part that reads nothing but the snapshot's
    clock is a filter on the days, as in the count of `snapshot_missing`."""
    closer = Reader(ctx, Shape((), shape.window, shape.grain, ()), lead)
    local = closer.local
    assert local is not None
    if lead.window_applied is not False:
        closer.source.where.extend(ctx.window_conditions(local, shape.window))
    closer.source.where.append(SqlBinary(local, "IS NOT", SqlLiteral(None)))
    if shape.filters:
        for item in ctx.call.where:
            for part in item.args if isinstance(item, And) else (item,):
                names = {written(r) for r in references_in(part)}
                if names and names <= {lead.clock}:
                    closer.source.where.append(closer.condition(part, lead, ("where",)))
    closer.source.apply_view(local)
    period: list[SqlExpr] = []
    if period_index is not None:
        grain = shape.keys[period_index].grain
        assert grain is not None
        period.append(ctx.bucket(grain, local))
    day = SqlCall("MAX" if pick == "last" else "MIN", [ctx.bucket("day", local)])
    fields = [*(SqlField(p, "p") for p in period), SqlField(day, "d")]
    return closer.source.select(fields, group_by=period)


def _snapshot_value(
    reader: Reader, leaf: Leaf, member: SqlExpr, test: SqlExpr | None
) -> tuple[SqlExpr, str]:
    """The value a snapshot leaf adds up across members on the day read, inside its condition."""
    # A composed count_distinct, min or max reads the rows of the day read, as a count_distinct
    # measure of the table does.
    if leaf.stat is not None and leaf.sort_attribute is None:
        raise Unsupported(leaf.measure, "a snapshot measure is read on its day")
    function, value = reader.value(leaf)
    if function == "count_distinct":
        value = value if value is not None else member
    elif (
        leaf.sort_attribute is None and leaf.extremum is None and function not in {"last", "first"}
    ):
        raise Unsupported(leaf.measure, f"{function}() on a snapshot table")
    if test is not None:
        value = SqlCase([SqlCaseWhen(test, value if value is not None else SqlLiteral(1))])
    assert value is not None
    return value, function


def _gaps(ctx: Ctx, leaves: list[Leaf], table_gaps: str | None) -> str:
    for leaf in leaves:
        definition = ctx.package.measures.get(leaf.measure)
        if definition is not None and definition.gaps is not None:
            return definition.gaps
    return table_gaps or ctx.package.snapshot_gaps


# ---------------------------------------------------------------- per statistics
def _own_last_day(ctx: Ctx, stat: PerStat) -> dt.date | None:
    """The day a statistic's periods are filled to where the answer's are filled to another: the
    last covered day of its tables, today at the latest, when the loads table gives it for each of
    them and the answer reads a table beside them. None where both are filled to the same day."""
    own = {ctx.measure(n).model for n in _measures(ctx, stat) if _dated(ctx, n)}
    days = [model.as_of if model.from_loads else None for model in map(ctx.model, own)]
    beside = {m.model for m in answer_measures(ctx.package, ctx.routed) if m.clock} - own
    known = [day for day in days if day is not None]
    if not beside or not known or len(known) < len(days):
        return None
    return min(*known, ctx.now_local().date())


def _filled_members(
    ctx: Ctx, inner: Grouped, shape: Shape, per: str, own: dt.date | None
) -> tuple[list[SqlCte], Relation]:
    """Fill the inner time grain before reducing its values, to a last day of its ``own`` if it has
    one. Two period keys describe their intersection, which is identified by its first day. This
    also holds for a week split across two months."""
    from ._answer import fill_periods, member_groups

    outer = shape.keys[0].grain if shape.keys and shape.keys[0].kind == "period" else None
    grain_order = ("day", "week", "month", "quarter", "year")
    grains = {per, outer} if outer else {per}
    grain = next(g for g in grain_order if g in grains)
    other_keys = inner.keys[1:-1] if outer else inner.keys[:-1]
    period = inner.keys[-1]
    split_week = grain == "week" and len(grains) == 2

    def intersection(first: SqlExpr, second: SqlExpr) -> SqlExpr:
        return SqlCase([SqlCaseWhen(SqlBinary(first, ">", second), first)], second)

    def split(day: SqlExpr) -> SqlExpr:
        assert outer is not None
        return intersection(ctx.bucket(outer, day), ctx.bucket(per, day))

    if split_week:
        period = intersection(inner.keys[0], period)
    elif grain == outer:
        period = inner.keys[0]
    ctes, layer = materialize(ctx, replace(inner, keys=[period, *other_keys]), "per_member")
    filled, layer = fill_periods(
        ctx,
        layer,
        "day" if split_week else grain,
        shape.window,
        period_key=split if split_week else None,
        mark=own is not None,
        members=member_groups(ctx, shape.keys, []) if shape.every_member else None,
        inner=True,
        own=own,
    )
    anchor = layer.keys[0]
    keys = list(layer.keys[1:])
    if outer is not None:
        keys.insert(0, ctx.bucket(outer, anchor))
    keys.append(ctx.bucket(per, anchor))
    return ctes + filled, replace(layer, keys=keys)


def _per_part(ctx: Ctx, shape: Shape, atoms: list[Atom]) -> Grouped:
    """A statistic over members or periods: each one's value, then the statistic of them."""
    from ._counts import through_period

    first = atoms[0]
    assert isinstance(first, PerStat | Members)
    stat = first if isinstance(first, PerStat) else first.of
    if isinstance(stat.per, str):
        member = Key(stat.per, "per", grain=stat.per)
    else:
        member = Key(written(stat.per), "per", written(stat.per))
    inner_atoms: list[Leaf] = []
    for item in parts(ctx, stat.input, stat.where, stat.for_):
        if not isinstance(item, Leaf):
            raise Unsupported(
                stat.stat, "a statistic is not nested in a statistic or a time function"
            )
        inner_atoms.append(item)
    all_zero = bool(inner_atoms) and all(
        isinstance(a, Leaf)
        and _empty(ctx, a) == "zero"
        and not _not_known(ctx, shape, a)
        and not (
            shape.filters and past_ungrained_coverage(ctx, a.measure, shape.window, shape.grain)
        )
        for a in inner_atoms
    )
    inner_shape = replace(
        shape,
        keys=(*shape.keys, member),
        keep_empty_periods=isinstance(stat.per, str) and (all_zero or ctx.fill_zero),
    )
    # A period kept or filled holds a 0 where no row matched: a sum must not add it to unknown
    # amounts and read 0, so each measure's ``Known`` is read too.
    told: list[Atom] = []
    if stat.stat == "sum" and inner_shape.keep_empty_periods:
        told = [Known(leaf) for leaf in inner_atoms]
    inner = grouped(ctx, inner_shape, [*inner_atoms, *told])
    if over_no_rows(ctx, stat.input, inner.additive, stat.where, stat.for_) != 0:
        told = []
    told = [known for known in told if known in inner.atoms]  # a count is never blank
    periods_filled = (
        ctx.fill_zero
        and shape.fill_members
        and (shape.grain is not None or any(inner.additive.values()))
    )
    own: dt.date | None = None
    if isinstance(stat.per, str) and periods_filled:
        own = _own_last_day(ctx, stat)
        ctes, relation = _filled_members(ctx, inner, shape, stat.per, own)
    else:
        ctes, relation = materialize(ctx, inner, "per_member")
        periods_filled = False
    # A period of the statistic's own that ends before the covered days has no value to count.
    covering = Covering(ctx, shape.window, stat.per if isinstance(stat.per, str) else None)
    own_period = relation.keys[-1] if isinstance(stat.per, str) else None
    value = evaluate(
        ctx,
        stat.input,
        lambda atom: covering.value(atom, relation.atoms[atom], own_period),
        where=stat.where,
        for_=stat.for_,
    )
    held = covering.test(stat, own_period)
    values = ctx.name("per_values")
    fields = [SqlField(k, f"k{i}") for i, k in enumerate(relation.keys)]
    fields.append(SqlField(value, "v"))
    if held is not None:
        fields.append(SqlField(SqlCase([SqlCaseWhen(held, SqlLiteral(1))]), "m"))
    if told:
        counts = [relation.atoms[leaf] for leaf in inner_atoms if Known(leaf) not in told]
        matched = [SqlBinary(relation.atoms[k], "IS NOT", SqlLiteral(None)) for k in told]
        matched += [SqlBinary(count, ">", SqlLiteral(0)) for count in counts]
        some = boolean_chain("OR", matched)
        blank = SqlCaseWhen(boolean_chain("AND", [some, SqlIsNull(value)]), SqlLiteral(0))
        told_of = SqlCase([blank, SqlCaseWhen(some, SqlLiteral(1))])
        # A day before the covered ones adds nothing, so nothing about it is unknown.
        fields.append(SqlField(covering.value(stat, told_of, own_period), "b"))
    listed: list[SqlExpr] = []
    joins: list[SqlJoin] = []
    shown: list[SqlExpr] = []
    if relation.has_row is not None and relation.filled is not None:
        # Filled past the answer's own last day: a period of the answer after it is listed only
        # where the statistic read a row, as any period is that the answer does not fill.
        one = SqlLiteral(1)
        read_or_filled = [SqlBinary(mark, "=", one) for mark in (relation.has_row, relation.filled)]
        listed.append(boolean_chain("OR", read_or_filled))
        if shape.grain is not None:
            any_row = SqlWindow(SqlCall("MAX", [relation.has_row]), list(relation.keys[:-1]))
            fields.append(SqlField(any_row, "h"))
            through_ctes, through = through_period(ctx, shape.grain)
            ctes.extend(through_ctes)
            joins.append(SqlJoin("CROSS", SqlTableRef(through, through)))
            within = SqlBinary(SqlIdentifier([values, "k0"]), "<=", SqlIdentifier([through, "p"]))
            has_row = SqlBinary(SqlIdentifier([values, "h"]), "=", one)
            shown.append(boolean_chain("OR", [has_row, within]))
    ctes.append(
        SqlCte(
            values,
            SqlSelect(
                select=fields,
                from_table=SqlTableRef(relation.name, relation.name),
                where=listed,
            ),
        )
    )
    group = [
        ReplayTimestamp.result(SqlIdentifier([values, f"k{i}"]), key)
        for i, key in enumerate(relation.keys[:-1])
    ]
    member_key = SqlIdentifier([values, f"k{len(shape.keys)}"])
    counted = member_key if held is None else SqlIdentifier([values, "m"])
    read = ReplayTimestamp.result(SqlIdentifier([values, "v"]), value)
    # A sum over members of measures that all set empty: zero reads 0 where no member has a row.
    zero = stat.stat == "sum" and all_zero
    per_guard: SqlExpr | None = None
    if zero and shape.filters:
        seen_sources: set[tuple[str, str | None]] = set()
        guards: list[SqlExpr] = []
        for item in inner_atoms:
            if not isinstance(item, Leaf):
                continue
            routed_m = ctx.measure(item.measure)
            source_key = (routed_m.model, routed_m.clock)
            if source_key in seen_sources:
                continue
            seen_sources.add(source_key)
            guard = has_data_from(ctx, item.measure, shape.window, shape.grain)
            if guard is not None:
                guards.append(guard)
        per_guard = all_of(guards)
    found: dict[Atom, SqlExpr] = {}
    summed_guards: dict[Atom, SqlExpr] = {}
    for atom in atoms:
        if isinstance(atom, Known):
            continue
        if isinstance(atom, Members):
            found[atom] = SqlCall("COUNT", [counted])
        else:
            whole = whole_valued(ctx, stat.input)
            any_type = bound_of_any_type(ctx, stat)
            if of_a_dimension(ctx, stat) and not any_type:
                found[atom] = ReplayTimestamp.result(ctx.dialect.extremum(stat.stat, read), read)
            else:
                found[atom] = aggregate(
                    ctx, stat.stat, read, None, stat.p, whole=whole, any_type=any_type
                )
            members = SqlCall("COUNT", [counted])
            known = _known(found[atom], members) if zero else None
            if told:
                known = SqlCall("MAX", [SqlIdentifier([values, "b"])])
                found[atom] = blank_where_unknown(found[atom], known)
            if known is not None and isinstance(atom, PerStat) and Known(atom) in atoms:
                found[Known(atom)] = known
            if zero:
                none: SqlExpr = no_row(members)
                if per_guard is not None:
                    none = SqlBinary(none, "AND", per_guard)
                    summed_guards[atom] = per_guard
                found[atom] = zero_where_no_row(ctx, found[atom], none)
    base = SqlSelect(
        select=[],
        from_table=SqlTableRef(values, values),
        joins=joins,
        where=[SqlBinary(member_key, "IS NOT", SqlLiteral(None)), *shown],
        ctes=ctes,
    )
    sums = frozenset(atom for atom in atoms if zero and isinstance(atom, PerStat))
    return Grouped(
        base,
        group,
        found,
        {atom: atom in sums for atom in atoms},
        sums,
        summed_guards,
        periods_filled,
    )


# ---------------------------------------------------------------- side by side
def side_by_side(ctx: Ctx, shape: Shape, built: list[Grouped]) -> Grouped:
    """Several grouped reads side by side: UNION ALL, then one GROUP BY on the group columns."""
    ctes: list[SqlCte] = []
    order: list[Atom] = []
    additive: dict[Atom, bool] = {}
    relations: list[Relation] = []
    for part in built:
        part_ctes, relation = materialize(ctx, part, "part")
        ctes.extend(part_ctes)
        relations.append(relation)
        for atom in relation.atoms:
            if atom not in additive:
                order.append(atom)
            additive[atom] = relation.additive.get(atom, False)
    stacked = ctx.name("side_by_side")
    # A part that holds a sum marks its own rows (``n<r>`` is 1 in its branch, blank in the
    # others): where a group has no row of that part, its sums read 0; where it has, their own
    # value, blank among them.
    summed = frozenset(atom for part in built for atom in part.summed)
    summed_guards = {atom: guard for part in built for atom, guard in part.summed_guards.items()}
    marked = [r for r, part in enumerate(built) if part.summed]
    branches = []
    if ctx.package.warehouse == "postgres" and len(relations) > 2:
        # PostgreSQL types a UNION two branches at a time and reads two blanks as text, so a
        # third branch's number would not match. A first branch with no rows gives every column
        # its own type: each read from the relation that holds it.
        owner = {atom: r for r in relations for atom in r.atoms}
        typed = [SqlField(k, f"k{i}") for i, k in enumerate(relations[0].keys)]
        typed += [SqlField(owner[atom].atoms[atom], f"a{j}") for j, atom in enumerate(order)]
        typed += [SqlField(SqlLiteral(1), f"n{r}") for r in marked]
        branches.append(
            SqlSelect(
                select=typed,
                from_table=SqlTableRef(relations[0].name, relations[0].name),
                joins=[SqlJoin("CROSS", SqlTableRef(r.name, r.name)) for r in relations[1:]],
                where=[SqlBinary(SqlLiteral(1), "=", SqlLiteral(0))],
            )
        )
    for index, relation in enumerate(relations):
        fields = [SqlField(k, f"k{i}") for i, k in enumerate(relation.keys)]
        fields += [
            SqlField(relation.atoms.get(atom, SqlLiteral(None)), f"a{j}")
            for j, atom in enumerate(order)
        ]
        fields += [SqlField(SqlLiteral(1 if r == index else None), f"n{r}") for r in marked]
        branches.append(
            SqlSelect(select=fields, from_table=SqlTableRef(relation.name, relation.name))
        )
    ctes.append(SqlCte(stacked, SqlSetQuery("UNION ALL", branches)))
    owned = {atom: r for r, part in enumerate(built) for atom in part.atoms}
    keys = [
        ReplayTimestamp.result(SqlIdentifier([stacked, f"k{i}"]), key)
        for i, key in enumerate(built[0].keys)
    ]
    period = _period(shape, keys)
    atoms: dict[Atom, SqlExpr] = {}
    for j, atom in enumerate(order):
        held = SqlIdentifier([stacked, f"a{j}"])  # blank but in its own part's branch
        top = ctx.dialect.greatest(held) if of_a_dimension(ctx, atom) else SqlCall("MAX", [held])
        late = after_last_day(ctx, shape.window, shape.grain, atom, period)
        if atom in summed:
            rows = SqlCall("COUNT", [SqlIdentifier([stacked, f"n{owned[atom]}"])])
            none: SqlExpr = no_row(rows)
            if atom in summed_guards:
                none = SqlBinary(none, "AND", summed_guards[atom])
            atoms[atom] = unless_late(zero_where_no_row(ctx, top, none), no_row(rows), late)
        elif additive[atom]:
            atoms[atom] = unless_late(
                SqlCall("COALESCE", [top, SqlLiteral(0)]), SqlIsNull(top), late
            )
        else:
            atoms[atom] = ReplayTimestamp.result(top, built[owned[atom]].atoms[atom])
    base = SqlSelect(select=[], from_table=SqlTableRef(stacked, stacked), ctes=ctes)
    return Grouped(
        base, keys, atoms, additive, summed, summed_guards, all(p.periods_filled for p in built)
    )
