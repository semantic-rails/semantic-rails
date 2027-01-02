"""The answer statement and the statements over it: the page, ``rows_total``, the column summaries
and the ungrouped total.

The answer selects only the result columns: the period when the call has a grain, then each ``by``
entry as written, then each value column. It is ordered by
the caller's order, then by every grouping column ascending, each key with NULLS LAST and, on
PostgreSQL, a text key with ``COLLATE "C"``; it has no LIMIT or OFFSET.
With no time function, no fill and one table, the grouped SELECT is the answer itself.

Time functions and ``share`` are computed over the grouped values: running sums by window, an
earlier period by a join on the period moved forward, a rolling sum by adding each period to the
periods it trails. A function that reads earlier periods widens the read back, and the answer keeps
the call's window; where that window cuts its first period, the function has a read of its own, so
no other column counts a day before the window. ``"fill": "zero"`` crosses the window's periods, up
to the earliest ``data_through``, with the groups seen, and reads 0 for counts and sums there.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import reduce
from typing import TYPE_CHECKING, Any, Literal

from semantic_rails._grammar.words import _TO_DATE
from semantic_rails.dialects import (
    BigQueryDialect,
    ClickHouseDialect,
    DuckDbDialect,
    PostgresDialect,
)
from semantic_rails.grammar import (
    And,
    Arithmetic,
    At,
    CallNode,
    Comparison,
    InList,
    Lit,
    NameRef,
    Negative,
    Rank,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    _walk,
)
from semantic_rails.package_files import references_in
from semantic_rails.refusal import CallError
from semantic_rails.routing import Reading, RoutedMeasure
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
    sql_nodes,
)

from ._comparison import check_pairs, result_operand
from ._context import (
    Ctx,
    ReplayTimestamp,
    Unsupported,
    Window,
    divide,
    period_start,
    reading_for,
    shift,
    whole_periods,
    whole_valued,
    written,
)
from ._counts import through_period, total_coverage
from ._coverage import Covering
from ._formula import (
    Atom,
    Calc,
    Earlier,
    Known,
    Leaf,
    Members,
    PerStat,
    RowsRead,
    WindowRows,
    evaluate,
    of_a_dimension,
    parts,
    reads_back,
    require_numeric,
    running_totals,
    split_calcs,
    summed_over_periods,
)
from ._frame import (
    Grouped,
    Key,
    Reader,
    Relation,
    Shape,
    after_last_day,
    blank_where_unknown,
    grouped,
    materialize,
    side_by_side,
    unless_late,
    zero_where_no_row,
)
from ._lower import condition
from ._shown import known_first
from ._source import _own_table, conditions_on

if TYPE_CHECKING:
    from semantic_rails.seam import TableCondition

_FIRST_ROW = "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"
_WITH_ROW_BEFORE = "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"
_GRAIN_NEEDED = {"previous", "rolling", "ytd", "qtd", "mtd", "running"}
_MOST_DAYS = {"day": 1, "week": 7, "month": 31, "quarter": 92, "year": 366}
CalcKey = Calc | Earlier | RowsRead  # what a computed column of the layer is held as


@dataclass(frozen=True)
class Column:
    """One value column: its name and formula."""

    name: str
    formula: Any


@dataclass(frozen=True)
class Answer:
    tree: SqlSelect
    names: tuple[str, ...]
    additive: dict[Atom, bool] = field(default_factory=dict)  # which atoms read 0 over no rows


def call_keys(ctx: Ctx) -> tuple[Key, ...]:
    """The grouping columns in reply order: the period, then every ``by`` entry as written."""
    keys: list[Key] = []
    if ctx.grain is not None:
        keys.append(Key(ctx.grain, "period", grain=ctx.grain))
    for reference in ctx.call.by:
        keys.append(_by_key(ctx, reference))
    return tuple(keys)


def _by_key(ctx: Ctx, reference: Reference) -> Key:
    text = written(reference)
    listed = () if ctx.routed.listing is None else (ctx.routed.listing,)
    for measure in (*ctx.routed.measures, *listed):
        reading = reading_for(measure, text, ("by",))
        if reading is not None and reading.place == "by":
            return Key(reading.name, "by", text, text=_text_kind(ctx, reading))
    raise Unsupported(text, f"no measure of the call is grouped by {text}")


# The calls whose value is a number or a date, and those whose value is text.
_NOT_TEXT_CALLS = {
    "abs", "ceil", "ceiling", "floor", "exp", "ln", "sqrt", "log", "round", "power", "length",
    "date_diff", "date_trunc", "date_add", "now",
}  # fmt: skip
_TEXT_CALLS = {"concat", "lower", "upper", "trim", "replace", "substr", "substring"}


def _text_kind(ctx: Ctx, reading: Reading) -> Literal["text", "unknown"] | None:
    """What is known of a grouping column's type without column types:
    a derived column the engine computes is known text or known not text; a plain column, a key
    or an attribute above all, is not known."""
    if reading.reads == "clock":
        return None
    derived = ctx.model(reading.supplier).derived.get(reading.columns[0])
    return "unknown" if derived is None else _value_kind(derived.value)


def _value_kind(value: Any) -> Literal["text", "unknown"] | None:
    if isinstance(value, Lit):
        return "text" if value.kind == "text" else None
    if isinstance(value, Arithmetic | Negative):
        return None
    if isinstance(value, CallNode):
        if value.name == "cast":
            target = value.args[1]
            return "text" if isinstance(target, Lit) and target.value == "varchar" else None
        if value.name in _NOT_TEXT_CALLS:
            return None
        if value.name in _TEXT_CALLS:
            return "text"
    return "unknown"


def build_answer(
    ctx: Ctx,
    keys: tuple[Key, ...],
    columns: list[Column],
    *,
    ordered: bool,
    members: bool = False,
    fill_allowed: bool = True,
    every_member: bool = False,
) -> Answer:
    """The answer statement for the given grouping columns and value columns; with
    ``fill_allowed`` false, the rows that have rows only, whatever the call's fill; with
    ``every_member``, the groups of the call's member table beside the ones that have rows."""
    grain = next((k.grain for k in keys if k.kind == "period"), None)
    window = ctx.call_window()
    calcs = [p for c in columns for p in parts(ctx, c.formula) if isinstance(p, Calc)]
    atoms = _atoms(ctx, columns, members)
    detail = bool(keys and ctx.call.detail_model and not atoms)
    if not detail and not atoms and any(isinstance(calc.node, At) for calc in calcs):
        # When every value lives at a parent grain, its own facts define the child groups.
        atoms = _atoms(ctx, columns, members, inside_parents=True)
    for calc in calcs:
        _check_calc(ctx, calc, grain, keys)
    by_period = any(isinstance(atom, PerStat) and isinstance(atom.per, str) for atom in atoms)
    if ctx.fill_zero or len(atoms) > 1 or by_period:  # else no period without rows is given a 0
        atoms += [Known(atom) for atom in summed_over_periods(ctx, calcs) if atom in atoms]
    read_window = _widened(ctx, window, grain, calcs)
    cut = (
        read_window != window
        and grain is not None
        and window.start is not None
        and period_start(grain, window.start, ctx.package.week_start) != window.start
    )
    held: list[Calc | Earlier] = (
        [p for c in columns for p in split_calcs(ctx, c.formula)] if cut else list(calcs)
    )
    shape = Shape(
        keys,
        read_window,
        grain,
        ctx.call.for_,
        fill_members=fill_allowed,
        every_member=every_member,
    )
    listed: list[Atom] = []  # what sorts a member is read from its own row
    if every_member:
        listed = [a for a in atoms if isinstance(a, Leaf) and a.sort_attribute is not None]
        atoms = [a for a in atoms if a not in listed]
    if detail:
        reader = Reader(ctx, shape, ctx.measure(""))
        reader.prepare(())
        frame = Grouped(
            reader.source.select([]),
            reader.keys,
            {},
            shown=reader.source.shown(),
            guarded=reader.guarded,
        )
    elif cut:
        frame = _beside_earlier(ctx, shape, window, atoms)
    else:
        frame = grouped(ctx, shape, atoms)
    if every_member and grain is None:
        frame = side_by_side(ctx, shape, [frame, member_groups(ctx, keys, listed)])
    fill = grain is not None and fill_allowed and ctx.fill_zero
    if fill and not cut and not every_member and frame.periods_filled and grain is not None:
        # The inner calendar ordinarily covers every output period. If the window
        # starts partway through its first output period, coverage can end earlier
        # in that same period: the outer period still qualifies even with no inner days.
        first_day = read_window.start
        # With no start, the first observed date can also be past coverage and belong
        # to just one group while other groups first appear in later periods.
        fill = (
            len(keys) > 1
            if first_day is None
            else period_start(grain, first_day, ctx.package.week_start) != first_day
        )
    names = tuple(k.name for k in keys) + tuple(c.name for c in columns)
    extra = _member_fields(ctx, columns) if members else []
    # What lies before the covered days reads blank once every period is there, a filled one too.
    covering = Covering(ctx, read_window, grain)
    late = any(covering.by_period(atom) for atom in frame.atoms)
    if not calcs and not fill and read_window == window and not frame.guarded and not late:
        frame.atoms = {a: covering.value(a, v, None) for a, v in frame.atoms.items()}
        values = [evaluate(ctx, c.formula, lambda atom: frame.atoms[atom]) for c in columns]
        values += [frame.atoms[Members(stat)] for stat, _ in extra]
        fields = _fields(keys, columns, frame.keys, values, extra)
        by_name = dict(zip(names, frame.keys + values, strict=False))
        having = [_having(ctx, item, by_name) for item in ctx.call.having] if ordered else []
        order = _order(ctx, keys, frame.keys, by_name) if ordered else []
        tree = frame.select(fields, having=having, order_by=order)
        if not keys:
            tree = replace(tree, group_by=[])
        return Answer(tree, names + tuple(f"{n}#members" for _, n in extra), frame.additive)
    ctes, layer = materialize(ctx, frame, "grouped")
    # A running total has a value for a group whose rows are all in earlier periods: each period
    # shown lists it, so the groups of a period add up to its total. A fill lists every group up to
    # the period of data_through, and none after it.
    # A period the window cuts is kept for a total too, when its only rows lie before the window.
    totals: list[Calc] = []
    between: list[Calc] = []
    if (len(keys) > 1 or cut) and grain is not None:
        totals = [calc for column in columns for calc in running_totals(ctx, column.formula)]
        # `previous(previous(x))` reads a group with no row in the period between, and lists none.
        between = [
            calc
            for calc in calcs
            if isinstance(calc.node, TimeFunction)
            and calc not in totals
            and _periods_deep(ctx, calc) > 1
        ]
    # Without the fill, the rows of the filled answer less those the fill added.
    # fill_periods already crosses every period with every group, so with mark=True it holds the
    # post-data_through rows a running total or nested previous needs without stacking
    # _with_every_group on top of filled.
    unfilled = bool(totals or between) and ctx.fill_zero and not fill_allowed
    if fill or unfilled:
        assert grain is not None
        fill_ctes, layer = fill_periods(
            ctx,
            layer,
            grain,
            read_window,
            mark=bool(totals or between),
            members=member_groups(ctx, keys, []) if every_member else None,
        )
        ctes += fill_ctes
    elif totals or between:
        assert grain is not None
        group_ctes, layer = _with_every_group(ctx, layer, grain, totals + between, window)
        ctes += group_ctes
    period = layer.keys[0] if grain is not None else None
    layer = replace(layer, atoms={a: covering.value(a, v, period) for a, v in layer.atoms.items()})
    start = None
    if read_window != window and grain is not None and window.start is not None:
        start = ctx.bucket(grain, ctx.day_literal(window.start))
    calc_names: dict[CalcKey, SqlExpr] = {}
    # Earlier periods are read from the last layer before the first of their depth, which holds all
    # they need. Read from the layer before it, each would double the work of a call: DuckDB plans a
    # CTE anew at each use, and ClickHouse, BigQuery and Athena run it anew.
    # Shares not read by a time function run after the time functions so rows kept only for time
    # calculations (hidden by the final WHERE) are excluded from share denominators.
    inside_time: set[Calc | Earlier] = set()
    for item in held:
        part = item.part if isinstance(item, Earlier) else item
        if isinstance(part, Calc) and isinstance(part.node, TimeFunction):
            early = isinstance(item, Earlier) or reads_back(part)
            for inner in parts(ctx, part.node.input, part.where, part.for_):
                if isinstance(inner, Calc):
                    if early and Earlier(inner) in held:
                        inside_time.add(Earlier(inner))
                    inside_time.add(inner)
    outer_shares = [
        item
        for item in held
        if isinstance(item, Calc) and isinstance(item.node, Share) and item not in inside_time
    ]
    base, depth = (layer, calc_names), 0
    for item in sorted(held, key=lambda item: _periods_deep(ctx, item)):
        if (
            item in calc_names
            or item in outer_shares
            or isinstance(item, Calc)
            and isinstance(item.node, Rank)
        ):
            continue
        if _periods_deep(ctx, item) > depth:
            base, depth = (layer, dict(calc_names)), _periods_deep(ctx, item)
        calc_ctes, layer, value = _calc_layer(
            ctx, layer, keys, item, calc_names, window, base, covering
        )
        ctes += calc_ctes
        calc_names[item] = value
    for item in outer_shares:
        if item in calc_names:
            continue
        visible = _shown_rows(
            layer, calc_names, fill=fill, unfilled=unfilled, totals=totals, between=between
        )
        calc_ctes, layer, value = _calc_layer(
            ctx, layer, keys, item, calc_names, window, base, covering, visible=visible
        )
        ctes += calc_ctes
        calc_names[item] = value
    for calc in calcs:
        if isinstance(calc.node, Rank):
            value = evaluate(ctx, calc.node.input, layer.atoms.__getitem__, calc_names.__getitem__)
            # Explicit null ordering agrees across warehouses in either direction.
            terms = [
                SqlOrderTerm(SqlIsNull(value)),
                SqlOrderTerm(value, calc.node.direction.upper()),
            ]
            calc_names[calc] = SqlWindow(SqlCall(calc.node.function.upper(), []), order_by=terms)
    values = [
        evaluate(ctx, c.formula, lambda atom: layer.atoms[atom], lambda calc: calc_names[calc])
        for c in columns
    ]
    values += [layer.atoms[Members(stat)] for stat, _ in extra]
    fields = _fields(keys, columns, layer.keys, values, extra)
    by_name = dict(zip(names, layer.keys + values, strict=False))
    where: list[SqlExpr] = []
    if start is not None:
        where.append(SqlBinary(layer.keys[0], ">=", start))
    shown = _shown_rows(
        layer, calc_names, fill=fill, unfilled=unfilled, totals=totals, between=between
    )
    if shown is not None:
        where.append(shown)
    post = []
    if ordered and ctx.call.having:
        ranks = {
            name
            for name, expr in by_name.items()
            if any(isinstance(node, SqlWindow) for node in sql_nodes(expr))
        }
        for i, item in enumerate(ctx.call.having):
            conjuncts = [item]
            for part in conjuncts:  # an entry's own `and` is staged as separate entries are
                if isinstance(part, And):
                    conjuncts.extend(part.args)
                    continue
                refs = {written(ref) for ref in references_in(part)}
                if not refs & ranks:
                    where.append(_having(ctx, part, by_name))
                elif refs - ranks:  # an `or` or a `not` over both has no one stage
                    raise InvalidPresentation(
                        f"having[{i}]",
                        "A condition mixes ranked and pre-rank columns.",
                        "write rank conditions and the others as distinct having entries, joined by and",
                    )
                else:
                    post.append(part)
    order = _order(ctx, keys, layer.keys, by_name) if ordered else []
    tree = SqlSelect(
        select=fields,
        from_table=SqlTableRef(layer.name, layer.name),
        where=where,
        order_by=order,
        ctes=ctes,
    )
    if post:
        tree = project(ctx, tree, names, post)
    return Answer(tree, names + tuple(f"{n}#members" for _, n in extra), layer.additive)


def _beside_earlier(ctx: Ctx, shape: Shape, window: Window, atoms: list[Atom]) -> Grouped:
    """The atoms over the call's own window, as a call with no time function reads them, beside
    the same ones over the wider window of ``shape``, for the time functions. The first read counts
    its rows: a group it has none of is there for a time function only."""
    own = grouped(ctx, replace(shape, window=window), atoms)
    own.atoms[WindowRows()] = SqlCall("COUNT", [SqlLiteral(1)])
    own.additive[WindowRows()] = True
    wide = grouped(ctx, shape, atoms)
    wide = replace(
        wide,
        atoms={Earlier(atom): value for atom, value in wide.atoms.items()},
        additive={Earlier(atom): additive for atom, additive in wide.additive.items()},
        summed=frozenset(Earlier(atom) for atom in wide.summed),
    )
    return side_by_side(ctx, shape, [own, wide])


def sorted_answer(ctx: Ctx, keys: tuple[Key, ...], columns: list[Column]) -> Answer:
    """Compute hidden keys at the displayed grain, then project the requested columns only."""
    sorts: list[Column] = []
    every_member = ctx.routed.members is not None
    if every_member:
        sorts = [
            Column(name, Leaf("", sort_attribute=name, stat="max" if desc else "min"))
            for name, desc in _attribute_sorts(ctx)
        ]
    elif ctx.call.order_attributes:
        leaves = [Leaf("")] if ctx.call.detail_model else _atoms(ctx, columns, False)
        if not leaves or not all(isinstance(a, Leaf) for a in leaves):
            raise Unsupported(
                "order", "an attribute sort needs one unambiguous set of contributing rows"
            )

        # A scalar key must come from the same governed set of contributing rows.
        def source(leaf: Leaf) -> tuple[object, ...]:
            reading = ctx.measure(leaf.measure)
            definition = ctx.package.measures.get(leaf.measure)
            return (
                reading.model,
                reading.clock,
                leaf.where,
                leaf.for_,
                definition.tree.where if definition else None,
                definition.tree.function
                if definition and ctx.model(reading.model).snapshot
                else None,
            )

        rows = {source(a): a for a in leaves if isinstance(a, Leaf)}
        if len(rows) != 1:
            raise Unsupported(
                "order", "an attribute sort needs one unambiguous set of contributing rows"
            )
        first = next(iter(rows.values()))
        for name, desc in _attribute_sorts(ctx):
            sorts.append(
                Column(name, replace(first, sort_attribute=name, stat="max" if desc else "min"))
            )
    answer = build_answer(ctx, keys, columns + sorts, ordered=True, every_member=every_member)
    if not (sorts or ctx.call.order_metrics):
        return answer
    count = len(keys) + len(columns)
    return _sort_projection(ctx, keys, answer.names[:count], replace(answer.tree, order_by=[]))


def _attribute_sorts(ctx: Ctx) -> list[tuple[str, bool]]:
    """Each attribute the call sorts by and does not show, and whether it sorts descending."""
    descending = {entry.column: entry.descending for entry in reversed(ctx.call.order)}
    names = [written(ref) for ref in ctx.call.order_attributes]
    return [(name, descending[name]) for name in names]


def member_groups(ctx: Ctx, keys: tuple[Key, ...], sorts: list[Atom]) -> Grouped:
    """The groups of the call's member table (``include_empty``), under the caller's view and the
    conditions that test a member: the group columns but the period, and for each sort attribute
    the least or the greatest value its members hold. It holds no measure, so beside the groups
    that have rows it adds a row to the answer and nothing to a value."""
    scan = ctx.routed.members
    assert scan is not None
    if any(_view_reads_dated(ctx, bound) for bound in conditions_on(ctx, scan.lead.model)):
        raise Unsupported(
            "include_empty", f"the members of {scan.entity} cannot be listed under a dated table"
        )
    own = tuple(key for key in keys if key.kind != "period")
    shape = Shape(own, ctx.call_window(), None, scan.for_, where=scan.where)
    reader = Reader(ctx, shape, scan.lead)
    reader.prepare(())
    values: dict[Atom, SqlExpr] = {}
    for sort in sorts:
        assert isinstance(sort, Leaf) and sort.sort_attribute is not None
        value = reader.read(scan.lead, sort.sort_attribute, ("by",))
        bound = ctx.dialect.greatest if sort.stat == "max" else ctx.dialect.least
        values[sort] = bound(value)
    return Grouped(
        reader.source.select([]),
        reader.keys,
        values,
        dict.fromkeys(values, False),
        shown=reader.source.shown(),
        guarded=reader.guarded,
    )


def build_listing(ctx: Ctx, keys: tuple[Key, ...]) -> Answer:
    """The answer of a call with no metric: the distinct groups of its ``by`` over the anchor's
    rows, read as a grouped answer reads them (the same keys, lookups, ``where`` and caller's
    view). The ``SELECT DISTINCT`` is a CTE; the answer reads its columns and orders them, each
    key with blanks last, so an order key need not be one of the distinct columns."""
    lead = ctx.routed.listing
    if lead is None:
        raise Unsupported(None, "the call lists nothing")
    if _borrowed_and_unread(ctx, lead):
        lead = replace(lead, clock=None, clock_set_by=None)
    reader = Reader(ctx, Shape(keys, ctx.call_window(), None, ctx.call.for_), lead)
    if not ctx.call.distinct and any(reader.dated_at(r) is not None for r in lead.readings):
        raise Unsupported(
            "distinct",
            "observation rows require to-one lookups; a dated lookup can match multiple versions",
        )
    reader.prepare(())
    names = tuple(key.name for key in keys)
    fields = [SqlField(expr, name) for expr, name in zip(reader.keys, names, strict=True)]
    attrs = ctx.call.order_attributes
    hidden = []
    for ref in attrs:
        name = written(ref)
        value = reader.read(lead, name, ("by",))
        if ctx.call.distinct:
            descending = next(o.descending for o in ctx.call.order if o.column == name)
            value = ctx.dialect.greatest(value) if descending else ctx.dialect.least(value)
        hidden.append(SqlField(value, name))
    distinct = reader.source.select(
        fields + hidden,
        distinct=ctx.call.distinct and not attrs,
        group_by=reader.keys if ctx.call.distinct and attrs else [],
    )
    return _sort_projection(ctx, keys, names, distinct)


def _sort_projection(
    ctx: Ctx, keys: tuple[Key, ...], names: tuple[str, ...], base: SqlSelect
) -> Answer:
    """Attach one governed sort value per group without adding groups or output columns."""
    listed = ctx.name("listed")
    columns: list[SqlExpr] = [SqlIdentifier([listed, name]) for name in names]
    by_name: dict[str, SqlExpr] = {f.alias: SqlIdentifier([listed, f.alias]) for f in base.select}
    ctes = [*base.ctes, SqlCte(listed, replace(base, ctes=[]))]
    joins = []
    if ctx.call.order_metrics:
        metrics = [Column(m.name, m.formula) for m in ctx.call.order_metrics]
        grouped_sorts = build_answer(
            ctx, keys, metrics, ordered=False, every_member=ctx.routed.members is not None
        ).tree
        source = ctx.name("sort_values")
        joins.append(
            _attach_groups(
                ctx, ctes, grouped_sorts, source, {k.name: by_name[k.name] for k in keys}
            )
        )
        by_name.update({m.name: SqlIdentifier([source, m.name]) for m in metrics})
    order = _order(ctx, keys, columns[: len(keys)], by_name)
    tree = SqlSelect(
        select=[SqlField(column, name) for column, name in zip(columns, names, strict=True)],
        from_table=SqlTableRef(listed, listed),
        order_by=order,
        ctes=ctes,
        joins=joins,
    )
    return Answer(tree, names)


def _attach_groups(
    ctx: Ctx, ctes: list[SqlCte], groups: SqlSelect, name: str, keys: dict[str, SqlExpr]
) -> SqlJoin:
    """Attach at most one independently computed row to each result, including a null group."""
    ctes.extend([*groups.ctes, SqlCte(name, replace(groups, ctes=[]))])
    table = SqlTableRef(name, name)
    if not keys:
        return SqlJoin("CROSS", table)  # A scalar aggregate has one row.
    matches = [
        ctx.dialect.null_safe_eq(left, SqlIdentifier([name, key])) for key, left in keys.items()
    ]
    return SqlJoin("LEFT", table, boolean_chain("AND", matches))


def _borrowed_and_unread(ctx: Ctx, lead: RoutedMeasure) -> bool:
    """A listing's clock is borrowed from another table and nothing it reads is dated by it: the
    listing then reads its rows without the clock, so the lending table is not joined for a clock
    no column reads. Not when a caller's condition on the anchor is tested through a dated
    table: that test reads at the clock. The reply is unchanged: it names the clock when the
    listing reads a dated table (as of now), unless the caller's view hides the clock, and no
    clock when it reads none."""
    if lead.clock is None or any(read.moment != "now" for read in lead.moments):
        return False
    if any(_view_reads_dated(ctx, bound) for bound in conditions_on(ctx, lead.model)):
        return False
    return any(
        clock.name == lead.clock and clock.borrowed is not None
        for clock in ctx.model(lead.model).clocks
    )


def _view_reads_dated(ctx: Ctx, bound: TableCondition) -> bool:
    """Whether a caller's condition is tested through a dated table: a step of its way, or the
    table that lists its entity's members when the test looks that table up (not when the way
    ends on that table's own row, which is read as it stands)."""
    hops = bound.way.hops
    if any(hop.dated for hop in hops):
        return True
    own = _own_table(ctx, bound.entity)
    if own is None or ctx.model(own).valid is None:
        return False
    return own != hops[-1].model or any(hop.kind == "any" for hop in hops)


def _atoms(
    ctx: Ctx, columns: list[Column], members: bool, *, inside_parents: bool = False
) -> list[Atom]:
    found: list[Atom] = []
    for column in columns:
        for part in parts(ctx, column.formula, inside_parents=inside_parents):
            if isinstance(part, Calc) or part in found:
                continue
            found.append(part)
    if members:
        found += [Members(stat) for stat, _ in _member_fields(ctx, columns)]
    return found


def _member_fields(ctx: Ctx, columns: list[Column]) -> list[tuple[PerStat, str]]:
    """A per statistic's column and the statistic, for its count of members in the total; a
    metric is read through its own formula, as ``parts`` reads it."""
    found = []
    for column in columns:
        formula = column.formula
        where: tuple[Any, ...] = ()
        for_: tuple[Any, ...] = ()
        while isinstance(formula, NameRef) and formula.name in ctx.package.metrics:
            metric = ctx.package.metrics[formula.name]
            where = where if formula.where is None else (*where, formula.where)
            for_ = (*for_, *metric.for_)
            formula = metric.tree
        if isinstance(formula, Statistic) and formula.per is not None:
            stat = PerStat(formula.stat, formula.p, formula.input, formula.per, where, for_)
            found.append((stat, column.name))
    return found


def _fields(
    keys: tuple[Key, ...],
    columns: list[Column],
    key_exprs: list[SqlExpr],
    values: list[SqlExpr],
    extra: list[tuple[PerStat, str]],
) -> list[SqlField]:
    fields = [SqlField(expr, key.name) for key, expr in zip(keys, key_exprs, strict=True)]
    names = [c.name for c in columns] + [f"{name}#members" for _, name in extra]
    return fields + [SqlField(v, n) for v, n in zip(values, names, strict=True)]


class InvalidPresentation(Exception):
    def __init__(self, at: str, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.error = CallError(at=at, problem=problem, fix=fix)


def shown_names(ctx: Ctx, keys: tuple[Key, ...], names: tuple[str, ...]) -> tuple[str, ...]:
    # A routed any() group can have a longer output name than the by entry that names it.
    spelled = {key.reference: key.name for key in keys}
    remaining = set(names)
    shown: list[str] = []
    for i, entry in enumerate(ctx.call.show or ()):
        name = spelled.get(entry, entry)
        if name not in remaining:
            raise InvalidPresentation(
                f"show[{i}]",
                f"{entry} must name a unique result column.",
                "name each displayed by entry, grain or metric once",
            )
        remaining.remove(name)
        shown.append(name)
    return tuple(shown)


def project(ctx: Ctx, tree: SqlSelect, names: tuple[str, ...], filters: list[Any]) -> SqlSelect:
    """Project or filter a finished query, preserving its ordering through the outer SELECT."""
    ctx.hold(tree)
    source = ctx.name("result")
    fields = list(tree.select)
    order = []
    for i, term in enumerate(tree.order_by):
        name = next((f.alias for f in fields if f.expression == term.expression), None)
        if name is None:
            name = f"order#{i}"
            fields.append(SqlField(term.expression, name))
        order.append(replace(term, expression=SqlIdentifier([source, name])))
    inner = replace(
        tree,
        select=fields,
        ctes=[],
        order_by=tree.order_by if tree.limit is not None or tree.offset else [],
    )
    by_name = {
        f.alias: ReplayTimestamp.result(SqlIdentifier([source, f.alias]), f.expression)
        for f in fields
    }
    return SqlSelect(
        select=[SqlField(by_name[n], n) for n in names],
        ctes=[*tree.ctes, SqlCte(source, inner)],
        from_table=SqlTableRef(source, source),
        where=[_having(ctx, node, by_name) for node in filters],
        order_by=order,
    )


def _having(ctx: Ctx, node: Any, by_name: dict[str, SqlExpr]) -> SqlExpr:
    check_pairs(ctx, node, lambda ref: result_operand(ctx, ref))
    for part in _walk(node):
        if not isinstance(part, Comparison | InList):
            continue
        values = (part.value,) if isinstance(part, Comparison) else part.values
        if any(isinstance(value, Lit) and value.kind == "number" for value in values):
            metric = next((m for m in ctx.call.metrics if m.name == written(part.name)), None)
            if metric is not None:
                require_numeric(ctx, metric.formula)

    def resolve(reference: Reference) -> tuple[SqlExpr, bool]:
        name = written(reference)
        if name not in by_name and reference in ctx.call.by:
            name = _by_key(ctx, reference).name
        if name not in by_name:
            raise Unsupported(name, f"having reads a result column; {name} is not one")
        return by_name[name], False

    test = condition(ctx, node, resolve, None, of_rows=False)
    if ctx.view is None or not ctx.view.conditions:
        return test
    # A group column read here is blank for a row the view hides.
    groups = [by_name[key.name] for key in call_keys(ctx) if key.name in by_name]
    return known_first(ctx.dialect, test, groups)


def _order(
    ctx: Ctx, keys: tuple[Key, ...], key_exprs: list[SqlExpr], by_name: dict[str, SqlExpr]
) -> list[SqlOrder]:
    """The caller's order, then every grouping column not yet ordered, ascending; blanks last."""
    postgres = ctx.package.warehouse == "postgres"
    kinds = {key.name: key.text for key in keys}
    for ref in ctx.call.order_attributes:
        key = _by_key(ctx, ref)
        kinds[key.name] = key.text

    def ordered(expr: SqlExpr, direction: str, kind: str | None) -> SqlOrder:
        """On PostgreSQL a key that is or may be text sorts by code point;
        one whose type is not known renders as two keys, right for every column type."""
        if kind is not None and ctx.package.warehouse == "clickhouse" and kind != "text":
            # an Enum sorts by its text there, as every text does
            return SqlOrder(expr, direction, True, enum_as_text=True)
        if not postgres or kind is None:
            return SqlOrder(expr, direction, True)
        return SqlOrder(expr, direction, True, "C", text_known=kind == "text")

    # A group column is named by its long form; the form the call wrote in by is taken too
    # (``any(user).country`` for ``account.any(user).country``).
    written_as = {k.reference: k.name for k in keys if k.reference and k.reference not in by_name}
    order: list[SqlOrder] = []
    done: set[str] = set()
    for entry in ctx.call.order:
        column = written_as.get(entry.column, entry.column)
        if column not in by_name:
            if any(m.name == column for m in ctx.call.order_metrics):
                continue  # attached outside the displayed groups
            raise Unsupported(entry.column, f"order names a result column; {entry.column} is not")
        direction = "DESC" if entry.descending else "ASC"
        order.append(ordered(by_name[column], direction, kinds.get(column)))
        done.add(column)
    for key, expr in zip(keys, key_exprs, strict=True):
        if key.name in done:
            continue
        order.append(ordered(expr, "ASC", key.text))
    return order


# ---------------------------------------------------------------- time functions and share
def _check_calc(ctx: Ctx, calc: Calc, grain: str | None, keys: tuple[Key, ...]) -> None:
    node = calc.node
    if isinstance(node, At | Rank):
        return
    if isinstance(node, Share):
        if node.across is not None:
            name = written(node.across)
            if not any(k.kind == "by" and name in {k.name, k.reference} for k in keys):
                raise Unsupported(name, f"share across {name} needs {name} in by")
        return
    if grain is None:
        raise Unsupported(node.function, f"{node.function}() needs a grain in the call")
    if node.function in {"previous", "rolling"}:
        unit = node.unit or grain
        if whole_periods(unit, node.count or 1, grain) is None:
            raise Unsupported(node.function, f"{node.function}() in {unit}s at {grain} grain")


def _widened(ctx: Ctx, window: Window, grain: str | None, calcs: list[Calc]) -> Window:
    """The window read, moved back far enough for every time function's earlier periods; a
    time function inside another reads back from where the outer one reads (``previous(ytd(m))``
    needs the year to date of the period before the window)."""
    if window.start is None or grain is None:
        return window
    starts = [_reads_from(ctx, calc, window.start, grain) for calc in calcs]
    first = min([window.start, *(s for s in starts if s is not None)])
    if any(start is None for start in starts):
        return Window(None, window.end, opens=first)
    return Window(first, window.end)


def _reads_from(ctx: Ctx, calc: Calc, start: dt.date, grain: str) -> dt.date | None:
    """The first day a calc reads when its first answered period starts on ``start``."""
    node = calc.node
    if not isinstance(node, TimeFunction):
        return start
    if node.function in {"previous", "rolling"}:
        start = shift(node.unit or grain, -(node.count or 1), start)
        if node.function == "previous":  # that period is read whole, wherever the window starts
            try:
                start = period_start(grain, start, ctx.package.week_start)
            except OverflowError:  # a week that begins before the first day there is
                start = dt.date.min
    elif node.function in _TO_DATE:
        start = period_start(_TO_DATE[node.function], start, ctx.package.week_start)
    elif node.function == "running" and node.over_all_time:
        return None
    earliest: dt.date | None = start
    for inner in parts(ctx, node.input, calc.where, calc.for_):
        if isinstance(inner, Calc):
            found = _reads_from(ctx, inner, start, grain)
            if found is None:
                return None
            earliest = min(earliest, found) if earliest is not None else found
    return earliest


def _periods_deep(ctx: Ctx, item: Calc | Earlier) -> int:
    """How many joins to earlier periods a calc's value goes through, one inside the other: 1 for
    `previous(x)`, 2 for `previous(rolling(x, 3 months))`, 0 for `ytd(x)`."""
    calc = item.part if isinstance(item, Earlier) else item
    assert isinstance(calc, Calc)
    node = calc.node
    if isinstance(node, At | Rank):
        return 0  # read in a statement of its own, or after every layer
    inner = parts(ctx, node.input, calc.where, calc.for_)
    deep = max((_periods_deep(ctx, each) for each in inner if isinstance(each, Calc)), default=0)
    moved = isinstance(node, TimeFunction) and node.function in {"previous", "rolling"}
    return deep + moved


def _shown_rows(
    layer: Relation,
    calc_names: Mapping[CalcKey, SqlExpr],
    *,
    fill: bool,
    unfilled: bool,
    totals: list[Calc],
    between: list[Calc],
) -> SqlExpr | None:
    """Which rows of ``layer`` belong in the answer: real rows, filled rows, and rows read by a
    total, excluding rows kept only to feed earlier-period calculations."""
    # With a fill the rows from before the window stay too, as rows of 0.
    own_rows = layer.has_row if fill else layer.atoms.get(WindowRows(), layer.has_row)
    tests: list[SqlExpr] = []
    if own_rows is not None and (totals or between or not fill):
        counts = [own_rows, *(calc_names[RowsRead(calc)] for calc in totals)]
        counts += [] if layer.filled is None else [layer.filled]
        tests.append(boolean_chain("OR", [SqlBinary(n, ">", SqlLiteral(0)) for n in counts]))
    if unfilled:
        assert layer.filled is not None
        tests.append(SqlBinary(layer.filled, "=", SqlLiteral(0)))
    return boolean_chain("AND", tests) if tests else None


def _calc_layer(
    ctx: Ctx,
    layer: Relation,
    keys: tuple[Key, ...],
    item: Calc | Earlier,
    done: dict[CalcKey, SqlExpr],
    window: Window,
    base: tuple[Relation, dict[CalcKey, SqlExpr]],
    covering: Covering,
    *,
    visible: SqlExpr | None = None,
) -> tuple[list[SqlCte], Relation, SqlExpr]:
    """A CTE that adds one time function's or share's value to every row of ``layer``, and where
    the layer says which of its rows were added (``has_row``), how many a sum over earlier periods
    reads. Earlier periods are read from ``base``: this layer or one before it, and the calcs it
    holds. A calc adds a column and no row, so their rows are the same."""
    calc = item.part if isinstance(item, Earlier) else item
    assert isinstance(calc, Calc)
    node = calc.node
    early = isinstance(item, Earlier) or reads_back(calc)

    def read(part: Any) -> Any:
        """What the calc reads for a part of its input: the one held for time functions, if any."""
        wide = Earlier(part)
        return wide if early and (wide in layer.atoms or wide in done) else part

    reads: SqlExpr | None = None  # the rows each row of the layer holds for a time function
    if (
        isinstance(node, TimeFunction) or (isinstance(node, Share) and visible is None)
    ) and layer.has_row is not None:
        has_row = layer.has_row if early else layer.atoms.get(WindowRows(), layer.has_row)
        reads = _rows_held(ctx, calc, has_row, done)
    rows_read: SqlExpr | None = None
    # Whether the amounts that a sum over periods adds up are known. It adds up one measure: a
    # formula is summed measure by measure.
    summed = next(iter(summed_over_periods(ctx, [calc])), None)
    known = None if summed is None else layer.atoms.get(read(Known(summed)))

    def value_over(relation: Relation, held: Mapping[CalcKey, SqlExpr]) -> SqlExpr:
        value = evaluate(
            ctx,
            node.input,
            lambda atom: relation.atoms[read(atom)],
            lambda inner: held[read(inner)],
            calc.where,
            calc.for_,
        )
        if reads is None:
            return value
        # An added row holds nothing to add up: it reads 0 beside a total, and blank inside one.
        some = SqlBinary(reads, ">", SqlLiteral(0))
        if relation.filled is not None:  # a filled one holds the 0 it shows
            some = SqlBinary(some, "OR", SqlBinary(relation.filled, ">", SqlLiteral(0)))
        return ReplayTimestamp.result(SqlCase([SqlCaseWhen(some, value)]), value)

    # A total of several tables adds up the periods from the latest of their first days on.
    whole = calc
    if calc.within is not None and isinstance(node, TimeFunction):
        whole = replace(calc, node=replace(node, input=calc.within), within=None)

    def covered_rows(rows: SqlExpr, period: SqlExpr) -> SqlExpr:
        """The rows a sum over periods counts as read: none of a period before the covered days."""
        held = covering.test(whole, period)
        return rows if held is None else SqlCase([SqlCaseWhen(held, rows)], SqlLiteral(0))

    def covered_value(value: SqlExpr, period: SqlExpr) -> SqlExpr:
        """What a sum over periods adds of one of them. A measure is blank before its own first
        day already, and a part of a formula is left out before the formula's."""
        held = None if whole is calc else covering.test(whole, period)
        return value if held is None else SqlCase([SqlCaseWhen(held, value)])

    groups = layer.keys[1:] if keys and keys[0].kind == "period" else layer.keys
    period = layer.keys[0] if keys and keys[0].kind == "period" else None
    ctes: list[SqlCte] = []
    joins: list[SqlJoin] = []
    computed: SqlExpr
    if isinstance(node, At):
        targets = {written(r) for r in node.by}
        parent_keys = tuple(key for key in keys if key.reference in targets)
        for target in targets:
            meanings = {
                (r.reads, r.entity or r.supplier, r.attribute, r.name)
                for measure in ctx.routed.measures
                for r in measure.readings
                if r.place == "by" and r.reference == target
            }
            if len(meanings) != 1:
                raise Unsupported(
                    target, "a parent key must have one shared meaning across the measures"
                )
        parent = build_answer(ctx, parent_keys, [Column("at#value", node.input)], ordered=False)
        name = ctx.name("parent")
        matches = {key.name: layer.keys[keys.index(key)] for key in parent_keys}
        tree, computed = parent.tree, SqlIdentifier([name, "at#value"])
        if parent_keys:
            # A group with no parent row reads what the measures read over no rows, as a plain
            # column beside it does: 0 for a count or a sum that may be added up, else blank.
            tree = replace(tree, select=[*tree.select, SqlField(SqlLiteral(1), "at#row")])
            none = evaluate(
                ctx,
                node.input,
                lambda atom: (
                    Covering(ctx, window, None).value(atom, SqlLiteral(0), None)
                    if parent.additive.get(atom)
                    else SqlLiteral(None)
                ),
                lambda inner: SqlLiteral(None),
            )
            missing = SqlIsNull(SqlIdentifier([name, "at#row"]))
            computed = SqlCase([SqlCaseWhen(missing, none)], computed)
        computed = ReplayTimestamp.result(computed, parent.tree.select[-1].expression)
        joins.append(_attach_groups(ctx, ctes, tree, name, matches))
    elif isinstance(node, Rank):
        raise Unsupported(node.function, "rank is read after having")
    elif isinstance(node, Share):
        partition = [] if period is None else [period]
        if node.across is not None:
            across = written(node.across)
            partition += [
                ctx.dialect.partition_key(expr)
                for key, expr in zip(keys, layer.keys, strict=True)
                if key.kind == "by" and across not in {key.name, key.reference}
            ]
        value = value_over(layer, done)
        if visible is not None:
            value = SqlCase([SqlCaseWhen(visible, value)])
        computed = divide(ctx.dialect, value, SqlWindow(SqlCall("SUM", [value]), partition))
    elif node.function in {"running", "ytd", "qtd", "mtd"}:
        assert period is not None
        value = covered_value(value_over(layer, done), period)
        reads = None if reads is None else covered_rows(reads, period)
        known = None if known is None else covered_value(known, period)
        partition = [ctx.dialect.partition_key(key) for key in groups]
        if node.function in _TO_DATE:
            partition.append(ctx.dialect.period_start(_TO_DATE[node.function], period))
        elif not node.over_all_time and window.start is not None:
            start = ctx.bucket(keys[0].grain or "day", ctx.day_literal(window.start))
            inside = SqlBinary(period, ">=", start)
            value = SqlCase([SqlCaseWhen(inside, value)])
            if reads is not None:
                reads = SqlCase([SqlCaseWhen(inside, reads)], SqlLiteral(0))
            if known is not None:
                known = SqlCase([SqlCaseWhen(inside, known)])
        computed = SqlWindow(SqlCall("SUM", [value]), partition, [SqlOrderTerm(period)], _FIRST_ROW)
        if whole_valued(ctx, node.input):  # an integer on every warehouse
            computed = ctx.dialect.whole_sum(computed)
        if reads is not None:
            rows_read = SqlWindow(
                SqlCall("SUM", [reads]), partition, [SqlOrderTerm(period)], _FIRST_ROW
            )
        if known is not None:
            known = SqlWindow(
                SqlCall("MAX", [known]), partition, [SqlOrderTerm(period)], _FIRST_ROW
            )
    else:
        assert period is not None and keys[0].grain is not None
        source, calcs = base
        if source.has_row is not None:
            reads = _rows_held(ctx, calc, source.has_row, calcs)
            if node.function == "rolling":
                reads = covered_rows(reads, source.keys[0])
        if summed is not None:
            known = source.atoms.get(read(Known(summed)))
        if known is not None:
            known = covered_value(known, source.keys[0])
        input_value = covered_value(value_over(source, calcs), source.keys[0])
        moved_cte, moved = _moved_rows(ctx, source, keys[0].grain, node, input_value, reads, known)
        ctes.append(moved_cte)
        tests = [SqlBinary(SqlIdentifier([moved, "k0"]), "=", period)]
        tests += [
            ctx.dialect.null_safe_eq(SqlIdentifier([moved, f"k{i}"]), key)
            for i, key in enumerate(layer.keys[1:], start=1)
        ]
        joins.append(SqlJoin("LEFT", SqlTableRef(moved, moved), boolean_chain("AND", tests)))
        computed = SqlIdentifier([moved, "v"])
        if node.function == "previous":
            computed = ReplayTimestamp.result(computed, input_value)
        if reads is not None:
            rows_read = SqlCall("COALESCE", [SqlIdentifier([moved, "r"]), SqlLiteral(0)])
        if known is not None:
            known = SqlIdentifier([moved, "b"])
    if known is not None:  # rows were read, and no value of theirs is known
        computed = blank_where_unknown(computed, known)
    if rows_read is not None and isinstance(node, TimeFunction) and node.function != "previous":
        # A total that reads no row of a group listed for another column: 0 for a count or a sum
        # that may be added up, else blank, as a plain column reads there.
        none = evaluate(
            ctx,
            node.input,
            lambda atom: SqlLiteral(
                ctx.dialect.zero_sum if layer.additive.get(read(atom)) else None
            ),
            lambda inner: SqlLiteral(None),
            calc.where,
            calc.for_,
        )
        no_rows = SqlBinary(rows_read, "=", SqlLiteral(0))
        cases = [SqlCaseWhen(no_rows, none)]
        if (held := covering.test(whole, period)) is not None:  # nor is a period before coverage 0
            # a case of its own: PostgreSQL takes the literal's type from the cases beside it
            covered = SqlCaseWhen(SqlBinary(no_rows, "AND", held), none)
            cases = [covered, SqlCaseWhen(no_rows, SqlLiteral(None))]
        computed = SqlCase(cases, computed)
    if isinstance(node, TimeFunction) and node.function != "previous":
        # The covered periods end with the one that holds the last covered day: a total of more
        # days than were loaded is no total to date.
        late = after_last_day(ctx, covering.window, covering.grain, calc, period)
        if late is not None:
            computed = SqlCase([SqlCaseWhen(late, SqlLiteral(None))], computed)
    name = ctx.name("calc")
    fields = [SqlField(k, f"k{i}") for i, k in enumerate(layer.keys)]
    order = list(layer.atoms)
    fields += [SqlField(layer.atoms[a], f"a{j}") for j, a in enumerate(order)]
    if layer.has_row is not None:
        fields.append(SqlField(layer.has_row, "h"))
    if layer.filled is not None:
        fields.append(SqlField(layer.filled, "f"))
    carried = [c for c in done if c != item]
    fields += [SqlField(done[c], f"c{i}") for i, c in enumerate(carried)]
    fields.append(SqlField(computed, f"c{len(carried)}"))
    if rows_read is not None:
        fields.append(SqlField(rows_read, "r"))
    query = SqlSelect(select=fields, from_table=SqlTableRef(layer.name, layer.name), joins=joins)
    ctes.append(SqlCte(name, query))
    relation = Relation.projected(name, layer)
    for i, c in enumerate(carried):
        done[c] = ReplayTimestamp.result(SqlIdentifier([name, f"c{i}"]), done[c])
    if rows_read is not None:
        done[RowsRead(calc)] = SqlIdentifier([name, "r"])
    return (
        ctes,
        relation,
        ReplayTimestamp.result(SqlIdentifier([name, f"c{len(carried)}"]), computed),
    )


def _rows_held(ctx: Ctx, calc: Calc, has_row: SqlExpr, done: Mapping[CalcKey, SqlExpr]) -> SqlExpr:
    """How many rows the input of a time function reads in one row of the layer: the row itself
    for a measure, and what an inner time function reads for its value."""
    found: list[SqlExpr] = []

    def add(rows: SqlExpr) -> SqlExpr:
        if rows not in found:
            found.append(rows)
        return SqlLiteral(0)

    def held(item: Calc) -> SqlExpr:
        if isinstance(item.node, TimeFunction):
            return add(done[RowsRead(item)])
        return evaluate(ctx, item.node.input, lambda _: add(has_row), held, item.where, item.for_)

    evaluate(ctx, calc.node.input, lambda _: add(has_row), held, calc.where, calc.for_)
    return reduce(lambda left, right: SqlBinary(left, "+", right), found or [has_row])


_MOST_ROLLING_PERIODS = 1_000


def _moved_rows(
    ctx: Ctx,
    layer: Relation,
    grain: str,
    node: TimeFunction,
    value: SqlExpr,
    reads: SqlExpr | None,
    known: SqlExpr | None,
) -> tuple[SqlCte, str]:
    """Each row's value carried forward to the period that reads it: one period ``n`` units on
    for ``previous``; the ``n`` units' periods summed for ``rolling``. ``reads``, the rows it
    holds, go with it as ``r``, and ``known`` as ``b``."""
    unit = node.unit or grain
    count = node.count or 1
    groups = [SqlField(k, f"k{i}") for i, k in enumerate(layer.keys) if i > 0]
    carried = [SqlField(value, "v")] + ([] if reads is None else [SqlField(reads, "r")])
    carried += [] if known is None else [SqlField(known, "b")]
    period = layer.keys[0]
    name = ctx.name(node.function)
    if node.function == "previous":
        moved = ctx.dialect.date_add(unit, SqlLiteral(count), period)
        query = SqlSelect(
            select=[SqlField(moved, "k0"), *groups, *carried],
            from_table=SqlTableRef(layer.name, layer.name),
        )
        return SqlCte(name, query), name
    periods = whole_periods(unit, count, grain) or 1
    if periods > _MOST_ROLLING_PERIODS:
        # Each row is written once for each period of the span; past this many a call costs too
        # much to run, so it is refused rather than sent.
        raise Unsupported(
            node.function,
            f"rolling() spans {periods} periods of the grain; at most "
            f"{_MOST_ROLLING_PERIODS} can be summed",
        )
    # The rows are read once, beside the list of periods ahead: ClickHouse writes a CTE out at each
    # use, so a read for each period would multiply all that is under it.
    ahead, spread = ctx.name("periods_ahead"), ctx.name("rolling_rows")
    numbers = SqlSetQuery(
        "UNION ALL", [SqlSelect(select=[SqlField(SqlLiteral(n), "n")]) for n in range(periods)]
    )
    moved = ctx.dialect.date_add(grain, SqlIdentifier([ahead, "n"]), period)
    rows = SqlSelect(
        select=[SqlField(moved, "k0"), *groups, *carried],
        from_table=SqlTableRef(layer.name, layer.name),
        joins=[SqlJoin("CROSS", SqlTableRef(ahead, ahead))],
    )
    keys = [SqlIdentifier([spread, f"k{i}"]) for i in range(len(layer.keys))]
    rolled: SqlExpr = SqlCall("SUM", [SqlIdentifier([spread, "v"])])
    if whole_valued(ctx, node.input):  # an integer on every warehouse
        rolled = ctx.dialect.whole_sum(rolled)
    query = SqlSelect(
        select=[SqlField(k, f"k{i}") for i, k in enumerate(keys)]
        + [SqlField(rolled, "v")]
        + ([] if reads is None else [SqlField(SqlCall("SUM", [SqlIdentifier([spread, "r"])]), "r")])
        + (
            [] if known is None else [SqlField(SqlCall("MAX", [SqlIdentifier([spread, "b"])]), "b")]
        ),
        from_table=SqlTableRef(spread, spread),
        group_by=list(keys),
        ctes=[SqlCte(ahead, numbers), SqlCte(spread, rows)],
    )
    return SqlCte(name, query), name


# ---------------------------------------------------------------- fill
def _days_read(ctx: Ctx, calc: Calc, grain: str) -> int | None:
    """At most how many days before a period a calc reads rows; None: every one before it."""
    node = calc.node
    days = 0
    if isinstance(node, TimeFunction):
        if node.function == "running":  # its window is tested where its rows are counted
            return None
        if node.function in _TO_DATE:
            days = _MOST_DAYS[_TO_DATE[node.function]]
        else:
            days = _MOST_DAYS[node.unit or grain] * (node.count or 1)
    inner = [
        _days_read(ctx, item, grain)
        for item in parts(ctx, node.input, calc.where, calc.for_)
        if isinstance(item, Calc)
    ]
    if None in inner:
        return None
    return days + max((n for n in inner if n is not None), default=0)


def _with_every_group(
    ctx: Ctx, layer: Relation, grain: str, totals: list[Calc], window: Window
) -> tuple[list[SqlCte], Relation]:
    """The layer's rows and, in each period between two rows of a group and after its last one, an
    added row where one of ``totals`` can read an earlier row of the group. ``has_row`` tells the
    two apart: an added row is kept only where a total does read one. Only periods the layer has a
    row in are given one, so no period is added."""
    periods, spans, name = ctx.name("periods"), ctx.name("spans"), ctx.name("every_group")
    own = layer.keys[0]
    first: list[SqlExpr] = []
    earlier = any(
        isinstance(calc.node, TimeFunction) and calc.node.function == "previous" for calc in totals
    )
    if window.start is not None and not earlier:  # `previous` reads a total of a period not shown
        first = [SqlBinary(own, ">=", ctx.bucket(grain, ctx.day_literal(window.start)))]
    shown = SqlSelect(
        select=[SqlField(own, "k0")],
        from_table=SqlTableRef(layer.name, layer.name),
        where=first,
        distinct=True,
    )

    # Each row with the period of its group's next one, or with the last period of all.
    group = [ctx.dialect.partition_key(key) for key in layer.keys[1:]]

    def with_next(call: SqlCall) -> SqlWindow:
        return SqlWindow(call, group, [SqlOrderTerm(own, "DESC")], _WITH_ROW_BEFORE)

    rows = with_next(SqlCall("COUNT", [SqlLiteral(1)]))
    until = SqlCase(
        [SqlCaseWhen(SqlBinary(rows, ">", SqlLiteral(1)), with_next(SqlCall("MAX", [own])))],
        SqlWindow(SqlCall("MAX", [own])),
    )
    carried = [SqlField(key, f"k{i}") for i, key in enumerate(layer.keys)]
    carried += [SqlField(atom, f"a{j}") for j, atom in enumerate(layer.atoms.values())]
    held = [SqlField(layer.has_row or SqlLiteral(1), "h")]
    none = [SqlField(SqlLiteral(0), "h")]
    if layer.filled is not None:
        held.append(SqlField(layer.filled, "f"))
        none.append(SqlField(SqlLiteral(0), "f"))
    spanned = SqlSelect(
        select=[*carried, SqlField(rows, "n"), SqlField(until, "u")],
        from_table=SqlTableRef(layer.name, layer.name),
    )
    before = Relation.projected(spans, layer)
    row, period = before.keys[0], SqlIdentifier([periods, "k0"])
    last = SqlBinary(SqlIdentifier([spans, "n"]), "=", SqlLiteral(1))
    end = SqlIdentifier([spans, "u"])

    def days_before(moment: SqlExpr, days: int) -> SqlExpr:
        return ctx.dialect.date_add("day", SqlLiteral(-days), moment)

    between: list[SqlExpr] = [
        SqlBinary(period, ">", row),
        SqlBinary(period, "<=", end),
        SqlBinary(last, "OR", SqlBinary(period, "<", end)),
        # A group with a row in the very next period has nothing to add: tested on its row alone.
        SqlBinary(last, "OR", SqlBinary(days_before(end, _MOST_DAYS[grain]), ">", row)),
    ]
    reach = [_days_read(ctx, calc, grain) for calc in totals]
    if None not in reach:
        furthest = max(days for days in reach if days is not None)
        between.append(SqlBinary(row, ">=", days_before(period, furthest)))
    # The columns of an added row have the types of the row before, and none of its values.
    blank: dict[Atom, SqlExpr] = {
        atom: SqlCase([SqlCaseWhen(SqlIsNull(row), value)]) for atom, value in before.atoms.items()
    }
    empty = replace(before, atoms=blank)
    added = [SqlField(period, "k0")]
    added += [SqlField(key, f"k{i}") for i, key in enumerate(before.keys) if i > 0]
    missing = SqlBinary(row, "IS NOT", SqlLiteral(None))  # each row added here
    added += [
        SqlField(
            _filled(ctx, empty, atom, missing, after_last_day(ctx, window, grain, atom, period)),
            f"a{j}",
        )
        for j, atom in enumerate(blank)
    ]
    query = SqlSetQuery(
        "UNION ALL",
        [
            SqlSelect(
                select=[*carried, *held],
                from_table=SqlTableRef(layer.name, layer.name),
            ),
            SqlSelect(
                select=[*added, *none],
                from_table=SqlTableRef(spans, spans),
                joins=[SqlJoin("CROSS", SqlTableRef(periods, periods))],
                where=between,
            ),
        ],
    )
    relation = replace(Relation.projected(name, layer), has_row=SqlIdentifier([name, "h"]))
    return [SqlCte(periods, shown), SqlCte(spans, spanned), SqlCte(name, query)], relation


def _groups_seen(layer: Relation) -> SqlSelect:
    """The different groups of the layer, as ``k1..``."""
    return SqlSelect(
        select=[SqlField(k, f"k{i}") for i, k in enumerate(layer.keys) if i > 0],
        from_table=SqlTableRef(layer.name, layer.name),
        distinct=True,
    )


def _with_members(ctx: Ctx, name: str, seen: SqlSelect, members: Grouped) -> list[SqlCte]:
    """The groups ``seen`` and those of the member table, each once, under the names ``seen``
    gives its columns."""
    columns = [f.alias for f in seen.select]
    fields = [SqlField(key, column) for key, column in zip(members.keys, columns, strict=True)]
    listed, every = ctx.name("members"), ctx.name("every_group")
    both = [replace(seen, ctes=[]), _named_rows(listed, columns)]
    return [
        *members.base.ctes,
        *seen.ctes,
        SqlCte(listed, members.select(fields, ctes=[])),
        SqlCte(every, SqlSetQuery("UNION ALL", both)),
        SqlCte(name, replace(_named_rows(every, columns), distinct=True)),
    ]


def _named_rows(name: str, columns: list[str]) -> SqlSelect:
    fields = [SqlField(SqlIdentifier([name, column]), column) for column in columns]
    return SqlSelect(select=fields, from_table=SqlTableRef(name, name))


def _filled(
    ctx: Ctx, layer: Relation, atom: Atom, added: SqlExpr, late: SqlExpr | None = None
) -> SqlExpr:
    """An atom in a row that may be ``added`` (no row of the layer): 0 there for a count and a sum
    that may be added up, but blank in a ``late`` period; a period with rows keeps its own value, a
    blank sum blank."""
    value = layer.atoms[atom]
    if atom in layer.summed:
        return unless_late(zero_where_no_row(ctx, value, added), added, late)
    if layer.additive.get(atom, False):
        return unless_late(SqlCall("COALESCE", [value, SqlLiteral(0)]), SqlIsNull(value), late)
    return value


def fill_periods(
    ctx: Ctx,
    layer: Relation,
    grain: str,
    window: Window,
    *,
    period_key: Callable[[SqlExpr], SqlExpr] | None = None,
    mark: bool = False,
    members: Grouped | None = None,
    inner: bool = False,
    own: dt.date | None = None,
) -> tuple[list[SqlCte], Relation]:
    """Every period of the window up to the earliest data_through, crossed with the groups seen
    and those of ``members``, each count and sum 0 where the group has no rows. ``mark`` keeps every period-group pair
    (including those after data_through) and tells the rows read (``has_row``) from those the
    fill added up to data_through (``filled``). ``inner`` periods are those of a statistic, which
    counts the 0 of a period with rows wherever it lies, and may fill to a last day of its ``own``."""
    periods = ctx.name("periods")
    through_ctes, through = through_period(ctx, grain, own)
    spine_ctes, spine = _spine(ctx, layer, grain, window, through)
    period = SqlIdentifier([periods, "k0"])
    spine_query = SqlSelect(
        select=[SqlField(period_key(period) if period_key else period, "k0")],
        from_table=SqlTableRef(periods, periods),
        joins=[SqlJoin("CROSS", SqlTableRef(through, through))],
        where=[SqlBinary(SqlIdentifier([periods, "k0"]), "<=", SqlIdentifier([through, "p"]))],
    )
    seen = SqlSelect(
        select=[SqlField(layer.keys[0], "k0")], from_table=SqlTableRef(layer.name, layer.name)
    )
    every = ctx.name("every_period")
    every_rows = ctx.name(every + "_rows")
    every_query = SqlSelect(
        select=[SqlField(SqlIdentifier([every_rows, "k0"]), "k0")],
        from_table=SqlTableRef(every_rows, every_rows),
        distinct=True,
        ctes=[SqlCte(every_rows, SqlSetQuery("UNION ALL", [spine_query, seen]))],
    )
    ctes = [*through_ctes, *spine_ctes, SqlCte(periods, spine), SqlCte(every, every_query)]
    joins = []
    group_keys: list[SqlExpr] = []
    if len(layer.keys) > 1:
        groups = ctx.name("groups")
        seen_groups = _groups_seen(layer)
        if members is None:
            ctes.append(SqlCte(groups, seen_groups))
        else:
            ctes += _with_members(ctx, groups, seen_groups, members)
        joins.append(SqlJoin("CROSS", SqlTableRef(groups, groups)))
        group_keys = [SqlIdentifier([groups, f"k{i}"]) for i in range(1, len(layer.keys))]
    tests = [SqlBinary(layer.keys[0], "=", SqlIdentifier([every, "k0"]))]
    tests += [
        ctx.dialect.null_safe_eq(key, group)
        for key, group in zip(layer.keys[1:], group_keys, strict=True)
    ]
    joins.append(SqlJoin("LEFT", SqlTableRef(layer.name, layer.name), boolean_chain("AND", tests)))
    joins.append(SqlJoin("CROSS", SqlTableRef(through, through)))
    # A (group, period) pair after data_through's period is shown only when it has rows, never
    # as 0. With ``mark``, those pairs stay with has_row = 0 and filled = 0 so running totals and
    # nested previous can read earlier rows of every group without another pass over ``filled``.
    within = SqlBinary(SqlIdentifier([every, "k0"]), "<=", SqlIdentifier([through, "p"]))
    kept = SqlBinary(within, "OR", SqlBinary(layer.keys[0], "IS NOT", SqlLiteral(None)))
    name = ctx.name("filled")
    fields = [SqlField(SqlIdentifier([every, "k0"]), "k0")]
    fields += [SqlField(g, f"k{i}") for i, g in enumerate(group_keys, start=1)]
    added = SqlIsNull(layer.keys[0])
    at = None if inner else SqlIdentifier([every, "k0"])
    fields += [
        SqlField(
            _filled(ctx, layer, atom, added, after_last_day(ctx, window, grain, atom, at)),
            f"a{j}",
        )
        for j, atom in enumerate(layer.atoms)
    ]
    if mark:
        one, zero = SqlLiteral(1), SqlLiteral(0)
        filled_row = SqlBinary(added, "AND", within)
        fields.append(SqlField(SqlCase([SqlCaseWhen(added, zero)], one), "h"))
        fields.append(SqlField(SqlCase([SqlCaseWhen(filled_row, one)], zero), "f"))
    query = SqlSelect(
        select=fields,
        from_table=SqlTableRef(every, every),
        joins=joins,
        where=[] if mark else [kept],
    )
    ctes.append(SqlCte(name, query))
    relation = Relation.projected(name, layer)
    if mark:
        relation = replace(
            relation, has_row=SqlIdentifier([name, "h"]), filled=SqlIdentifier([name, "f"])
        )
    return ctes, relation


# A period is a whole number of grains after the first. The offsets are written as digits crossed
# with each other: enough for every period from 0001-01-01 to 9999-12-31 (3,652,059 days, 521,723
# weeks, 119,988 months, 39,996 quarters, 9,999 years).
_OFFSET_DIGITS = {"day": 7, "week": 6, "month": 6, "quarter": 5, "year": 4}
# The fewest days a period of each grain has: an offset whose periods would hold more days than lie
# between the first period and data_through's is never turned into a date, so no date past
# data_through is computed (on ClickHouse such a date would wrap round to 1970).
_FEWEST_DAYS = {"day": 1, "week": 7, "month": 28, "quarter": 90, "year": 365}
# A window of at most this many periods has them written out; a longer one is written as offsets.
_WRITTEN_PERIODS = 1000


def _spine(
    ctx: Ctx, layer: Relation, grain: str, window: Window, through: str
) -> tuple[list[SqlCte], SqlSetQuery | SqlSelect]:
    """The periods a fill may show, as ``k0``. With both ends of a window, each period of the
    window, written out, when there are at most ``_WRITTEN_PERIODS``. Otherwise from the window's
    first period, or with no start from the first period that has a row (beside a total over all
    time, from the window's own first period when that is earlier), each period up to the
    window's last and up to the period of data_through (``through``), written as offsets from the
    first: a window to 9999-12-31 is filled to
    data_through like one with no end."""
    written = ctx.periods(grain, window, _WRITTEN_PERIODS)
    if written is not None:
        return [], SqlSetQuery(
            "UNION ALL",
            [
                SqlSelect(select=[SqlField(ctx.bucket(grain, ctx.day_literal(day)), "k0")])
                for day in written
            ],
        )
    first = ctx.name("first_period")
    if window.start is not None:
        start: SqlExpr = ctx.bucket(grain, ctx.day_literal(window.start))
        first_query = SqlSelect(select=[SqlField(start, "p")])
    else:
        lowest: SqlExpr = SqlCall("MIN", [layer.keys[0]])
        if window.opens is not None:
            opens = ctx.bucket(grain, ctx.day_literal(window.opens))
            lowest = SqlCase([SqlCaseWhen(SqlBinary(lowest, "<", opens), lowest)], opens)
        first_query = SqlSelect(
            select=[SqlField(lowest, "p")], from_table=SqlTableRef(layer.name, layer.name)
        )
    digits = ctx.name("digits")
    digit_rows = SqlSetQuery(
        "UNION ALL", [SqlSelect(select=[SqlField(SqlLiteral(n), "n")]) for n in range(10)]
    )
    places = [ctx.name("digit") for _ in range(_OFFSET_DIGITS[grain])]
    begin, end = SqlIdentifier([first, "p"]), SqlIdentifier([through, "p"])
    span = ctx.dialect.date_diff("day", begin, end)
    fewest = _FEWEST_DAYS[grain]
    offset: SqlExpr = SqlIdentifier([places[0], "n"])
    # Each digit is held to the span on its own, so only the offsets the span needs are made.
    small = [
        SqlBinary(
            SqlBinary(SqlIdentifier([place, "n"]), "*", SqlLiteral(10**power * fewest)), "<=", span
        )
        for power, place in enumerate(places)
    ]
    for power, place in enumerate(places[1:], start=1):
        weighted = SqlBinary(SqlIdentifier([place, "n"]), "*", SqlLiteral(10**power))
        offset = SqlBinary(offset, "+", weighted)
    within = SqlBinary(SqlBinary(offset, "*", SqlLiteral(fewest)), "<=", span)
    kept = ctx.name("kept_offsets")
    kept_query = SqlSelect(
        select=[SqlField(offset, "n"), SqlField(begin, "p")],
        from_table=SqlTableRef(first, first),
        joins=[
            SqlJoin("CROSS", SqlTableRef(through, through)),
            *[SqlJoin("CROSS", SqlTableRef(digits, place)) for place in places],
        ],
        where=[SqlBinary(begin, "IS NOT", SqlLiteral(None)), *small, within],
    )
    period = ctx.dialect.date_add(grain, SqlIdentifier([kept, "n"]), SqlIdentifier([kept, "p"]))
    where: list[SqlExpr] = []
    # data_through is never after now, so a window that ends after today bounds nothing more (and
    # a far end such as 9999-12-31 is past what some warehouses' timestamps hold).
    if window.end is not None and window.end < ctx.now_local().date():
        last = ctx.bucket(grain, ctx.day_literal(window.end))
        where.append(SqlBinary(period, "<=", last))
    spine = SqlSelect(
        select=[SqlField(period, "k0")], from_table=SqlTableRef(kept, kept), where=where
    )
    ctes = [SqlCte(first, first_query), SqlCte(digits, digit_rows), SqlCte(kept, kept_query)]
    return ctes, spine


# ---------------------------------------------------------------- statements over the answer
def page(ctx: Ctx, answer: SqlSelect) -> Statement:
    """The page: the answer with the call's limit and offset."""
    return Statement(
        frozenset({"answer", "page"}),
        replace(answer, limit=ctx.call.limit, offset=ctx.call.offset),
    )


def _over(ctx: Ctx, answer: SqlSelect) -> tuple[str, SqlCte]:
    ctx.hold(answer)
    name = ctx.name("answer")
    return name, SqlCte(name, replace(answer, order_by=[]))


def rows_total(ctx: Ctx, answer: SqlSelect) -> Statement:
    """How many rows the whole answer has, after having."""
    name, cte = _over(ctx, answer)
    query = SqlSelect(
        select=[SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "rows_total")],
        from_table=SqlTableRef(name, name),
        ctes=[cte],
    )
    return Statement(frozenset({"rows_total"}), query)


def column_summaries(
    ctx: Ctx,
    answer: SqlSelect,
    keys: tuple[Key, ...],
    names: tuple[str, ...],
    unfilled: SqlSelect | None = None,
) -> Statement:
    """A short profile of every column over all the answer's rows: for the
    i-th column, ``c<i>_values`` (different values of a group or time column), ``c<i>_min``,
    ``c<i>_max``, on a value column ``c<i>_median``, and on a group or value column
    ``c<i>_type``, the warehouse's name of its type, so a column whose every value is blank, or
    an answer with no row, still has one (DuckDB, PostgreSQL and ClickHouse
    name it, other warehouses leave it out; see ``_with_types``).

    With a grain, ``unfilled`` is the answer with no fill and no ``having`` (it is built
    unordered, and only the ordered answer applies ``having``): the (group, period) pairs that
    have rows. Its pairs counted per period (``e_period``, ``e_rows``) and its different groups
    (``e_groups``) are read beside the summaries, one row per period, so the reply can count the
    empty periods of exactly the range it counts over."""
    ctx.hold(unfilled)
    name, cte = _over(ctx, answer)
    of_dimensions = {m.name for m in ctx.call.metrics if of_a_dimension(ctx, m.formula)}
    fields: list[SqlField] = []
    for i, column in enumerate(names):
        value = SqlIdentifier([name, column])

        def some(summary: SqlExpr, value: SqlExpr = value) -> SqlExpr:
            # Blank over no values on every warehouse: ClickHouse reads 0 and nan otherwise.
            known = SqlBinary(SqlCall("COUNT", [value]), ">", SqlLiteral(0))
            return SqlCase([SqlCaseWhen(known, summary)])

        least, greatest = SqlCall("MIN", [value]), SqlCall("MAX", [value])
        if i < len(keys):
            fields.append(SqlField(SqlCall("COUNT", [value], distinct=True), f"c{i}_values"))
            any_type = keys[i].kind != "period"
        else:
            any_type = column in of_dimensions
        if any_type:  # it may be a boolean, which not every warehouse takes a MIN or a MAX of
            least, greatest = ctx.dialect.least(value), ctx.dialect.greatest(value)
        fields.append(SqlField(some(least), f"c{i}_min"))
        fields.append(SqlField(some(greatest), f"c{i}_max"))
        if i >= len(keys):
            # A value column may hold dates, times or text (min(..), max(..)): read as a
            # number or blank, so the summary never fails the call.
            median = ctx.dialect.median(ctx.dialect.number_or_blank(value))
            fields.append(SqlField(some(median), f"c{i}_median"))
    if not keys:
        fields.extend(total_coverage(ctx))
    typed = [i for i in range(len(names)) if i >= len(keys) or keys[i].kind != "period"]
    query = _with_types(ctx, fields, name, cte, [(i, names[i]) for i in typed])
    if unfilled is not None:
        query = _with_pairs(ctx, query, unfilled, keys, name)
    return Statement(frozenset({"column_summaries"}), query)


def _with_types(
    ctx: Ctx,
    fields: list[SqlField],
    name: str,
    cte: SqlCte,
    typed: list[tuple[int, str]],
    *,
    probe: bool = False,
) -> SqlSelect:
    """The summaries over the answer, with ``c<i>_type`` for each column of ``typed``: the
    warehouse's own name of the column's type, read from the column and not from its values, so
    a column has a type when the answer has no row or every value is blank.

    DuckDB and PostgreSQL name the type of a blank of the column: one row (``SELECT 1``) left
    joined to the answer on a condition that never holds. ClickHouse names the type of the
    column's minimum, which keeps the column's type over no rows. On other warehouses, only
    a type probe reads the type of the blank, and on BigQuery, which refuses an outer join with
    no equality between its sides, of ANY_VALUE over no rows: NULL, of the column's own type
    whatever it is (docs.cloud.google.com/bigquery/docs/reference/standard-sql/
    aggregate_functions)."""
    table = SqlTableRef(name, name)
    if isinstance(ctx.dialect, ClickHouseDialect):
        fields = fields + [
            SqlField(
                SqlCall("toTypeName", [SqlCall("MIN", [SqlIdentifier([name, column])])]),
                f"c{i}_type",
            )
            for i, column in typed
        ]
        return SqlSelect(select=fields, from_table=table, ctes=[cte])
    pg_type = isinstance(ctx.dialect, DuckDbDialect | PostgresDialect)
    joined = not isinstance(ctx.dialect, BigQueryDialect)
    if not typed or (not probe and not pg_type):
        return SqlSelect(select=fields, from_table=table, ctes=[cte])
    summary = ctx.name("summary")
    one = ctx.name("one_row") if joined else ""
    types = ctx.name("column_types")
    blank = ctx.name("blank")

    def type_name(column: str) -> SqlExpr:
        expr: SqlExpr = SqlIdentifier([blank, column])
        if probe and isinstance(ctx.dialect, PostgresDialect):
            # An untyped ELSE resolves even nested domains to the underlying type. Keep the
            # regtype here: the numeric gate compares type identities after this projection.
            base = SqlCase([SqlCaseWhen(SqlLiteral(True), expr)], SqlLiteral(None))
            return SqlCall("PG_TYPEOF", [base])
        if pg_type:
            return SqlCast(SqlCall("PG_TYPEOF", [expr]), "VARCHAR")
        if not joined:
            expr = SqlCall("ANY_VALUE", [expr])
        function = "SYSTEM$TYPEOF" if ctx.package.warehouse == "snowflake" else "TYPEOF"
        return SqlCall(function, [expr])

    type_fields = [SqlField(type_name(column), f"c{i}_type") for i, column in typed]
    of_answer = SqlTableRef(name, blank)
    if joined:
        never = SqlBinary(SqlLiteral(1), "=", SqlLiteral(0))
        type_query = SqlSelect(
            select=type_fields,
            from_table=SqlTableRef(one, one),
            joins=[SqlJoin("LEFT", of_answer, never)],
        )
    else:  # an aggregate with no GROUP BY gives its one row over no rows too
        type_query = SqlSelect(select=type_fields, from_table=of_answer, where=[SqlLiteral(False)])
    out = [SqlField(SqlIdentifier([summary, f.alias]), f.alias) for f in fields]
    out += [SqlField(SqlIdentifier([types, f.alias]), f.alias) for f in type_fields]
    return SqlSelect(
        select=out,
        from_table=SqlTableRef(summary, summary),
        joins=[SqlJoin("CROSS", SqlTableRef(types, types))],
        ctes=[
            cte,
            SqlCte(summary, SqlSelect(select=fields, from_table=table)),
            *([SqlCte(one, SqlSelect(select=[SqlField(SqlLiteral(1), "one")]))] if joined else []),
            SqlCte(types, type_query),
        ],
    )


def _with_pairs(
    ctx: Ctx, summaries: SqlSelect, unfilled: SqlSelect, keys: tuple[Key, ...], answer: str
) -> SqlSelect:
    """The summaries beside the counts of the unfilled answer: one row per period that has
    pairs, ``e_period`` and ``e_rows`` (its pairs), and one more row with a blank period and 0,
    so there is a row whatever the answer holds; every row carries the summaries,
    ``e_groups`` (the different combinations of the group columns, those of the member table among
    them under ``include_empty``; 1 with none, when there is a row) and ``e_filled``, the filled rows the answer shows: its rows, after ``having``, whose
    (group, period) pair has no rows. The summaries' own CTEs, the
    answer among them, are read at the top, so the answer is read where both use it."""
    rows = ctx.name("unfilled")
    groups = ctx.name("unfilled_groups")
    groups_n = ctx.name(groups + "_n")
    counts = ctx.name("pairs")
    summary = ctx.name("summaries")
    filled = ctx.name("filled_shown")
    group_fields = [
        SqlField(SqlIdentifier([rows, key.name]), f"g{i}")
        for i, key in enumerate(keys)
        if key.kind != "period"
    ] or [SqlField(SqlLiteral(1), "g0")]
    distinct = SqlSelect(select=group_fields, from_table=SqlTableRef(rows, rows), distinct=True)
    seen = [SqlCte(groups, distinct)]
    if ctx.routed.members is not None:  # a member with no rows is a group too
        seen = _with_members(ctx, groups, distinct, member_groups(ctx, keys, []))
    period = next(key.name for key in keys if key.kind == "period")
    first = SqlIdentifier([rows, period])
    per_period = SqlSelect(
        select=[
            SqlField(first, "e_period"),
            SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "e_rows"),
        ],
        from_table=SqlTableRef(rows, rows),
        group_by=[first],
    )
    none = SqlSelect(
        select=[
            SqlField(ctx.dialect.timestamp_cast(SqlLiteral(None)), "e_period"),
            SqlField(SqlLiteral(0), "e_rows"),
        ]
    )
    group_count = SqlSelect(
        select=[SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "e_groups")],
        from_table=SqlTableRef(groups, groups),
    )
    same_pair = [
        SqlBinary(SqlIdentifier([answer, key.name]), "=", SqlIdentifier([rows, key.name]))
        if key.kind == "period"
        else ctx.dialect.null_safe_eq(
            SqlIdentifier([answer, key.name]), SqlIdentifier([rows, key.name])
        )
        for key in keys
    ]
    shown = SqlSelect(
        select=[SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "e_filled")],
        from_table=SqlTableRef(answer, answer),
        joins=[SqlJoin("LEFT", SqlTableRef(rows, rows), boolean_chain("AND", same_pair))],
        where=[SqlBinary(SqlIdentifier([rows, period]), "IS", SqlLiteral(None))],
    )
    fields = [SqlField(SqlIdentifier([summary, f.alias]), f.alias) for f in summaries.select]
    fields += [
        SqlField(SqlIdentifier([counts, "e_period"]), "e_period"),
        SqlField(SqlIdentifier([counts, "e_rows"]), "e_rows"),
        SqlField(SqlIdentifier([groups_n, "e_groups"]), "e_groups"),
        SqlField(SqlIdentifier([filled, "e_filled"]), "e_filled"),
    ]
    return SqlSelect(
        select=fields,
        from_table=SqlTableRef(summary, summary),
        joins=[
            SqlJoin("CROSS", SqlTableRef(counts, counts)),
            SqlJoin("CROSS", SqlTableRef(groups_n, groups_n)),
            SqlJoin("CROSS", SqlTableRef(filled, filled)),
        ],
        ctes=[
            *summaries.ctes,
            SqlCte(summary, replace(summaries, ctes=[])),
            SqlCte(rows, unfilled),
            *seen,
            SqlCte(counts, SqlSetQuery("UNION ALL", [per_period, none])),
            SqlCte(groups_n, group_count),
            SqlCte(filled, shown),
        ],
    )


def totalled(ctx: Ctx, columns: list[Column]) -> list[Column]:
    """The value columns that have a total: not one that needs a grain, not a share, and not
    one that reads a non-additive ``sum(col)`` over its rows anywhere in its formula, bare or in
    arithmetic, since an ungrouped total is the rollup its rule refuses."""
    kept = []
    for column in columns:
        found = list(parts(ctx, column.formula))
        calcs = [p for p in found if isinstance(p, Calc)]
        if any(
            isinstance(c.node, Share | At | Rank) or c.node.function in _GRAIN_NEEDED for c in calcs
        ):
            continue
        if any(_not_rolled_up(ctx, p) for p in found):
            continue
        kept.append(column)
    return kept


def _not_rolled_up(ctx: Ctx, atom: Any) -> bool:
    """Whether an atom is a measure's own ``sum`` over its rows that its rule keeps from being
    added up past the stored rows."""
    if not isinstance(atom, Leaf) or atom.stat is not None or atom.distinct is not None:
        return False
    definition = ctx.package.measures.get(atom.measure)
    if definition is None:
        return False
    return definition.tree.function == "sum" and "sum" not in definition.governance.allows


def total(ctx: Ctx, columns: list[Column]) -> Statement | None:
    """One ungrouped statement: the call with by, grain, having, order and limit removed."""
    kept = totalled(ctx, columns)
    if not kept:
        return None
    built = build_answer(ctx, (), kept, ordered=False, members=True)
    return Statement(frozenset({"total"}), built.tree, tuple(c.name for c in kept))
