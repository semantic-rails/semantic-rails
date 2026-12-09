"""Compare operand types before sending a row or result predicate to the warehouse."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from semantic_rails._comparison_types import column_family, column_pairs, mismatch
from semantic_rails._grammar.classification import row_family
from semantic_rails.grammar import At, MetricLine, NameRef, Reference, Statistic, TimeFunction
from semantic_rails.routing import Reading, RoutedMeasure
from semantic_rails.sql_ast import (
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlCte,
    SqlExpr,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlJoin,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    Statement,
)

from ._context import ComparisonOperand, Ctx, Unsupported, written
from ._lower import row_value


def check_pairs(
    ctx: Ctx, node: Any, operand: Callable[[Reference], ComparisonOperand | None]
) -> None:
    for lhs, rhs in column_pairs(node):
        left, right = operand(lhs), operand(rhs)
        if left is None or right is None or left == right:
            continue

        def known(source: ComparisonOperand) -> str | None:
            if isinstance(source, str):
                return None
            model, name = source
            return column_family(ctx.model(model), name, lambda _: None) if model else name

        first, second = known(left), known(right)
        problem = mismatch(first, second)
        if problem:
            raise Unsupported(written(node), problem)
        if first is None or second is None:
            ctx.comparisons.setdefault((left, right), None)


def result_operand(ctx: Ctx, ref: Reference) -> ComparisonOperand | None:
    """The source of a grouping/result column, or its known result family."""
    name = written(ref)
    if name == ctx.grain:
        return "", "time"
    listed = () if ctx.routed.listing is None else (ctx.routed.listing,)
    for measure in (*ctx.routed.measures, *listed):
        for read in measure.readings:
            if read.place == "by" and name in {read.reference, read.name}:
                return read.supplier, read.columns[0]
    metric = next((m for m in ctx.call.metrics if m.name == name), None)
    if not metric:
        return None
    node = metric.formula
    while True:
        if isinstance(node, MetricLine):
            node = node.formula
        elif (
            isinstance(node, At)
            or (isinstance(node, TimeFunction) and node.function == "previous")
            or (isinstance(node, Statistic) and node.stat in {"min", "max"})
        ):
            node = node.input
        elif isinstance(node, NameRef) and node.name in ctx.package.metrics:
            node = ctx.package.metrics[node.name].tree
        else:
            break
    if isinstance(node, NameRef) and (definition := ctx.package.measures.get(node.name)):
        tree = definition.tree
        if tree.function in {"min", "max"}:  # first/last snapshot outputs sum the selected rows
            if isinstance(tree.argument, Reference):
                return definition.model, tree.argument.steps[0].name
            kind = row_family(
                tree.argument,
                lambda column: column_family(ctx.model(definition.model), column, lambda _: None),
            )
            return ("", kind) if kind else node.name
    return "", "number"


def comparison_types(ctx: Ctx) -> Statement | None:
    """One schema-only statement, even for comparisons across different models.
    Each operand's type exists on an empty table. No row values leave the database."""
    from ._answer import _with_types
    from ._frame import Reader, Shape

    if not ctx.comparisons and not ctx.numeric_inputs:
        return None
    leads = list(ctx.routed.measures)
    if ctx.routed.listing is not None:
        leads.append(ctx.routed.listing)
    anchors = {lead.model: lead for lead in leads}
    lookups = [(lead, r) for lead in leads for r in lead.readings if r.way]
    groups: dict[RoutedMeasure, dict[ComparisonOperand, Reading | None]] = {}
    operands_to_read = dict.fromkeys(operand for pair in ctx.comparisons for operand in pair)
    operands_to_read.update(ctx.numeric_inputs)
    for operand in operands_to_read:
        if isinstance(operand, str):
            lead = anchors[ctx.package.measures[operand].model]
            groups.setdefault(lead, {})[operand] = None
            continue
        model, column = operand
        if not model:
            continue
        origin = anchors.get(model)
        reading = None
        if origin is None:
            # The supplier can be visible only through a keyed lookup from the counted rows.
            for lead, read in lookups:
                if read.supplier != model:
                    continue
                if read.columns == (column,):
                    origin, reading = lead, read
                    break
                if read.reads == "attribute":
                    # A derived attribute may compare physical columns of the same supplier.
                    origin, reading = lead, replace(read, columns=(column,))
            if origin is None:
                raise Unsupported(column, "the comparison has no routed read of this column")
        groups.setdefault(origin, {})[operand] = reading
    ctes = []
    tables = []
    types = {}
    for lead, operands in groups.items():
        reader = Reader(ctx, Shape((), ctx.call_window(), None, ()), lead)
        source = reader.source
        source.apply_view(reader.local)
        values = []
        for i, (operand, path) in enumerate(operands.items()):
            if isinstance(operand, str):
                expr = row_value(ctx, ctx.package.measures[operand].tree.argument, source.column)
            elif path is None:
                expr = source.column(operand[1])
            else:
                expr = source.reading(path, reader.moment(lead, path.reference))
            values.append(SqlField(expr, f"v{i}"))
        name = ctx.name("operand_columns")
        empty = SqlCte(name, source.select(values, where=[SqlLiteral(False)]))
        relation = ctx.name("operand_types")
        typed = _with_types(
            ctx,
            [SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "n")],
            name,
            empty,
            [(i, f"v{i}") for i in range(len(values))],
            probe=True,
        )
        ctes.append(SqlCte(relation, typed))
        tables.append(SqlTableRef(relation, relation))
        for i, operand in enumerate(operands):
            types[operand] = SqlIdentifier([relation, f"c{i}_type"])

    def operand_type(source: ComparisonOperand) -> SqlExpr:
        if isinstance(source, str) or source[0]:
            value = types[source]
            return SqlCast(value, "VARCHAR") if ctx.package.warehouse == "postgres" else value
        family = source[1]
        return SqlLiteral({"number": "numeric", "time": "timestamp"}.get(family, family))

    fields = [
        SqlField(operand_type(source), f"t{i}_{side}")
        for i, pair in enumerate(ctx.comparisons)
        for side, source in enumerate(pair)
    ]
    for i, name in enumerate(ctx.numeric_inputs):
        value: SqlExpr = types[name]
        if ctx.package.warehouse == "postgres":
            # regtype compares by identity. A visible user type may have a built-in numeric name.
            kinds = ("int2", "int4", "int8", "numeric", "float4", "float8")
            numeric = SqlIn(value, [SqlLiteral(f"pg_catalog.{kind}") for kind in kinds])
            value = SqlCase([SqlCaseWhen(numeric, SqlLiteral("numeric"))], SqlLiteral("other"))
        fields.append(SqlField(value, f"numeric{i}"))
    query = SqlSelect(
        select=fields,
        from_table=tables[0],
        ctes=ctes,
        joins=[SqlJoin("CROSS", table) for table in tables[1:]],
    )
    return Statement(frozenset({"comparison_types"}), query)
