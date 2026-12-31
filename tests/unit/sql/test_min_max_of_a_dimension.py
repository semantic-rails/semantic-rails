"""The SQL of `min(<dimension>)` and `max(<dimension>)` composed in a call, on every warehouse: one
aggregate of the value `by` would read, beside the counts, over rows that are joined to one row
each. PostgreSQL, which has no MIN of a boolean, takes the first value in the type's own order."""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails.loader import load_package_texts

from .conftest import WAREHOUSES, variant_texts

CALL = {
    "metrics": [
        "emails_sent",
        {"first_plan": "min(account.plan)"},
        {"last_status": "max(status)"},
    ],
    "by": ["user.country"],
    "dry_run": True,
}


@pytest.fixture
def ask(pigeon_texts):
    def reply(warehouse, call, **options):
        texts = variant_texts(pigeon_texts, "pigeon", warehouse)
        found = query(load_package_texts(texts, root="pigeon").package, call, **options)
        assert found.verdict == "composed", (warehouse, found.message)
        return found

    return reply


def _aggregates(warehouse, plan, status):
    if warehouse == "postgres":  # a text by code point, whatever the database's collation is
        return [
            f"(ARRAY_AGG({plan} ORDER BY (CASE WHEN",
            f'THEN CAST({plan} AS VARCHAR) END) COLLATE "C" ASC, {plan} ASC)',
            f'THEN CAST({status} AS VARCHAR) END) COLLATE "C" DESC, {status} DESC)',
        ]
    return ["MIN(", "MAX("]


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_one_aggregate_of_a_to_one_lookup(ask, warehouse):
    reply = ask(warehouse, CALL)
    for text in _aggregates(warehouse, "accounts_1.plan", "email_sends_1.status"):
        assert text in reply.sql, reply.sql
    assert reply.sql.count("LEFT JOIN") == 2  # the user, and the user's account: one row each
    assert "DISTINCT" not in reply.sql and "COALESCE" not in reply.sql
    first, last = reply.columns[2:]
    assert [c.basis for c in (first, last)] == ["composed", "composed"]
    assert not first.may_be_added_up.across_groups and not last.may_be_added_up.across_groups


# Athena's connection binds no parameter, so a row condition is refused there
@pytest.mark.parametrize("warehouse", [w for w in WAREHOUSES if w != "athena"])
def test_a_row_condition_stands_on_the_counted_rows_and_on_the_lookup(ask, warehouse):
    view = CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "eu"})}
    )
    with_view = ask(warehouse, CALL, caller_view=view)
    assert with_view.caller_view.row_conditions_applied == ["account"]
    # the test on the counted rows, on the users looked up and on their accounts
    assert with_view.sql.count("region") >= 3


def test_asked_alone_it_reads_the_entitys_own_table(ask):
    reply = ask("duckdb", {"metrics": [{"first_plan": "min(account.plan)"}], "dry_run": True})
    assert "FROM pigeon.accounts AS" in reply.sql, reply.sql
    assert "JOIN" not in reply.sql
