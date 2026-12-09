"""Governed aggregation classes for measures."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from semantic_rails.shapes import MeasureClass

from .literals import _fail
from .printer import _print_row, print_tree
from .trees import Arithmetic, CallNode, Governance, If, Lit, MeasureLine, Negative, Reference
from .words import _POINT_STATS, _SUMMING

# ---------------------------------------------------------------- classify_measure
# The cells of the class table: A allowed, F forbidden, U unsupported, P allowed only per the
# entity of the model's primary key (the non-additive row)
_FORMS = ("row_stat", "row_sum", "stat_entity", "sum_entity", "stat_grain", "sum_grain",
          "previous", "summing", "share", "conversion")  # fmt: skip
_TABLE: dict[str, dict[str, str]] = {
    "event_count": dict(zip(_FORMS, "FAAAAAAAAA", strict=True)),
    "additive_flow": dict(zip(_FORMS, "AAAAAAAAAU", strict=True)),
    "snapshot": dict(zip(_FORMS, "FFAAAFAFFU", strict=True)),
    "intensive": dict(zip(_FORMS, "AFAFAFAFFU", strict=True)),
    "distinct": dict(zip(_FORMS, "FFAFAFAFFU", strict=True)),
    "non_additive": dict(zip(_FORMS, "AFPFFFAFFU", strict=True)),
}
# The time functions and the share a refusal may offer, each with its cell of the table (6.2);
# rolling is left out, since its form needs a count and a unit the measure does not say.
_TIMED_FORMS = (
    ("previous", "previous"),
    ("ytd", "summing"),
    ("qtd", "summing"),
    ("mtd", "summing"),
    ("running", "summing"),
    ("share", "share"),
)
_WHY = {
    "event_count": "each row counts 1, so a statistic over its rows is always 1",
    "additive_flow": "it is a sum of a value per row",
    "snapshot": "it restates the same quantity on every day, so adding it across days counts it once per day",
    "intensive": "it is a statistic of a value, which adding up does not keep",
    "distinct": "a member is counted once per group, so adding groups or periods counts it again",
    "non_additive": "its stored rows may not be added up past one stored row",
}
_ACROSS = {
    "event_count": (True, True),
    "additive_flow": (True, True),
    "snapshot": (True, False),
    "intensive": (False, False),
    "distinct": (False, False),
    "non_additive": (False, False),
}


def _class_allows(measure_class: str, has_primary_key: bool) -> frozenset[str]:
    cells = _TABLE[measure_class]
    allows: set[str] = set()
    if "A" in (cells["row_sum"], cells["sum_entity"], cells["sum_grain"]):
        allows.add("sum")
    if {"A", "P"} & {cells["row_stat"], cells["stat_entity"], cells["stat_grain"]}:
        allows.update(_POINT_STATS)
    if cells["previous"] == "A":
        allows.add("previous")
    if cells["summing"] == "A":
        allows.update(_SUMMING)
    if cells["share"] == "A":
        allows.add("share")
    if cells["conversion"] == "A" and has_primary_key:
        allows.add("conversion")
    return frozenset(allows)


_NUMERIC_CALLS = {
    "abs", "ceil", "ceiling", "floor", "exp", "ln", "sqrt", "log", "round", "power", "length",
    "date_diff",
}  # fmt: skip


def row_family(node: Any, resolve: Callable[[str], str | None]) -> str | None:
    """The result family of a row expression, given what is known about its columns."""
    if isinstance(node, Reference) and len(node.steps) == 1:
        return resolve(node.steps[0].name)
    if isinstance(node, Lit):
        return {"period": "time", "null": None}.get(node.kind, node.kind)
    if isinstance(node, Negative):
        return "number" if row_family(node.operand, resolve) == "number" else None
    if isinstance(node, Arithmetic):
        kinds = {row_family(value, resolve) for value in (node.left, node.right)}
        return "number" if kinds == {"number"} else None
    if isinstance(node, If):
        kinds = {row_family(value, resolve) for value in (node.then, node.otherwise)}
        return kinds.pop() if len(kinds) == 1 else None
    if isinstance(node, CallNode):
        if node.name == "cast":
            return (
                "text"
                if isinstance(node.args[1], Lit) and node.args[1].value == "varchar"
                else "number"
            )
        if node.name == "date_add":
            kind = row_family(node.args[2], resolve)
            return kind if kind in {"time", "time-of-day"} else None
        if node.name in {"date_trunc", "now"}:
            return "time"
        if node.name in {"concat", "lower", "upper", "trim", "replace", "substr", "substring"}:
            return "text"
        if node.name in _NUMERIC_CALLS:
            return "number"
        if node.name == "nullif":
            return row_family(node.args[0], resolve)
        if node.name == "coalesce":
            kinds = {row_family(arg, resolve) for arg in node.args}
            return kinds.pop() if len(kinds) == 1 else None
    return None


def classify_measure(
    line: MeasureLine,
    *,
    on_snapshot: bool,
    has_primary_key: bool,
    allow: Sequence[str] | None = None,
    derived: Mapping[str, Any] | None = None,
    clocks: Sequence[str] = (),
) -> Governance:
    """The measure's class and the operations it allows after allow:."""
    text = print_tree(line)
    function = line.function
    argument = _print_row(line.argument) if function not in ("count", "count_distinct") else ""
    if on_snapshot and function == "sum":
        _fail(
            "snapshot_sum",
            f"{text} adds a snapshot's rows, but a snapshot table holds one row per member per day: a "
            "sum would add each value once per day.",
            f"last({argument}); for an average, a metric avg(<measure> per <entity>) or avg(<measure> per day)",
            text,
            0,
        )
    if on_snapshot and function in _POINT_STATS:
        _fail(
            "snapshot_bare_statistic",
            f"{text} takes a statistic of every row of a snapshot table, which does not say what it runs over.",
            f"last({argument}) or first({argument}); for an average, a metric avg(<measure> per <entity>) "
            "or avg(<measure> per day)",
            text,
            0,
        )
    if on_snapshot and function == "count":
        _fail(
            "snapshot_count",
            "count() on a snapshot table would count member-days.",
            "count_distinct(<the snapshot's entity>)",
            text,
            0,
        )
    if not on_snapshot and function in ("last", "first"):
        _fail(
            "last_needs_snapshot",
            f"{function}() reads a snapshot's closing or opening day, and this table has no snapshot:.",
            "declare snapshot: {of: <entity>, every: <clock>} on the table, or use another function",
            text,
            0,
        )
    if function == "count":
        measure_class: MeasureClass = "event_count"
    elif function == "count_distinct":
        measure_class = "distinct"
    elif function == "sum":
        measure_class = (
            "non_additive" if allow is not None and "sum" not in allow else "additive_flow"
        )
    elif function in ("last", "first"):
        measure_class = "snapshot"
    else:
        measure_class = "intensive"
    full = _class_allows(measure_class, has_primary_key)

    def derived_family(name: str) -> str | None:
        # A derived value can only read real columns, whose physical types are unknown at load.
        if name in clocks:
            return "time"
        return (
            row_family(derived[name], lambda col: "time" if col in clocks else None)
            if derived and name in derived
            else None
        )

    kind = row_family(line.argument, derived_family) if function in ("min", "max") else "number"
    numeric = None if kind is None else kind == "number"
    if numeric is False:
        full = full & {"min", "max", "previous"}
        for operation in allow or ():
            if operation in {"avg", "median", "percentile"}:
                _fail(
                    "allow_cannot_widen",
                    f"{operation} requires a numeric input; {argument} has no declared numeric type.",
                    f"remove {operation}, or cast the numeric input in the measure line",
                    text,
                    0,
                )
    allows = full
    if allow is not None:
        for entry in allow:
            if entry not in full:
                if measure_class == "non_additive" and entry in (*_SUMMING, "share"):
                    fix = f"add sum to allow:, or remove {entry}"
                elif entry == "conversion" and measure_class == "event_count":
                    fix = f"remove {entry}, or declare a primary key line on the table"
                else:
                    fix = f"remove {entry}; allow: may list only {', '.join(sorted(full)) or 'nothing'} here"
                _fail(
                    "allow_cannot_widen",
                    f"allow: lists {entry}, which a measure of the class {measure_class} never allows: "
                    f"{_WHY[measure_class]}.",
                    f"{fix} (the class {measure_class} never allows {entry}: {_WHY[measure_class]})",
                    text,
                    0,
                )
        allows = full & frozenset(allow)
    across_groups, across_periods = _ACROSS[measure_class]
    return Governance(measure_class, allows, across_groups, across_periods, numeric)
