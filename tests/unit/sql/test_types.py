"""The types that cross boundary 4, and walking a tree with `sql_nodes`.

Rules held:
- An internal type is a frozen dataclass; nothing changes after it is built.
- A test may construct the statement-level classes, compare trees with `==`, and walk any tree with
  `sql_nodes`."""

from __future__ import annotations

import dataclasses
import typing

import pytest

from semantic_rails.lineage import CallLineage
from semantic_rails.sql_ast import (
    Purpose,
    RenderedStatement,
    SqlCte,
    SqlField,
    SqlIdentifier,
    SqlSelect,
    SqlTableRef,
    Statement,
    StatementSet,
    sql_nodes,
)


def select(**fields):
    values = dict(
        select=[],
        from_table=None,
        joins=[],
        where=[],
        group_by=[],
        having=[],
        qualify=[],
        order_by=[],
        limit=None,
        offset=None,
        ctes=[],
        distinct=False,
        observation_scan=False,
    )
    values.update(fields)
    return SqlSelect(**values)


def test_statement_purposes():
    assert set(typing.get_args(Purpose)) == {
        "answer",
        "page",
        "rows_total",
        "column_summaries",
        "comparison_types",
        "total",
        "data_through",
        "unmatched",
    }


def test_a_statement_is_about_nothing_unless_told():
    statement = Statement(purposes=frozenset({"answer"}), tree=None)
    assert statement.about == ()


@pytest.mark.parametrize(
    "value, field, new",
    [
        (Statement(purposes=frozenset({"page"}), tree=None), "purposes", frozenset({"total"})),
        (StatementSet(answer=None, column_names=("a",), statements=()), "column_names", ("b",)),
        (RenderedStatement(sql="SELECT 1", parameters=()), "sql", "SELECT 2"),
        (CallLineage(tables_read={}, physical_lineage={}), "tables_read", {"x": []}),
    ],
    ids=["Statement", "StatementSet", "RenderedStatement", "CallLineage"],
)
def test_a_boundary_value_cannot_be_changed_after_it_is_built(value, field, new):
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(value, field, new)


def test_two_hand_built_trees_with_the_same_fields_are_equal():
    def tree():
        return select(
            select=[SqlField(expression=SqlIdentifier(parts=["e", "sent_at"]), alias="sent_at")],
            from_table=SqlTableRef(name="pigeon.email_sends", alias="e"),
        )

    assert tree() == tree()


def test_sql_nodes_yields_the_node_itself_first_then_its_children():
    ident = SqlIdentifier(parts=["e", "sent_at"])
    field = SqlField(expression=ident, alias="sent_at")
    table = SqlTableRef(name="pigeon.email_sends", alias="e")
    tree = select(select=[field], from_table=table)
    nodes = list(sql_nodes(tree))
    assert nodes[0] is tree
    position = {id(n): i for i, n in enumerate(nodes)}
    for node in (field, table, ident):
        assert id(node) in position
    assert position[id(field)] < position[id(ident)]


def test_sql_nodes_reaches_a_query_inside_a_cte():
    inner = select(
        select=[SqlField(expression=SqlIdentifier(parts=["e", "sent_at"]), alias="sent_at")],
        from_table=SqlTableRef(name="pigeon.email_sends", alias="e"),
    )
    outer = select(
        select=[SqlField(expression=SqlIdentifier(parts=["r", "sent_at"]), alias="sent_at")],
        from_table=SqlTableRef(name="recent", alias="r"),
        ctes=[SqlCte(name="recent", query=inner)],
    )
    nodes = list(sql_nodes(outer))
    assert any(n is inner for n in nodes)
    assert [n for n in nodes if isinstance(n, SqlSelect)][0] is outer


@pytest.mark.parametrize("clock", ["TIME", "time with time zone", "TIME(6)", "TIMETZ"])
def test_a_time_of_day_requires_a_calendar_date_to_compare_with_a_timestamp(clock):
    from semantic_rails._comparison_types import family, mismatch

    assert mismatch(family(clock), family("TIMESTAMP")) is not None
    assert mismatch(family("DATE"), family("TIMESTAMP")) is None


def test_replay_clock_has_a_temporal_result_type():
    from semantic_rails._grammar.classification import row_family
    from semantic_rails.grammar import CallNode

    assert row_family(CallNode("now", ()), lambda _: None) == "time"
