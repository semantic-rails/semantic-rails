"""The shape of the statement that counts unmatched rows, on every warehouse.

Snowflake and Databricks refuse a ROW_NUMBER whose window has no ORDER BY (#688). A subquery inside
an aggregate runs, but can read a table's keys again for every count. The counts write neither,
whatever way they follow, and read the keys of a table looked up once for a measure, however many
counts test them.
"""

from __future__ import annotations

import datetime as dt
import functools

import pytest

from semantic_rails.call import Call, parse_call
from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.compiler import build_statements
from semantic_rails.loader import load_package_texts
from semantic_rails.renderer import render_statement
from semantic_rails.routing import route_call
from semantic_rails.seam import bind_view
from semantic_rails.sql_ast import (
    SqlCall,
    SqlCte,
    SqlExists,
    SqlInQuery,
    SqlSelect,
    SqlWindow,
    StatementSet,
    sql_nodes,
)

WAREHOUSES = (
    "duckdb",
    "snowflake",
    "postgres",
    "bigquery",
    "databricks",
    "motherduck",
    "ducklake",
    "athena",
    "clickhouse",
)
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "ARG_MIN", "ARRAY_AGG"}

TEXTS = {
    "graph.yml": """\
entities: [user, account, region, team, shelf, aisle]
links:
  user -> account: users
  account -> region: accounts
  user <-> team: memberships
  shelf -> aisle: shelves
""",
    "models/visits.yml": """\
table: visits
keys:
  user_id: foreign user
  to_site + to_no: foreign shelf
clocks: [visited_at]
dimensions: [channel]
measures:
  visits: count()
  web_visits: count() where channel = 'web'
""",
    "models/users.yml": (
        "table: users\nkeys:\n  user_id: primary user\n  account_id: foreign account\n"
    ),
    "models/accounts.yml": (
        "table: accounts\nkeys:\n  account_id: primary account\n  region_id: foreign region\n"
        "dimensions: [title]\n"
    ),
    "models/regions.yml": (
        "table: regions\nkeys:\n  region_id: primary region\ndimensions: [label]\n"
    ),
    "models/memberships.yml": (
        "table: memberships\nkeys:\n  user_id: foreign user\n  team_id: foreign team\n"
    ),
    "models/teams.yml": "table: teams\nkeys:\n  team_id: primary team\ndimensions: [team_name]\n",
    "models/user_levels.yml": (
        "table: user_levels\nkeys:\n  user_id: unique user\nvalid: [valid_from, valid_to]\n"
        "dimensions: [level]\n"
    ),
    "models/shelves.yml": (
        "table: shelves\nkeys:\n  site + no: primary shelf\n  aisle_id: foreign aisle\n"
    ),
    "models/aisles.yml": (
        "table: aisles\nkeys:\n  aisle_id: primary aisle\ndimensions: [aisle_name]\n"
    ),
    "models/balances.yml": """\
table: balances
keys:
  account_id: foreign account
clocks: [balance_date]
snapshot: {of: account, every: balance_date}
measures:
  balance: last(amount)
  balance_carried: {is: last(amount), gaps: carry_forward}
""",
}

MONTHS = {"from": "2026-01-01", "to": "2026-03-31", "grain": "month"}
CALLS = {
    "one lookup": {"metrics": ["visits"], "by": ["user.account"]},
    "three lookups": {"metrics": ["visits", "web_visits"], "by": ["user.account.region.label"]},
    "by month": {"metrics": ["visits"], "by": ["user.account.title"], "time": MONTHS},
    "filter": {"metrics": ["visits"], "where": ["user.account.title = 'a'"], "time": MONTHS},
    "for": {"metrics": ["visits"], "for": ["user with visits > 1"]},
    "any": {"metrics": ["visits"], "by": ["user.any(team).team_name"]},
    "dated": {"metrics": ["visits"], "by": ["user.level"]},
    "two columns": {"metrics": ["visits"], "by": ["shelf.aisle.aisle_name"]},
    "snapshot": {
        "metrics": ["balance", "balance_carried"],
        "by": ["account.region.label"],
        "time": {"grain": "month"},
    },
    "snapshot by any": {
        "metrics": ["balance", "balance_carried", {"m": "avg(balance_carried per month)"}],
        "by": ["account.any(user)"],
    },
}
VIEW = CallerView(
    row_conditions={"account": RowCondition(where="title = :title", params={"title": "a"})}
)


@functools.cache
def _package(warehouse: str):
    head = {"package.yml": f"package: clinic\nwarehouse: {warehouse}\nschema: clinic\n"}
    found = load_package_texts({**head, **TEXTS}, root="clinic")
    assert found.loaded is not None, found.findings
    return found.loaded


def _statements(name: str, warehouse: str, view: CallerView | None = None) -> StatementSet:
    package = _package(warehouse)
    routed = route_call(package, parse_call(Call.model_validate(CALLS[name])))
    bound = None if view is None else bind_view(package, routed, view)
    now = dt.datetime(2026, 7, 1, tzinfo=dt.UTC)
    built = build_statements(package, routed, now=now, view=bound)
    assert isinstance(built, StatementSet), built
    return built


def _counts(name: str, warehouse: str, view: CallerView | None = None) -> list[SqlSelect]:
    """The unmatched statements of a call, but the one that counts each `for` entry."""
    statements = _statements(name, warehouse, view).statements
    trees = [s.tree for s in statements if "unmatched" in s.purposes and not s.parts]
    assert trees
    return trees


def _refused_shapes(tree: SqlSelect) -> list[str]:
    """What a count must not write: a ROW_NUMBER in no order, a subquery in an aggregate."""
    found = []
    for node in sql_nodes(tree):
        if isinstance(node, SqlWindow) and node.function.name == "ROW_NUMBER" and not node.order_by:
            found.append("ROW_NUMBER with no order")
        if isinstance(node, SqlCall) and node.name.upper() in AGGREGATES:
            inside = [n for n in sql_nodes(node.args) if isinstance(n, SqlInQuery | SqlExists)]
            found += [f"{type(n).__name__} in {node.name}" for n in inside]
    return found


@pytest.mark.parametrize("warehouse", WAREHOUSES)
@pytest.mark.parametrize("name", list(CALLS))
def test_no_count_numbers_rows_in_no_order_or_nests_a_subquery_in_an_aggregate(name, warehouse):
    for tree in _counts(name, warehouse):
        assert _refused_shapes(tree) == []
        assert "OVER ()" not in render_statement(tree, warehouse).sql


# the warehouses that bind the values of a row condition here
@pytest.mark.parametrize("warehouse", ["duckdb", "postgres", "clickhouse"])
@pytest.mark.parametrize("name", [n for n in CALLS if n != "dated"])
def test_the_same_holds_under_a_row_condition(name, warehouse):
    for tree in _counts(name, warehouse, VIEW):
        assert _refused_shapes(tree) == []


@pytest.mark.parametrize("warehouse", WAREHOUSES)
@pytest.mark.parametrize("name", list(CALLS))
def test_no_statement_numbers_rows(name, warehouse):
    # A row numbered after a join that multiplies it, or beside a row of the same day, is picked
    # by chance: a snapshot reads every row of the day it reads.
    built = _statements(name, warehouse)
    for tree in [built.answer, *(s.tree for s in built.statements)]:
        assert "ROW_NUMBER" not in render_statement(tree, warehouse).sql


def test_the_keys_of_a_looked_up_table_are_read_once_for_a_measure():
    # two measures; each reads the keys of users, accounts and regions once, for all its counts
    (tree,) = _counts("three lookups", "snowflake")
    names = [n.name for n in sql_nodes(tree) if isinstance(n, SqlCte)]
    listed = [n for n in names if n.startswith("known_")]
    assert listed == [
        "known_users",
        "known_accounts",
        "known_regions",
        "known_users_2",
        "known_accounts_2",
        "known_regions_2",
    ]


def test_a_time_that_only_dates_the_rows_is_grouped_as_blank_or_not():
    # rows of different moments are one group, unless a dated table is read at each row's time
    (by_month,) = _counts("by month", "duckdb")
    (dated,) = _counts("dated", "duckdb")
    assert "CASE WHEN visits_1.visited_at IS NOT NULL THEN 1 END AS t" in (
        render_statement(by_month, "duckdb").sql
    )
    assert "visits_1.visited_at AS t" in render_statement(dated, "duckdb").sql
