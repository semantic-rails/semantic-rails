"""Traversals of formulas and the definitions they reference."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from semantic_rails.grammar import (
    Arithmetic,
    Conversion,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    names_in,
)
from semantic_rails.package_files import references_in


class _MetricReads:
    """What each metric reads, worked out once per metric from its own formula and what the
    metrics it names read: the measures under a formula in order of first
    use (as `names_in(formula, metrics)` lists them), the (measure, entity) pairs its `per`,
    `across`, bracketed `where` and conversion `per` reach, and the first time
    function that wraps another beyond what `previous` may. `order` lists the metrics that reach
    no loop, each after those it reads, so nothing recurses through a chain of metrics."""

    def __init__(self, formulas: Mapping[str, Any], measures: set[str], order: list[str]):
        self.formulas = formulas
        self.measures = measures
        self._measures: dict[str, list[str]] = {}
        self._scoped: dict[tuple[str, frozenset[str]], list[tuple[str, str]]] = {}
        self._depth: dict[str, int] = {}
        self._nested: dict[str, str | None] = {}
        self.order = order
        self._scoped_for: set[frozenset[str]] = set()
        for name in order:
            self._measures[name] = self.measures_of(formulas[name])
            self._depth[name] = self.time_depth(formulas[name])
            self._nested[name] = self.nested_time(formulas[name])

    def measures_of(self, node: Any) -> list[str]:
        out: dict[str, None] = {}
        for name in names_in(node):
            if name in self.measures:
                out.setdefault(name)
            elif name in self._measures:
                out.update(dict.fromkeys(self._measures[name]))
            elif name in self.formulas:  # a metric not yet worked out: read it whole
                out.update(
                    dict.fromkeys(n for n in names_in(node, self.formulas) if n in self.measures)
                )
                break
        return list(out)

    def scoped(self, formula: Any, listed: set[str]) -> list[tuple[str, str]]:
        """The (measure, entity) pairs the formula's nodes reach, metrics opened, in pre-order.
        The first time a set of entities is asked, every metric's pairs are worked out for it in
        `order`, inner metrics first, so the walk never recurses through a chain of metrics."""
        frozen = frozenset(listed)
        if frozen not in self._scoped_for:
            self._scoped_for.add(frozen)
            for name in self.order:
                self._scoped[(name, frozen)] = self._scoped_of(self.formulas[name], listed)
        return self._scoped_of(formula, listed)

    def _scoped_of(self, formula: Any, listed: set[str]) -> list[tuple[str, str]]:
        out: dict[tuple[str, str], None] = {}
        for node in _formula_nodes(formula):
            refs: list[tuple[Reference, Any]] = []
            if isinstance(node, Statistic) and isinstance(node.per, Reference):
                refs.append((node.per, node.input))
            elif isinstance(node, Share) and node.across is not None:
                refs.append((node.across, node.input))
            elif isinstance(node, NameRef) and node.where is not None:
                refs += [(ref, node) for ref in references_in(node.where)]
            elif isinstance(node, Conversion):
                refs += [(ref, node) for ref in node.match_refs]
            for ref, scope in refs:
                first = ref.steps[0].name
                if first in listed and not ref.steps[0].any:
                    for name in self.measures_of(scope):
                        out.setdefault((name, first))
            if isinstance(node, NameRef) and node.name in self.formulas:
                key = (node.name, frozenset(listed))
                if key not in self._scoped:  # a metric that reads a loop: never asked
                    self._scoped[key] = self._scoped_of(self.formulas[node.name], listed)
                out.update(dict.fromkeys(self._scoped[key]))
        return list(out)

    def time_depth(self, node: Any) -> int:
        """How many time functions sit inside one another at the deepest point, metrics opened."""
        deepest = 0
        stack = [(node, 0)]
        while stack:
            item, above = stack.pop()
            if isinstance(item, TimeFunction):
                above += 1
                deepest = max(deepest, above)
            if isinstance(item, NameRef) and item.name in self.formulas:
                inner = self._depth.get(item.name)
                if inner is None:  # a metric not yet worked out: open it
                    stack.append((self.formulas[item.name], above))
                else:
                    deepest = max(deepest, above + inner)
            elif isinstance(item, Statistic | TimeFunction | Share):
                stack.append((item.input, above))
            elif isinstance(item, Arithmetic):
                stack += [(item.right, above), (item.left, above)]
            elif isinstance(item, Negative):
                stack.append((item.operand, above))
        return deepest

    def nested_time(self, formula: Any) -> str | None:
        """The first time function, in pre-order with metrics opened, that wraps another (or,
        for previous, wraps one that wraps another): its function's name, or None."""
        for node in _formula_nodes(formula):
            if isinstance(node, TimeFunction):
                if self.time_depth(node.input) > (1 if node.function == "previous" else 0):
                    return node.function
            elif isinstance(node, NameRef) and node.name in self.formulas:
                if node.name not in self._nested:
                    self._nested[node.name] = self.nested_time(self.formulas[node.name])
                if self._nested[node.name] is not None:
                    return self._nested[node.name]
        return None


def _first_loop(
    formula: Any,
    formulas: Mapping[str, Any],
    clean: dict[str, None],
    looped: dict[str, tuple[str, ...]],
) -> tuple[str, ...] | None:
    """The first loop of metrics the formula reaches, as `names_in(formula, formulas)` finds it
    (the names from the first that comes back), or None. Walked with no recursion. A metric found
    to reach no loop is added to `clean`, after every metric it reads, and one found to reach a
    loop to `looped`, with that loop; neither is walked again by a later call."""
    path: dict[str, None] = {}
    stack: list[tuple[Iterator[str], str | None]] = [(iter(names_in(formula)), None)]
    while stack:
        names, owner = stack[-1]
        name = next(names, None)
        if name is None:
            stack.pop()
            if owner is not None:
                del path[owner]
                clean[owner] = None
            continue
        if name not in formulas or name in clean:
            continue
        loop = looped.get(name)
        if name in path:
            read = list(path)
            loop = (*read[read.index(name) :], name)
        if loop is not None:
            looped.update(dict.fromkeys(path, loop))
            return loop
        path[name] = None
        stack.append((iter(names_in(formulas[name])), name))
    return None


def _formula_nodes(node: Any, metrics: Mapping[str, Any] | None = None) -> Iterator[Any]:
    """Every node of a formula, the root first; with `metrics`, a metric's name is followed by its
    own formula's nodes, each metric once (a metric in a cycle too). Walked with no recursion, so a
    metric chain of any depth is read."""
    opened: set[str] = set()
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        if isinstance(item, Statistic | TimeFunction | Share):
            stack.append(item.input)
        elif isinstance(item, Arithmetic):
            stack += [item.right, item.left]
        elif isinstance(item, Negative):
            stack.append(item.operand)
        elif isinstance(item, MetricLine):
            stack.append(item.formula)
        elif (
            isinstance(item, NameRef)
            and metrics is not None
            and item.name in metrics
            and item.name not in opened
        ):
            opened.add(item.name)
            stack.append(metrics[item.name])


def _bare_entities(tree: MeasureLine, entities: set[str]) -> list[str]:
    """The entities a measure names bare, as count_distinct(account) does."""
    if tree.function == "count_distinct" and isinstance(tree.argument, Reference):
        steps = tree.argument.steps
        if len(steps) == 1 and not steps[0].any and steps[0].name in entities:
            return [steps[0].name]
    return []
