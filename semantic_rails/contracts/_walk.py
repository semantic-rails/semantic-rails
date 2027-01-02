"""The walk behind the contract's column list and the contract.

The column list is built from the package alone, with no warehouse and no caller, by walking every
definition, never by sampling calls. The walk builds one statement per definition and per way, as
trees of the SQL tree, with the statement builder's own reader of a table and its lookups
(``_statements._source``), so a ``derived:`` column is compiled to its expression exactly as a call
compiles it, and lineage sees only the real columns it names. It builds
statements, not calls, so nothing in it is refused: a measure the router would refuse by name is
still read.

Each statement carries the definition it reads, spelled ``<kind>:<name>`` as ``required_by``
spells it: ``measure:emails_sent``, ``metric:delivery_rate``, ``attribute:account.plan``,
``key:account``, ``role:owner`` (a role's key line), ``link:user -> account``, ``clock:sent_at``,
``dimension:status`` (a column of a table's own rows that is no entity's attribute),
``snapshot:<model>`` and ``valid:<model>``. The statements, per definition:

- each model's explicit row key, then each entity key line, travelled to the member table
  of its entity; each link line, travelled from the
  table that holds it to the member table of each end, read at a moment when it is dated;
- each clock, a borrowed one through its chain; each snapshot's ``every`` column and member key;
  each ``valid:`` pair, read at a moment; each listed dimension;
- each measure alone on its own table (its argument, its ``where``, its pinned clock, and for a
  distinct count of an entity or a role, the key along each way to it);
- each metric alone: the measures it reads, each on its own table, with what the metric adds there
  (a ``where`` on a name, a ``per`` entity or the clocks a grain or a time function needs, the
  column a ``share`` is across, a ``for`` entry's entity, measure and ``where``);
- each attribute of each entity, and the entity's key, from every table along every way the
  package offers: each plain way, the way a ``routes`` line names, each role of the table and
  each role of a member table a plain way reaches, and each ``any()`` reading off an entity a
  plain way reaches (a bridge is read the same way).

Every statement feeds the column list, but a key or attribute statement names its definition in
``required_by`` only when its table holds a measure or a link, or its way is the table's own key
of the entity alone. A call starts only on a measure's table, and passes through a table with no
measure only when that table links two entities; a table that holds no link is an end, and what
the walk reads onward from it no call reads.

Rollups are not walked: no call uses one in 0.4.0.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from semantic_rails._statements._context import Ctx, Unsupported, paired
from semantic_rails._statements._lower import condition
from semantic_rails._statements._source import Source
from semantic_rails.call import ParsedCall
from semantic_rails.grammar import (
    Arithmetic,
    CallNode,
    ChainStep,
    Conversion,
    If,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Reference,
    Share,
    Statistic,
    TimeFunction,
)
from semantic_rails.package_model import LoadedPackage, ModelDef
from semantic_rails.refusal import Refusal
from semantic_rails.routing import (
    EntityWay,
    Hop,
    Place,
    Reading,
    RoutedCall,
    default_way,
    plain_ways,
    resolve_reference,
)
from semantic_rails.sql_ast import SqlCall, SqlExpr, SqlField, SqlLiteral, SqlSelect

# The walk reads at no real moment: a dated table is read at this fixed one, a literal that reads
# no column, so the column list is the same on every call.
_MOMENT = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)


@dataclass(frozen=True)
class Walked:
    """One statement of the walk, and the definition it reads (``<kind>:<name>``). ``credited`` is
    False when ``required_by`` does not name the definition for the statement's columns (a key or
    attribute read onward from a table that holds no measure and no link); the columns are still
    read."""

    definition: str
    tree: SqlSelect
    credited: bool = True


def walk_package(package: LoadedPackage) -> tuple[Walked, ...]:
    """Every statement of the walk, in a fixed order: models in the package's order, then the
    links, then the measures, the metrics and the attributes along every way."""
    walker = _Walker(package)
    out: list[Walked] = []
    for model in package.models.values():
        out += walker.key_lines(model)
        out += walker.clocks(model)
        out += walker.snapshot(model)
        out += walker.valid(model)
        out += walker.dimensions(model)
    out += walker.links()
    for name in package.measures:
        out += walker.measure(name)
    for name in package.metrics:
        out += walker.metric(name)
    for model in package.models.values():
        out += walker.attributes(model)
    return tuple(out)


def named_columns(package: LoadedPackage) -> dict[str, dict[str, set[str]]]:
    """Every column a package file names, by model, with the definitions that name it: a key
    line, ``clocks:``, ``dimensions:``, ``snapshot:``, ``valid:``, a
    measure line, or a ``derived:`` expression. A derived name is never a column, and never a
    definition of ``required_by``: the columns its expression names stand in its place
    and carry the definitions that read the derived column. A column
    only an unread derived expression names is listed with no definition."""
    out: dict[str, dict[str, set[str]]] = {}
    for model in package.models.values():
        named: dict[str, set[str]] = {}
        add = partial(_name_column, named, model)

        for column in model.distinct:
            add(column, f"distinct:{model.name}")
        for column in model.unique:
            add(column, f"key:{model.name}.unique")
        for key in model.keys:
            for column in key.columns:
                add(column, _key_label(key.entity, key.role))
        for clock in model.clocks:
            if clock.borrowed is None:
                add(clock.name, f"clock:{clock.name}")
        for dimension in model.dimensions:
            add(dimension, _dimension_label(package, model, dimension))
        if model.snapshot is not None:
            add(model.snapshot.every, f"snapshot:{model.name}")
        if model.valid is not None:
            for column in model.valid:
                add(column, f"valid:{model.name}")
        for name in model.measures:
            for column in _measure_columns(package, model, package.measures[name].tree):
                add(column, f"measure:{name}")
        for derived in model.derived.values():
            for column in _row_value_columns(derived.value):
                if column not in model.derived:
                    named.setdefault(column, set())
        out[model.name] = named
    return out


def table_of(package: LoadedPackage, model: str) -> str:
    """The warehouse table a model reads, as the SQL names it."""
    table = package.models[model].table
    return table if "." in table else f"{package.schema}.{table}"


# ---------------------------------------------------------------- labels and names
def _key_label(entity: str, role: str | None) -> str:
    return f"role:{role}" if role is not None else f"key:{entity}"


def _dimension_label(package: LoadedPackage, model: ModelDef, dimension: str) -> str:
    """An entity's attribute when the model supplies it, else a dimension of the table's rows."""
    for entity in package.graph.entities.values():
        if entity.attributes.get(dimension) == model.name:
            return f"attribute:{entity.name}.{dimension}"
    return f"dimension:{dimension}"


def _real_columns(model: ModelDef, name: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """The real columns a name of a model stands for: itself, or a derived column's columns."""
    derived = model.derived.get(name)
    if derived is None or name in seen:
        return {name}
    out: set[str] = set()
    for column in _row_value_columns(derived.value):
        out |= _real_columns(model, column, seen | {name})
    return out


def _row_value_columns(value: Any) -> set[str]:
    """The names of the table's own columns a row value or a condition reads."""
    out: set[str] = set()
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, Reference):
            if len(node.steps) == 1 and not node.steps[0].any:
                out.add(node.steps[0].name)
        elif isinstance(node, list | tuple):
            stack.extend(node)
        elif isinstance(node, CallNode):
            stack.extend(node.args)
        elif isinstance(node, If):
            stack.extend([node.condition, node.then, node.otherwise])
        elif isinstance(node, Arithmetic):
            stack.extend([node.left, node.right])
        elif isinstance(node, Negative):
            stack.append(node.operand)
        elif hasattr(node, "__dataclass_fields__"):
            stack.extend(getattr(node, name) for name in node.__dataclass_fields__)
    return out


def _is_column(package: LoadedPackage, model: ModelDef, name: str) -> bool:
    """A bare name of a measure line or a condition that is a column of its own table, not an
    entity or a role. A row value reads columns only, so a name that is also a measure's or a
    metric's (``amount: sum(amount)``) is the column."""
    roles = {key.role for key in model.keys if key.role is not None}
    return not (name in package.graph.entities or name in roles)


def _measure_columns(package: LoadedPackage, model: ModelDef, tree: MeasureLine) -> set[str]:
    """The columns of its own table a measure line names."""
    names: set[str] = set()
    if tree.function == "count_distinct":
        if isinstance(tree.argument, Reference) and len(tree.argument.steps) == 1:
            names.add(tree.argument.steps[0].name)
    elif tree.argument is not None:
        names |= _row_value_columns(tree.argument)
    if tree.where is not None:
        names |= _row_value_columns(tree.where)
    if tree.by is not None and len(tree.by.steps) == 1:
        names.add(tree.by.steps[0].name)
    return {name for name in names if _is_column(package, model, name)}


# ---------------------------------------------------------------- the walker
class _Skip(Exception):
    """A part of a statement the walk cannot read: the part is left out, never guessed."""


class _Walker:
    def __init__(self, package: LoadedPackage) -> None:
        self.package = package
        nothing = ParsedCall((), (), (), (), (), None, (), 1, 0, True)
        self.ctx = Ctx(package, RoutedCall(nothing, (), ()), _MOMENT, None)
        # The tables a call can pass through on its way from a measure: those holding a link.
        self.link_holders: frozenset[str] = frozenset(link.model for link in package.graph.links)

    # ------------------------------------------------------------ building one statement
    def _statement(
        self,
        definition: str,
        model: str,
        read: Callable[[Source], list[SqlExpr]],
        *,
        credited: bool = True,
    ) -> list[Walked]:
        """One statement over ``model``'s rows that selects what ``read`` gives; none when the
        builder cannot read it (``Unsupported``). ``credited`` is passed on to ``Walked``."""
        source = Source(self.ctx.fresh(), model)
        try:
            values = read(source)
        except (Unsupported, _Skip):
            return []
        fields = [SqlField(value, f"v{index}") for index, value in enumerate(values)]
        if not fields:  # a count of rows names no column; it still reads the table
            fields = [SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "v0")]
        return [Walked(definition, source.select(fields), credited)]

    def _moment(self) -> SqlExpr:
        return self.ctx.now_literal()

    def _resolve(self, source: Source, model: str, place: Place) -> Callable[[Reference], Any]:
        """How a condition's names read: a bare column of the table as itself, anything else as
        the router reads it from this table."""
        defn = self.package.models[model]
        clocks = {clock.name for clock in defn.clocks}

        def resolve(reference: Reference) -> tuple[SqlExpr, bool]:
            steps = reference.steps
            if (
                len(steps) == 1
                and not steps[0].any
                and _is_column(self.package, defn, steps[0].name)
            ):
                return (
                    source.column(steps[0].name, quoted=steps[0].quoted),
                    steps[0].name in clocks,
                )
            reading = self._reading(model, reference, place)
            return source.reading(reading, self._moment()), reading.reads == "clock"

        return resolve

    def _reading(self, model: str, reference: Reference, place: Place) -> Reading:
        reading = resolve_reference(self.package, model, reference, place=place, in_package=True)
        if isinstance(reading, Refusal):
            raise _Skip
        return reading

    def _condition(self, source: Source, model: str, node: Any, place: Place) -> None:
        """A condition as a WHERE entry; left out when a name in it cannot be read."""
        if node is None:
            return
        try:
            source.where.append(
                condition(self.ctx, node, self._resolve(source, model, place), None)
            )
        except _Skip:
            return

    # ------------------------------------------------------------ keys, links, columns
    def key_lines(self, model: ModelDef) -> list[Walked]:
        """Each key line, travelled to the member table of its entity (a key line on a derived
        column reads the columns its expression names)."""
        out: list[Walked] = []
        if model.unique:
            out += self._statement(
                f"key:{model.name}.unique",
                model.name,
                lambda source: [source.column(column) for column in model.unique],
            )
        for key in model.keys:

            def read(source: Source, key: Any = key) -> list[SqlExpr]:
                carried = [source.column(column) for column in key.columns]
                return carried + self._member_key(
                    source, key.entity, key.columns, carried, exclude=model.name
                )

            out += self._statement(_key_label(key.entity, key.role), model.name, read)
        return out

    def _member_key(
        self,
        source: Source,
        entity: str,
        names: tuple[str, ...],
        carried: list[SqlExpr],
        *,
        exclude: str,
    ) -> list[SqlExpr]:
        """The key of the entity's member table, looked up on the key carried by the line that
        names ``names``, paired through the entity's primary line (``paired``)."""
        member = self._member_model(entity)
        if member is None or member == exclude:
            return []
        own = self.ctx.entity_key(member, entity)
        if own is None or len(own) != len(carried):
            return []
        key = paired(own, names, carried, self.ctx.primary_line(entity))
        alias = source.look_up(member, own, key, self._moment())
        return [source.column(column, alias, member) for column in own]

    def _member_model(self, entity: str) -> str | None:
        found = self.package.graph.entities.get(entity)
        if found is None:
            return None
        if found.primary_model is not None:
            return found.primary_model
        return found.unique_models[0] if found.unique_models else None

    def links(self) -> list[Walked]:
        """Each link line, travelled from its table to the member table of each end; a dated
        link is read at a moment."""
        out: list[Walked] = []
        for link in self.package.graph.links:
            holder = self.package.models.get(link.model)
            if holder is None:
                continue

            def read(source: Source, link: Any = link, holder: ModelDef = holder) -> list[SqlExpr]:
                values: list[SqlExpr] = []
                for entity in (link.source, link.target):
                    key = next(
                        (k for k in holder.keys if k.entity == entity and k.role is None), None
                    )
                    if key is None:
                        continue
                    carried = [source.column(column) for column in key.columns]
                    values += carried
                    values += self._member_key(
                        source, entity, key.columns, carried, exclude=holder.name
                    )
                if holder.valid is not None:
                    source.where += source.covers(source.alias, holder.name, self._moment())
                return values

            label = f"link:{link.source} {link.arrow} {link.target}"
            out += self._statement(label, holder.name, read)
        return out

    def clocks(self, model: ModelDef) -> list[Walked]:
        """Each clock: the table's own column, or a borrowed clock read through its chain."""
        out: list[Walked] = []
        for clock in model.clocks:

            def read(source: Source, clock: Any = clock) -> list[SqlExpr]:
                if clock.borrowed is None:
                    return [source.column(clock.name)]
                reading = self._reading(model.name, clock.borrowed, "clock")
                return [source.reading(reading, self._moment())]

            out += self._statement(f"clock:{clock.name}", model.name, read)
        return out

    def snapshot(self, model: ModelDef) -> list[Walked]:
        """A snapshot's ``every`` column and the key of the entity it is of."""
        if model.snapshot is None:
            return []
        return self._statement(f"snapshot:{model.name}", model.name, self._snapshot_values)

    def _snapshot_values(self, source: Source) -> list[SqlExpr]:
        snapshot = self.package.models[source.model].snapshot
        if snapshot is None:
            return []
        values = [source.column(snapshot.every)]
        if snapshot.of is None:
            return values
        key = self.ctx.foreign_key(source.model, snapshot.of) or self.ctx.entity_key(
            source.model, snapshot.of
        )
        return values + [source.column(column) for column in key or ()]

    def valid(self, model: ModelDef) -> list[Walked]:
        """A ``valid:`` pair, read at a moment."""
        if model.valid is None:
            return []

        def read(source: Source) -> list[SqlExpr]:
            source.where += source.covers(source.alias, model.name, self._moment())
            return source.version_dates(source.alias, model.name)

        return self._statement(f"valid:{model.name}", model.name, read)

    def dimensions(self, model: ModelDef) -> list[Walked]:
        """Each listed dimension, so a column the walk groups by is read."""
        out: list[Walked] = []
        for dimension in model.dimensions:
            label = _dimension_label(self.package, model, dimension)
            out += self._statement(label, model.name, partial(_column_value, dimension))
        return out

    # ------------------------------------------------------------ measures
    def measure(self, name: str) -> list[Walked]:
        """A measure alone on its own table, once per way to a distinct count's entity or role."""
        measure = self.package.measures[name]
        out: list[Walked] = []
        for way in self._argument_ways(measure.model, measure.tree):
            out += self._statement(
                f"measure:{name}",
                measure.model,
                partial(self._measure_values, name=name, way=way),
            )
        return out

    def _argument_ways(self, model: str, tree: MeasureLine) -> list[EntityWay | None]:
        """The ways a distinct count of an entity or a role reads its key: the one the router
        picks and every plain way; ``[None]`` for any other measure."""
        argument = tree.argument
        if tree.function != "count_distinct" or not isinstance(argument, Reference):
            return [None]
        steps = argument.steps
        defn = self.package.models[model]
        if len(steps) == 1 and _is_column(self.package, defn, steps[0].name):
            return [None]
        reading = resolve_reference(self.package, model, argument, place="measure", in_package=True)
        ways: list[EntityWay] = []
        if isinstance(reading, Reading):
            plain = (
                plain_ways(self.package, model, reading.entity)
                if reading.entity is not None
                else ()
            )
            ways = [w for w in (reading.way, *plain) if w is not None]
        elif len(steps) == 1 and steps[0].name in self.package.graph.entities:
            ways = list(plain_ways(self.package, model, steps[0].name))
        return list(_unique_ways(ways)) or [None]

    def _measure_values(self, source: Source, *, name: str, way: EntityWay | None) -> list[SqlExpr]:
        """What a measure reads on its own table: its argument (a distinct count of an entity or
        a role along ``way``), its ``where``, its pinned clock, and a snapshot's columns."""
        measure = self.package.measures[name]
        tree = measure.tree
        model = measure.model
        values: list[SqlExpr] = []
        if tree.function == "count_distinct" and isinstance(tree.argument, Reference):
            if way is None:
                values.append(self._resolve(source, model, "measure")(tree.argument)[0])
            else:
                values += list(source.carried_key(source.walk(way, self._moment())))
        elif tree.argument is not None:
            values.append(source.value(tree.argument))
        self._condition(source, model, tree.where, "where")
        if tree.by is not None:
            values.append(source.reading(self._reading(model, tree.by, "clock"), self._moment()))
        values += self._snapshot_values(source)
        return values

    # ------------------------------------------------------------ metrics
    def metric(self, name: str) -> list[Walked]:
        """A metric alone: each measure it reads, on its own table, with what the metric adds
        there. A metric that reads measures of several tables is one statement per table."""
        parts: dict[str, list[_Part]] = {}
        self._formula(self.package.metrics[name].tree, parts, (name,), ())
        for entry in self.package.metrics[name].for_:
            self._for_entry(entry, parts)
        out: list[Walked] = []
        for model, found in parts.items():
            out += self._statement(
                f"metric:{name}",
                model,
                partial(self._part_values, found=found),
            )
        return out

    def _formula(
        self,
        node: Any,
        parts: dict[str, list[_Part]],
        opened: tuple[str, ...],
        extras: tuple[_Extra, ...],
    ) -> None:
        """Every measure a formula reads, with what the formula adds to it: a ``where`` on its
        name, the entity it is taken per, the column a share is across, and the clocks a grain or
        a time function reads. A metric it names is opened, once on each path, and its ``for``
        entries read after it. Walked with no recursion, so a metric chain of any depth is
        read."""
        stack: list[tuple[Any, tuple[str, ...], tuple[_Extra, ...]]] = [(node, opened, extras)]
        while stack:
            item, opened, extras = stack.pop()
            if isinstance(item, _ForStep):
                self._for_step(item.entry, parts, stack)
            elif isinstance(item, MetricLine):
                stack.append((item.formula, opened, extras))
            elif isinstance(item, NameRef):
                more = extras if item.where is None else (*extras, _Extra("where", item.where))
                if item.name in self.package.measures:
                    model = self.package.measures[item.name].model
                    parts.setdefault(model, []).append(_Part(item.name, more))
                elif item.name in self.package.metrics and item.name not in opened:
                    metric = self.package.metrics[item.name]
                    stack += [(_ForStep(entry), (), ()) for entry in reversed(metric.for_)]
                    stack.append((metric.tree, (*opened, item.name), more))
            elif isinstance(item, Statistic):
                more = extras
                if isinstance(item.per, Reference):
                    more = (*extras, _Extra("per", item.per))
                elif item.per is not None:
                    more = (*extras, _Extra("clocks", None))
                stack.append((item.input, opened, more))
            elif isinstance(item, TimeFunction):
                stack.append((item.input, opened, (*extras, _Extra("clocks", None))))
            elif isinstance(item, Share):
                more = extras if item.across is None else (*extras, _Extra("by", item.across))
                stack.append((item.input, opened, more))
            elif isinstance(item, Conversion):
                keys = (_Extra("per", ref) for ref in item.match_refs)
                more = (*extras, *keys, _Extra("clocks", None))
                stack.append((NameRef(item.converted), opened, more))
                stack.append((NameRef(item.base), opened, more))
            elif isinstance(item, Arithmetic):
                stack.append((item.right, opened, extras))
                stack.append((item.left, opened, extras))
            elif isinstance(item, Negative):
                stack.append((item.operand, opened, extras))

    def _for_entry(self, entry: Any, parts: dict[str, list[_Part]]) -> None:
        """A ``for`` entry: its measure with its ``where``, on its own table, and the entity's key
        from that table and from every table the metric reads."""
        self._formula(_ForStep(entry), parts, (), ())

    def _for_step(
        self,
        entry: Any,
        parts: dict[str, list[_Part]],
        stack: list[tuple[Any, tuple[str, ...], tuple[_Extra, ...]]],
    ) -> None:
        """What `_for_entry` says, the entry's metric left on the walk's stack."""
        entity = Reference((_step(entry.entity),))
        for found in parts.values():
            for index, part in enumerate(found):
                found[index] = replace(part, extras=(*part.extras, _Extra("for", entity)))
        extras: tuple[_Extra, ...] = (_Extra("for", entity),)
        if entry.where is not None:
            extras = (*extras, _Extra("where", entry.where))
        if entry.measure in self.package.measures:
            model = self.package.measures[entry.measure].model
            parts.setdefault(model, []).append(_Part(entry.measure, extras))
        elif entry.measure in self.package.metrics:
            stack.append((NameRef(entry.measure), (), extras))

    def _part_values(self, source: Source, *, found: list[_Part]) -> list[SqlExpr]:
        values: list[SqlExpr] = []
        model = source.model
        for part in found:
            values += self._measure_values(
                source, name=part.measure, way=self._first_way(part.measure)
            )
            for extra in part.extras:
                if extra.kind == "where":
                    self._condition(source, model, extra.value, "where")
                elif extra.kind == "clocks":
                    values += self._clock_values(source)
                else:
                    try:
                        reading = self._reading(model, extra.value, extra.kind)
                        values.append(source.reading(reading, self._moment()))
                    except _Skip:
                        continue
        return values

    def _first_way(self, measure: str) -> EntityWay | None:
        defn = self.package.measures[measure]
        return self._argument_ways(defn.model, defn.tree)[0]

    def _clock_values(self, source: Source) -> list[SqlExpr]:
        """Every clock of the table, a borrowed one through its chain."""
        values: list[SqlExpr] = []
        for clock in self.package.models[source.model].clocks:
            if clock.borrowed is None:
                values.append(source.column(clock.name))
                continue
            try:
                reading = self._reading(source.model, clock.borrowed, "clock")
            except _Skip:
                continue
            values.append(source.reading(reading, self._moment()))
        return values

    # ------------------------------------------------------------ attributes along every way
    def attributes(self, model: ModelDef) -> list[Walked]:
        """Each entity's key and each of its attributes, read from this table along every way
        the package offers. A statement names its definition in ``required_by`` only when the table
        holds a measure or a link, or the way is the table's own key of the entity alone (a
        table's own key of an entity is how a call or ``values()`` reaches that entity's rows)."""
        # A call starts only on a measure's table and passes through a table with no measure only
        # when it links two entities; a table holding neither is an end, so only its own keys count.
        on_a_call = bool(model.measures) or model.name in self.link_holders
        out: list[Walked] = []
        for entity in self.package.graph.entities.values():
            for way in self._ways(model.name, entity.name):
                own_key = len(way.hops) == 1 and way.hops[0].kind == "own_key"
                credited = on_a_call or own_key
                out += self._statement(
                    f"key:{entity.name}",
                    model.name,
                    partial(self._key_along, way=way),
                    credited=credited,
                )
                for attribute in entity.attributes:
                    out += self._statement(
                        f"attribute:{entity.name}.{attribute}",
                        model.name,
                        partial(self._attribute_along, way=way, attribute=attribute),
                        credited=credited,
                    )
        return out

    def _key_along(self, source: Source, *, way: EntityWay) -> list[SqlExpr]:
        return list(source.carried_key(source.walk(way, self._moment())))

    def _attribute_along(self, source: Source, *, way: EntityWay, attribute: str) -> list[SqlExpr]:
        supplier = self.package.graph.entities[way.entity].attributes[attribute]
        at = source.walk(way, self._moment())
        moment = self._moment()
        return [source.attribute(at, way.entity, supplier, (attribute,), moment, attribute)]

    def _ways(self, model: str, entity: str) -> Iterator[EntityWay]:
        """Every way the package offers from a table to an entity: the plain ways, the way a routes
        line names, the table's roles, a member table's roles off a plain way, and any()."""
        found: list[EntityWay] = list(plain_ways(self.package, model, entity))
        chosen = default_way(self.package, model, entity).way
        if chosen is not None:
            found.append(chosen)
        defn = self.package.models[model]
        for key in defn.keys:
            if key.role is not None and key.entity == entity:
                found.append(EntityWay(model, entity, (_role_hop(model, key),)))
        for reached in self.package.graph.entities:
            for way in plain_ways(self.package, model, reached):
                found += self._role_steps(way, entity)
                found += self._any_steps(way, entity)
        yield from _unique_ways(found)

    def _role_steps(self, way: EntityWay, entity: str) -> list[EntityWay]:
        member = self._member_model(way.entity)
        if member is None:
            return []
        defn = self.package.models[member]
        return [
            EntityWay(
                way.model, entity, (*way.hops, _role_hop(member, key, defn.valid is not None))
            )
            for key in defn.keys
            if key.role is not None and key.entity == entity and member != way.model
        ]

    def _any_steps(self, way: EntityWay, entity: str) -> list[EntityWay]:
        """``any(<entity>)`` off the entity a plain way reaches: its members hang off it by a
        many link, or by a bridge."""
        out: list[EntityWay] = []
        for link in self.package.graph.links:
            ends = {link.source, link.target}
            many = link.arrow == "->" and link.cardinality != "one_to_one"
            if not (
                (many and link.source == entity and link.target == way.entity)
                or (link.arrow == "<->" and ends == {entity, way.entity} and entity != way.entity)
            ):
                continue
            holder = self.package.models.get(link.model)
            if holder is None:
                continue
            key = next((k for k in holder.keys if k.entity == entity and k.role is None), None)
            if key is None:
                continue
            hop = Hop(
                f"any({entity})", entity, "any", link.model, key.columns, holder.valid is not None
            )
            out.append(EntityWay(way.model, entity, (*way.hops, hop)))
        return out


@dataclass(frozen=True)
class _Extra:
    """What a metric adds to a measure it reads: a ``where``, or a reference read at a place."""

    kind: Any  # "where", "clocks", or a Place: "per", "by", "for"
    value: Any


@dataclass(frozen=True)
class _ForStep:
    """A metric's ``for`` entry, read on the formula walk's stack after the metric's formula."""

    entry: Any


@dataclass(frozen=True)
class _Part:
    measure: str
    extras: tuple[_Extra, ...]


def _name_column(named: dict[str, set[str]], model: ModelDef, column: str, definition: str) -> None:
    for real in _real_columns(model, column):
        named.setdefault(real, set()).add(definition)


def _column_value(column: str, source: Source) -> list[SqlExpr]:
    return [source.column(column)]


def _step(name: str) -> ChainStep:
    return ChainStep(name)


def _role_hop(model: str, key: Any, dated: bool = False) -> Hop:
    return Hop(key.role, key.entity, "role", model, key.columns, dated)


def _unique_ways(ways: list[EntityWay]) -> Iterator[EntityWay]:
    seen: set[tuple[tuple[str, str, tuple[str, ...]], ...]] = set()
    for way in ways:
        key = tuple((hop.kind, hop.model, hop.columns) for hop in way.hops)
        if key not in seen:
            seen.add(key)
            yield way
