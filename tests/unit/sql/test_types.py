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


@pytest.mark.parametrize(
    ("warehouse", "code", "message", "by_type"),
    [
        ("duckdb", None, "Binder Error: Cannot compare values of type VARCHAR and type INT", True),
        ("duckdb", None, "Conversion Error: Could not convert string 'x' to INT32", True),
        ("duckdb", None, "Binder Error: Referenced column x not found", False),
        ("postgres", "42883", "operator does not exist: text < integer", True),
        ("postgres", "42703", "column x does not exist", False),
        ("clickhouse", "386", "There is no supertype for types String, UInt16", True),
        ("clickhouse", "47", "Unknown identifier x", False),
        # its words are read for DuckDB alone, whose driver gives no code
        ("postgres", None, "Binder Error: Cannot compare values of type VARCHAR", False),
        ("snowflake", "100038", "Numeric value 'x' is not recognized", False),
    ],
)
def test_only_an_error_over_a_type_is_explained(warehouse, code, message, by_type):
    from semantic_rails._comparison_types import refused_by_type
    from semantic_rails.result import WarehouseError

    error = WarehouseError(kind="warehouse_error", message=message, code=code)
    assert refused_by_type(warehouse, error) is by_type
    late = WarehouseError(kind="timeout", message=message, code=code)
    assert not refused_by_type(warehouse, late)


@pytest.mark.parametrize(
    ("kind", "condition", "example"),
    [
        ("text", "c < 56", "c < '56'"),
        ("text", "c in ('a', 5, 5.5)", "c in ('a', '5', '5.5')"),
        ("text", "c = true", "c = 'true'"),
        ("number", "c > 'many'", "c > 10"),
        ("number", "c = true", "c = 10"),
        ("boolean", "c = 1", "c = true"),
        ("time", "c >= 2026", "c >= 2026-01-01"),
        ("time", "c not in (5, 7)", "c not in (2026-01-31)"),
        ("time-of-day", "c < 9", "c < '10:30:00'"),
        ("uuid", "c = 'a'", "c = '00000000-0000-0000-0000-000000000000'"),
        # a literal that reads as the column's type is never blamed
        ("text", "c < '56'", None),
        ("text", "c = 2026-01", None),
        ("number", "c > '5'", None),
        ("boolean", "c = 'yes'", None),
        ("time", "c >= '2026-01-31'", None),
        ("time", "c >= '2026-01-31 10:00:00'", None),
        ("uuid", "c = '3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c'", None),
        # nor is any beside a column whose type is not known
        (None, "c < 56", None),
    ],
)
def test_a_literal_no_value_of_its_column_is_named_with_one_to_write(kind, condition, example):
    from semantic_rails._comparison_types import literal_fault
    from semantic_rails.grammar import parse, print_tree

    fault = literal_fault("where[0]", parse(condition, "condition"), kind)
    if example is None:
        assert fault is None
        return
    assert fault.at == "where[0]" and fault.problem.startswith("c is a")
    assert fault.fix.endswith(example)
    # the example is itself a condition the grammar reads, and no fault
    again = parse(example, "condition")
    assert print_tree(again) == example and literal_fault("where[0]", again, kind) is None
