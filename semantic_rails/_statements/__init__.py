"""The statement builder of 0.4.0: every statement one call would run, as trees of the SQL tree.

``build`` reads the loaded package, the routed call, the caller's bound view and the moment taken as
now. It opens no connection, reads no clock and raises nothing: a shape it cannot build is a
``Refusal`` (``not_available``, ``unsupported``).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from typing import TYPE_CHECKING

from semantic_rails.dialects import ClickHouseDialect
from semantic_rails.errors import SemanticLayerError
from semantic_rails.grammar import print_tree
from semantic_rails.refusal import Refusal
from semantic_rails.sql_ast import SqlSelect, Statement, StatementSet

from ._answer import (
    Column,
    InvalidPresentation,
    build_answer,
    build_listing,
    call_keys,
    column_summaries,
    page,
    project,
    rows_total,
    shown_names,
    sorted_answer,
    total,
)
from ._comparison import LiteralUse, comparison_types, literal_uses
from ._computed import computed_first
from ._context import Ctx, Unsupported
from ._counts import data_through, unmatched
from ._equi import equal_joins
from ._for_counts import for_counts
from ._no_rows import blank_over_no_rows
from ._rows_first import rows_first

if TYPE_CHECKING:
    from semantic_rails.package_model import LoadedPackage
    from semantic_rails.routing import RoutedCall
    from semantic_rails.seam import BoundView

    from ._frame import Key


def build(
    package: LoadedPackage, routed: RoutedCall, *, now: dt.datetime, view: BoundView | None
) -> StatementSet | Refusal:
    """Every statement the call would run, in the order they run (``_RUN_ORDER``): the page, the
    unmatched counts, the counts of the ``for`` entries, ``rows_total``, each ``data_through``,
    the total, the column summaries. A call with no metric (a listing) has the page,
    ``rows_total`` and the column summaries only.
    A dry run builds the same set."""
    try:
        ctx, keys, columns = _begun(package, routed, now, view)
        if not ctx.call.metrics and routed.listing is None:  # nothing to count or to list
            raise Unsupported(None, "the call names no metric and lists nothing")
        if routed.listing is not None:
            answer = build_listing(ctx, keys)
            statements = [page(ctx, answer.tree), rows_total(ctx.fresh(), answer.tree)]
            statements += unmatched(ctx.fresh())
            passing = for_counts(ctx.fresh())
            if passing is not None:
                statements.append(passing)
            unfilled = None
        else:
            answer = sorted_answer(ctx, keys, columns)
            # With a grain, the pairs that have rows, to count the empty periods; built on the
            # answer's names, so the two can sit in one statement.
            unfilled = (
                None
                if ctx.grain is None
                else build_answer(ctx, keys, columns, ordered=False, fill_allowed=False)
            )
            statements = [page(ctx, answer.tree), rows_total(ctx.fresh(), answer.tree)]
            statements += _counts(ctx, columns)
        statements.append(
            column_summaries(
                ctx.fresh(),
                answer.tree,
                keys,
                answer.names,
                None if unfilled is None else unfilled.tree,
            )
        )
        statements = computed_first(ctx, statements)
        answer_tree = answer.tree
        if isinstance(ctx.dialect, ClickHouseDialect):
            answer_tree = _on_clickhouse(ctx, answer_tree)
            statements = [replace(s, tree=_on_clickhouse(ctx, s.tree)) for s in statements]
        names = answer.names
        before_show = None
        if ctx.call.show is not None:
            names = shown_names(ctx, keys, names)
            before_show = answer_tree
            answer_tree = project(ctx.fresh(), before_show, names, [])
            statements = [
                replace(s, tree=project(ctx.fresh(), s.tree, names, []))
                if "page" in s.purposes
                else s
                for s in statements
            ]
        if (types := _types(ctx)) is not None:
            statements.insert(0, types)
    except InvalidPresentation as fault:
        return Refusal(
            "invalid_request", None, None, "the call could not be read", errors=(fault.error,)
        )
    except Unsupported as fault:
        return Refusal("not_available", "unsupported", fault.subject, fault.message)
    except SemanticLayerError as fault:  # a dialect that cannot write a shape
        return Refusal("not_available", "unsupported", None, _sentence(str(fault)))
    except Exception:  # noqa: BLE001 - build_statements raises nothing
        # Any other fault, a slot's ValueError among them, is this refusal;
        # its own text is not passed on, so no value or table name can reach a reply. A call of
        # one metric names it, so the fault can be found.
        return Refusal("not_available", "unsupported", _one_metric(routed), _CANNOT)
    return StatementSet(answer_tree, names, tuple(sorted(statements, key=_turn)), before_show)


# The type gate, the values the call computes, the page, then the checks: the unmatched rows first,
# since they say what the rows leave out, so they are the last to go without when the checks' time
# runs out.
_RUN_ORDER = (
    "comparison_types",
    "computed_values",
    "page",
    "unmatched",
    "rows_total",
    "data_through",
    "total",
    "column_summaries",
)


def _turn(statement: Statement) -> int:
    return next(i for i, purpose in enumerate(_RUN_ORDER) if purpose in statement.purposes)


def _begun(
    package: LoadedPackage, routed: RoutedCall, now: dt.datetime, view: BoundView | None
) -> tuple[Ctx, tuple[Key, ...], list[Column]]:
    ctx = Ctx(package, routed, now, view)
    keys = call_keys(ctx)
    columns = [Column(metric.name, metric.formula) for metric in ctx.call.metrics]
    ctx.reserve_columns(
        [key.name for key in keys]
        + [column.name for column in columns]
        + [m.name for m in ctx.call.order_metrics]
        + [print_tree(r) for r in ctx.call.order_attributes]
    )
    return ctx, keys, columns


def before_rows(ctx: Ctx, trees: list[SqlSelect]) -> tuple[list[SqlSelect], list[Statement]]:
    """Statements that are not a call's own, a page of values, as the warehouse runs them, and what
    runs before them: the types they rely on, then the values they compute. ``Unsupported`` is
    raised as by ``computed_first``."""
    read = [Statement(frozenset({"page"}), tree) for tree in trees]
    computed = [s for s in computed_first(ctx, read) if s not in read]
    if isinstance(ctx.dialect, ClickHouseDialect):
        trees = [_on_clickhouse(ctx, tree) for tree in trees]
        computed = [replace(s, tree=_on_clickhouse(ctx, s.tree)) for s in computed]
    types = _types(ctx)
    return trees, computed if types is None else [types, *computed]


def _types(ctx: Ctx) -> Statement | None:
    """The type statement, once ``computed_first`` has said what the types have to be."""
    return _equal_types(ctx, comparison_types(ctx.fresh()))


def _equal_types(ctx: Ctx, types: Statement | None) -> Statement | None:
    """The type statement as ClickHouse joins it, by equality alone."""
    if types is None or not isinstance(ctx.dialect, ClickHouseDialect):
        return types
    scoped = bool(ctx.view and ctx.view.conditions)
    return replace(types, tree=equal_joins(types.tree, ctx.dialect, scoped=scoped))


def _on_clickhouse(ctx: Ctx, tree: SqlSelect) -> SqlSelect:
    """The statement as ClickHouse runs it: the rows a view shows read first, joins that compare
    by equality alone, and an aggregate over no rows that reads blank too."""
    scoped = bool(ctx.view and ctx.view.conditions)
    made = equal_joins(rows_first(ctx, tree), ctx.dialect, scoped=scoped)
    joined: SqlSelect = blank_over_no_rows(made)
    return joined


def literals(
    package: LoadedPackage, routed: RoutedCall, *, now: dt.datetime, view: BoundView | None
) -> tuple[list[LiteralUse], Statement | None]:
    """Every comparison with a literal the call wrote, and the statement that reads the column
    types the package does not say. Built only for a call the warehouse has already refused, so
    unlike ``build`` it may raise."""
    ctx, keys, columns = _begun(package, routed, now, view)
    if routed.listing is not None:
        build_listing(ctx, keys)
    else:
        sorted_answer(ctx, keys, columns)
    uses, types = literal_uses(ctx.fresh())
    return uses, _equal_types(ctx, types)


def _counts(ctx: Ctx, columns: list[Column]) -> list[Statement]:
    """The checks of a grouped call but ``rows_total`` and the column summaries: the total, each
    ``data_through``, the unmatched counts, the counts of the ``for`` entries."""
    statements: list[Statement] = []
    totals = total(ctx.fresh(), columns)
    if totals is not None:
        statements.append(totals)
    statements += data_through(ctx.fresh())
    statements += unmatched(ctx.fresh())
    passing = for_counts(ctx.fresh())  # after the unmatched counts
    if passing is not None:
        statements.append(passing)
    return statements


def _one_metric(routed: object) -> str | None:
    """The name of the call's one metric, read without trusting ``routed`` to be a routed call."""
    call = getattr(routed, "call", None)
    metrics = getattr(call, "metrics", None)
    if not isinstance(metrics, tuple | list) or len(metrics) != 1:
        return None
    name = getattr(metrics[0], "name", None)
    return name if isinstance(name, str) else None


_CANNOT = "This call cannot be built on this warehouse."


def _sentence(text: str) -> str:
    return text.split("\n")[0].strip() or _CANNOT
