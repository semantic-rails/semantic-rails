"""Canonical spelling of a parsed tree."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .literals import _show_number
from .trees import (
    And,
    AnyEntry,
    Arithmetic,
    At,
    CallNode,
    ChainStep,
    Comparison,
    Conversion,
    DistinctCount,
    Extremum,
    ForEntry,
    If,
    InList,
    IsNull,
    KeySpec,
    LinkKey,
    Lit,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Not,
    Or,
    OrderEntry,
    Parameter,
    Period,
    Rank,
    Reference,
    RouteKey,
    RouteValue,
    Share,
    Statistic,
    TextMatch,
    TimeFunction,
    Tree,
)
from .words import _COLUMN_RULE, RESERVED


# ---------------------------------------------------------------- print_tree
def _quote_step(step: ChainStep) -> str:
    if step.any:
        return f"any({step.name})"
    if not step.quoted and _COLUMN_RULE.fullmatch(step.name) and step.name not in RESERVED:
        return step.name
    return f'"{step.name}"'


def _print_reference(ref: Reference) -> str:
    return ".".join(_quote_step(s) for s in ref.steps)


def _print_value(value: Lit | Reference | Parameter | str) -> str:
    if isinstance(value, Reference):
        return _print_reference(value)
    if isinstance(value, Parameter):
        return f":{value.name}"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if value.kind == "text":
        return "'" + str(value.value).replace("'", "''") + "'"
    if value.kind == "boolean":
        return "true" if value.value else "false"
    if value.kind == "null":
        return "null"
    if value.kind == "number":
        return _show_number(value.value)  # type: ignore[arg-type]
    return str(value.value)


def _print_condition(node: Any) -> str:
    if isinstance(node, Comparison):
        return f"{_print_reference(node.name)} {node.op} {_print_value(node.value)}"
    if isinstance(node, InList):
        word = "not in" if node.negated else "in"
        return f"{_print_reference(node.name)} {word} ({', '.join(_print_value(v) for v in node.values)})"
    if isinstance(node, IsNull):
        return f"{_print_reference(node.name)} is {'not ' if node.negated else ''}null"
    if isinstance(node, TextMatch):
        return f"{_print_reference(node.name)} {node.word} {_print_value(node.text)}"
    if isinstance(node, Not):
        inner = _print_condition(node.arg)
        return f"not ({inner})" if isinstance(node.arg, And | Or) else f"not {inner}"
    if isinstance(node, And):
        return " and ".join(
            f"({_print_condition(a)})" if isinstance(a, And | Or) else _print_condition(a)
            for a in node.args
        )
    if isinstance(node, Or):
        return " or ".join(
            f"({_print_condition(a)})" if isinstance(a, Or) else _print_condition(a)
            for a in node.args
        )
    raise TypeError(f"not a condition: {node!r}")


_PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}


def _print_operand(node: Any, printer: Callable[[Any], str], parent: int, right: bool) -> str:
    shown = printer(node)
    if isinstance(node, Arithmetic):
        mine = _PRECEDENCE[node.op]
        if mine < parent or (right and mine == parent):
            return f"({shown})"
    if isinstance(node, NameRef) and node.where is not None:
        return f"({shown})"
    return shown


def _print_arithmetic(node: Arithmetic | Negative, printer: Callable[[Any], str]) -> str:
    if isinstance(node, Negative):
        inner = printer(node.operand)
        needs = isinstance(node.operand, Arithmetic) or (
            isinstance(node.operand, NameRef) and node.operand.where
        )
        return f"-({inner})" if needs else f"-{inner}"
    mine = _PRECEDENCE[node.op]
    left = _print_operand(node.left, printer, mine, right=False)
    right = _print_operand(node.right, printer, mine, right=True)
    return f"{left} {node.op} {right}"


def _print_row(node: Any) -> str:
    if isinstance(node, Reference):
        return _print_reference(node)
    if isinstance(node, Lit):
        return _print_value(node)
    if isinstance(node, CallNode):
        return f"{node.name}({', '.join(_print_row(a) for a in node.args)})"
    if isinstance(node, If):
        return f"if({_print_condition(node.condition)}, {_print_row(node.then)}, {_print_row(node.otherwise)})"
    if isinstance(node, Arithmetic | Negative):
        return _print_arithmetic(node, _print_row)
    raise TypeError(f"not a row value: {node!r}")


def _units(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def _print_formula(node: Any) -> str:
    if isinstance(node, Lit):
        return _print_value(node)
    if isinstance(node, NameRef):
        return (
            node.name if node.where is None else f"{node.name} where {_print_condition(node.where)}"
        )
    if isinstance(node, Statistic):
        per = ""
        if node.per is not None:
            per = f" per {node.per if isinstance(node.per, str) else _print_reference(node.per)}"
        p = f", {_show_number(node.p)}" if node.p is not None else ""
        return f"{node.stat}({_print_formula(node.input)}{per}{p})"
    if isinstance(node, TimeFunction):
        inner = _print_formula(node.input)
        if node.over_all_time:
            inner += " over all time"
        if node.count is not None and node.unit is not None:
            inner += f", {_units(node.count, node.unit)}"
        return f"{node.function}({inner})"
    if isinstance(node, At):
        return f"at({', '.join([_print_formula(node.input), *map(_print_reference, node.by)])})"
    if isinstance(node, Rank):
        return f"{node.function}({_print_formula(node.input)} {node.direction})"
    if isinstance(node, Share):
        across = f" across {_print_reference(node.across)}" if node.across is not None else ""
        return f"share({_print_formula(node.input)}{across})"
    if isinstance(node, Conversion):
        return (
            f"conversion({node.base}, {node.converted} per {' + '.join(node.per)}, "
            f"within {_units(node.count, node.unit)})"
        )
    if isinstance(node, Extremum):
        return f"{node.function}({_print_reference(node.dimension)})"
    if isinstance(node, DistinctCount):
        return f"count_distinct({_print_reference(node.dimension)})"
    if isinstance(node, Arithmetic | Negative):
        return _print_arithmetic(node, _print_formula)
    raise TypeError(f"not a formula: {node!r}")


def _print_measure_line(line: MeasureLine) -> str:
    if line.function == "count":
        text = "count()"
    elif line.function == "count_distinct":
        text = f"count_distinct({_print_reference(line.argument)})"
    elif line.function == "percentile":
        text = f"percentile({_print_row(line.argument)}, {_show_number(line.p)})"  # type: ignore[arg-type]
    else:
        text = f"{line.function}({_print_row(line.argument)})"
    if line.where is not None:
        text += f" where {_print_condition(line.where)}"
    if line.by is not None:
        text += f" by {_print_reference(line.by)}"
    if line.unit is not None:
        text += f" as {line.unit}"
    return text


def print_tree(tree: Tree) -> str:
    """The canonical one line of any tree `parse` returns."""
    if isinstance(tree, MeasureLine):
        return _print_measure_line(tree)
    if isinstance(tree, MetricLine):
        unit = f" as {tree.unit}" if tree.unit is not None else ""
        return _print_formula(tree.formula) + unit
    if isinstance(tree, Comparison | InList | IsNull | TextMatch | And | Or | Not):
        return _print_condition(tree)
    if isinstance(tree, Reference | CallNode | If):
        return _print_row(tree)
    if isinstance(
        tree, NameRef | Statistic | TimeFunction | Share | At | Rank | Conversion | DistinctCount
    ):
        return _print_formula(tree)
    if isinstance(tree, Lit | Arithmetic | Negative):
        return _print_formula(tree) if _is_formula(tree) else _print_row(tree)
    if isinstance(tree, ForEntry):
        where = "" if tree.where is None else f" where {_print_condition(tree.where)}"
        if isinstance(tree, AnyEntry):
            none = "not " if tree.negated else ""
            text = f"{tree.entity} with {none}any({tree.member}{where})"
        else:
            measure = f"({tree.measure}{where})" if where else tree.measure
            text = f"{tree.entity} with {measure} {tree.op} {_show_number(tree.number)}"
        if tree.scope == "window":
            text += " over window"
        elif tree.scope == "all_time":
            text += " over all time"
        elif isinstance(tree.scope, Period):
            text += f" over {tree.scope.text}"
        return text
    if isinstance(tree, OrderEntry):
        return f"{tree.column} {'desc' if tree.descending else 'asc'}"
    if isinstance(tree, Period):
        return tree.text
    if isinstance(tree, KeySpec):
        return f"{tree.kind} {tree.entity}" + (f" as {tree.role}" if tree.role else "")
    if isinstance(tree, LinkKey):
        return f"{tree.source} {tree.arrow} {tree.target}"
    if isinstance(tree, RouteKey):
        return f"{tree.model} -> {tree.entity}"
    if isinstance(tree, RouteValue):
        through = f"through {'.'.join(tree.through)}" if tree.through else ""
        role = f"as {tree.as_role}" if tree.as_role else ""
        return " ".join(part for part in (through, role) if part)
    if isinstance(tree, tuple):
        return " + ".join(str(column) for column in tree)
    raise TypeError(f"not a tree of the grammar: {tree!r}")


def _is_formula(node: Any) -> bool:
    """Whether an arithmetic tree is a formula rather than a row value, judged by its operands only.

    A condition or a count_distinct inside a formula operand holds references too, so the walk stops
    at the first operand that is not arithmetic and does not descend into it.
    """
    if isinstance(node, Arithmetic):
        return _is_formula(node.left) and _is_formula(node.right)
    if isinstance(node, Negative):
        return _is_formula(node.operand)
    return not isinstance(node, Reference | CallNode | If)
