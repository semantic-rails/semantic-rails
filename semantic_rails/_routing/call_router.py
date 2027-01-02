from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from semantic_rails._comparison_types import column_pairs
from semantic_rails._hidden import text_hidden
from semantic_rails.call import ParsedCall, ParsedTime
from semantic_rails.grammar import (
    AnyEntry,
    Arithmetic,
    At,
    ChainStep,
    Conversion,
    DistinctCount,
    Extremum,
    ForEntry,
    MetricLine,
    NameRef,
    Negative,
    Rank,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    _children,
    _walk,
    print_tree,
)
from semantic_rails.package_files import references_in
from semantic_rails.package_model import EntityDef, LoadedPackage
from semantic_rails.refusal import Instead, Option, Refusal, RoutingEntry, Way

from .call_inputs import _call_counts, _formula_names, _swap, _written
from .clocks import clocks_for, hidden_day, member_clocks_for
from .moments import _as_the_rows_hold, _in_listed_row, _moment_words, _moments, _row_moments
from .references import (
    _NOTHING_REACHES,
    UNANSWERED,
    _call_key,
    _disallowed,
    _Fail,
    _is_key_column,
    _not_defined_disallowed,
    _own_columns,
    _read,
    _refuse,
    _replace_refusal,
    _split_columns,
    _with_options,
    column_readers,
    left_out,
)
from .types import Hop, MomentRead, Place, Reading, RoutedCall, RoutedMeasure
from .ways import _link_step, _roles

VERDICT_RANK = {"invalid_request": 0, "not_available": 1, "more_than_one_meaning": 2}
_PLACE_RANK = {"metrics": 0, "by": 1, "where": 2, "for": 3, "having": 4, "time": 5, "order": 6}


@dataclass
class _Use:
    """One measure the call reads, and what it must reach."""

    name: str
    model: str
    asks: list[tuple[Reference, Place, str, tuple[str, int], Any, bool]] = field(
        default_factory=list
    )
    # (reference, place, asked_by, (call key, index), the condition it sits in or None, whether
    # the package's own text writes it rather than the call)
    member: str | None = None  # the entity whose members an any() entry tests


class _CallRouter:
    def __init__(self, package: LoadedPackage, call: ParsedCall) -> None:
        self.package = package
        self.call = call
        self.uses: dict[str, _Use] = {}
        self.fails: list[
            tuple[tuple[int, int, int], _Fail, str, str]
        ] = []  # (rank, fail, measure, asked_by)
        self.distinct: list[tuple[DistinctCount, int]] = []
        # a composed count of an entity, role, chain or attribute: the listed measure anchoring
        # it, the name as written, and what it reads
        self.composed: dict[str, tuple[str, str, Reading]] = {}
        self.for_only: set[str] = set()  # measures read only by a for entry: not grouped
        # measures a for entry with no scope counts in each row's own period of the call's grain
        self.for_by_period: set[str] = set()
        # a composed count beside listed measures of the table it counts, all pinned to one clock:
        # one of them, whose clock dates it
        self.anchor_of: dict[str, str] = {}
        # (measure, reference as written) -> the package metric or measure whose own text asks it
        self.defined_in: dict[tuple[str, str], str] = {}
        # by the id of a condition of the call: the ids of the names it compares a column with
        self.compared: dict[int, frozenset[int]] = {}

    # -- collecting the measures
    def fail(self, fail: _Fail, key: tuple[str, int], measure: str, asked_by: str) -> None:
        rank = (VERDICT_RANK[fail.refusal.verdict], _PLACE_RANK[key[0]], key[1])
        self.fails.append((rank, fail, measure, asked_by))

    def note_definition(self, measure: str, reference: Reference, opened: tuple[str, ...]) -> None:
        """Notes that a package definition's own text (the innermost of `opened`: a metric, or the
        measure itself) asks `reference` of `measure`; nothing when the call itself writes it."""
        if opened:
            self.defined_in.setdefault((measure, print_tree(reference)), opened[-1])

    def use(self, name: str) -> _Use:
        if name not in self.uses:
            self.uses[name] = _Use(name, self.package.measures[name].model)
        return self.uses[name]

    def gather(self, node: Any, index: int, opened: tuple[str, ...]) -> list[str]:
        """The measures under a formula node, each added once in order of first use; the
        references their own text asks for are noted on them."""
        package = self.package
        if isinstance(node, MetricLine):
            return self.gather(node.formula, index, opened)
        if isinstance(node, NameRef):
            if node.name in package.measures:
                found = [node.name]
                self.use(node.name)
            elif node.name in package.metrics and node.name not in opened:
                metric = package.metrics[node.name]
                found = self.gather(metric.tree, index, (*opened, node.name))
                for entry in metric.for_:
                    self.for_entry(
                        entry, ("metrics", index), f"inside {node.name}", found, node.name
                    )
            elif node.name in package.metrics:
                self.fail(
                    _refuse(
                        "unsupported",
                        node.name,
                        f"The metrics {node.name} name each other in a loop.",
                    ),
                    ("metrics", index),
                    node.name,
                    node.name,
                )
                return []
            else:
                self.fail(
                    _refuse("not_defined", node.name, f"{node.name} is not a measure or a metric."),
                    ("metrics", index),
                    node.name,
                    node.name,
                )
                return []
            if node.where is not None:
                for name in found:
                    for reference in references_in(node.where):
                        self.note_definition(name, reference, opened)
                        self.uses[name].asks.append(
                            (
                                reference,
                                "where",
                                print_tree(reference),
                                ("metrics", index),
                                node.where,
                                bool(opened),
                            )
                        )
            return found
        if isinstance(node, Statistic):
            found = self.gather(node.input, index, opened)
            if isinstance(node.per, Reference):
                for name in found:
                    self.note_definition(name, node.per, opened)
                    self.uses[name].asks.append(
                        (
                            node.per,
                            "per",
                            print_tree(node.per),
                            ("metrics", index),
                            None,
                            bool(opened),
                        )
                    )
            return found
        if isinstance(node, TimeFunction | Share | At | Rank):
            return self.gather(node.input, index, opened)
        if isinstance(node, Conversion):
            found = self.gather(NameRef(node.base), index, opened) + self.gather(
                NameRef(node.converted), index, opened
            )
            for per in node.match_refs:
                for name in found:
                    self.note_definition(name, per, opened)
                    self.uses[name].asks.append(
                        (per, "per", print_tree(per), ("metrics", index), None, bool(opened))
                    )
            return found
        if isinstance(node, DistinctCount):
            self.distinct.append((node, index))
            return []
        if isinstance(node, Arithmetic):
            return self.gather(node.left, index, opened) + self.gather(node.right, index, opened)
        if isinstance(node, Negative):
            return self.gather(node.operand, index, opened)
        return []

    def for_entry(
        self,
        entry: ForEntry,
        key: tuple[str, int],
        asked_by: str,
        counted: list[str],
        defined_in: str | None = None,
    ) -> None:
        """A for entry: its entity, reached by the counted measures and by its own measure, and its
        where, read by its own measure. `defined_in` names the package metric that writes the
        entry, None for the call's own."""
        entity = Reference((ChainStep(entry.entity),))
        opened = () if defined_in is None else (defined_in,)
        for name in counted:
            self.uses[name].asks.append((entity, "for", asked_by, key, None, bool(opened)))
        before = set(self.uses)
        if isinstance(entry, AnyEntry):
            own = self.gather_members(entry, key, asked_by)
        else:
            own = self.gather(NameRef(entry.measure), key[1], ())
        self.for_only |= set(self.uses) - before
        if entry.scope is None:
            self.for_by_period |= set(own)
        for name in own:
            self.uses[name].asks.append((entity, "for", asked_by, key, None, bool(opened)))
            if entry.where is not None:
                for reference in references_in(entry.where):
                    self.note_definition(name, reference, opened)
                    self.uses[name].asks.append(
                        (
                            reference,
                            "where",
                            print_tree(reference),
                            key,
                            entry.where,
                            bool(opened),
                        )
                    )

    def gather_members(self, entry: AnyEntry, key: tuple[str, int], asked_by: str) -> list[str]:
        """The one count an any() entry reads: the rows of its table that hold a member. Refused
        when the entity has no such members, or when the entry's scope means nothing there."""
        package = self.package
        member, entity, text = entry.member, entry.entity, f"any({entry.member})"
        holder = package.models.get(entry.model)
        fail: _Fail | None = None
        if member not in package.graph.entities:
            disallowed = _disallowed(package, member)
            if disallowed is not None:
                fail = _not_defined_disallowed(text, disallowed)
            elif any(member in _roles(defn) for defn in package.models.values()):
                fail = _refuse("unsupported", text, "any() names an entity, never a role.")
            else:
                fail = _refuse("not_defined", text, f"{member} is not an entity.")
        elif member == entity or _link_step(package, entity, member):
            means = f"write the condition in where, on {member}.<attribute>"
            fail = _refuse(
                "unsupported",
                text,
                f"any({member}) tests many members, and each {entity} "
                + ("is one." if member == entity else f"has one {member}."),
                instead=(Instead(send=None, means=means),),
            )
        elif holder is None:
            fail = _refuse(
                "no_route", text, f"Nothing declared says which {member} belongs to which {entity}."
            )
        elif holder.snapshot is not None:
            means = "test a measure of that table, such as its balance, in the for entry"
            fail = _refuse(
                "unsupported",
                text,
                f"the rows that hold each {member} are kept for every day, so none is current.",
                instead=(Instead(send=None, means=means),),
            )
        elif (holder.valid is not None or not holder.clocks) and entry.scope != "all_time":
            held = "are read as of now" if holder.valid is not None else "have no clock"
            fail = _refuse(
                "unsupported",
                text,
                f"the rows that hold each {member} {held}, so the entry has no period to read.",
                instead=(Instead(send=None, means="leave out over in the for entry"),),
            )
        if fail is not None:
            self.fail(fail, key, entry.measure, asked_by)
            return []
        if entry.measure not in self.uses:
            self.uses[entry.measure] = _Use(entry.measure, entry.model, member=member)
        return [entry.measure]

    def distinct_model(self, node: DistinctCount, index: int, others: list[str]) -> str | None:
        """The table a composed count_distinct counts rows of. An attribute beside listed
        measures is counted as `by` would read it; asked with no other measure, on the entity's
        own member table."""
        package = self.package
        reference = node.dimension
        text = print_tree(node)
        shown = print_tree(reference)
        steps = reference.steps
        key = ("metrics", index)
        if isinstance(node, Extremum) and self.counts_key(reference):
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{shown} is an entity, and {node.function}() reads a dimension or an "
                    "attribute.",
                    instead=(
                        Instead(send=None, means=f"name an attribute, such as {shown}.<attribute>"),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        if self.counts_key(reference) or (len(steps) > 1 and others):
            return self.key_model(node, reference, key, others)
        if len(steps) > 1:
            for step in steps:  # disallowed_names hold in a chain too
                disallowed = _disallowed(package, step.name)
                if disallowed is not None:
                    self.fail(_not_defined_disallowed(shown, disallowed), key, text, text)
                    return None
            if len(steps) > 2:
                return self.chain_model(node, key)
            entity = steps[-2].name
            found = package.graph.entities.get(entity)
            supplier = None if found is None else found.attributes.get(steps[-1].name)
            if found is None or supplier is None:
                self.fail(
                    _refuse("not_defined", shown, f"{shown} is not an attribute."), key, text, text
                )
                return None
            return self.member_model(node, found, supplier, key)
        return self.dimension_model(node, key, others)

    def member_model(
        self, node: DistinctCount, entity: EntityDef, supplier: str, key: tuple[str, int]
    ) -> str | None:
        """`count_distinct(<entity>.<attribute>)` asked
        with no other measure is counted on the entity's own member table, the attribute read
        from there as `by` reads it: a dated table of the entity is read as of now.
        An attribute the member table lists itself is its own column, joining nothing.
        Every version of a dated table at once is not in 0.4.0, so with no
        member table, or a longer chain, a dated attribute has no moment and is refused."""
        package = self.package
        text = print_tree(node)
        reference = node.dimension
        shown = print_tree(reference)
        member = entity.primary_model
        if member == supplier or (
            package.models[supplier].valid is None and (member is None or len(reference.steps) > 2)
        ):
            return supplier
        if member is None or len(reference.steps) > 2:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{shown} comes from a dated table, and {text} asked alone has no moment "
                    "to read it at.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"ask for {text} beside a measure of {entity.name}'s table, "
                            "or define it as a measure in the model",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        got = _read(package, member, reference, "by")
        if isinstance(got, _Fail):
            self.fail(got, key, text, shown)
            return None
        self.composed[text] = (self.call.metrics[key[1]].name, shown, got)
        return member

    def chain_model(self, node: DistinctCount, key: tuple[str, int]) -> str | None:
        """A lone `count_distinct` of a chain of more than one link counts
        the values reached from the rows of the chain's first entity, the blank left out: the
        groups `by` on the same name gives beside a measure of that entity's own table.
        Never the last table's own count. A chain that
        starts with a role starts from the one table that holds the role. A chain whose first
        step has no such table is refused as unsupported."""
        package = self.package
        text = print_tree(node)
        reference = node.dimension
        shown = print_tree(reference)
        start = reference.steps[0].name
        first = package.graph.entities.get(start)
        if first is not None:
            member = first.primary_model or next(iter(sorted(first.unique_models)), None)
        else:
            holders = [
                name
                for name, model in package.models.items()
                if any(k.role == start for k in model.keys)
            ]
            member = holders[0] if len(holders) == 1 else None
        if member is None:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{text} asked alone reads the values reached from the rows that list "
                    f"{start}, and no one table lists them.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"ask for {text} beside a measure whose rows reach it",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        got = _read(package, member, reference, "by")
        if isinstance(got, _Fail):
            self.fail(got, key, text, shown)
            return None
        self.composed[text] = (self.call.metrics[key[1]].name, shown, got)
        return member

    def dimension_model(
        self, node: DistinctCount, key: tuple[str, int], others: list[str]
    ) -> str | None:
        """A composed count of a bare dimension, counted on
        the one table of the call's other measures that lists it."""
        package = self.package
        reference = node.dimension
        text = print_tree(node)
        shown = print_tree(reference)
        steps = reference.steps
        name = steps[0].name
        disallowed = _disallowed(package, name)
        if disallowed is not None:
            self.fail(_not_defined_disallowed(shown, disallowed), key, text, text)
            return None
        if any(
            _is_key_column(d, name) and not left_out(package, d.name, name)
            for d in package.models.values()
        ):
            self.fail(
                _refuse(
                    "raw_column", shown, f"{shown} is a key column; write its entity in a measure."
                ),
                key,
                text,
                text,
            )
            return None
        holders = [d.name for d in package.models.values() if name in _split_columns(d)]
        tables = list(dict.fromkeys(self.uses[o].model for o in others))
        if not holders and not self.is_column(name) and len(tables) == 1:
            # no dimension and no raw column (a clock, an entity's attribute, a name no table
            # lists): beside one table's measures, as `by` decides it
            got = _read(package, tables[0], reference, "by")
            if isinstance(got, _Fail):
                anchor = next(o for o in others if self.uses[o].model == tables[0])
                self.fail_as_by(got, node, key, anchor)
                return None
        if not holders:
            self.fail(
                _refuse(
                    "raw_column" if self.is_column(name) else "not_defined",
                    shown,
                    f"{shown} is not a declared dimension.",
                ),
                key,
                text,
                text,
            )
            return None
        # a raw column is decided above; a declared dimension beside one
        # table's measures is refused as `by` refuses it, and beside the
        # measures of more than one table none anchors the count
        if len(tables) == 1:
            got = _read(package, tables[0], reference, "by")
            if isinstance(got, _Fail):
                anchor = next(o for o in others if self.uses[o].model == tables[0])
                self.fail_as_by(got, node, key, anchor)
                return None
        tables = [m for m in tables if m in holders] if len(tables) == 1 else tables
        if len(tables) != 1:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{text} needs one table of the call's other measures to read, and has {'none' if not tables else 'several'}.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"define {text} as a measure in the model that lists it",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        return tables[0]

    def counts_key(self, reference: Reference) -> bool:
        """The reference names an entity, a role or a chain ending in one,
        whose key is counted, not a dimension or an attribute."""
        last = reference.steps[-1].name
        roles = {role for d in self.package.models.values() for role in _roles(d)}
        return last in self.package.graph.entities or last in roles

    def key_model(
        self, node: DistinctCount, reference: Reference, key: tuple[str, int], others: list[str]
    ) -> str | None:
        """The one table of the call's listed measures
        that anchors the count, and what the count reads there, resolved exactly as the same
        name in `by` beside those measures. A key the table holds is read alone; a name reached by
        a way is looked up as `by` looks it up, with by's routing entry; a name `by` would ask back
        about is asked back with the composed entry, the chain written in full; a name `by` would
        refuse is refused with by's verdict and reason."""
        package = self.package
        text = print_tree(node)
        shown = print_tree(reference)
        for step in reference.steps:
            disallowed = _disallowed(package, step.name)
            if disallowed is not None:
                self.fail(_not_defined_disallowed(shown, disallowed), key, text, text)
                return None
        # Beside the measures of more than one table there is no
        # one table to count on, also when only one of them holds the key.
        tables = list(dict.fromkeys(self.uses[o].model for o in others))
        if len(tables) != 1:
            self.fail(
                _refuse(
                    "unsupported",
                    text,
                    f"{text} needs one table of the call's other measures to read, and has {'none' if not tables else 'several'}.",
                    instead=(
                        Instead(
                            send=None,
                            means=f"define the count of {shown} as a measure in the model that holds it",
                        ),
                    ),
                ),
                key,
                text,
                text,
            )
            return None
        model = tables[0]
        anchor = next(o for o in others if self.uses[o].model == model)
        got = _read(package, model, reference, "by")
        if isinstance(got, _Fail):
            self.fail_as_by(got, node, key, anchor)
            return None
        self.composed[text] = (anchor or self.call.metrics[key[1]].name, shown, got)
        return model

    def fail_as_by(
        self, got: _Fail, node: DistinctCount, key: tuple[str, int], anchor: str
    ) -> None:
        """A composed count refused, or asked back about,
        as `by` on the same name beside the same measures would be; each option's `send` is the
        composed entry alone, the name inside it written in full."""
        text = print_tree(node)
        metric = self.call.metrics[key[1]]
        written = print_tree(metric.formula)

        def send(new: str) -> dict[str, Any]:
            entry = written.replace(text, text.replace(print_tree(node.dimension), new))
            return {"metrics": [{metric.name: entry}]}

        refusal = _with_options(got, send, "by", f"metrics[{key[1]}]")
        self.fail(refusal, key, anchor, print_tree(node.dimension))

    def is_column(self, name: str) -> bool:
        return bool(column_readers(self.package, name))

    # -- the call
    def run(self) -> RoutedCall | Refusal:
        call = self.call
        for index, metric in enumerate(call.metrics):
            self.gather(metric.formula, index, ())
        # A conversion is grouped and filtered by its base side: a measure
        # only a conversion matches against is asked for its entity and clock alone.
        plain = {
            name
            for metric in call.metrics
            for name in _formula_names(
                self.package, metric.formula, with_for=False, converted=False
            )
        }
        # A cohort metric may also be a requested value later in the call.
        self.for_only.difference_update(plain)
        main = [name for name in self.uses if name in plain]
        self.converted_side(main)
        if call.detail_model is not None:
            self.uses[""] = _Use("", call.detail_model)
            main.append("")
        for node, at in self.distinct:
            if call.detail_model is None:
                model = self.distinct_model(node, at, main)
            else:
                model = self.key_model(node, node.dimension, ("metrics", at), [""])
            if model is not None:
                name = print_tree(node)
                self.uses.setdefault(name, _Use(name, model))
                beside = [
                    m for m in main if m in self.package.measures and self.uses[m].model == model
                ]
                # measures of the table that date their rows by different clocks count different
                # rows: no one of them anchors the count, which is then dated as before (and
                # refused when the call does not say which clock), never by the order of the list
                if (
                    call.detail_model is None
                    and len({self.package.measures[m].pinned_clock for m in beside}) == 1
                ):
                    self.anchor_of[name] = beside[0]
                main.append(name)
        parent_keys = self.parent_keys()
        for name in main:
            self.ask_call(self.uses[name], parent_keys.get(name))
        for index, entry in enumerate(call.for_):
            self.for_entry(entry, ("for", index), f"for[{index}]", main)
        measures = []
        entries: list[RoutingEntry] = []
        for use in self.uses.values():
            routed = self.route_measure(use, entries)
            if routed is not None:
                measures.append(routed)
        if self.fails:
            return self.refusal()
        return RoutedCall(call, tuple(measures), tuple(entries))

    def parent_keys(self) -> dict[str, set[Reference]]:
        """Keys required by measures that appear only inside at(). With no child measure
        and no separate detail model the parent inputs also supply the child groups."""
        if not any(isinstance(n, At) for m in self.call.metrics for n in _walk(m.formula)):
            return {}
        parents: dict[str, set[Reference]] = {}
        child: set[str] = set()

        def visit(node: Any, by: tuple[Reference, ...] | None) -> None:
            if isinstance(node, At):
                visit(node.input, node.by)
            elif children := _children(node):
                for part in children:
                    visit(part, by)
            else:
                names = _formula_names(self.package, node)
                names += [print_tree(count) for count in _call_counts(node)]
                for name in names:
                    if by is None:
                        child.add(name)
                    else:
                        parents.setdefault(name, set()).update(by)

        for metric in self.call.metrics:
            visit(metric.formula, None)
        if not child and self.call.detail_model is None:
            return {}
        return {name: keys for name, keys in parents.items() if name not in child}

    def ask_call(self, use: _Use, by: set[Reference] | None = None) -> None:
        """Every `by` entry and every reference inside `where`, asked of one use."""
        for index, reference in enumerate(self.call.by):
            if by is not None and reference not in by:
                continue
            use.asks.append((reference, "by", print_tree(reference), ("by", index), None, False))
        for index, condition in enumerate(self.call.where):
            for reference in references_in(condition):
                use.asks.append(
                    (reference, "where", print_tree(reference), ("where", index), condition, False)
                )

        if by is not None and self.call.detail_model is not None:
            return
        attributes = {print_tree(ref): ref for ref in self.call.order_attributes}
        for index, sort in enumerate(self.call.order):
            if sort.column in attributes:
                use.asks.append(
                    (attributes[sort.column], "by", sort.column, ("order", index), None, False)
                )

    def listing(self, model: str) -> RoutedCall | None:
        """The call's `by` and `where` read from one model, as a measure of that model reads
        them, dated as a measure of that model with no pinned clock is in a call with no time:
        by the model's only clock, else by none. The routed listing, its routing entries naming
        no measure; None when a reference fails (each failure is noted)."""
        use = _Use("", model)
        self.ask_call(use)
        entries: list[RoutingEntry] = []
        self.uses[""] = use
        for index, entry in enumerate(self.call.for_):
            self.for_entry(entry, ("for", index), f"for[{index}]", [""])
        measures = [
            r
            for name, counted in self.uses.items()
            if name and (r := self.route_measure(counted, entries)) is not None
        ]
        readings = self.read_asks(use, entries, "")
        if self.fails:
            return None
        clocks = clocks_for(self.package.models[model], self.call.hidden)
        clock = clocks[0] if len(clocks) == 1 else None
        set_by: Literal["only_clock"] | None = None if clock is None else "only_clock"
        moments = _row_moments(_moments(self.package, model, readings, clock, self.call), clock)
        listed = RoutedMeasure("", model, clock, set_by, None, tuple(_unique(readings)), moments)
        return RoutedCall(self.call, tuple(measures), tuple(entries), listed)

    def own_versions(self, use: _Use, readings: list[Reading]) -> bool:
        """A measure of a dated table counts every version of its rows: a reference that reads
        the table's entity back from each counted row (an attribute the row supplies, or a step
        the row holds) would read that row's own version, not the entity at the moment the reply
        states. Refused, naming the first such reference and the name that reads what each
        counted row holds, as a listing of the same rows is. A snapshot table is read on each
        period's closing day and is not refused here; nor is a measure of a table with no clock
        that the call's grain groups (one the call counts, or a for entry with no scope counts
        in each period), refused when its statement is built. A for entry's measure counted over
        a scope of its own is not grouped by the grain and is refused here. False when
        refused."""
        package = self.package
        defn = package.models[use.model]
        time = self.call.time
        grain = time is not None and time.grain is not None
        grouped = use.name not in self.for_only or use.name in self.for_by_period
        if (
            defn.valid is None
            or defn.snapshot is not None
            or (grain and not defn.clocks and grouped)
        ):
            return True
        for reading in readings:
            if reading.way is None or not _in_listed_row(package, use.model, reading):
                continue
            key = next(
                (k for r, _, _, k, *_ in use.asks if print_tree(r) == reading.reference),
                ("metrics", 0),
            )
            self.fail(self.read_back(use, reading), key, use.name, reading.reference)
            return False
        return True

    def read_back(self, use: _Use, reading: Reading) -> _Fail:
        """The refusal of a reference a measure of a dated table would read from each counted
        row's own version: it names the moment the reply would state, and what to write instead.
        A package metric or measure whose own text asks the reference can be changed by its
        author only; beside a measure of another table that the call groups or filters by the
        same reference, the measure is asked in a call of its own, where the name each counted row
        holds is read. An internal definition, which no call may name, is not named: its text
        says a definition the call uses, and an internal measure beside another table's has no
        call of its own, so nothing is offered."""
        chosen, _ = self.chosen_clock(use)
        clocks: list[str | None] = [*clocks_for(self.package.models[use.model], self.call.hidden)]
        if chosen is not None or not clocks:
            clocks = [chosen]
        moment = _moment_words(self.package, use.model, reading, clocks, self.call)
        held = _as_the_rows_hold(reading)
        said = (
            f"{reading.reference} would be read from each counted row's own version, not {moment}; "
        )
        definition = self.defined_in.get((use.name, reading.reference))
        # a for entry's own measure reads its where alone, so the name its rows hold answers there
        others = [
            other.name
            for other in self.uses.values()
            if other.model != use.model
            and use.name not in self.for_only
            and other.name not in self.for_only
            and any(print_tree(r) == reading.reference for r, *_ in other.asks)
        ]
        instead: tuple[Instead, ...]
        if definition is not None and self.internal(definition):
            text = (
                f"{said}a definition the call uses reads it, and only its author can write "
                f"{held} there for what each counted row holds."
            )
            instead = (Instead(send=None, means=f"its author writes {held} in that definition"),)
        elif definition is not None:
            text = (
                f"{said}{definition} reads it in its definition, and only its author can write "
                f"{held} there for what each counted row holds."
            )
            means = f"the author of {definition} writes {held} in its definition"
            instead = (Instead(send=None, means=means),)
        elif others and self.internal(use.name):
            text = (
                f"{said}the measure that counts those rows is read beside a measure of another "
                "table and cannot be asked in a call of its own."
            )
            instead = ()
        elif others:
            text = (
                f"{said}ask {use.name} in a call of its own and write {held} for what each "
                "counted row holds."
            )
            instead = (
                Instead(send=None, means=f"ask {use.name} in a call of its own, and write {held}"),
            )
        else:
            text = f"{said}write {held} for what each counted row holds."
            instead = (Instead(send=None, means=f"write {held}, read from each counted row"),)
        return _refuse("unsupported", reading.reference, text, instead=instead)

    def internal(self, name: str) -> bool:
        """Whether a package measure or metric is `internal: true`: no call may name it."""
        definition = self.package.measures.get(name) or self.package.metrics.get(name)
        return definition is not None and definition.internal

    def member_clocks(self, use: _Use, readings: list[Reading]) -> bool:
        """Past any(x), a dated lookup is read at the members' own clock; when the member table
        has more than one, nothing in a call says which, so the call is refused naming them.
        False when refused."""
        package = self.package
        for reading in readings:
            if reading.way is None:
                continue
            hops = reading.way.hops
            dated = any(h.dated for h in hops) or (
                reading.reads == "attribute" and package.models[reading.supplier].valid is not None
            )
            after_any = [h for h in hops if h.kind == "any"]
            if not (dated and after_any):
                continue
            # a clock an edition leaves out still dates its table's rows
            hidden = self.call.hidden | package.unknown
            own = member_clocks_for(
                package.whole or package, after_any[-1].model, self.uses, hidden
            )
            if len(own) > 1:
                key = ("by", 0)
                for place, written in (("by", self.call.by), ("where", self.call.where)):
                    texts = [print_tree(r) for r in written] if place == "by" else []
                    if reading.reference in texts:
                        key = (place, texts.index(reading.reference))
                        break
                self.fail(
                    _refuse(
                        "unsupported",
                        reading.reference,
                        f"{reading.reference} reads a dated table past any(); the members' "
                        f"table has the clocks {', '.join(own)}, and nothing in a call says "
                        "which one dates the lookup."
                        if hidden.isdisjoint(own)
                        else UNANSWERED,
                    ),
                    key,
                    use.name,
                    reading.reference,
                )
                return False
        return True

    def converted_side(self, main: list[str]) -> None:
        """A filter on the converted side of a conversion: a `where` name that is a column of
        the converted measure's table and of no table the call groups and filters is refused,
        `unsupported`; its instead is to define a metric that filters the converted measure and
        to convert to that."""
        package = self.package
        converted = [name for name in self.uses if name not in main and name not in self.for_only]
        if not converted:
            return
        own = {package.measures[n].model for n in main if n in package.measures}
        for index, condition in enumerate(self.call.where):
            for reference in references_in(condition):
                if len(reference.steps) != 1:
                    continue
                column = reference.steps[0].name
                held = [
                    name
                    for name in converted
                    if name in package.measures
                    and column in _own_columns(package.models[package.measures[name].model])
                ]
                if not held or any(column in _own_columns(package.models[m]) for m in own):
                    continue
                means = (
                    f"define a metric that filters {held[0]} (a measure line with "
                    f"where {print_tree(condition)}) and convert to that"
                )
                self.fail(
                    _refuse(
                        "unsupported",
                        print_tree(reference),
                        f"{column} is a column of the converted side of a conversion; a "
                        "conversion is filtered by its base side only.",
                        instead=(Instead(send=None, means=means),),
                    ),
                    ("where", index),
                    held[0],
                    print_tree(reference),
                )

    def route_measure(self, use: _Use, entries: list[RoutingEntry]) -> RoutedMeasure | None:
        package = self.package
        readings: list[Reading] = []
        measure = package.measures.get(use.name)
        if (
            measure is not None
            and measure.tree.function == "count_distinct"
            and isinstance(measure.tree.argument, Reference)
        ):
            # its own line is read as the whole package reads it, whatever a call may name
            whole = package.whole or package
            got = _read(whole, use.model, measure.tree.argument, "measure", in_package=True)
            # the measure's own definition asks its argument
            self.note_definition(use.name, measure.tree.argument, (use.name,))
            asked = f"inside {use.name}"
            if isinstance(got, Reading):
                readings.append(got)
                if got.entity is not None:
                    entries.append(_entry(use.name, asked, got, inside=True))
            else:
                self.fail(got, ("metrics", 0), use.name, asked)
        composed = self.composed.get(use.name)
        if composed is not None:  # read as by reads it
            anchor, shown, reading = composed
            readings.append(replace(reading, place="measure"))
            if reading.entity is not None:
                entries.append(_entry(anchor, shown, reading, inside=False))
        # a composed count's entries name what anchors it
        named = use.name if composed is None else composed[0]
        readings += self.read_asks(use, entries, named)
        # an any() entry counts the versions valid now, so what a row holds of them is of now
        current = use.member is not None and package.models[use.model].valid is not None
        if not current and not self.own_versions(use, readings):
            return None
        clock = (None, None) if current else self.clock(use)
        if clock is None:
            return None
        chosen, set_by = clock
        time = self.call.time
        window = None if time is None or time.start is None else chosen is not None
        if not self.member_clocks(use, readings):
            return None
        untimed = replace(self.call, time=None) if current else self.call
        moments = _moments(package, use.model, readings, chosen, untimed)
        if current:
            moments = (MomentRead(use.name, "now", None), *moments)
        read = tuple(_unique(readings))
        return RoutedMeasure(use.name, use.model, chosen, set_by, window, read, moments, use.member)

    def read_asks(self, use: _Use, entries: list[RoutingEntry], named: str) -> list[Reading]:
        """What each reference asked of a use reads from its model; a reference that fails is
        noted, placed where the call wrote it. Every entity reached adds a routing entry naming
        ``named``."""
        package = self.package
        readings: list[Reading] = []
        for reference, place, asked_by, key, condition, in_package in use.asks:
            got = _read(package, use.model, reference, place, in_package)
            if isinstance(got, _Fail):
                if place == "per":
                    # a per has no asked_by: the refusal has no entry,
                    # so it names no reading by name either
                    refusal = got.refusal
                    if got.by_name and got.entity is not None:
                        refusal = _replace_refusal(
                            refusal, message=_NOTHING_REACHES.format(got.entity)
                        )
                    got = _Fail(refusal, fault=got.fault)
                self.fail(
                    self.placed(got, place, key, reference, condition), key, use.name, asked_by
                )
                continue
            got = _named_for(got, self.call.hidden)
            readings.append(got)
            if got.entity is not None:  # every entity the question reached
                shown = f"per {asked_by}" if place == "per" else asked_by
                entry = _entry(named, shown, got, inside=False)
                if entry not in entries:
                    entries.append(entry)
        return readings

    def compared_in(self, condition: Any) -> frozenset[int]:
        found = self.compared.get(id(condition))
        if found is None:
            found = frozenset(id(right) for _, right in column_pairs(condition))
            self.compared[id(condition)] = found
        return found

    def placed(
        self, fail: _Fail, place: Place, key: tuple[str, int], reference: Reference, condition: Any
    ) -> _Fail:
        at = (
            f"{key[0]}[{key[1]}]"
            if key[0] in ("by", "where", "for", "metrics", "order")
            else key[0]
        )

        if (
            fail.refusal.reason == "not_defined"
            and len(reference.steps) == 1
            and id(reference) in self.compared_in(condition)
        ):
            name = reference.steps[0].name.replace("'", "''")
            hint = Instead(
                send=None, means=f"quote a text literal with single quotes, e.g. '{name}'"
            )
            fail = replace(
                fail, refusal=_replace_refusal(fail.refusal, instead=(*fail.refusal.instead, hint))
            )

        def send(new: str) -> dict[str, Any]:
            if key[0] == "by":
                by = [print_tree(r) for r in self.call.by]
                by[key[1]] = new
                return {"by": by}
            if key[0] == "order":
                return {
                    "order": [
                        f"{new if i == key[1] else e.column} {'desc' if e.descending else 'asc'}"
                        for i, e in enumerate(self.call.order)
                    ]
                }
            if key[0] == "where" and condition is not None:
                where = [print_tree(c) for c in self.call.where]
                where[key[1]] = print_tree(_swap(condition, reference, _written(new)))
                return {"where": where}
            if key[0] == "for" and condition is not None:
                entries = list(self.call.for_)
                swapped = _swap(condition, reference, _written(new))
                entries[key[1]] = replace(entries[key[1]], where=swapped)
                return {"for": [print_tree(entry) for entry in entries]}
            return {_call_key(place): [new]}

        return _with_options(fail, send, place if key[0] != "metrics" else "measure", at)

    def clock(
        self, use: _Use
    ) -> tuple[str | None, Literal["only_clock", "measure_pin", "call"] | None] | None:
        """Which clock dates the measure."""
        package = self.package
        clocks = clocks_for(package.models[use.model], self.call.hidden)
        time = self.call.time
        asked = None if time is None or time.clock is None else print_tree(time.clock)
        chosen, set_by = self.chosen_clock(use)
        anchor = self.anchor_of.get(use.name)
        anchored = anchor is not None and package.measures[anchor].pinned_clock is not None
        # a clock the call names against the anchor's pin is the anchor's refusal, not the count's,
        # and a snapshot kept by a hidden clock is refused for that, whatever the call names
        kept_by = hidden_day(package.models[use.model], self.call.hidden)
        if set_by == "measure_pin" and not anchored and (chosen is None or chosen != kept_by):
            assert chosen is not None
            if asked is not None and asked != chosen and asked in clocks:
                self.fail(self.forbidden(use, chosen, asked), ("time", 0), use.name, "time.clock")
                return None
        if set_by is not None or not clocks:
            return chosen, set_by
        readings = tuple((c, f"date {use.name} by {c}", False) for c in clocks)
        fail = _Fail(
            Refusal(
                "more_than_one_meaning",
                None,
                use.name,
                f"{use.name} can be dated by {' or '.join(clocks)}; name one in time.clock.",
                options=tuple(
                    Option(send={"time": {"clock": c}}, means=m, overlapping=o)
                    for c, m, o in readings
                ),
            )
        )
        self.fail(fail, ("time", 0), use.name, "time.clock")
        return None

    def chosen_clock(
        self, use: _Use
    ) -> tuple[str | None, Literal["only_clock", "measure_pin", "call"] | None]:
        """The clock that dates a measure, by the first rule that holds: the pin of the measure
        a composed count is anchored by (it counts among that measure's rows, dated as that
        measure dates them), the measure's own pin, the hidden clock its snapshot table is kept
        by (`hidden_day`), its table's only clock, the clock the call names among its table's.
        (None, None) when the table has no clock, or several and the call names none of them. Its
        table's are those the caller may use (`clocks_for`).
        Nothing is refused here."""
        package = self.package
        clocks = clocks_for(package.models[use.model], self.call.hidden)
        time = self.call.time
        asked = None if time is None or time.clock is None else print_tree(time.clock)
        anchor = self.anchor_of.get(use.name)
        if anchor is not None and package.measures[anchor].pinned_clock is not None:
            return package.measures[anchor].pinned_clock, "measure_pin"
        measure = package.measures.get(use.name)
        if measure is not None and measure.pinned_clock is not None:
            return measure.pinned_clock, "measure_pin"
        day = hidden_day(package.models[use.model], self.call.hidden)
        if day is not None:
            return day, "only_clock"
        if len(clocks) == 1:
            return clocks[0], "only_clock"
        if asked in clocks:
            return asked, "call"
        return None, None

    def forbidden(self, use: _Use, pinned: str, asked: str) -> _Fail:
        """A call clock other than a measure's pin; instead the call with no
        clock, or one sendable call per measure when another measure needs the clock."""
        time = _time_send(self.call.time, keep_clock=False)
        needs = [
            other.name
            for other in self.uses.values()
            if other.name != use.name
            and other.model == use.model
            and (
                self.package.measures.get(other.name) is None
                or self.package.measures[other.name].pinned_clock is None
            )
            and len(clocks_for(self.package.models[other.model], self.call.hidden)) > 1
        ]
        if needs:
            sends = [
                Instead(
                    send={"metrics": [use.name], "time": time},
                    means=f"ask {use.name} on its own, dated by {pinned}",
                )
            ]
            sends += [
                Instead(
                    send={"metrics": [n], "time": _time_send(self.call.time, keep_clock=True)},
                    means=f"ask {n} on its own, dated by {asked}",
                )
                for n in needs
            ]
        else:
            sends = [
                Instead(
                    send={"time": time}, means=f"leave out clock: {use.name} is dated by {pinned}"
                )
            ]
        return _refuse(
            "forbidden_by_rule",
            asked,
            f"{use.name} is dated by {pinned}, which its definition pins; the call names {asked}.",
            instead=tuple(sends),
        )

    def refusal(self) -> Refusal:
        """The refusal read first; its routing names every entity the question could not reach
        with that verdict, one entry per measure, entity and reference."""
        ranked = sorted(self.fails, key=lambda item: item[0])
        _, fail, measure, asked_by = ranked[0]
        refusal = fail.refusal
        if fail.entity is None or refusal.verdict == "invalid_request":
            return refusal
        entries: list[RoutingEntry] = []
        for _, other, name, asked in ranked:
            if other.entity is None or other.refusal.verdict != refusal.verdict:
                continue
            entry = _failed_entry(other, name, asked)
            if entry not in entries:
                entries.append(entry)
        return _replace_refusal(refusal, routing=tuple(entries))


def _failed_entry(fail: _Fail, measure: str, asked_by: str) -> RoutingEntry:
    assert fail.entity is not None
    inside = asked_by.startswith("inside ")
    sends = [
        Way(
            send=None if inside else ".".join(h.name for h in w.hops) + fail.rest,
            chain=[h.name for h in w.hops],
            steps=[_step_word(h) for h in w.hops],
        )
        for w in fail.ways
    ]
    return RoutingEntry(
        measure=measure,
        entity=fail.entity,
        asked_by=asked_by,
        used=None,
        chosen_by=None,
        ways=sends,
        by_name=list(fail.by_name),
        to_set_one=fail.to_set_one,
    )


def _time_send(time: ParsedTime | None, *, keep_clock: bool) -> dict[str, Any]:
    """The call's time block as a call writes it."""
    if time is None:
        return {}
    out: dict[str, Any] = {}
    if time.start is not None:
        out["from"] = time.start.text
    if time.end is not None:
        out["to"] = time.end.text
    if time.grain is not None:
        out["grain"] = time.grain
    if keep_clock and time.clock is not None:
        out["clock"] = print_tree(time.clock)
    if time.fill is not None:
        out["fill"] = time.fill
    if time.now is not None:
        out["now"] = time.now.isoformat()
    return out


def _step_word(hop: Hop) -> str:
    """A hop as a reply's `steps` writes it."""
    if hop.kind == "role":
        return f"role {hop.name}"
    if hop.kind == "any":
        return "any()"
    return hop.kind.replace("_", " ")


def _named_for(reading: Reading, hidden: Collection[str]) -> Reading:
    """The reading as a reply names it to a caller: in its long form, or as the call wrote it when
    the long form adds a name the caller's view hides."""
    if reading.name == reading.reference:
        return reading
    added = reading.name.removesuffix(reading.reference)
    return replace(reading, name=reading.reference) if text_hidden(added, hidden) else reading


def _entry(measure: str, asked_by: str, reading: Reading, *, inside: bool) -> RoutingEntry:
    assert reading.entity is not None and reading.way is not None
    rest = f".{reading.attribute}" if reading.attribute else ""
    ways = [
        Way(
            send=None if inside else ".".join(h.name for h in w.hops) + rest,
            chain=[h.name for h in w.hops],
            steps=[_step_word(h) for h in w.hops],
        )
        for w in reading.ways
    ]
    return RoutingEntry(
        measure=measure,
        entity=reading.entity,
        asked_by=asked_by,
        used=".".join(h.name for h in reading.way.hops),
        chosen_by=reading.chosen_by,
        ways=ways,
        by_name=[],
        to_set_one=None,
    )


def _unique(readings: list[Reading]) -> list[Reading]:
    out: list[Reading] = []
    for reading in readings:
        if reading not in out:
            out.append(reading)
    return out
