"""The SQL of `include_empty: true`, on every warehouse: the member table's groups are a second
branch beside the counted ones, so a member with no rows adds a row and never a value, and no
counted row is dropped or read twice."""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails.loader import load_package_texts

from .conftest import WAREHOUSES, variant_texts

CALL = {
    "metrics": ["emails_sent", {"each": "avg(emails_sent per user)"}],
    "by": ["account.plan"],
    "where": ["status = 'delivered'", "account.region = 'eu'"],
    "having": ["emails_sent < 5"],
    "order": ["emails_sent asc"],
    "limit": 3,
    "offset": 1,
    "include_empty": True,
    "dry_run": True,
}


@pytest.fixture
def ask(pigeon_texts):
    def reply(warehouse, call, **options):
        texts = variant_texts(pigeon_texts, "pigeon", warehouse)
        return query(load_package_texts(texts, root="pigeon").package, call, **options)

    return reply


def _member_branch(sql):
    """The one SELECT that groups the accounts and reads no email."""
    (found,) = [
        part.split("\n)")[0]
        for part in sql.split(" AS (\nSELECT\n")
        if "FROM pigeon.accounts AS" in part.split("\n)")[0]
        and "email_sends" not in part.split("\n)")[0]
    ]
    return found


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_the_members_stand_beside_the_counted_groups(ask, warehouse):
    reply = ask(warehouse, CALL)
    assert reply.verdict == "composed", reply.message
    sql = reply.sql
    members = _member_branch(sql)
    assert "region" in members and "status" not in members, members
    assert "JOIN" not in members and "COUNT" not in members
    assert sql.count("status") == 2  # each of the two counted reads keeps the rows' own condition
    assert "UNION ALL" in sql and "COALESCE(" in sql.upper()
    assert sql.index("UNION ALL") < sql.index("HAVING") < sql.index("ORDER BY")


# Athena's connection binds no parameter, so a row condition is refused there
@pytest.mark.parametrize("warehouse", [w for w in WAREHOUSES if w != "athena"])
def test_a_row_condition_stands_on_both_sides(ask, warehouse):
    view = CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "eu"})}
    )
    call = {**CALL, "metrics": ["emails_sent"], "where": ["status = 'delivered'"]}
    reply = ask(warehouse, call, caller_view=view)
    assert reply.verdict == "defined", reply.message
    assert reply.caller_view.row_conditions_applied == ["account"]
    assert "region" in _member_branch(reply.sql)
    assert reply.sql.count("region") >= 2


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_by_period_the_members_join_the_groups_to_fill(ask, warehouse):
    time = {"from": "2026-01", "to": "2026-03", "grain": "month", "fill": "zero"}
    call = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": time, "dry_run": True}
    reply = ask(warehouse, {**call, "include_empty": True})
    assert reply.verdict == "defined", reply.message
    assert "every_group AS (" in reply.sql and "FROM pigeon.accounts AS" in reply.sql
    assert "every_group" not in ask(warehouse, call).sql


def test_the_answer_without_it_is_unchanged(ask):
    plain = {key: value for key, value in CALL.items() if key != "include_empty"}
    assert ask("duckdb", plain).sql == ask("duckdb", {**plain, "include_empty": False}).sql
    assert "FROM pigeon.accounts AS" not in ask("duckdb", plain).sql
