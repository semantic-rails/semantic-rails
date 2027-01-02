"""One table read with the lookups its ways need.

A way's first hop is the counted row's own key; each later hop looks up the model that carries the
next key, on that model's own key for the entity before it. An attribute is read from its supplier,
looked up on the supplier's key; nothing is looked up when the row already is the entity's own row,
so a key-only read joins nothing. Every lookup is a LEFT join on every warehouse, and what is read of
a row looked up is blank where there is no row, a derived column too. A dated table is
read at a moment: a version covers it when its start is blank or at or before it, and its end blank
or after it. An ``any()`` step reads the different members' values once each, so one counted row
stands once in each group it reaches; from a dated member table, those of the versions that hold
now. What a way reads past an ``any()`` step is read inside the
members' own table, with the lookups that need, and a dated table looked up there is read at the
member's own clock (``member_time``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from semantic_rails._view_slots import placed
from semantic_rails.dialects import BigQueryDialect, ClickHouseDialect
from semantic_rails.grammar import Reference
from semantic_rails.routing import EntityWay, Hop, Reading
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCase,
    SqlCaseWhen,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlInQuery,
    SqlIsNull,
    SqlJoin,
    SqlLiteral,
    SqlParameter,
    SqlSelect,
    SqlTableRef,
    boolean_chain,
)

from ._comparison import check_pairs
from ._context import (
    Ctx,
    ReplayTimestamp,
    SessionTime,
    Unsupported,
    ViewTest,
    all_of,
    paired,
    written,
)
from ._lower import Column, condition, row_value
from ._shown import Shown, aliases_in, blank_without_a_row, conjuncts, plain_tests, renamed

if TYPE_CHECKING:
    from semantic_rails.seam import TableCondition


@dataclass
class _Lookup:
    table: SqlTableRef
    keys: list[SqlExpr]
    dates: list[SqlExpr]
    visibility: list[SqlExpr]
    shown: tuple[SqlExpr, ...] = ()  # what shows the row found (`_shown`)
    dates_in_where: bool = False
    # The rows read before the join, and what is read of them by column: set when no part of the
    # key is blank without a row, so that nothing in the join would tell whether one was found.
    rows: Source | None = None
    read: dict[tuple[str, bool], SqlExpr] = field(default_factory=dict)  # by name, in quotes

    def join(self) -> SqlJoin:
        dates = [] if self.dates_in_where else self.dates
        return SqlJoin(
            "LEFT", self.table, boolean_chain("AND", [*self.keys, *dates, *self.visibility])
        )


@dataclass
class _Any:
    """The different members' values of one ``any()`` step, read once each: each value is read
    by ``inner``, the members' own table with its lookups."""

    alias: str
    model: str
    link: tuple[str, ...]  # the member model's columns that carry the entity before the step
    carried: tuple[SqlExpr, ...]  # that entity's key, as the counted row carries it
    moment: SqlExpr | None  # now, for a dated member table: the moment its versions are read at
    inner: Source
    clock: SqlExpr | None  # the member's own clock, the moment of a dated lookup past the step
    values: list[SqlExpr] = field(default_factory=list)


@dataclass(frozen=True)
class Carried:
    """Where a way has got to: the alias whose row carries the key, its model and columns."""

    alias: str
    model: str
    columns: tuple[str, ...]
    member: _Any | None = None  # set when the way passed an any() step
    inner: Carried | None = None  # with member: where the way got to inside the members' table


def members_as_of_now(hop: Hop) -> str:
    """Why a dated table of an ``any()`` step's members is not read at another moment than now."""
    return f"{hop.name} reads a dated table, whose members are read as of now only"


class Source:
    """One model's rows, the lookups read from them, and the conditions on them."""

    def __init__(self, ctx: Ctx, model: str) -> None:
        self.ctx = ctx
        self.model = model
        self.alias = ctx.alias(model)
        self._steps: list[_Lookup | _Any] = []
        self._looked: dict[tuple[object, ...], _Lookup] = {}
        self._read_first: dict[str, _Lookup] = {}  # by alias, the lookups with ``rows``
        self._found: dict[str, SqlExpr] = {}  # by alias, the test that a row was looked up
        self._members: dict[tuple[object, ...], _Any] = {}
        self.where: list[SqlExpr] = []
        self._view_tests: list[SqlExpr] = []  # the caller's view's, each also in ``where``
        self.ctes: list[SqlCte] = []
        self.joins_after: list[SqlJoin] = []  # joins the builder adds beside the lookups
        # why a dated table read here has no moment (the members of any() with several clocks)
        self.no_moment: str | None = None

    # ------------------------------------------------------------ columns
    def column(
        self,
        name: str,
        alias: str | None = None,
        model: str | None = None,
        *,
        quoted: bool = False,
    ) -> SqlExpr:
        """A column of a model read under ``alias``; a derived column is its expression. Without a
        row looked up it is blank, as a column of the table is: an expression that makes a value of
        blanks is computed only where a row was found."""
        alias = alias or self.alias
        model = model or self.model
        first = self._read_first.get(alias)
        if first is not None:
            assert first.rows is not None
            # only where an unquoted name is read in upper case are the two spellings two columns
            quoted = quoted and self.ctx.dialect.folds_unquoted_to_upper
            value = first.rows.column(name, quoted=quoted)
            first.read[name, quoted] = value
            return self._like(SqlIdentifier([alias, name], quoted=quoted), value)
        made_from = self.written_as(name, model)
        if made_from is None:
            return SqlIdentifier([alias, name], quoted=quoted)
        stored = Column(lambda real, *, quoted=False: SqlIdentifier([alias, real], quoted=quoted))
        value = row_value(self.ctx, made_from, stored)
        found = self._found.get(alias)
        if found is None or blank_without_a_row(value):
            return value
        return self._like(SqlCase([SqlCaseWhen(found, value)]), value)

    def _like(self, made: SqlExpr, value: SqlExpr) -> SqlExpr:
        """``made`` of ``value``, still known as a UTC time where the value is one, so that what
        stands beside it is read in UTC too; in a UTC package every clock is."""
        return made if self.ctx.zone == "UTC" else ReplayTimestamp.result(made, value)

    def written_as(self, name: str, model: str | None = None) -> Any | None:
        """What a derived column of ``model`` is written as, the columns it compares noted for the
        type check; None for a column of the table."""
        model = model or self.model
        derived = self.ctx.model(model).derived.get(name)
        if derived is None:
            return None
        check_pairs(
            self.ctx,
            derived.value,
            lambda ref: (model, ref.steps[0].name, ref.steps[0].quoted),
        )
        return derived.value

    def value(self, value: Any) -> SqlExpr:
        """A row value over the counted table's columns, as a measure takes it from each row."""
        return row_value(self.ctx, value, Column(self.column, self.written_as))

    def snapshot_member(self, entity: str | None, measure: str) -> SqlExpr:
        """A snapshot without an entity holds one level on each recorded day."""
        if entity is None:
            return SqlLiteral(1)
        columns = self.ctx.foreign_key(self.model, entity) or self.ctx.entity_key(
            self.model, entity
        )
        if columns is None or len(columns) != 1:
            raise Unsupported(measure, f"a snapshot names its {entity} by one column")
        return self.column(columns[0])

    # ------------------------------------------------------------ lookups
    def look_up(
        self,
        model: str,
        on: Sequence[str],
        carried: Sequence[SqlExpr],
        moment: SqlExpr | None,
        *,
        required: list[SqlExpr] | None = None,
    ) -> str:
        """The alias of ``model`` looked up on its columns ``on`` equal to the ``carried`` key."""
        dated = self.ctx.model(model).valid
        key = (model, tuple(on), tuple(repr(c) for c in carried), repr(moment) if dated else None)
        lookup = self._looked.get(key)
        if lookup is None:
            alias = self.ctx.alias(model)
            # A row found holds every part of its key, so a part that is blank without a row tells
            # whether there is one.
            held = next((c for c in on if blank_without_a_row(self.column(c, alias, model))), None)
            if held is None:
                table = SqlTableRef(self.ctx.name(f"lookup_{model}"), alias)
                rows = Source(self.ctx, model)
                rows.apply_view(None)
                self._read_first[alias] = lookup = _Lookup(table, [], [], [], rows=rows)
            else:
                table, tests = lookup_source(self.ctx, alias, model, on, self.ctes)
                lookup = _Lookup(table, [], [], tests, _shown_by(self.ctx, table, model, tests))
            keys: list[SqlExpr] = [
                SqlBinary(self.column(column, alias, model), "=", value)
                for column, value in zip(on, carried, strict=True)
            ]
            self._found[alias] = _known(self.column(held or on[0], alias, model))
            dates = []
            if dated is not None:
                if moment is None:
                    raise Unsupported(
                        None,
                        self.no_moment or "a dated step is read at a moment; this read has none",
                    )
                for column in dated if held is None else ():
                    in_quotes = column in self.ctx.model(model).valid_in_quotes
                    self.column(column, alias, model, quoted=in_quotes)
                dates = self.covers(alias, model, moment)
            if not seen_alone(self.ctx, model):
                # Shown are the rows a row shown leads to: at its key and its moment, from a row
                # that is itself shown.
                before = [t for a in aliases_in(keys) for t in self._shown_on_the_way(a)]
                lookup.shown = (*before, *keys, *dates)
            lookup.keys, lookup.dates = keys, dates
            self._steps.append(lookup)
            self._looked[key] = lookup
        if (
            required is not None
            and lookup.dates
            and isinstance(self.ctx.dialect, ClickHouseDialect)
        ):
            # This row condition already rejects a missing member. Test the version in the
            # same WHERE, at the row's moment, without an additional read to find the moments.
            required.extend(lookup.dates)
            lookup.dates_in_where = True
        return lookup.table.alias

    def _shown_on_the_way(self, alias: str) -> tuple[SqlExpr, ...]:
        steps = (step for step in self._steps if isinstance(step, _Lookup))
        return next((step.shown for step in steps if step.table.alias == alias), ())

    def version_dates(self, alias: str, model: str) -> list[SqlExpr]:
        """The two columns of ``valid:``, in quotes where the rename of one writes it so."""
        defn = self.ctx.model(model)
        assert defn.valid is not None
        return [
            SqlIdentifier([alias, column], quoted=column in defn.valid_in_quotes)
            for column in defn.valid
        ]

    def covers(self, alias: str, model: str, moment: SqlExpr) -> list[SqlExpr]:
        """A version covers the moment: from blank or at or before it, to blank or after it. The
        version's dates are read as a clock is, as wall times in the package's zone, like the
        moment: a date begins at midnight on the zone's clock.

        Where a date of the version and the moment both have a time of day, the two are compared
        as moments, in UTC (``Ctx.utc``). Their wall times may stand in another order: when the
        zone sets its clocks back, an hour is shown twice."""
        dates = self.version_dates(alias, model)
        start, end = (self.ctx.local(date) for date in dates)
        if isinstance(moment, SqlLiteral) and not isinstance(self.ctx.dialect, BigQueryDialect):
            # now, with its time of day, which BigQuery does not compare with a date
            start, end = SessionTime.stored(start), SessionTime.stored(end)
        tests: list[SqlExpr] = [SqlBinary(start, "<=", moment), SqlBinary(end, ">", moment)]
        at = self.ctx.utc_of(moment)
        if at is not None:
            for i, (date, test) in enumerate(zip(dates, ("<=", ">"), strict=True)):
                # A moment is blank where its clock is a date: then the wall times decide, as a
                # day is counted. Written with tests alone, and the same for a clock as for now,
                # so that the check of a caller's view finds its conditions in it (``seam``).
                own = self.ctx.utc(date)
                a_day = SqlBinary(SqlIsNull(own), "OR", SqlIsNull(at))
                by_wall = SqlBinary(a_day, "AND", tests[i])
                tests[i] = SqlBinary(SqlBinary(own, test, at), "OR", by_wall)
        return [
            SqlBinary(SqlIsNull(start), "OR", tests[0]),
            SqlBinary(SqlIsNull(end), "OR", tests[1]),
        ]

    def key_on(self, at: Carried, on: Sequence[str], entity: str) -> tuple[SqlExpr, ...]:
        """The key of ``entity`` that ``at`` carries, its parts paired with ``on`` through the
        entity's primary line (``paired``)."""
        return paired(on, at.columns, self.carried_key(at), self.ctx.primary_line(entity))

    def carried_key(self, carried: Carried) -> tuple[SqlExpr, ...]:
        if carried.member is not None:
            assert carried.inner is not None
            member = carried.member
            return tuple(
                self._member_value(member, v) for v in member.inner.carried_key(carried.inner)
            )
        return tuple(self.column(c, carried.alias, carried.model) for c in carried.columns)

    def walk(self, way: EntityWay, moment: SqlExpr | None, upto: int | None = None) -> Carried:
        """Follow a way's hops (all of them, or the first ``upto``) from the counted row."""
        hops = way.hops if upto is None else way.hops[:upto]
        first = hops[0]
        if first.model != self.model or first.kind not in {"own_key", "role"}:
            raise Unsupported(way.entity, "a way starts at the counted row's own key")
        return self._follow(Carried(self.alias, self.model, first.columns), hops, moment)

    def _follow(self, at: Carried, hops: Sequence[Hop], moment: SqlExpr | None) -> Carried:
        """Follow ``hops[1:]`` from ``at``, the row ``hops[0]`` reached. Past an ``any()`` step
        the rest is followed inside the members' own table, at the member's own clock."""
        for index in range(1, len(hops)):
            before, hop = hops[index - 1], hops[index]
            if hop.kind == "any":
                member = self._any_step(before, hop, at, moment)
                start = Carried(member.inner.alias, hop.model, hop.columns)
                inner = member.inner._follow(start, hops[index:], member.clock)
                return Carried(member.alias, hop.model, hop.columns, member, inner)
            on = self.ctx.entity_key(hop.model, before.entity)
            if on is None:
                raise Unsupported(hop.name, f"{hop.name} is reached on no key of {before.entity}")
            if hop.model == at.model and set(on) == set(at.columns):
                # The row at hand already is that row: nothing is looked up (the key alone,
                # joining nothing).
                at = Carried(at.alias, hop.model, hop.columns)
                continue
            if moment is None and self.ctx.model(hop.model).valid is not None:
                raise Unsupported(
                    hop.name,
                    self.no_moment or f"{hop.name} is dated and read at a moment; none is set",
                )
            alias = self.look_up(hop.model, on, self.key_on(at, on, before.entity), moment)
            at = Carried(alias, hop.model, hop.columns)
        return at

    def _any_step(self, before: Hop, hop: Hop, at: Carried, moment: SqlExpr | None) -> _Any:
        link = self.ctx.foreign_key(hop.model, before.entity)
        if link is None:
            raise Unsupported(hop.name, f"no member of {hop.name} names its {before.entity}")
        carried = self.key_on(at, link, before.entity)
        dated = self.ctx.model(hop.model).valid is not None
        if dated and moment is None:
            raise Unsupported(hop.name, f"{hop.name} is dated and read at a moment; none is set")
        if dated and moment != self.ctx.now_literal():
            # The versions that hold now are chosen before each value is read once. At each row's
            # own moment, two versions with one value would each find the row.
            raise Unsupported(hop.name, members_as_of_now(hop))
        key = (hop.model, link, tuple(repr(c) for c in carried), repr(moment) if dated else None)
        member = self._members.get(key)
        if member is None:
            inner = Source(self.ctx, hop.model)
            inner.apply_view(None)
            own = [c.name for c in self.ctx.model(hop.model).clocks if c.borrowed is None]
            # the members' own clock dates what is read past them; with none, as of now; with
            # several, nothing in a call says which, so no moment is set, and only a dated table
            # read past them is refused
            clock: SqlExpr | None = None
            if len(own) > 1:
                inner.no_moment = f"{hop.name} has the clocks {', '.join(own)}; none is chosen"
            else:
                clock = self.ctx.local(inner.column(own[0])) if own else self.ctx.now_literal()
            alias = self.ctx.name(f"any_{hop.model}")
            member = _Any(alias, hop.model, link, carried, moment if dated else None, inner, clock)
            self._members[key] = member
            self._steps.append(member)
        return member

    def _member_value(self, member: _Any, value: SqlExpr) -> SqlExpr:
        """A value the members' table reads, as the counted row sees it: one column of the
        members' CTE, each value once."""
        texts = [repr(v) for v in member.values]
        if repr(value) not in texts:
            member.values.append(value)
            texts.append(repr(value))
        return SqlIdentifier([member.alias, f"v{texts.index(repr(value))}"])

    def reading(self, reading: Reading, moment: SqlExpr | None, *, quoted: bool = False) -> SqlExpr:
        """The value one reading reads, for each counted row."""
        if reading.reads == "dimension" or reading.way is None:
            if len(reading.columns) != 1:
                raise Unsupported(reading.reference, "a value is read from one column")
            if reading.supplier != self.model:
                raise Unsupported(reading.reference, "a dimension is the counted table's own")
            return self.column(reading.columns[0], quoted=quoted)
        at = self.walk(reading.way, moment)
        if reading.reads == "key":
            keys = self.carried_key(at)
            if len(keys) != 1:
                raise Unsupported(reading.reference, "a key of several columns is not grouped")
            return keys[0]
        return self.attribute(
            at,
            reading.entity or reading.way.entity,
            reading.supplier,
            reading.columns,
            moment,
            reading.reference,
            quoted=quoted,
        )

    def found(self, reading: Reading, moment: SqlExpr | None) -> SqlExpr | None:
        """For an attribute read along a way, the test that its chain did not break: the row
        that supplies it was found. A filter cannot test a row whose chain broke; None for any other
        reading."""
        if reading.way is None or reading.reads not in {"attribute", "key"}:
            return None
        at = self.walk(reading.way, moment)
        if at.member is not None:
            return None
        if reading.reads == "key":
            # A key carried by a looked-up row (user.account from an email) is tested only when
            # that row was found; the row's own key is always there to test.
            hops = reading.way.hops
            if at.alias == self.alias or len(hops) < 2:
                return None
            return self._found.get(at.alias)
        entity = reading.entity or reading.way.entity
        own = self.ctx.entity_key(reading.supplier, entity)
        keys = self.carried_key(at)
        if own is None or (reading.supplier == at.model and own == at.columns):
            return all_of([_known(key) for key in keys])
        return self._found[
            self.look_up(reading.supplier, own, self.key_on(at, own, entity), moment)
        ]

    def attribute(
        self,
        at: Carried,
        entity: str,
        supplier: str,
        columns: Sequence[str],
        moment: SqlExpr | None,
        subject: str,
        *,
        quoted: bool = False,
    ) -> SqlExpr:
        """An attribute of the entity a way reached, read from the model that supplies it."""
        if len(columns) != 1:
            raise Unsupported(subject, "a value is read from one column")
        if at.member is not None:
            assert at.inner is not None
            member = at.member
            value = member.inner.attribute(
                at.inner, entity, supplier, columns, member.clock, subject, quoted=quoted
            )
            return self._member_value(member, value)
        own = self.ctx.entity_key(supplier, entity)
        if supplier == at.model and own == at.columns:
            value = self.column(columns[0], at.alias, supplier, quoted=quoted)
            if at.alias != self.alias:
                return value  # a row looked up on its key
            # The counted row is the entity's own row: with a blank key it is no member and its
            # chain breaks at this step, so it reads blank and lands in the blank group, as a
            # filter leaves it untested.
            known = all_of([_known(key) for key in self.carried_key(at)])
            assert known is not None
            return self._like(SqlCase([SqlCaseWhen(known, value)]), value)
        if own is None:
            raise Unsupported(subject, f"{subject} is read on no key of {entity}")
        if moment is None and self.ctx.model(supplier).valid is not None:
            raise Unsupported(
                subject, self.no_moment or f"{subject} is dated and read at a moment; none is set"
            )
        alias = self.look_up(supplier, own, self.key_on(at, own, entity), moment)
        return self.column(columns[0], alias, supplier, quoted=quoted)

    # ------------------------------------------------------------ the caller's view
    def apply_view(self, moment: SqlExpr | None) -> None:
        """Keep only the rows the caller may see: each condition on an entity this table reaches,
        along the package's way. ``moment`` is what a dated table on that way is read at: the
        row's clock as a wall time in the package's zone (``Ctx.local``), as a version's dates
        are read, or now; never the clock as stored."""
        for bound in conditions_on(self.ctx, self.model):
            test = self.view_test(bound, moment)
            self.where.append(test)
            self._view_tests.append(test)

    def shown(self) -> Shown | None:
        """What shows a row of this read to the caller; None when no row condition applies to
        it or to a table looked up, and every expression is then written as it is."""
        lookups = {
            step.table.alias: step.shown
            for step in self._steps
            if isinstance(step, _Lookup) and step.shown
        }
        blank = frozenset(m.alias for m in self._members.values() if m.inner.shown() is not None)
        tests = plain_tests([part for test in self._view_tests for part in conjuncts(test)])
        if not (tests or lookups or blank):
            return None
        return Shown(self.ctx.dialect, self.alias, tests, lookups, blank)

    def view_test(self, bound: TableCondition, moment: SqlExpr | None) -> SqlExpr:
        """A counted row is visible when its way to the entity reaches a member whose row passes
        the condition. A row whose way breaks (a blank key, a key with no row in the entity's
        own table) is not visible, whatever the condition says of blanks. The condition's values
        are placeholders from the bound slots, never text. A condition the builder cannot apply
        refuses the call, naming no part of it."""
        try:
            return self._view_test(bound, moment)
        except Unsupported as fault:
            raise Unsupported(None, "the caller's view cannot be applied to this call") from fault

    def _view_test(self, bound: TableCondition, moment: SqlExpr | None) -> SqlExpr:
        entity = bound.entity
        at = self.walk(bound.way, moment)
        keys = self.carried_key(at)
        if len(keys) != 1:
            raise Unsupported(entity, "a condition is read over a key of one column")
        found: list[SqlExpr] = [_known(keys[0])]
        own = _own_table(self.ctx, entity)
        if own is not None and not (own == at.model and at.member is None):
            columns = self.ctx.entity_key(own, entity)
            assert columns is not None
            alias = self.look_up(own, columns, keys, moment, required=found)
            found.append(self._found[alias])

        own_key = () if own is None else (self.ctx.entity_key(own, entity) or ())

        def resolve(reference: Reference) -> tuple[SqlExpr, bool]:
            name = written(reference)
            # the entity's key, by its own name or by the column that holds it in its own table
            if name == entity or (len(own_key) == 1 and name == own_key[0]):
                return keys[0], False
            supplier = self.ctx.package.graph.entities[entity].attributes.get(name)
            if supplier is None:
                raise Unsupported(name, f"{name} is not an attribute of {entity}")
            return self.attribute(at, entity, supplier, (name,), moment, name), False

        uses: Counter[str] = Counter()

        def param(name: str) -> tuple[tuple[SqlExpr, ...], bool]:
            given = bound.slots.get(name, ())
            if not given:  # never a guess
                raise Unsupported(f":{name}", f"the parameter {name} has no slot to bind")
            if uses[name]:  # it stands beside another column of the same condition
                given = placed(given, f"{bound.model}.{uses[name]}")
            uses[name] += 1
            return tuple(SqlParameter(slot) for slot in given), given[0].index is not None

        test = condition(self.ctx, bound.where, resolve, param)
        return ViewTest.of([test, *found])

    # ------------------------------------------------------------ the statement
    def joins(self) -> list[SqlJoin]:
        """The lookups in the order they were planned, then the builder's own joins."""
        joins: list[SqlJoin] = []
        for step in self._steps:
            if isinstance(step, _Lookup):
                joins.append(step.join())
                continue
            on = [
                SqlBinary(SqlIdentifier([step.alias, f"k{i}"]), "=", value)
                for i, value in enumerate(step.carried)
            ]
            joins.append(SqlJoin("LEFT", SqlTableRef(step.alias, step.alias), all_of(on)))
        return joins + self.joins_after

    def lookup_ctes(self) -> list[SqlCte]:
        """One CTE per table read before its lookup: what is read of its rows, computed there."""
        return [
            SqlCte(
                lookup.table.name,
                lookup.rows.select(
                    [SqlField(value, c, quoted=q) for (c, q), value in lookup.read.items()]
                ),
            )
            for lookup in self._read_first.values()
            if lookup.rows is not None
        ]

    def member_ctes(self) -> list[SqlCte]:
        """One CTE per ``any()`` step: the different (entity key, member values) pairs, of a dated
        member table those of the versions that hold now. The dates stay out of the pairs: a value
        that two versions hold is one value."""
        ctes = []
        for member in self._members.values():
            inner = member.inner
            shown = inner.shown()
            fields = [SqlField(inner.column(c), f"k{i}") for i, c in enumerate(member.link)] + [
                SqlField(value if shown is None else shown.only(value), f"v{i}")
                for i, value in enumerate(member.values)
            ]
            holds = (
                []
                if member.moment is None
                else inner.covers(inner.alias, member.model, member.moment)
            )
            ctes.append(SqlCte(member.alias, inner.select(fields, where=holds, distinct=True)))
        return ctes

    def select(
        self,
        fields: list[SqlField],
        *,
        where: Sequence[SqlExpr] = (),
        group_by: Sequence[SqlExpr] = (),
        having: Sequence[SqlExpr] = (),
        distinct: bool = False,
    ) -> SqlSelect:
        """A SELECT over this table and its lookups; the ``any()`` CTEs are its own. Under a row
        condition its expressions are worked out for the rows shown (``_shown``)."""
        made = SqlSelect(
            select=fields,
            from_table=self.ctx.table(self.model, self.alias),
            joins=self.joins(),
            where=[*self.where, *where],
            group_by=list(group_by),
            having=list(having),
            ctes=self.ctes + self.lookup_ctes() + self.member_ctes(),
            distinct=distinct,
        )
        shown = self.shown()
        if shown is None:
            return made
        own = len(made.joins) - len(self.joins_after)
        joins = [
            join if i < own or join.on is None else replace(join, on=shown.match(join.on))
            for i, join in enumerate(made.joins)
        ]
        tests = [t if t in self._view_tests else shown.value(t) for t in made.where]
        return shown.fields(replace(made, joins=joins, where=tests))


def _known(value: SqlExpr) -> SqlExpr:
    return SqlBinary(value, "IS NOT", SqlLiteral(None))


def conditions_on(ctx: Ctx, model: str) -> list[TableCondition]:
    """The caller's conditions a model is read through."""
    return [] if ctx.view is None else [c for c in ctx.view.conditions if c.model == model]


def seen_alone(ctx: Ctx, model: str) -> bool:
    """Whether the caller may see rows of ``model`` whichever row leads to them: those that pass
    its conditions, or every row of a shared table. Of any other table a view with row conditions
    shows only the rows that the rows shown lead to."""
    view = ctx.view
    if view is None or not (view.conditions or view.unconditioned):
        return True
    return ctx.model(model).shared or bool(conditions_on(ctx, model))


def _own_table(ctx: Ctx, entity: str) -> str | None:
    """The table that lists an entity's members: its primary table, else a unique side table."""
    found = ctx.package.graph.entities.get(entity)
    if found is None:
        return None
    return found.primary_model or next(iter(found.unique_models), None)


def lookup_source(
    ctx: Ctx, alias: str, model: str, on: Sequence[str], ctes: list[SqlCte]
) -> tuple[SqlTableRef, list[SqlExpr]]:
    """Filter projected tuples themselves. A visible sibling with the same key must never
    grant access to another row, even if the declared key turns out to be false."""
    table = ctx.table(model, alias)
    if table.distinct and conditions_on(ctx, model):
        inner = Source(ctx, model)
        inner.apply_view(None)
        name = ctx.name(f"visible_{model}")
        quoted_cols = set(table.quoted_distinct)
        fields = [
            SqlField(inner.column(c, quoted=c in quoted_cols), c, quoted=c in quoted_cols)
            for c in table.distinct
        ]
        mark = SqlCase([SqlCaseWhen(boolean_chain("AND", inner.where), SqlLiteral(1))])
        fields.append(SqlField(mark, MARK))
        ctes.append(SqlCte(name, inner.select(fields)))
        return SqlTableRef(name, alias), []
    return table, visible(ctx, alias, model, on)


# The column of a ``visible_`` CTE that is 1 for each row the caller may see.
MARK = "sr_shown"


def _shown_by(
    ctx: Ctx, table: SqlTableRef, model: str, tests: Sequence[SqlExpr]
) -> tuple[SqlExpr, ...]:
    """The tests that show a row looked up under ``table``: its conditions tested on the row itself
    where they read its own columns only, else the tests its join makes (``visible``)."""
    if not conditions_on(ctx, model):
        return ()
    if not tests:
        return (SqlBinary(SqlIdentifier([table.alias, MARK]), "=", SqlLiteral(1)),)
    found: list[SqlExpr] = []
    for test in tests:
        assert isinstance(test, SqlInQuery)
        rows = test.query
        if rows.joins or rows.ctes or not isinstance(rows.from_table, SqlTableRef):
            return tuple(tests)
        for entry in rows.where:
            found += conjuncts(renamed(entry, rows.from_table.alias, table.alias))
    return plain_tests(found)


def visible(ctx: Ctx, alias: str, model: str, on: Sequence[str]) -> list[SqlExpr]:
    """The tests that keep a looked-up row of ``model`` only when the caller may see it: its key
    is among the keys of the rows its own conditions keep. A looked-up table is read through the
    condition as a counted one is. The key is taken as declared: a table with no ``valid:``
    whose key line looked up on is a plain primary or unique line is read as one row per key, as
    it declares, and its row passes when a row with its key passes. Otherwise several rows may
    share the key looked up on (a dated table's versions, a bridge's rows), and the row is tested
    by its own value of each column its conditions start from, so that another row with the same
    key never lets it through."""
    if not conditions_on(ctx, model):
        return []
    if len(on) != 1:
        raise Unsupported(None, "a condition is read over a key of one column")
    if not _one_row_per_key(ctx, model, on):
        return _visible_by_columns(ctx, alias, model)
    inner = Source(ctx, model)
    inner.apply_view(None)
    key = inner.column(on[0])
    query = inner.select([SqlField(key, "k")], where=[SqlBinary(key, "IS NOT", SqlLiteral(None))])
    return [SqlInQuery(inner.column(on[0], alias, model), query)]


def _one_row_per_key(ctx: Ctx, model: str, on: Sequence[str]) -> bool:
    """A table is taken to hold one row for each value of ``on``, as its key lines declare: it
    has no ``valid:`` and ``on`` is the columns of one of its plain primary or unique key lines.
    The rows are not read to see whether the key holds."""
    defn = ctx.model(model)
    return defn.valid is None and any(
        key.kind in {"primary", "unique"} and key.role is None and tuple(key.columns) == tuple(on)
        for key in defn.keys
    )


def _visible_by_columns(ctx: Ctx, alias: str, model: str) -> list[SqlExpr]:
    """The tests that keep a looked-up row of a table whose key several rows share (a dated
    table's versions, a bridge's rows) only when the caller may see that row. The table's rows
    are read through every condition, as a counted table's are; then each column the row holds
    for the first step of a condition's way is among that column's values in the rows kept, one
    test per distinct column. Whether a row passes a condition depends on that column alone, so
    the tests hold for exactly the row found, at whatever moment it was looked up, and never
    through another row that shares its key."""
    columns: list[str] = []
    for bound in conditions_on(ctx, model):
        first = bound.way.hops[0].columns
        if len(first) != 1:
            raise Unsupported(None, "a condition is read over a key of one column")
        if first[0] not in columns:
            columns.append(first[0])
    tests: list[SqlExpr] = []
    for column in columns:
        inner = Source(ctx, model)
        inner.apply_view(None)
        link = inner.column(column)
        query = inner.select(
            [SqlField(link, "k")], where=[SqlBinary(link, "IS NOT", SqlLiteral(None))]
        )
        tests.append(SqlInQuery(inner.column(column, alias, model), query))
    return tests
