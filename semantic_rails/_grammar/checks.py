"""Governed formula validation and non-additive grouping."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import fields
from typing import Any, NoReturn, cast

from semantic_rails.refusal import Instead, Refusal
from semantic_rails.shapes import Grain

from .classification import _TABLE, _TIMED_FORMS, _WHY, _class_allows
from .printer import _print_reference, print_tree
from .trees import (
    Arithmetic,
    At,
    ChainStep,
    Conversion,
    DistinctCount,
    Extremum,
    Formula,
    Governance,
    Lit,
    MeasureFacts,
    MetricLine,
    NameRef,
    Negative,
    Rank,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    _walk,
)
from .words import _GRAIN_RANK, _SUMMING, _TO_DATE

# ---------------------------------------------------------------- check_formula
_DISTINCT_GOVERNANCE = Governance("distinct", _class_allows("distinct", False), False, False)
# A composed min or max of a dimension is a min or max measure of it: the warehouse knows its type.
_EXTREMUM_GOVERNANCE = Governance(
    "intensive", _class_allows("intensive", False), False, False, numeric=None
)


class _Refused(Exception):
    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.message)
        self.refusal = refusal


_ON_ITS_OWN = Instead(send=None, means="ask for each measure on its own")
_MAX_OFFERED = 2000  # nodes of a formula a refusal offers in place of the one it refuses


def _composed_name(expr: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", expr.lower()).strip("_")


def _composed(expr: str, means: str) -> Instead:
    return Instead(send={"metrics": [{_composed_name(expr): expr}]}, means=means)


class _Checker:
    """One run of check_formula: the arguments, read only."""

    def __init__(
        self,
        measures: Mapping[str, MeasureFacts],
        metrics: Mapping[str, Formula],
        columns: Collection[str],
        by: Sequence[Reference] | None,
        grain: Grain | None,
    ) -> None:
        self.measures = measures
        # a metric may arrive as its whole line (formula and unit): the rules read its formula
        self.metrics = {
            name: line.formula if isinstance(line, MetricLine) else line
            for name, line in metrics.items()
        }
        self.columns = frozenset(columns)
        self.by = by
        self.grain = grain
        self.at_call = by is not None
        # Metrics already checked clean by this checker, at load: their own nodes pass every
        # rule again, whatever reads them, so a formula that names one is not walked into it.
        self.trusted: set[str] = set()
        # What is worked out once per node of the opened trees, kept with the node itself so the
        # id stays its own: a metric chain of any depth is read with no recursion, in time that
        # grows with its length.
        self._memo: dict[str, dict[int, tuple[Any, Any]]] = {}

    # ---- the tree, with metric names opened
    def nodes(self, node: Any) -> Iterator[tuple[Any, bool]]:
        """Every node in pre-order, metrics opened, each with whether it sits inside a statistic.
        A metric is opened once inside a statistic and once outside, however often it is named, and
        one this checker has already checked clean not at all (`trusted`)."""
        stack: list[tuple[Any, bool]] = [(node, False)]
        path: dict[str, None] = {}  # the metrics open around the item, the outermost first
        opened: set[tuple[str, bool]] = set()
        while stack:
            item, inside = stack.pop()
            if isinstance(item, str):  # every node of this metric is read
                del path[item]
                continue
            yield item, inside
            if (
                isinstance(item, NameRef)
                and item.name in self.metrics
                and item.name not in self.measures
            ):
                if item.name in path:
                    self.refuse(
                        "not_defined",
                        item.name,
                        f"The metrics {' and '.join(path)} name each other in a loop.",
                    )
                if item.name not in self.trusted and (item.name, inside) not in opened:
                    opened.add((item.name, inside))
                    path[item.name] = None
                    stack += [(item.name, inside), (self.metrics[item.name], inside)]
            elif isinstance(item, Statistic):
                stack.append((item.input, True))
            elif isinstance(item, TimeFunction | Share | At | Rank):
                stack.append((item.input, inside))
            elif isinstance(item, Arithmetic):
                stack += [(item.right, inside), (item.left, inside)]
            elif isinstance(item, Negative):
                stack.append((item.operand, inside))

    def _metric_of(self, node: Any) -> Any:
        """The formula a node stands for when it names a metric, else None."""
        if (
            isinstance(node, NameRef)
            and node.name in self.metrics
            and node.name not in self.measures
        ):
            return self.metrics[node.name]
        return None

    def opened(self, node: Any) -> Any:
        """The node with every metric name replaced by its formula, all the way down; built once
        per node, from the bottom up, with no recursion."""
        memo = self._memo.setdefault("opened", {})
        busy: set[int] = set()
        stack = [node]
        while stack:
            item = stack[-1]
            if id(item) in memo:
                stack.pop()
                continue
            target = self._metric_of(item)
            needs = (target,) if target is not None else _children(item)
            waiting = [n for n in needs if id(n) not in memo and id(n) not in busy]
            if waiting and id(item) not in busy:
                busy.add(id(item))
                stack.extend(reversed(waiting))
                continue
            stack.pop()
            busy.discard(id(item))
            built = [memo[id(n)][1] if id(n) in memo else n for n in needs]
            if target is not None:
                memo[id(item)] = (item, built[0])
            else:
                memo[id(item)] = (item, _rebuilt(item, built))
        return memo[id(node)][1]

    def fold(self, name: str, node: Any, combine: Callable[[Any, list[Any]], Any]) -> Any:
        """A value of an opened node worked out from its own and its children's, each node once,
        bottom up, with no recursion."""
        return _fold(node, combine, self._memo.setdefault(name, {}))

    def leaves(self, node: Any) -> list[MeasureFacts]:
        """The measures under a node, metrics opened, each once; a composed distinct count is in
        the distinct class, and a composed min or max of a dimension in a min or max measure's."""

        def combine(item: Any, below: list[dict[str, MeasureFacts]]) -> dict[str, MeasureFacts]:
            found: dict[str, MeasureFacts] = {}
            if isinstance(item, NameRef) and item.name in self.measures:
                found[item.name] = self.measures[item.name]
            elif isinstance(item, DistinctCount):
                governance = (
                    _EXTREMUM_GOVERNANCE if isinstance(item, Extremum) else _DISTINCT_GOVERNANCE
                )
                name = print_tree(item)
                found[name] = MeasureFacts(name, governance, None, None, None)
            for part in below:
                found.update(part)
            return found

        return list(self.fold("leaves", self.opened(node), combine).values())

    def refuse(
        self, reason: str, subject: str, message: str, instead: Sequence[Instead] = ()
    ) -> NoReturn:
        raise _Refused(Refusal("not_available", reason, subject, message, instead=tuple(instead)))  # type: ignore[arg-type]

    # ---- the rules, in order
    def run(self, formula: Any) -> Refusal | None:
        try:
            self.check_names(formula)
            self.check_nesting(formula)
            self.check_operations(formula)
            self.check_products(formula)
            if self.at_call:
                self.check_call_shape(formula)
                self.check_grouping(formula)
        except _Refused as refused:
            return refused.refusal
        return None

    def check_names(self, formula: Any) -> None:
        """A column name is raw_column, an unknown name not_defined. A table's column written
        with its table (`orders.amount`) is judged by its last step, as the bare name is."""
        for node, _ in self.nodes(formula):
            names: list[str] = []
            if isinstance(node, NameRef):
                names.append(node.name)
            elif isinstance(node, Conversion):
                names += [node.base, node.converted]
            for name in names:
                table, _, column = name.rpartition(".")
                if not table and (name in self.measures or name in self.metrics):
                    continue
                elif column in self.columns:
                    self.refuse(
                        "raw_column",
                        column,
                        f"{column} is a column; a formula reads measures and metrics, never a raw column.",
                        [
                            Instead(
                                send=None,
                                means=f"name a measure defined on {column}, or define one in its model",
                            )
                        ],
                    )
                else:
                    never = "; a formula reads those, never a table's column" if table else ""
                    self.refuse(
                        "not_defined", column, f"{name} is not a measure or a metric{never}."
                    )

    def check_nesting(self, formula: Any) -> None:
        """One stage only; previous may wrap one other time function."""
        for node, _ in self.nodes(formula):
            if isinstance(node, Rank | At) and not self.leaves(node.input):
                self.refuse(
                    "unsupported", print_tree(node), "This formula needs a governed measure."
                )
            if isinstance(node, Rank | At | TimeFunction | Share | Statistic) and any(
                isinstance(inner, Rank) or (isinstance(inner, At) and not isinstance(node, Rank))
                for inner in _walk(node.input)
            ):
                self.refuse(
                    "unsupported", print_tree(node), "These grouping stages cannot be nested."
                )
            if isinstance(node, TimeFunction):
                inner = self.fold("time_depth", self.opened(node.input), _time_depth)
                if inner > (1 if node.function == "previous" else 0):
                    self.refuse(
                        "unsupported",
                        print_tree(node),
                        f"{node.function}() wraps another time function; only previous may wrap one.",
                        [
                            Instead(
                                send=None,
                                means="previous may wrap one other time function, such as previous(ytd(m))",
                            )
                        ],
                    )
            if isinstance(node, Statistic):
                if node.per is None:
                    self.check_row_level(node)
                first, inner_stat = self.fold("special", self.opened(node.input), _special)
                if inner_stat is not None:
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        f"{node.stat}() runs over another statistic; a statistic is taken in one stage only: "
                        f"{_classes_of(self.leaves(inner_stat.input))}.",
                        [
                            *self.on_its_own(inner_stat, "the inner statistic on its own"),
                            *self.forms_of(node.input),
                        ],
                    )
                if first is not None:
                    self.refuse(
                        "unsupported",
                        print_tree(node),
                        f"{node.stat}() runs over a time function, a share or a conversion, which has no lowering.",
                        [
                            *self.on_its_own(first, "that function on its own"),
                            *self.forms_of(node.input),
                        ],
                    )

    def check_row_level(self, node: Statistic) -> None:
        """A min or max of a dimension is a statistic of rows already: another one is taken over
        periods (`per`), never over the rows again."""
        taken = self.fold("extremum", self.opened(node.input), _first_extremum)
        if taken is not None:
            self.refuse(
                "forbidden_by_rule",
                print_tree(node),
                f"{node.stat}() runs over {print_tree(taken)}, which is a statistic of rows "
                "already; a statistic is taken in one stage only.",
                [
                    *self.on_its_own(taken, "the inner statistic on its own"),
                    Instead(
                        send=None,
                        means=f"take the {node.stat} over periods, such as "
                        f"{node.stat}({print_tree(taken)} per day)",
                    ),
                ],
            )

    def check_operations(self, formula: Any) -> None:
        """Each operation against the class and the allow: of every measure under it."""
        for node, _ in self.nodes(formula):
            if isinstance(node, Arithmetic | Negative) and self.fold(
                "unknown_numeric", self.opened(node), self.unknown_numeric
            ):
                self.refuse(
                    "forbidden_by_rule",
                    print_tree(node),
                    "Arithmetic needs numeric measures. Cast a numeric min/max input in its definition.",
                    self.forms_of(node),
                )
            if isinstance(node, Conversion):
                self.check_conversion(node)
            elif isinstance(node, Statistic):
                if node.per is None:
                    form = "row_sum" if node.stat == "sum" else "row_stat"
                elif isinstance(node.per, str):
                    form = "sum_grain" if node.stat == "sum" else "stat_grain"
                else:
                    form = "sum_entity" if node.stat == "sum" else "stat_entity"
                if form in ("row_stat", "row_sum", "sum_entity", "sum_grain") and self.fold(
                    "quotient", self.opened(node.input), _has_quotient
                ):
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        "A quotient of two values never takes a row-level statistic or a sum per members or periods.",
                        self._quotient_instead(node),
                    )
                self.check_cells(node, node.stat, form, node.per)
            elif isinstance(node, TimeFunction):
                summing = node.function in _SUMMING
                if summing:
                    self.check_summable(node)
                self.check_cells(node, node.function, "summing" if summing else "previous", None)
            elif isinstance(node, Share):
                if self.fold("quotient", self.opened(node.input), _has_quotient):
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        "A quotient of two values never takes a share.",
                        self.forms_of(node.input),
                    )
                self.check_summable(node)
                self.check_cells(node, "share", "share", None)

    def unknown_numeric(self, node: Any, below: list[bool]) -> bool:
        if isinstance(node, Rank):
            return False
        if isinstance(node, NameRef) and node.name in self.measures:
            return self.measures[node.name].governance.numeric is False
        return any(below)

    def check_summable(self, node: TimeFunction | Share) -> None:
        """The window rule: a summing window or a share reads sums and counts only."""
        if self.fold("unsummable", self.opened(node.input), _unsummable):
            self.refuse(
                "forbidden_by_rule",
                print_tree(node),
                f"{print_tree(node)} would add up a value that is not a sum or a count.",
                self.forms_of(node.input),
            )
        if isinstance(node, TimeFunction) and window_form(
            node.input, self._metric_of, self._memo.setdefault("window_form", {})
        ) not in ("total", "ratio"):
            example = print_tree(_replace(node, input=NameRef("amount")))
            self.refuse(
                "forbidden_by_rule",
                print_tree(node),
                f"{node.function}() needs an additive total or a ratio of two additive totals.",
                [
                    Instead(
                        send=None,
                        means=(
                            f"Apply {node.function}() to each sum or count first, then combine the "
                            f"window totals. For a fixed offset, write {example} + 10."
                        ),
                    )
                ],
            )

    def check_cells(
        self, node: Any, operation: str, form: str, per: Reference | str | None
    ) -> None:
        for facts in self.leaves(node.input):
            governance = facts.governance
            cell = _TABLE[governance.measure_class][form]
            if cell == "P":
                own = (
                    Reference((ChainStep(facts.primary_entity),)) if facts.primary_entity else None
                )
                cell = "A" if own is not None and per == own else "F"
            if cell == "U":
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{operation} has no meaning for {facts.name}, a measure of the class {governance.measure_class}.",
                )
            if cell == "F" or operation not in governance.allows:
                why = (
                    f"its allow: leaves out {operation}"
                    if cell != "F"
                    else _WHY[governance.measure_class]
                )
                if governance.numeric is False and operation in {"avg", "median", "percentile"}:
                    why = f"{operation} needs a numeric input; cast a numeric column in its min/max definition"
                self.refuse(
                    "forbidden_by_rule",
                    print_tree(node),
                    f"{print_tree(node)} is forbidden by a rule of the definition: {facts.name} is "
                    f"{_article(governance.measure_class)} {governance.measure_class.replace('_', ' ')} "
                    f"measure, and {why}.",
                    self.forms(facts, timed=form in ("summing", "previous", "share")),
                )

    def check_conversion(self, node: Conversion) -> None:
        for name in (node.base, node.converted):
            facts = self.measures.get(name)
            if (
                facts is None
                or facts.governance.measure_class != "event_count"
                or facts.primary_entity is None
            ):
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{name} cannot be an operand of conversion: an operand counts the events of a table "
                    "with a primary key line.",
                )
            if "conversion" not in facts.governance.allows:
                self.refuse(
                    "forbidden_by_rule",
                    print_tree(node),
                    f"{name}'s allow: leaves out conversion.",
                    self.forms(facts),
                )

    def check_products(self, formula: Any) -> None:
        """No product rebuilds a forbidden sum."""
        for node, _ in self.nodes(formula):
            if isinstance(node, Arithmetic | Negative) or node is formula:
                bad = self.fold("bad_term", self.opened(node), self.bad_term)
                if bad is not None:
                    facts = list({m.name: m for g in bad for m in self.leaves(g)}.values())
                    self.refuse(
                        "forbidden_by_rule",
                        print_tree(node),
                        f"{print_tree(node)} multiplies a value that may not be added up by a count or a "
                        f"sum, which rebuilds a sum the definitions forbid: {_classes_of(facts)}.",
                        [i for m in facts for i in self.forms(m)],
                    )

    def bad_term(self, node: Any, below: list[Any]) -> tuple[Any, ...] | None:
        """The product check over the terms of an opened node (split at + and -), in order: the
        first term that multiplies a guarded factor by a counting one at the same power, as its
        guarded factors at that power; None when no term does."""
        if isinstance(node, Arithmetic) and node.op in "+-":
            return below[0] if below[0] is not None else below[1]
        if isinstance(node, Negative):
            return cast("tuple[Any, ...] | None", below[0])
        by_power = self.fold("factor_kinds", node, self.factor_kinds)
        for power in (1, -1):
            guarded, counting = by_power[power]
            if guarded and counting:
                return guarded
        return None

    def factor_kinds(self, node: Any, below: list[Any]) -> dict[int, tuple[tuple[Any, ...], bool]]:
        """The factors of one term (split at * and /), read at the powers +1 and -1: the guarded
        factors at each power, in order, and whether a counting factor stands at it. A metric named
        twice gives its factors once."""
        if isinstance(node, Arithmetic) and node.op in "*/":
            left, right = below
            if node.op == "/":
                right = {1: right[-1], -1: right[1]}
            guarded = {p: {id(f): f for f in left[p][0] + right[p][0]} for p in (1, -1)}
            return {p: (tuple(guarded[p].values()), left[p][1] or right[p][1]) for p in (1, -1)}
        if isinstance(node, Negative):
            return cast("dict[int, tuple[tuple[Any, ...], bool]]", below[0])
        kind = self.kind(node)
        return {1: ((node,) if kind == "guarded" else (), kind == "counting"), -1: ((), False)}

    def kind(self, factor: Any) -> str:
        """A factor is guarded, counting, or neither."""
        if isinstance(factor, NameRef):
            facts = self.measures.get(factor.name)
            if facts is None:
                return "neither"
            measure_class = facts.governance.measure_class
            if measure_class in ("snapshot", "intensive"):
                return "guarded"
            return (
                "counting"
                if measure_class in ("event_count", "additive_flow", "distinct")
                else "neither"
            )
        if isinstance(factor, Extremum):
            return "guarded"
        if isinstance(factor, DistinctCount):
            return "counting"
        if isinstance(factor, Statistic):
            classes = {m.governance.measure_class for m in self.leaves(factor.input)}
            if classes & {"snapshot", "intensive", "distinct", "non_additive"}:
                return "guarded"
            return "counting" if factor.stat == "sum" else "neither"
        if isinstance(factor, TimeFunction | At):
            return self.kind(factor.input)
        if isinstance(factor, Arithmetic | Negative):
            guarded, some, counting = self.fold("flat_kinds", factor, self.flat_kinds)
            if guarded:
                return "guarded"
            return "counting" if some and counting else "neither"
        return "neither"

    def flat_kinds(self, node: Any, below: list[Any]) -> tuple[bool, bool, bool]:
        """Over the factors of every term of a node (split at + - * / and a minus sign), a
        number aside: whether one is guarded, whether there is one, and whether all count."""
        if isinstance(node, Arithmetic | Negative):
            return (
                any(b[0] for b in below),
                any(b[1] for b in below),
                all(b[2] for b in below),
            )
        if isinstance(node, Lit):
            return (False, False, True)
        kind = self.kind(node)
        return (kind == "guarded", True, kind == "counting")

    def check_call_shape(self, formula: Any) -> None:
        """What the call's grain and by must hold."""
        for node, _ in self.nodes(formula):
            if isinstance(node, At):
                if len(set(node.by)) != len(node.by) or not set(node.by) <= set(self.by or ()):
                    self.refuse(
                        "unsupported", print_tree(node), "at() needs distinct columns from by."
                    )
                parent = _Checker(self.measures, self.metrics, self.columns, node.by, None)
                parent.check_grouping(node.input)
                parent.check_call_shape(node.input)
            if isinstance(node, TimeFunction) and node.function == "rolling" and self.grain is None:
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    "rolling() needs a grain in the call.",
                    [
                        Instead(
                            send={"time": {"grain": node.unit}}, means=f"add the grain {node.unit}"
                        )
                    ],
                )
            if (
                isinstance(node, TimeFunction)
                and node.unit is not None
                and self.grain is not None
                and not _divides(node.unit, self.grain)
            ):
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{node.function}() steps by {node.unit}s, which is not a whole number of the "
                    f"call's {self.grain}s.",
                    [
                        Instead(
                            send={"time": {"grain": node.unit}},
                            means=f"ask at the grain {node.unit}",
                        )
                    ],
                )
            if (
                isinstance(node, TimeFunction)
                and node.function in _TO_DATE
                and self.grain is not None
                and not _divides(_TO_DATE[node.function], self.grain)
            ):
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"{node.function}() starts again with each {_TO_DATE[node.function]}, which is "
                    f"not a whole number of the call's {self.grain}s.",
                    [Instead(send={"time": {"grain": "day"}}, means="ask at the grain day")],
                )
            if (
                isinstance(node, Share)
                and node.across is not None
                and node.across not in (self.by or ())
            ):
                by = [_print_reference(r) for r in self.by or ()] + [_print_reference(node.across)]
                self.refuse(
                    "unsupported",
                    print_tree(node),
                    f"share across {_print_reference(node.across)} needs that column in by.",
                    [
                        Instead(
                            send={"by": by}, means=f"group by {_print_reference(node.across)} too"
                        )
                    ],
                )

    def check_grouping(self, formula: Any) -> None:
        """A bare non-additive measure answers only at one stored row per output row."""
        for node, in_stat in self.nodes(formula):
            if in_stat or not isinstance(node, NameRef) or node.name not in self.measures:
                continue
            facts = self.measures[node.name]
            if facts.governance.measure_class != "non_additive":
                continue
            by = tuple(self.by or ())
            if facts.primary_entity is not None and _one_step(facts.primary_entity) in by:
                continue
            if (
                facts.snapshot_of is not None
                and _one_step(facts.snapshot_of) in by
                and (
                    self.grain == "day"
                    or (facts.snapshot_every is not None and _one_step(facts.snapshot_every) in by)
                )
            ):
                continue
            asked = ", ".join(_print_reference(r) for r in by) or "no grouping"
            instead = [
                _composed(f"{stat}({facts.name})", f"the row-level {stat} of {facts.name}")
                for stat in ("avg", "max", "min", "median")
                if stat in facts.governance.advertised
            ]
            if facts.primary_entity is not None:
                instead += [
                    _composed(
                        f"{stat}({facts.name} per {facts.primary_entity})",
                        f"the {stat} over {facts.primary_entity}s",
                    )
                    for stat in ("avg", "max", "min", "median")
                    if stat in facts.governance.advertised
                ]
                instead.append(
                    Instead(
                        send={"by": [facts.primary_entity]},
                        means=f"group by {facts.primary_entity}, one stored row per row",
                    )
                )
            elif facts.snapshot_of is not None:
                instead.append(
                    Instead(
                        send={
                            "by": [facts.snapshot_of, facts.snapshot_every],
                            "time": {"grain": "day"},
                        },
                        means=f"group by {facts.snapshot_of} and each day, one stored row per row",
                    )
                )
            else:
                instead.append(
                    Instead(
                        send=None,
                        means="declare the table's primary key, so its stored rows are known",
                    )
                )
            self.refuse(
                "forbidden_by_rule",
                facts.name,
                f"{facts.name} is a sum that may not be added up past its stored rows (its allow: leaves out "
                f"sum), and the call groups by {asked}.",
                instead,
            )

    # ---- the allowed forms a refusal names (6.5)
    def forms(self, facts: MeasureFacts, timed: bool = False) -> list[Instead]:
        """The allowed forms of one measure (6.5); with `timed`, for a refused time function or
        share, also the time functions and the share the measure allows."""
        governance = facts.governance
        name = facts.name
        cells = _TABLE[governance.measure_class]
        out: list[Instead] = []
        # a composed count_distinct(<dim>) has no name in measures: it is sent composed
        if name in self.measures:
            if governance.measure_class != "non_additive":
                out.append(Instead(send={"metrics": [name]}, means=f"{name} as defined"))
        else:
            out.append(_composed(name, f"{name} as defined"))
        if timed:
            out += [
                _composed(f"{op}({name})", f"{op} of {name}")
                for op, cell in _TIMED_FORMS
                if op in governance.advertised
                and cells[cell] == "A"
                # a time function needs a grain: offered to a call only when it has one
                and (op == "share" or not self.at_call or self.grain is not None)
                and (op not in _TO_DATE or not self.grain or _divides(_TO_DATE[op], self.grain))
            ]
        stats = [s for s in ("avg", "max", "min", "median", "sum") if s in governance.advertised]
        if not stats:
            return out or [_ON_ITS_OWN]
        for stat in stats:  # every statistic the measure allows (6.5: the allowed forms)
            level = "sum" if stat == "sum" else "stat"
            # a composed min or max of a dimension is a statistic of rows already
            if cells[f"row_{level}"] == "A" and name in self.measures:
                out.append(_composed(f"{stat}({name})", f"the {stat} of {name} over its rows"))
            if cells[f"{level}_grain"] == "A":
                out.append(_composed(f"{stat}({name} per day)", f"the {stat} of each day's {name}"))
            for entity in self.entities(facts):
                if cells[f"{level}_entity"] == "A" or (
                    cells[f"{level}_entity"] == "P" and entity == facts.primary_entity
                ):
                    out.append(
                        _composed(
                            f"{stat}({name} per {entity})", f"the {stat} of each {entity}'s {name}"
                        )
                    )
        return out

    def on_its_own(self, node: Any, means: str) -> list[Instead]:
        """The inner form of a refused formula, offered only when the engine would answer it: it
        passes the nesting rules, the class table and allow: of every measure under it. One whose
        metrics open to a longer text than anyone would send is not offered."""
        if self.fold("terms", node, _terms) > _MAX_OFFERED:
            return []
        try:
            self.check_nesting(node)
            self.check_operations(node)
        except _Refused:
            return []
        return [_composed(print_tree(node), means)]

    def _quotient_instead(self, node: Statistic) -> list[Instead]:
        """Suggestions for a refused row-level statistic or per-sum on a quotient: lead with the
        named metric as defined and a valid `avg(<input> per <per>)` before leaf-measure forms."""
        out: list[Instead] = []
        if isinstance(node.input, NameRef) and node.input.name in self.metrics:
            out.append(
                Instead(send={"metrics": [node.input.name]}, means=f"{node.input.name} as defined")
            )
        if (
            node.stat == "sum"
            and node.per is not None
            and self.fold("terms", node.input, _terms) <= _MAX_OFFERED
        ):
            avg_node = Statistic("avg", node.input, node.per, None)
            avg_form = "stat_grain" if isinstance(node.per, str) else "stat_entity"
            try:
                self.check_nesting(avg_node)
                self.check_cells(avg_node, "avg", avg_form, node.per)
            except _Refused:
                pass
            else:
                per = node.per if isinstance(node.per, str) else _print_reference(node.per)
                out.append(
                    _composed(
                        print_tree(avg_node),
                        f"the avg of each {per}'s {print_tree(node.input)}",
                    )
                )
        for item in self.forms_of(node.input):
            if item not in out:
                out.append(item)
        return out or [_ON_ITS_OWN]

    def forms_of(self, node: Any) -> list[Instead]:
        out: list[Instead] = []
        for facts in self.leaves(node):
            out += [i for i in self.forms(facts) if i not in out]
        return out or [_ON_ITS_OWN]

    def entities(self, facts: MeasureFacts) -> list[str]:
        """The entities a per-entity form of this measure groups by: its own model's
        primary entity and snapshot entity. A measure with neither, such as emails_sent, still has
        its per-entity forms (such as avg(emails_sent per account)), and MeasureFacts
        says nothing of which entities reach it, so it is offered the entities the others name."""
        own = [e for e in (facts.primary_entity, facts.snapshot_of) if e]
        if own:
            return list(dict.fromkeys(own))
        found = [e for o in self.measures.values() for e in (o.primary_entity, o.snapshot_of)]
        return list(dict.fromkeys(e for e in found if e))


def _replace(node: Any, **changes: Any) -> Any:
    values = {f.name: getattr(node, f.name) for f in fields(node)}
    values.update(changes)
    return type(node)(**values)


def _article(word: str) -> str:
    return "an" if word[0] in "aeiou" else "a"


def _one_step(name: str) -> Reference:
    return Reference((ChainStep(name),))


def _divides(unit: str, grain: str) -> bool:
    """Whether one unit is a whole number of the call's periods."""
    if _GRAIN_RANK[unit] < _GRAIN_RANK[grain]:
        return False
    if grain == "day" or unit == grain:
        return True
    return grain != "week" and (grain, unit) in {
        ("month", "quarter"),
        ("month", "year"),
        ("quarter", "year"),
    }


def _children(node: Any) -> tuple[Any, ...]:
    """The formula nodes right under a node, in the order they are written."""
    if isinstance(node, Statistic | TimeFunction | Share | At | Rank):
        return (node.input,)
    if isinstance(node, Arithmetic):
        return (node.left, node.right)
    if isinstance(node, Negative):
        return (node.operand,)
    return ()


def _fold(
    node: Any,
    combine: Callable[[Any, list[Any]], Any],
    memo: dict[int, tuple[Any, Any]],
    children: Callable[[Any], tuple[Any, ...]] = _children,
) -> Any:
    """Compute each node once, bottom up. Retain the node so its id stays unique."""
    stack = [node]
    while stack:
        item = stack[-1]
        if id(item) in memo:
            stack.pop()
            continue
        inputs = children(item)
        waiting = [n for n in inputs if id(n) not in memo]
        if waiting:
            stack.extend(reversed(waiting))
            continue
        stack.pop()
        memo[id(item)] = (item, combine(item, [memo[id(n)][1] for n in inputs]))
    return memo[id(node)][1]


def _rebuilt(node: Any, children: list[Any]) -> Any:
    """The node with its children replaced (each a fresh node, as opening builds one)."""
    if isinstance(node, Statistic | TimeFunction | Share | At | Rank):
        return _replace(node, input=children[0])
    if isinstance(node, Arithmetic):
        return Arithmetic(node.op, children[0], children[1])
    if isinstance(node, Negative):
        return Negative(children[0])
    return node


def _terms(node: Any, below: list[int]) -> int:
    """How many nodes a tree has when it is written out."""
    return 1 + sum(below)


def _first_extremum(node: Any, below: list[Any]) -> Any:
    """In pre-order, the first min or max of a dimension in a tree."""
    if isinstance(node, Extremum):
        return node
    return next((found for found in below if found is not None), None)


def _time_depth(node: Any, below: list[int]) -> int:
    """How many time functions sit inside one another at the deepest point."""
    if isinstance(node, TimeFunction):
        return 1 + below[0]
    return max(below, default=0)


def _has_quotient(node: Any, below: list[bool]) -> bool:
    """Whether a formula is, or holds outside any function, a quotient of two values (not by a number)."""
    if isinstance(node, Arithmetic):
        if node.op == "/" and not isinstance(node.right, Lit) and not isinstance(node.left, Lit):
            return True
        return below[0] or below[1]
    if isinstance(node, Negative):
        return below[0]
    return isinstance(node, Conversion)


def _special(node: Any, below: list[tuple[Any, Any]]) -> tuple[Any, Any]:
    """In pre-order, the first statistic, time function, share or conversion of a tree, and its
    first statistic."""
    first = next((b[0] for b in below if b[0] is not None), None)
    stat = next((b[1] for b in below if b[1] is not None), None)
    if isinstance(node, Statistic):
        return node, node
    if isinstance(node, TimeFunction | Share | At | Rank | Conversion):
        return node, stat
    return first, stat


def window_form(
    node: Any, metric_of: Callable[[NameRef], Any | None], memo: dict[int, tuple[Any, str]]
) -> str:
    """Look through aliases for classification without losing the original filtered inputs."""

    def children(item: Any) -> tuple[Any, ...]:
        if isinstance(item, NameRef) and (target := metric_of(item)) is not None:
            return (target,)
        return _children(item)

    return cast(str, _fold(node, _window_term, memo, children))


def _window_term(node: Any, below: list[str]) -> str:
    """Classify the arithmetic of a window input. check_cells checks each measure's permission.

    Totals can be added to each other, and a ratio divides two totals. A constant
    scales either form but adding it once per period changes a window's meaning.
    """
    if isinstance(node, NameRef):
        return below[0] if below else "total"
    if isinstance(node, Lit):
        return "constant"
    if isinstance(node, Negative):
        return below[0]
    if isinstance(node, Statistic) and node.stat == "sum" and below[0] == "total":
        return "total"
    if isinstance(node, Arithmetic):
        left, right = below
        if node.op in ("+", "-") and left == right and left in ("total", "constant"):
            return left
        if node.op in ("*", "/") and right == "constant":
            return left
        if node.op == "*" and left == "constant":
            return right
        if node.op == "/" and left == right == "total":
            return "ratio"
    return "unsafe"


def _unsummable(node: Any, below: list[bool]) -> bool:
    """Whether a tree holds a statistic other than sum, a share or a conversion."""
    if (isinstance(node, Statistic) and node.stat != "sum") or isinstance(
        node, Share | Conversion | At | Rank
    ):
        return True
    return any(below)


def _classes_of(facts: Sequence[MeasureFacts]) -> str:
    """Each measure once with its class, as a forbidden_by_rule message names them (the
    measure, its class)."""
    named = {f.name: f.governance.measure_class for f in facts}
    return ", ".join(
        f"{name} is {_article(c)} {c.replace('_', ' ')} measure" for name, c in named.items()
    )


class _FormulaChecks:
    """check_formula at load for every metric of one package, sharing what each check works out:
    `check(formula)` gives what `check_formula(formula,
    measures=..., metrics=...)` gives. Checked inner metrics first, a metric chain of any depth is
    read once in all, with no recursion: a metric that passed is not walked again, since its own
    nodes pass every rule again whatever reads them."""

    def __init__(self, measures: Mapping[str, MeasureFacts], metrics: Mapping[str, Formula]):
        self._checker = _Checker(measures, metrics, (), None, None)
        self._done: dict[str, Refusal | None] = {}
        self._named: dict[str, Refusal | None] = {}

    def check_metric(self, name: str) -> Refusal | None:
        """The refusal of one metric's formula, or None; worked out once."""
        if name not in self._done:
            formula = self._checker.metrics[name]
            self._done[name] = self.check(formula)
            if self._done[name] is None:
                self._checker.trusted.add(name)
        return self._done[name]

    def check_name(self, name: str) -> Refusal | None:
        """The refusal of a formula that is this name alone, or None; worked out once."""
        if name not in self._named:
            self._named[name] = self.check(NameRef(name))
        return self._named[name]

    def check(self, formula: Formula) -> Refusal | None:
        if isinstance(formula, MetricLine):
            formula = formula.formula
        return self._checker.run(formula)


def check_formula(
    formula: Formula,
    *,
    measures: Mapping[str, MeasureFacts],
    metrics: Mapping[str, Formula],
    columns: Collection[str] = (),
    by: Sequence[Reference] | None = None,
    grain: Grain | None = None,
) -> Refusal | None:
    """The formula rules and the non-additive grouping rule; with
    by=None (a metric at load) the call's grouping and grain are not read. Raises nothing."""
    if isinstance(formula, MetricLine):
        formula = formula.formula
    return _Checker(measures, metrics, columns, by, grain).run(formula)
