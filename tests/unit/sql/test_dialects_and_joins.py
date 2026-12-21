"""Multi-dialect compilation and rendering, and left joins on every warehouse.

- A lookup onto a member table, a side table or a dated table is a left join on every warehouse; no
  dialect switch decides it (protected: unknown and blank values are kept).
- ClickHouse keeps `SETTINGS join_use_nulls = 1`; `"fill": "zero"` must work on ClickHouse (S10b is
  among the calls that render on every warehouse).
- Dated mappings are read through a left join (protected: attributes that change over time).
  Snapshots under either gap setting (protected: snapshots and closing days).
- On PostgreSQL each text key of ORDER BY is rendered with `COLLATE "C"`.
- The unit tests compiles and renders every dialect; it may compare texts across warehouses.
- Pure: equal arguments give equal statements and equal text."""

from __future__ import annotations

import datetime as dt

import pytest

from semantic_rails.compiler import build_statements
from semantic_rails.refusal import Refusal
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import (
    RenderedStatement,
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlField,
    SqlIdentifier,
    SqlJoin,
    SqlLike,
    SqlSelect,
    SqlTableRef,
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


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_distinct_lookup_qualifies_physical_names_and_quotes_keywords(warehouse):
    table = SqlTableRef("shop.sales", "fees_1", ("AccountID", "order"))
    tree = SqlSelect([SqlField(SqlIdentifier(["fees_1", "order"]), "fee")], table)
    sql = render_statement(tree, warehouse).sql
    assert "(SELECT DISTINCT p0." in sql and "FROM shop.sales AS p0) AS fees_1" in sql
    assert 'p0."order"' in sql or "p0.`order`" in sql
    if warehouse == "postgres":
        assert 'p0."AccountID"' in sql


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_ungrouped_source_coverage_sql(sql_env, warehouse):
    for time in ({}, {"from": "2026-01", "to": "2026-02"}):
        call = {
            "metrics": ["emails_sent"],
            "time": time,
            "for": ["account with sms_sent > 0 over all time"],
        }
        built = sql_env.build(call, warehouse=warehouse)
        summaries = next(s.tree for s in built.statements if "column_summaries" in s.purposes)
        sql = render_statement(summaries, warehouse).sql
        assert "coverage0" in sql and "coverage1" not in sql
        assert "empty_source" in sql and "NOT EXISTS" in sql
        assert ("before_first_row" in sql) is bool(time)


CALLS = {
    "column comparisons": {
        "metrics": ["emails_sent", "emails_delivered"],
        "where": ["status != campaign.channel"],
        "having": ["emails_sent > emails_delivered"],
    },
    "S1 emails per month": {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    },
    "S2a by account.plan": {
        "metrics": ["emails_sent"],
        "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03"},
    },
    "S2b by campaign.account.plan": {
        "metrics": ["emails_sent"],
        "by": ["campaign.account.plan"],
        "time": {"from": "2026-01", "to": "2026-03"},
    },
    "S7 composed by month": {
        "metrics": [
            "emails_sent",
            "sending_accounts",
            {"emails_per_account": "emails_sent / sending_accounts"},
        ],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    },
    "S9 paging by account": {
        "metrics": ["emails_sent"],
        "by": ["account", "account.account_name"],
        "time": {"from": "2026-01", "to": "2026-06"},
        "offset": 50,
    },
    "S10a free plan by day": {
        "metrics": ["emails_sent"],
        "where": ["account.plan = 'free'"],
        "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day"},
    },
    "S10b filled": {
        "metrics": ["emails_sent"],
        "where": ["account.plan = 'free'"],
        "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day", "fill": "zero"},
    },
    "S5a snapshot by week": {
        "metrics": ["credit_balance"],
        "time": {"from": "2026-01-05", "to": "2026-03-01", "grain": "week"},
    },
    "Q1 sms by account.plan": {"metrics": ["sms_sent"], "by": ["account.plan"]},
    "Q3 emails by account.region": {"metrics": ["emails_sent"], "by": ["account.region"]},
    "Q7 sms by any(user).country": {"metrics": ["sms_sent"], "by": ["any(user).country"]},
    "Q8 sms_cost for account": {
        "metrics": ["sms_cost"],
        "for": ["account with (users where country = 'US') > 0"],
    },
    "Q9 sms and emails by account": {"metrics": ["sms_sent", "emails_sent"], "by": ["account"]},
    "Q10 emails by campaign.account.plan": {
        "metrics": ["emails_sent"],
        "by": ["campaign.account.plan"],
    },
    "S6a accounts by owner.country": {"metrics": ["accounts"], "by": ["owner.country"]},
    "delivery_rate by month": {
        "metrics": ["delivery_rate"],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    },
    "avg_account_balance by month": {
        "metrics": ["avg_account_balance"],
        "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
    },
}

LOOKUPS = [
    "S2a by account.plan",
    "S2b by campaign.account.plan",
    "S9 paging by account",
    "Q1 sms by account.plan",
    "Q3 emails by account.region",
    "Q7 sms by any(user).country",
    "Q10 emails by campaign.account.plan",
    "S6a accounts by owner.country",
]

# Month literals, so the window reads the same whichever day a week starts on
WEEKS = {"metrics": ["emails_sent"], "time": {"from": "2026-01", "to": "2026-03", "grain": "week"}}
TRACK = {"metrics": ["matches"], "by": ["slot.country_code"]}


def joins_in(tree):
    return [n for n in sql_nodes(tree) if isinstance(n, SqlJoin)]


# ---------------------------------------------------------------- left joins everywhere
@pytest.mark.parametrize("warehouse", WAREHOUSES)
@pytest.mark.parametrize("name", LOOKUPS)
def test_every_join_of_an_answer_that_looks_up_an_attribute_is_a_left_join(
    sql_env, name, warehouse
):
    answer = sql_env.build(CALLS[name], warehouse=warehouse).answer
    joins = joins_in(answer)
    assert joins, "a call that groups by an attribute looks it up"
    assert [j.join_type for j in joins] == ["LEFT"] * len(joins)


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_lookup_through_a_dated_mapping_is_a_left_join(sql_env, warehouse):
    call = {
        "metrics": ["emails_sent"],
        "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03"},
    }
    joins = joins_in(sql_env.build(call, variant="dated", warehouse=warehouse).answer)
    assert joins
    assert [j.join_type for j in joins] == ["LEFT"] * len(joins)


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_join_on_a_derived_key_is_one_left_join_comparing_the_expression(sql_env, warehouse):
    answer = sql_env.build(TRACK, variant="track", warehouse=warehouse).answer
    assert len(answer.joins) == 1
    join = answer.joins[0]
    assert join.join_type == "LEFT"
    assert isinstance(join.table, SqlTableRef)
    assert join.table.name == "analytics.slots_mart"
    assert isinstance(join.on, SqlBinary)
    kinds = {type(n) for n in sql_nodes(join.on)}
    assert {SqlCase, SqlLike, SqlCall} <= kinds


# ---------------------------------------------------------------- every warehouse renders
@pytest.mark.parametrize("warehouse", WAREHOUSES)
@pytest.mark.parametrize("name", list(CALLS))
def test_every_statement_of_a_pigeon_call_renders_on_every_warehouse(sql_env, name, warehouse):
    built = sql_env.build(CALLS[name], warehouse=warehouse)
    for tree in [built.answer] + [s.tree for s in built.statements]:
        rendered = render_statement(tree, warehouse)
        assert isinstance(rendered, RenderedStatement)
        assert rendered.sql.strip()
        assert isinstance(rendered.parameters, tuple)


@pytest.mark.parametrize("warehouse", ["snowflake", "duckdb", "postgres"])
def test_unmatched_row_number_order(sql_env, warehouse):
    built = sql_env.build(CALLS["S2a by account.plan"], warehouse=warehouse)
    unmatched = next(s.tree for s in built.statements if "unmatched" in s.purposes)
    sql = render_statement(unmatched, warehouse).sql
    if warehouse == "snowflake":
        assert "ROW_NUMBER() OVER ()" not in sql
        assert "ROW_NUMBER() OVER (ORDER BY NULL ASC) AS rid" in sql
    else:
        assert "ROW_NUMBER() OVER () AS rid" in sql


@pytest.mark.parametrize("warehouse", ["snowflake", "duckdb", "postgres"])
def test_column_summary_median_of_a_count(sql_env, warehouse):
    built = sql_env.build(CALLS["S2a by account.plan"], warehouse=warehouse)
    summaries = next(s.tree for s in built.statements if "column_summaries" in s.purposes)
    sql = render_statement(summaries, warehouse).sql
    if warehouse == "snowflake":
        assert "TRY_CAST(answer.emails_sent AS DOUBLE)" not in sql
        assert "MEDIAN(TRY_CAST(CAST(answer.emails_sent AS VARCHAR) AS DOUBLE))" in sql
    elif warehouse == "duckdb":
        assert "MEDIAN(TRY_CAST(answer.emails_sent AS DOUBLE))" in sql
    else:
        assert "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY CASE WHEN" in sql
        assert "PG_TYPEOF(answer.emails_sent)" in sql
        assert "TRY_CAST" not in sql


@pytest.mark.parametrize("name", list(CALLS))
def test_on_clickhouse_every_statement_with_a_join_holds_join_use_nulls(sql_env, name):
    built = sql_env.build(CALLS[name], warehouse="clickhouse")
    for tree in [built.answer] + [s.tree for s in built.statements]:
        if joins_in(tree):
            assert "SETTINGS join_use_nulls = 1" in render_statement(tree, "clickhouse").sql


def test_on_clickhouse_a_join_on_a_derived_key_holds_join_use_nulls(sql_env):
    built = sql_env.build(TRACK, variant="track", warehouse="clickhouse")
    assert "SETTINGS join_use_nulls = 1" in render_statement(built.answer, "clickhouse").sql


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_derived_key_renders_on_every_warehouse(sql_env, warehouse):
    built = sql_env.build(TRACK, variant="track", warehouse=warehouse)
    assert render_statement(built.answer, warehouse).sql.strip()


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_derived_cohort_dimension_renders_on_every_warehouse(sql_env, warehouse):
    call = {"metrics": ["emails_sent"], "by": ["user.signup_month"]}
    built = sql_env.build(call, variant="cohort", warehouse=warehouse)
    assert render_statement(built.answer, warehouse).sql.strip()


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_week_that_starts_on_sunday_is_written_on_every_warehouse(sql_env, warehouse):
    monday = render_statement(sql_env.build(WEEKS, warehouse=warehouse).answer, warehouse).sql
    sunday = render_statement(
        sql_env.build(WEEKS, variant="week_sunday", warehouse=warehouse).answer, warehouse
    ).sql
    assert sunday.strip()
    assert sunday != monday


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_snapshot_with_carry_forward_renders_on_every_warehouse(sql_env, warehouse):
    built = sql_env.build(
        CALLS["S5a snapshot by week"], variant="carry_forward", warehouse=warehouse
    )
    for tree in [built.answer] + [s.tree for s in built.statements]:
        assert render_statement(tree, warehouse).sql.strip()


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_dated_mapping_renders_on_every_warehouse(sql_env, warehouse):
    call = {
        "metrics": ["emails_sent"],
        "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03"},
    }
    built = sql_env.build(call, variant="dated", warehouse=warehouse)
    for tree in [built.answer] + [s.tree for s in built.statements]:
        assert render_statement(tree, warehouse).sql.strip()


@pytest.mark.parametrize("name", ["oracle", "sqlite", ""])
def test_render_refuses_a_name_that_is_not_one_of_the_nine_warehouses(sql_env, name):
    answer = sql_env.build(CALLS["S1 emails per month"]).answer
    with pytest.raises(ValueError):
        render_statement(answer, name)


def test_on_postgres_each_text_key_of_the_order_sorts_by_code_point(sql_env):
    # A rendered PostgreSQL statement may be asserted to hold COLLATE "C" on its text keys
    answer = sql_env.build(CALLS["S2a by account.plan"], warehouse="postgres").answer
    assert 'COLLATE "C"' in render_statement(answer, "postgres").sql


# ---------------------------------------------------------------- never raises, pure
@pytest.mark.parametrize("name", list(CALLS))
def test_build_gives_a_statement_set_or_an_unsupported_refusal_and_never_raises(sql_env, name):
    built = sql_env.build_raw(CALLS[name])
    assert isinstance(built, (StatementSet, Refusal))
    if isinstance(built, Refusal):
        assert (built.verdict, built.reason) == ("not_available", "unsupported")


@pytest.mark.parametrize(
    "name", ["S2a by account.plan", "S7 composed by month", "Q9 sms and emails by account"]
)
def test_equal_arguments_build_equal_statements_and_render_equal_text(sql_env, name):
    package = sql_env.package()
    now = dt.datetime(2026, 7, 1, 12, 0, tzinfo=dt.UTC)
    first = build_statements(package, sql_env.route(CALLS[name]), now=now)
    second = build_statements(package, sql_env.route(CALLS[name]), now=now)
    assert first == second
    assert render_statement(first.answer, "duckdb") == render_statement(second.answer, "duckdb")
