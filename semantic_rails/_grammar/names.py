"""Name dependencies of formulas and metrics."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .printer import _print_reference
from .trees import (
    Arithmetic,
    At,
    Conversion,
    DistinctCount,
    Formula,
    GrammarError,
    MetricLine,
    NameRef,
    Negative,
    Rank,
    Share,
    Statistic,
    TimeFunction,
)


# ---------------------------------------------------------------- names_in
def names_in(formula: Formula, metrics: Mapping[str, Formula] | None = None) -> tuple[str, ...]:
    """Every defined name the formula reads, in order of first use, each once; with `metrics`,
    each metric is followed by the names its own formula reads.
    Walked with no recursion, each metric opened once, so a chain of any depth is read in time
    that grows with its length."""
    found: dict[str, None] = {}
    if metrics is None:  # no metric opened: the formula's own nodes, in the same order
        nodes = [formula]
        while nodes:
            node = nodes.pop()
            if isinstance(node, NameRef):
                found.setdefault(node.name)
            elif isinstance(node, Arithmetic):
                nodes += [node.right, node.left]
            elif isinstance(node, Statistic | TimeFunction | Share | At | Rank):
                nodes.append(node.input)
            elif isinstance(node, MetricLine):
                nodes.append(node.formula)
            elif isinstance(node, Conversion):
                found.setdefault(node.base)
                found.setdefault(node.converted)
            elif isinstance(node, DistinctCount):
                found.setdefault(_print_reference(node.dimension))
            elif isinstance(node, Negative):
                nodes.append(node.operand)
        return tuple(found)
    path: list[str] = []  # the metrics opened on the way to the node at hand
    on_path: set[str] = set()
    done: set[str] = set()  # metrics read whole: one met again adds no name and no loop
    stack: list[tuple[str, Any]] = [("walk", formula)]
    while stack:
        step, item = stack.pop()
        if step == "leave":
            on_path.discard(path.pop())
            done.add(item)
        elif step == "visit":
            found.setdefault(item)
            if metrics is None or item not in metrics or item in done:
                continue
            if item in on_path:
                loop = [*path[path.index(item) :], item]
                raise GrammarError(
                    "metric_cycle",
                    f"The metrics {', '.join(loop[:-1])} name each other in a loop.",
                    " -> ".join(loop),
                    item,
                    0,
                )
            path.append(item)
            on_path.add(item)
            stack.append(("leave", item))
            stack.append(("walk", metrics[item]))
        elif isinstance(item, MetricLine):
            stack.append(("walk", item.formula))
        elif isinstance(item, NameRef):
            stack.append(("visit", item.name))
        elif isinstance(item, Conversion):
            stack += [("visit", item.converted), ("visit", item.base)]
        elif isinstance(item, DistinctCount):
            found.setdefault(_print_reference(item.dimension))
        elif isinstance(item, Statistic | TimeFunction | Share | At | Rank):
            stack.append(("walk", item.input))
        elif isinstance(item, Arithmetic):
            stack += [("walk", item.right), ("walk", item.left)]
        elif isinstance(item, Negative):
            stack.append(("walk", item.operand))
    return tuple(found)
