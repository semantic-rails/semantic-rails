"""The SQL of an `any()` entry of `for`, on every warehouse: one grouped read of the table that
joins the two entities, one row per entity, joined to the counted rows on its key. No warehouse is
asked for a subquery that reads the row around it, which ClickHouse does not take everywhere."""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails.loader import load_package_texts

from .conftest import WAREHOUSES, variant_texts

CALL = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-02", "now": "2026-04-10T00:00:00Z"},
    "dry_run": True,
}
BRIDGE = """\
table: pigeon.account_tags
keys: {account_id: foreign account, tag_id: foreign tag}
valid: [valid_from, valid_to]
"""
TAGS = """\
table: pigeon.tags
keys: {tag_id: primary tag}
dimensions: [label]
"""


@pytest.fixture
def ask(pigeon_texts):
    def reply(warehouse, *entries, **options):
        texts = variant_texts(pigeon_texts, "pigeon", warehouse)
        graph = texts["graph.yml"].replace("campaign]", "campaign, tag]")
        texts["graph.yml"] = graph.replace("links:\n", "links:\n  account <-> tag: account_tags\n")
        texts |= {"models/account_tags.yml": BRIDGE, "models/tags.yml": TAGS}
        package = load_package_texts(texts, root="pigeon").package
        found = query(package, {**CALL, "for": list(entries)}, **options)
        assert found.verdict == "defined", (warehouse, found.message)
        return found

    return reply


def _cohort(sql):
    """The text of the CTE of the entities, and what follows it."""
    _, _, rest = sql.partition("for_entities AS (")
    inside, _, after = rest.partition("\n)\n")
    return inside, after


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_the_entities_that_pass_are_one_grouped_read_joined_once(ask, warehouse):
    sql = ask(warehouse, "account with any(user where country = 'US' and role = 'admin')").sql
    cohort, answer = _cohort(sql)
    assert cohort.count("SELECT") == 1 and "GROUP BY" in cohort
    assert "'US'" in cohort and "'admin'" in cohort and "email_sends" not in cohort
    assert cohort.rstrip().endswith("> 0")
    assert answer.count("SELECT") == 1 and "EXISTS" not in sql and "DISTINCT" not in sql
    assert answer.count("INNER JOIN for_entities") == 1 and "'US'" not in answer


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_the_entities_with_no_such_member_are_the_rest(ask, warehouse):
    cohort, answer = _cohort(ask(warehouse, "account with not any(user).country = 'US'").sql)
    assert cohort.count("SELECT") == 1
    assert answer.count("LEFT JOIN for_entities") == 1 and "INNER JOIN" not in answer
    assert "k0 IS NULL" in answer and "account_id IS NOT NULL" in answer


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_bridge_with_versions_is_read_at_now_and_no_window(ask, warehouse):
    reply = ask(warehouse, "account with any(tag).label in ('vip', 'new')")
    cohort, answer = _cohort(reply.sql)
    assert "valid_from" in cohort and "valid_to" in cohort and "2026-04-10" in cohort
    assert "2026-01-01" not in cohort and "2026-01-01" in answer
    assert "account_tags" not in answer
    assert reply.for_[0].scope == "all_time"


# Athena's connection binds no parameter, so a row condition is refused there
@pytest.mark.parametrize("warehouse", [w for w in WAREHOUSES if w != "athena"])
def test_the_callers_condition_stands_on_the_members_and_on_the_counted_rows(ask, warehouse):
    view = CallerView(
        row_conditions={"account": RowCondition(where="plan = :plan", params={"plan": "pro"})}
    )
    for entry in ("account with any(user)", "account with not any(tag).label = 'vip'"):
        cohort, answer = _cohort(ask(warehouse, entry, caller_view=view).sql)
        assert "plan =" in cohort and "plan =" in answer
