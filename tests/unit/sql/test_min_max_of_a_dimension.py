"""The SQL of `min(<dimension>)` and `max(<dimension>)` composed in a call, on every warehouse: one
aggregate of the value `by` would read, beside the counts, over rows that are joined to one row
each. PostgreSQL, which has no MIN of a boolean, takes the first value in the type's own order."""

from __future__ import annotations

import json
import re

import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails._answer import bounds_of_any_type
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


PLAN = "max(account.plan)"
SHAPES = {
    "grouped": {"metrics": ["emails_sent", {"x": PLAN}]},
    "beside a statistic over periods": {
        "metrics": ["emails_sent", {"daily": "avg(emails_sent per day)"}, {"x": PLAN}]
    },
    "over periods": {"metrics": ["emails_sent", {"x": f"max({PLAN} per month)"}]},
    "beside the groups with no rows": {
        "metrics": ["emails_sent", {"x": PLAN}],
        "include_empty": True,
    },
    "a sort by an attribute that is not shown": {
        "metrics": ["emails_sent", {"x": "min(account.region)"}],
        "include_empty": True,
        "order": ["account.plan desc"],
    },
    "the month before a window that cuts one": {
        "metrics": ["emails_sent", {"x": f"previous({PLAN})"}, {"y": PLAN}],
        "time": {"from": "2026-02-06", "to": "2026-03-20", "grain": "month"},
    },
}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("scoped", [False, True])
def test_postgresql_takes_no_max_of_a_value_that_may_be_a_boolean(ask, shape, scoped):
    """PostgreSQL has no MIN or MAX of a boolean, so none is left of a value of a dimension, in the
    answer or in a check. One read as its text (the values computed first, for a view) is fine."""
    view = CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "eu"})}
    )
    call = {"by": ["account.plan"], **SHAPES[shape], "dry_run": True}
    _takes_no_max_of_a_picked_value(ask("postgres", call, caller_view=view if scoped else None))


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("scoped", [False, True])
def test_postgresql_takes_none_of_a_measure_either_once_it_has_refused_one(
    pigeon_texts, shape, scoped
):
    """The same calls with `top_plan`, a measure of its own, as they are written again."""
    texts = variant_texts(pigeon_texts, "pigeon", "postgres")
    accounts = texts["models/accounts.yml"]
    texts["models/accounts.yml"] = accounts.replace(
        "measures:\n", "measures:\n  top_plan: max(plan)\n"
    )
    package = bounds_of_any_type(load_package_texts(texts, root="pigeon").package)
    view = CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "eu"})}
    )
    named = json.loads(json.dumps(SHAPES[shape]).replace(PLAN, "top_plan"))
    call = {"by": ["account.plan"], **named, "dry_run": True}
    reply = query(package, call, caller_view=view if scoped else None)
    assert reply.verdict in ("defined", "composed"), reply.message
    _takes_no_max_of_a_picked_value(reply)


def _takes_no_max_of_a_picked_value(reply):
    bounds = 0
    for sql in [reply.sql, *(other.sql for other in reply.sql_also)]:
        for bound, table, column in re.findall(r"\b(MIN|MAX)\((\w+)\.\"?([\w#]+)\"?\)", sql):
            bounds += 1
            for made in _made_of(sql, table, column):
                assert not made.startswith("(ARRAY_AGG("), (bound, table, column, made)
    assert bounds and "ARRAY_AGG" in reply.sql


def _made_of(sql, table, column):
    """What the statement's WITH makes a column of, in each of its branches: one is on a line."""
    found = re.search(rf"(?:^|\n|WITH ){table} AS \(\n(.*?)\n\)(?:,|\n)", sql, re.DOTALL)
    if found is None:  # a table of the package
        return []
    made = re.findall(rf"^  (.*) AS \"?{re.escape(column)}\"?,?$", found[1], re.MULTILINE)
    assert made, (table, column)
    out = []
    for each in made:
        read = re.fullmatch(r"(\w+)\.\"?(\w+)\"?", each)
        out += _made_of(sql, *read.groups()) if read else [each]
    return out


def test_postgresql_compares_a_text_by_code_point_over_periods_too(ask):
    reply = ask("postgres", {**SHAPES["over periods"], "by": ["user.country"], "dry_run": True})
    assert reply.sql.count('COLLATE "C" DESC, ') == 2  # in a month, and over the months


def test_asked_alone_it_reads_the_entitys_own_table(ask):
    reply = ask("duckdb", {"metrics": [{"first_plan": "min(account.plan)"}], "dry_run": True})
    assert "FROM pigeon.accounts AS" in reply.sql, reply.sql
    assert "JOIN" not in reply.sql
