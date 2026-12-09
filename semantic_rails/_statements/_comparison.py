"""Compare operand types before sending a row or result predicate to the warehouse."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from semantic_rails._comparison_types import column_family, column_pairs, mismatch
from semantic_rails._grammar.classification import row_family
from semantic_rails.dialects import ClickHouseDialect, DuckDbDialect, PostgresDialect
from semantic_rails.grammar import At, MetricLine, NameRef, Reference, Statistic, TimeFunction
from semantic_rails.sql_ast import (
    SqlCall,
    SqlCte,
    SqlField,
    SqlIdentifier,
    SqlJoin,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    Statement,
)

from ._context import Ctx, Unsupported, written


def check_pairs(
    ctx: Ctx, node: Any, operand: Callable[[Reference], tuple[str, str] | None]
) -> None:
    for lhs, rhs in column_pairs(node):
        left, right = operand(lhs), operand(rhs)
        if left is None or right is None or left == right:
            continue

        def known(source: tuple[str, str]) -> str | None:
            model, name = source
            return column_family(ctx.model(model), name, lambda _: None) if model else name

        first, second = known(left), known(right)
        problem = mismatch(first, second)
        if problem:
            raise Unsupported(written(node), problem)
        if first is None or second is None:
            ctx.comparisons.setdefault((left, right), None)


def result_operand(ctx: Ctx, ref: Reference) -> tuple[str, str] | None:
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
        if tree.function in {"min", "max", "last", "first"}:
            if isinstance(tree.argument, Reference):
                return definition.model, tree.argument.steps[0].name
            kind = row_family(
                tree.argument,
                lambda column: column_family(ctx.model(definition.model), column, lambda _: None),
            )
            return ("", kind) if kind else None
    return "", "number"


def comparison_types(ctx: Ctx) -> Statement | None:
    """One schema-only statement, even for comparisons across different models.
    Each operand's type exists on an empty table. No row values leave the database."""
    from ._answer import _with_types
    from ._source import Source

    if not ctx.comparisons or not isinstance(
        ctx.dialect, DuckDbDialect | PostgresDialect | ClickHouseDialect
    ):
        return None
    by_model: dict[str, dict[str, int]] = {}
    for pair in ctx.comparisons:
        for model, column in pair:
            if model:
                indices = by_model.setdefault(model, {})
                indices.setdefault(column, len(indices))
    ctes = []
    tables = []
    types = {}
    for model, indices in by_model.items():
        source = Source(ctx, model)
        source.apply_view(ctx.now_literal())
        values = [SqlField(source.column(c), f"v{i}") for c, i in indices.items()]
        name = ctx.name("operand_columns")
        empty = SqlCte(name, source.select(values, where=[SqlLiteral(False)]))
        relation = ctx.name("operand_types")
        typed = _with_types(
            ctx,
            [SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "n")],
            name,
            empty,
            [(i, f"v{i}") for i in indices.values()],
        )
        ctes.append(SqlCte(relation, typed))
        tables.append(SqlTableRef(relation, relation))
        for column, i in indices.items():
            types[model, column] = SqlIdentifier([relation, f"c{i}_type"])
    fields = [
        SqlField(
            types.get(
                source,
                SqlLiteral({"number": "numeric", "time": "timestamp"}.get(source[1], source[1])),
            ),
            f"t{i}_{side}",
        )
        for i, pair in enumerate(ctx.comparisons)
        for side, source in enumerate(pair)
    ]
    query = SqlSelect(
        select=fields,
        from_table=tables[0],
        ctes=ctes,
        joins=[SqlJoin("CROSS", table) for table in tables[1:]],
    )
    return Statement(frozenset({"comparison_types"}), query)
