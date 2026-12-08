"""The SQL tree and its renderer: a join type that carries SQL is never printed.

Rules held:
- `SqlJoin.join_type` "is one of `CROSS`, `FULL`, `FULL OUTER`, `INNER`, `LEFT`, `LEFT OUTER`,
  `RIGHT`, `RIGHT OUTER`", and the tree is the one the renderer prints. A join whose type is not one
  of the eight and carries SQL (`INNER; DROP TABLE x; --`) is refused where the tree is made or
  where it is rendered: building it, or `render_statement` of a tree that holds it, raises, and no
  text is returned, on DuckDB, PostgreSQL and ClickHouse alike.

Not held here: that the refusal names the token kind; `SqlOrder.direction`; the guards of the
expression classes (a test does not build them).

The join is made from one `build_statements` gave, by replacing its `join_type` (a test may
construct the statement-level classes). Packages: Pigeon, and Pigeon with only its `warehouse:` line
changed (tests/unit/sql/conftest.py). No expected number is set here."""

from __future__ import annotations

import dataclasses

import pytest

from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlJoin, sql_nodes

UNSAFE = ["INNER; DROP TABLE x; --", "LEFT JOIN pigeon.accounts AS x ON TRUE --"]
PLAN = {"metrics": ["sms_sent"], "by": ["account.plan"]}  # One left join


def _swap(node, target, new):
    """`node` with the one node `target` (found by identity) put back as `new`; parts that hold no `target`
    are kept as the same objects."""
    if node is target:
        return new
    if isinstance(node, (list, tuple)):
        items = [_swap(item, target, new) for item in node]
        return node if all(a is b for a, b in zip(items, node, strict=False)) else type(node)(items)
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        changes = {
            f.name: _swap(getattr(node, f.name), target, new)
            for f in dataclasses.fields(node)
            if f.init
        }
        changes = {k: v for k, v in changes.items() if v is not getattr(node, k)}
        return dataclasses.replace(node, **changes) if changes else node
    return node


@pytest.mark.parametrize("warehouse", ["duckdb", "postgres", "clickhouse"])
@pytest.mark.parametrize("join_type", UNSAFE, ids=["drop_table", "a_second_join"])
def test_a_join_type_that_carries_sql_is_refused_and_no_text_is_returned(
    sql_env, warehouse, join_type
):
    answer = sql_env.build(PLAN, warehouse=warehouse).answer
    joins = [n for n in sql_nodes(answer) if isinstance(n, SqlJoin)]
    assert joins, "a lookup is a left join"
    try:
        unsafe = dataclasses.replace(joins[0], join_type=join_type)
    except Exception:
        return  # refused where the tree is made
    forged = _swap(answer, joins[0], unsafe)
    assert forged is not answer
    try:
        rendered = render_statement(forged, warehouse)
    except Exception:
        return  # refused where the tree is rendered
    pytest.fail(f"{join_type!r} was rendered: {rendered.sql[:300]!r}")
