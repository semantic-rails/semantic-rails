"""Compare operand types before sending a row or result predicate to the warehouse."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from semantic_rails._comparison_types import column_family, column_pairs, mismatch
from semantic_rails._grammar.classification import row_family
from semantic_rails.grammar import (
    At,
    Comparison,
    Extremum,
    InList,
    MetricLine,
    NameRef,
    Reference,
    Statistic,
    TimeFunction,
    _walk,
)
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
from ._formula import extremum_operand


def check_pairs(
    ctx: Ctx, node: Any, operand: Callable[[Reference], ComparisonOperand | None]
) -> None:
    ctx.conditions.append((node, operand))
    for lhs, rhs in column_pairs(node):
        left, right = operand(lhs), operand(rhs)
        if left is None or right is None or left == right:
            continue
        first, second = _known(ctx, left), _known(ctx, right)
        problem = mismatch(first, second)
        if problem:
            raise Unsupported(None, problem)
        if first is None or second is None:
            ctx.comparisons.setdefault((left, right), None)


def _operand_parts(operand: tuple[str, str] | tuple[str, str, bool]) -> tuple[str, str, bool]:
    if len(operand) == 3:
        return operand
    return operand[0], operand[1], False


def _known(ctx: Ctx, source: ComparisonOperand) -> str | None:
    """An operand's family where the package itself says it."""
    if isinstance(source, str):
        return None
    model, name, _ = _operand_parts(source)
    return column_family(ctx.model(model), name, lambda _: None) if model else name


@dataclass(frozen=True)
class LiteralUse:
    """A comparison with a literal the call wrote: its place in the call, and the family of its
    column, or the output column of the type statement that names the column's type."""

    at: str
    node: Comparison | InList
    clock: bool  # a clock, which a condition compares with a whole period
    family: str | None
    typed_by: str | None


def literal_uses(ctx: Ctx) -> tuple[list[LiteralUse], Statement | None]:
    """Every comparison of the call's own conditions with a literal, once the call is lowered on
    this ``ctx``, and the one schema-only statement for the types the package does not say. A
    condition the package wrote is left out: the call cannot change it."""
    call = ctx.call
    places = [(f"where[{i}]", tree) for i, tree in enumerate(call.where)]
    places += [(f"having[{i}]", tree) for i, tree in enumerate(call.having)]
    places += [(f"for[{i}]", entry.where) for i, entry in enumerate(call.for_)]
    places += [(f"metrics[{i}]", m.formula) for i, m in enumerate(call.metrics) if m.composed]
    wrote: dict[Any, str] = {}
    for at, tree in places:
        for node in _walk(tree):
            if isinstance(node, InList) or (
                isinstance(node, Comparison) and not isinstance(node.value, Reference)
            ):
                wrote.setdefault(node, at)
    found: dict[tuple[Any, ComparisonOperand], None] = {}
    for tree, operand in ctx.conditions:
        for node in _walk(tree):
            if isinstance(node, Comparison | InList) and node in wrote:
                source = operand(node.name)
                if source is not None:
                    found.setdefault((node, source))
    unknown = list(dict.fromkeys(s for _, s in found if _known(ctx, s) is None))
    statement = None
    if unknown:
        ctes, tables, types = _operand_types(ctx, unknown)
        fields = [SqlField(_named_type(ctx, types[s]), f"t{i}") for i, s in enumerate(unknown)]
        statement = _types_statement(fields, ctes, tables)
    uses = []
    for node, source in found:
        model, name = ("", source) if isinstance(source, str) else _operand_parts(source)[:2]
        clock = bool(model) and any(clock.name == name for clock in ctx.model(model).clocks)
        column = f"t{unknown.index(source)}" if source in unknown else None
        uses.append(LiteralUse(wrote[node], node, clock, _known(ctx, source), column))
    return uses, statement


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
    if isinstance(node, Extremum):
        return extremum_operand(ctx, node)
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
    if not ctx.comparisons and not ctx.numeric_inputs and not ctx.relied_on:
        return None
    operands_to_read = dict.fromkeys(operand for pair in ctx.comparisons for operand in pair)
    operands_to_read.update(ctx.numeric_inputs)
    ctes, tables, types = _operand_types(ctx, operands_to_read)
    relied = sorted((need for need in ctx.relied_on if need[0] != "takes"), key=repr)
    beside: dict[tuple[str, str], list[Any]] = {}  # what is written beside each column
    for need in sorted((need for need in ctx.relied_on if need[0] == "takes"), key=repr):
        beside.setdefault(need[1], []).append(need[2])
    held_ctes, held_tables, held = _stored_types(ctx)
    ctes += held_ctes
    tables += held_tables

    def operand_type(source: ComparisonOperand) -> SqlExpr:
        if isinstance(source, str) or source[0]:
            return _named_type(ctx, types[source])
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
    for i, (what, *columns) in enumerate(relied):
        word = {"one type": "same"}.get(what, what)
        fields += [
            SqlField(_named_type(ctx, held[column]), f"{word}{i}_{j}")
            for j, column in enumerate(columns)
        ]
    fields += [
        SqlField(_named_type(ctx, held[column]), f"takes{i}") for i, column in enumerate(beside)
    ]
    written = tuple((f"takes{i}", tuple(values)) for i, values in enumerate(beside.values()))
    return replace(_types_statement(fields, ctes, tables), written=written)


def _stored_types(
    ctx: Ctx,
) -> tuple[list[SqlCte], list[SqlTableRef], dict[tuple[str, str], SqlExpr]]:
    """The type of each column `_computed` relies on, read over no rows."""
    from ._computed import named

    ctes: list[SqlCte] = []
    tables: list[SqlTableRef] = []
    types: dict[tuple[str, str], SqlExpr] = {}
    for read, columns in ctx.typed_by:
        made = named(ctx, read)
        ctes += made.ctes
        empty = replace(made, where=[*made.where, SqlLiteral(False)], ctes=[])
        relation = _typed(ctx, empty, len(columns), ctes, tables)
        for i, column in enumerate(columns):
            types[column] = SqlIdentifier([relation, f"c{i}_type"])
    return ctes, tables, types


def _typed(
    ctx: Ctx, empty: SqlSelect, count: int, ctes: list[SqlCte], tables: list[SqlTableRef]
) -> str:
    """The relation whose ``c<i>_type`` names the type of each ``v<i>`` of ``empty``."""
    from ._answer import _with_types

    name = ctx.name("operand_columns")
    relation = ctx.name("operand_types")
    typed = _with_types(
        ctx,
        [SqlField(SqlCall("COUNT", [SqlLiteral(1)]), "n")],
        name,
        SqlCte(name, empty),
        [(i, f"v{i}") for i in range(count)],
        probe=True,
    )
    ctes.append(SqlCte(relation, typed))
    tables.append(SqlTableRef(relation, relation))
    return relation


def _named_type(ctx: Ctx, value: SqlExpr) -> SqlExpr:
    return SqlCast(value, "VARCHAR") if ctx.package.warehouse == "postgres" else value


def _types_statement(
    fields: list[SqlField], ctes: list[SqlCte], tables: list[SqlTableRef]
) -> Statement:
    query = SqlSelect(
        select=fields,
        from_table=tables[0],
        ctes=ctes,
        joins=[SqlJoin("CROSS", table) for table in tables[1:]],
    )
    return Statement(frozenset({"comparison_types"}), query)


def _operand_types(
    ctx: Ctx, operands_to_read: Iterable[ComparisonOperand]
) -> tuple[list[SqlCte], list[SqlTableRef], dict[ComparisonOperand, SqlExpr]]:
    """The type of each operand, read from the operand over no rows."""
    from ._frame import Reader, Shape

    leads = list(ctx.routed.measures)
    if ctx.routed.listing is not None:
        leads.append(ctx.routed.listing)
    anchors = {lead.model: lead for lead in leads}
    lookups = [(lead, r) for lead in leads for r in lead.readings if r.way]
    groups: dict[RoutedMeasure, dict[ComparisonOperand, Reading | None]] = {}
    for operand in operands_to_read:
        if isinstance(operand, str):
            lead = anchors[ctx.package.measures[operand].model]
            groups.setdefault(lead, {})[operand] = None
            continue
        model, column, _ = _operand_parts(operand)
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
    ctes: list[SqlCte] = []
    tables: list[SqlTableRef] = []
    types: dict[ComparisonOperand, SqlExpr] = {}
    for lead, operands in groups.items():
        reader = Reader(ctx, Shape((), ctx.call_window(), None, ()), lead)
        source = reader.source
        source.apply_view(reader.local)
        values = []
        for i, (operand, path) in enumerate(operands.items()):
            if isinstance(operand, str):
                expr = source.value(ctx.package.measures[operand].tree.argument)
            else:
                _, col_name, col_quoted = _operand_parts(operand)
                if path is None:
                    expr = source.column(col_name, quoted=col_quoted)
                else:
                    expr = source.reading(
                        path, reader.moment(lead, path.reference), quoted=col_quoted
                    )
            values.append(SqlField(expr, f"v{i}"))
        empty = source.select(values, where=[SqlLiteral(False)])
        relation = _typed(ctx, empty, len(values), ctes, tables)
        for i, operand in enumerate(operands):
            types[operand] = SqlIdentifier([relation, f"c{i}_type"])
    return ctes, tables, types
