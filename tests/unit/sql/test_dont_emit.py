"""What the compiler does not emit: one SELECT, short SQL, no join for a key, no spine, no coverage scan.

- "Emails per month" (S1) renders in at most 450 characters on DuckDB.
- A key-only read joins nothing for the key, and the account list is never read for it, on every
  warehouse; `count_distinct(<dimension>)` over a dimension the counted table lists joins nothing;
  after a dated hop the key is the mapping's own column. A composed `count_distinct` of an entity or
  a role "counts the key that table holds for it, the key alone, joining nothing".
- No spine with fill off (the call overrides the package's default); no coverage scan ever.
- A derived column is written into the statement as its expression; no view, no CTE."""

from __future__ import annotations

import re

import pytest

from semantic_rails.lineage import physical_lineage
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlSelect, SqlTableFunction, sql_nodes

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

S1 = {"metrics": ["emails_sent"], "time": {"from": "2026-01", "to": "2026-06", "grain": "month"}}
S2A = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03"},
}
S2B = {
    "metrics": ["emails_sent"],
    "by": ["campaign.account.plan"],
    "time": {"from": "2026-01", "to": "2026-03"},
}
S9 = {
    "metrics": ["emails_sent"],
    "by": ["account", "account.account_name"],
    "time": {"from": "2026-01", "to": "2026-06"},
}
Q2 = {"metrics": ["sms_sent"], "by": ["account"]}
Q6 = {"metrics": ["emails_sent"], "by": ["account"]}
S7 = {
    "metrics": [
        "emails_sent",
        "sending_accounts",
        {"emails_per_account": "emails_sent / sending_accounts"},
    ],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
}
S10A = {
    "metrics": ["emails_sent"],
    "where": ["account.plan = 'free'"],
    "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day"},
}
S10B = {
    "metrics": ["emails_sent"],
    "where": ["account.plan = 'free'"],
    "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day", "fill": "zero"},
}
S5A = {
    "metrics": ["credit_balance"],
    "time": {"from": "2026-01-05", "to": "2026-03-01", "grain": "week"},
}
COUNTRIES = {"metrics": ["users", {"countries": "count_distinct(country)"}]}
# (The call, the one table it reads, the key column counted)
KEYS_COUNTED = {
    "an entity by its foreign key": (
        {"metrics": ["sms_sent", {"n": "count_distinct(account)"}]},
        "pigeon.sms_sends",
        "account_id",
    ),
    "an entity the table reaches account through": (
        {"metrics": ["emails_sent", {"n": "count_distinct(user)"}]},
        "pigeon.email_sends",
        "sender_user_id",
    ),
    "a role": (
        {"metrics": ["accounts", {"n": "count_distinct(owner)"}]},
        "pigeon.accounts",
        "owner_user_id",
    ),
}
TRACK = {"metrics": ["matches"], "by": ["slot.country_code"]}


def selects_in(tree):
    return [n for n in sql_nodes(tree) if isinstance(n, SqlSelect)]


# ----------------------------------------------------------------
def test_emails_per_month_is_one_select_with_no_cte(sql_env):
    answer = sql_env.build(S1).answer
    assert isinstance(answer, SqlSelect)
    assert len(answer.ctes) == 0
    assert selects_in(answer) == [answer]


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_emails_per_month_renders_with_no_with_clause_on_every_warehouse(sql_env, warehouse):
    answer = sql_env.build(S1, warehouse=warehouse).answer
    assert not re.search(r"\bWITH\b", render_statement(answer, warehouse).sql, re.IGNORECASE)


@pytest.mark.parametrize("call", [S2A, S2B, S9, Q2, Q6], ids=["S2a", "S2b", "S9", "Q2", "Q6"])
def test_one_fact_table_with_many_to_one_lookups_is_one_select_with_no_cte(sql_env, call):
    answer = sql_env.build(call).answer
    assert len(answer.ctes) == 0
    assert selects_in(answer) == [answer]
    assert not re.search(r"\bWITH\b", render_statement(answer, "duckdb").sql, re.IGNORECASE)


# ----------------------------------------------------------------
def test_emails_per_month_is_at_most_450_characters_on_duckdb(sql_env):
    answer = sql_env.build(S1).answer
    assert len(render_statement(answer, "duckdb").sql) <= 450


def test_emails_per_month_reads_email_sends_with_no_join(sql_env):
    answer = sql_env.build(S1).answer
    assert len(answer.joins) == 0
    assert physical_lineage(answer) == {"pigeon.email_sends": {"sent_at"}}


# ---------------------------------------------------------------- key-only reads
def test_sms_sent_by_account_joins_nothing(sql_env):
    answer = sql_env.build(Q2).answer
    assert len(answer.joins) == 0


def test_sms_sent_by_account_reads_only_the_sms_table(sql_env):
    assert set(physical_lineage(sql_env.build(Q2).answer)) == {"pigeon.sms_sends"}


def test_emails_sent_by_account_reads_the_user_table_for_the_key_and_never_the_account_list(
    sql_env,
):
    lineage = physical_lineage(sql_env.build(Q6).answer)
    assert set(lineage) == {"pigeon.email_sends", "pigeon.users"}


def test_two_tables_meeting_on_account_never_read_the_account_list(sql_env):
    call = {"metrics": ["sms_sent", "emails_sent"], "by": ["account"]}
    lineage = physical_lineage(sql_env.build(call).answer)
    assert "pigeon.accounts" not in lineage
    assert set(lineage) == {"pigeon.email_sends", "pigeon.sms_sends", "pigeon.users"}


def test_count_distinct_of_a_dimension_the_counted_table_lists_joins_nothing(sql_env):
    answer = sql_env.build(COUNTRIES).answer
    assert len(answer.joins) == 0
    assert set(physical_lineage(answer)) == {"pigeon.users"}


@pytest.mark.parametrize("name", list(KEYS_COUNTED))
def test_a_composed_count_distinct_of_an_entity_or_a_role_counts_the_key_alone_and_joins_nothing(
    sql_env, name
):
    # Rule 1: "A read of the key alone (group by it, `count_distinct`, ...) joins no other table"
    call, table, column = KEYS_COUNTED[name]
    answer = sql_env.build(call).answer
    assert len(answer.joins) == 0
    lineage = physical_lineage(answer)
    assert set(lineage) == {table}
    assert column in lineage[table]


def test_key_only_reads_hold_on_a_dated_mapping(sql_env):
    # The key carried after a dated hop is the mapping table's own column; the account list is never
    # needed for the key
    lineage = physical_lineage(sql_env.build(Q6, variant="dated").answer)
    assert "pigeon.accounts" not in lineage
    assert "account_id" in lineage["pigeon.user_accounts"]


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_key_only_read_joins_nothing_on_every_warehouse(sql_env, warehouse):
    assert len(sql_env.build(Q2, warehouse=warehouse).answer.joins) == 0


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_key_read_through_user_never_reads_the_account_list_on_every_warehouse(
    sql_env, warehouse
):
    lineage = physical_lineage(sql_env.build(Q6, warehouse=warehouse).answer)
    assert set(lineage) == {"pigeon.email_sends", "pigeon.users"}


# ---------------------------------------------------------------- no spine, no coverage scan
@pytest.mark.parametrize("call", [S1, S7, S10A, S5A, S2A], ids=["S1", "S7", "S10a", "S5a", "S2a"])
def test_no_spine_when_fill_is_not_asked(sql_env, call):
    answer = sql_env.build(call).answer
    assert not any(isinstance(n, SqlTableFunction) for n in sql_nodes(answer))


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_per_statistic_fills_its_inner_grain_from_package_or_call(sql_env, warehouse):
    call = {
        "metrics": [{"daily": "avg(emails_sent per day)"}],
        "time": {"from": "2026-01-01", "to": "2026-01-03", "grain": "month"},
    }
    explicit = {**call, "time": {**call["time"], "fill": "zero"}}
    answer = sql_env.build(explicit, warehouse=warehouse).answer
    assert answer == sql_env.build(call, warehouse=warehouse, variant="fill_zero").answer
    sql = render_statement(answer, warehouse).sql
    assert "2026-01-02" in sql and sql.index("filled AS") < sql.index("per_values AS")
    assert (
        "filled AS"
        not in render_statement(sql_env.build(call, warehouse=warehouse).answer, warehouse).sql
    )


def test_no_spine_when_the_call_turns_off_a_package_default_of_zero(sql_env):
    call = {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "fill": "none"},
    }
    answer = sql_env.build(call, variant="fill_zero").answer
    assert not any(isinstance(n, SqlTableFunction) for n in sql_nodes(answer))


@pytest.mark.parametrize(
    "call", [S1, S7, S10A, S10B, S5A, S2A, Q2], ids=["S1", "S7", "S10a", "S10b", "S5a", "S2a", "Q2"]
)
def test_no_answer_carries_a_coverage_scan(sql_env, call):
    answer = sql_env.build(call).answer
    assert all(s.observation_scan is False for s in selects_in(answer))


# ---------------------------------------------------------------- a derived column is its expression
def test_a_derived_key_adds_no_cte_and_no_nested_select(sql_env):
    answer = sql_env.build(TRACK, variant="track").answer
    assert len(answer.ctes) == 0
    assert selects_in(answer) == [answer]
