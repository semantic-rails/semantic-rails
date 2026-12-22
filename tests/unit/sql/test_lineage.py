"""Physical lineage: what one statement reads, what a call read, and what the package can read.

- Lineage resolves each name the way SQL does: a FROM item is a table unless it names a CTE written
  before it; a qualified column belongs to what its qualifier names in the nearest enclosing FROM
  (protected: alias scoping in SQL); a name that resolves to nothing is an engine fault. Tables are
  named as the SQL names them; a derived column is read through to the real columns it names.
- `tables_read` is lineage merged over every statement of the call; `physical_lineage` is per result
  column, in the columns' order; the union of `physical_lineage` equals `tables_read`; lists are
  sorted and tables sorted by name.
- A key-only read never reads the account list.
- Output 6 is the union over one statement per definition and per way; every call's output 4 is
  within it; every model's table, every key line, clock, measure column and attribute is in it;
  Pigeon's `billing_user_id` is in it; a derived name is never in it."""

from __future__ import annotations

import pytest

from semantic_rails.lineage import CallLineage, call_lineage, physical_lineage
from semantic_rails.sql_ast import (
    SqlCte,
    SqlField,
    SqlIdentifier,
    SqlJoin,
    SqlOrder,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    Statement,
    StatementSet,
)

WINDOW = {"from": "2026-01", "to": "2026-03"}
GRAIN = {"from": "2026-01", "to": "2026-06", "grain": "month"}

CALLS = {
    "S1": {"metrics": ["emails_sent"], "time": GRAIN},
    "S2a": {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW},
    "S2b": {"metrics": ["emails_sent"], "by": ["campaign.account.plan"], "time": WINDOW},
    "S7": {
        "metrics": [
            "emails_sent",
            "sending_accounts",
            {"emails_per_account": "emails_sent / sending_accounts"},
        ],
        "time": GRAIN,
    },
    "S9": {
        "metrics": ["emails_sent"],
        "by": ["account", "account.account_name"],
        "time": {"from": "2026-01", "to": "2026-06"},
    },
    "S10a": {
        "metrics": ["emails_sent"],
        "where": ["account.plan = 'free'"],
        "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day"},
    },
    "S5a": {
        "metrics": ["credit_balance"],
        "time": {"from": "2026-01-05", "to": "2026-03-01", "grain": "week"},
    },
    "Q1": {"metrics": ["sms_sent"], "by": ["account.plan"]},
    "Q2": {"metrics": ["sms_sent"], "by": ["account"]},
    "Q6": {"metrics": ["emails_sent"], "by": ["account"]},
    "Q7": {"metrics": ["sms_sent"], "by": ["any(user).country"]},
    "Q8": {"metrics": ["sms_cost"], "for": ["account with (users where country = 'US') > 0"]},
    "Q9": {"metrics": ["sms_sent", "emails_sent"], "by": ["account"]},
    "Q10": {"metrics": ["emails_sent"], "by": ["campaign.account.plan"]},
    "S6a": {"metrics": ["accounts"], "by": ["owner.country"]},
    "delivery_rate": {"metrics": ["delivery_rate"], "time": GRAIN},
    "avg_daily_balance": {"metrics": ["avg_daily_balance"], "time": WINDOW},
}

TRACK = {"metrics": ["matches"], "by": ["slot.country_code"]}
COHORT = {"metrics": ["emails_sent"], "by": ["user.signup_month"]}


def select(**fields):
    values = dict(
        select=[],
        from_table=None,
        joins=[],
        where=[],
        group_by=[],
        having=[],
        order_by=[],
        limit=None,
        offset=None,
        ctes=[],
        distinct=False,
    )
    values.update(fields)
    return SqlSelect(**values)


def col(*parts):
    return SqlIdentifier(parts=list(parts))


def field(alias, *parts):
    return SqlField(expression=col(*parts), alias=alias)


def table(name, alias):
    return SqlTableRef(name=name, alias=alias)


def as_sets(lineage: dict) -> dict:
    return {t: set(c) for t, c in lineage.items()}


def merged(trees) -> dict:
    out: dict = {}
    for tree in trees:
        for t, cols in physical_lineage(tree).items():
            out.setdefault(t, set()).update(cols)
    return out


# ---------------------------------------------------------------- the way SQL reads a tree (hand-built)
def test_one_table_with_qualified_columns_reads_those_columns():
    tree = select(
        select=[field("status", "e", "status"), field("sent_at", "e", "sent_at")],
        from_table=table("pigeon.email_sends", "e"),
    )
    assert physical_lineage(tree) == {"pigeon.email_sends": {"status", "sent_at"}}


def test_an_unqualified_column_of_the_one_table_is_read_from_it():
    tree = select(select=[field("status", "status")], from_table=table("pigeon.email_sends", "e"))
    assert physical_lineage(tree) == {"pigeon.email_sends": {"status"}}


def test_each_qualifier_names_its_own_table_across_a_join():
    tree = select(
        select=[field("status", "e", "status"), field("country", "u", "country")],
        from_table=table("pigeon.email_sends", "e"),
        joins=[SqlJoin(join_type="CROSS", table=table("pigeon.users", "u"), on=None)],
    )
    assert physical_lineage(tree) == {"pigeon.email_sends": {"status"}, "pigeon.users": {"country"}}


def test_a_cte_written_before_the_from_is_not_a_table_and_the_tables_inside_it_are():
    inner = select(
        select=[field("sent_at", "e", "sent_at")], from_table=table("pigeon.email_sends", "e")
    )
    tree = select(
        select=[field("sent_at", "r", "sent_at")],
        from_table=table("recent", "r"),
        ctes=[SqlCte(name="recent", query=inner)],
    )
    assert physical_lineage(tree) == {"pigeon.email_sends": {"sent_at"}}


def test_a_cte_read_by_a_later_cte_is_resolved_through_both():
    a = select(select=[field("t", "e", "sent_at")], from_table=table("pigeon.email_sends", "e"))
    b = select(select=[field("t", "a", "t")], from_table=table("a", "a"))
    tree = select(
        select=[field("t", "b", "t")],
        from_table=table("b", "b"),
        ctes=[SqlCte(name="a", query=a), SqlCte(name="b", query=b)],
    )
    assert physical_lineage(tree) == {"pigeon.email_sends": {"sent_at"}}


def test_an_alias_reused_inside_a_cte_names_the_inner_table_there_and_the_outer_table_outside():
    inner = select(select=[field("country", "s", "country")], from_table=table("pigeon.users", "s"))
    tree = select(
        select=[field("segments", "s", "segments"), field("country", "u", "country")],
        from_table=table("pigeon.sms_sends", "s"),
        joins=[SqlJoin(join_type="CROSS", table=table("u", "u"), on=None)],
        ctes=[SqlCte(name="u", query=inner)],
    )
    assert physical_lineage(tree) == {"pigeon.sms_sends": {"segments"}, "pigeon.users": {"country"}}


def test_an_order_key_naming_an_output_alias_reads_no_column_of_that_name():
    tree = select(
        select=[field("first_seen", "e", "sent_at")],
        from_table=table("pigeon.email_sends", "e"),
        order_by=[SqlOrder(expression=col("first_seen"), direction="ASC", nulls_last=True)],
    )
    assert physical_lineage(tree) == {"pigeon.email_sends": {"sent_at"}}


def test_a_union_reads_the_tables_of_each_branch():
    one = select(
        select=[field("sent_at", "e", "sent_at")], from_table=table("pigeon.email_sends", "e")
    )
    two = select(
        select=[field("sent_at", "s", "sent_at")], from_table=table("pigeon.sms_sends", "s")
    )
    tree = SqlSetQuery(operator="UNION ALL", queries=[one, two])
    assert physical_lineage(tree) == {
        "pigeon.email_sends": {"sent_at"},
        "pigeon.sms_sends": {"sent_at"},
    }


def test_a_qualifier_that_names_nothing_is_a_value_error():
    tree = select(select=[field("x", "nowhere", "x")], from_table=table("pigeon.email_sends", "e"))
    with pytest.raises(ValueError):
        physical_lineage(tree)


def test_call_lineage_raises_the_same_value_error_for_a_name_that_resolves_to_nothing():
    tree = select(select=[field("x", "nowhere", "x")], from_table=table("pigeon.email_sends", "e"))
    statements = StatementSet(
        answer=tree,
        column_names=("x",),
        statements=(Statement(purposes=frozenset({"answer", "page"}), tree=tree),),
    )
    with pytest.raises(ValueError):
        call_lineage(statements)


def test_call_lineage_of_a_hand_built_set_gives_each_column_its_own_columns():
    tree = select(
        select=[field("status", "e", "status"), field("sent", "e", "sent_at")],
        from_table=table("pigeon.email_sends", "e"),
    )
    statements = StatementSet(
        answer=tree,
        column_names=("status", "sent"),
        statements=(Statement(purposes=frozenset({"answer", "page"}), tree=tree),),
    )
    lineage = call_lineage(statements)
    assert isinstance(lineage, CallLineage)
    assert lineage.tables_read == {"pigeon.email_sends": ["sent_at", "status"]}
    assert lineage.physical_lineage == {
        "status": {"pigeon.email_sends": ["status"]},
        "sent": {"pigeon.email_sends": ["sent_at"]},
    }


# ----------------------------------------------------------------
S2A_TABLES_READ = {
    "pigeon.accounts": ["account_id", "plan"],
    "pigeon.email_sends": ["sender_user_id", "sent_at"],
    "pigeon.users": ["account_id", "user_id"],
}
S2A_PLAN_LINEAGE = {
    "pigeon.accounts": ["account_id", "plan"],
    "pigeon.email_sends": ["sender_user_id", "sent_at"],
    "pigeon.users": ["account_id", "user_id"],
}
S2A_EMAILS_LINEAGE = {
    "pigeon.accounts": ["account_id"],
    "pigeon.email_sends": ["sender_user_id", "sent_at"],
    "pigeon.users": ["account_id", "user_id"],
}


def test_emails_sent_by_account_plan_has_the_tables_read_the_reference_draws(sql_env):
    assert call_lineage(sql_env.build(CALLS["S2a"])).tables_read == S2A_TABLES_READ


def test_emails_sent_by_account_plan_feeds_its_value_column_as_the_reference_draws(sql_env):
    assert (
        call_lineage(sql_env.build(CALLS["S2a"])).physical_lineage["emails_sent"]
        == S2A_EMAILS_LINEAGE
    )


def test_emails_sent_by_account_plan_feeds_its_group_column_with_the_windows_clock_included(
    sql_env,
):
    # A column's lineage holds every table column that decides its value or which rows reach it, the
    # window's clock included
    assert (
        call_lineage(sql_env.build(CALLS["S2a"])).physical_lineage["account.plan"]
        == S2A_PLAN_LINEAGE
    )


def test_the_dry_run_of_emails_per_month_reads_only_sent_at(sql_env):
    lineage = call_lineage(sql_env.build(dict(CALLS["S1"], dry_run=True)))
    assert lineage.tables_read == {"pigeon.email_sends": ["sent_at"]}
    assert lineage.physical_lineage == {
        "month": {"pigeon.email_sends": ["sent_at"]},
        "emails_sent": {"pigeon.email_sends": ["sent_at"]},
    }


@pytest.mark.parametrize(
    "call, tables",
    [
        ({"metrics": ["emails_sent"], "by": ["account"]}, {"pigeon.email_sends", "pigeon.users"}),
        (
            {"metrics": ["sms_sent", "emails_sent"], "by": ["account"]},
            {"pigeon.email_sends", "pigeon.sms_sends", "pigeon.users"},
        ),
        ({"metrics": ["sms_sent"], "by": ["account"]}, {"pigeon.sms_sends"}),
    ],
    ids=["emails_sent by account", "sms_sent and emails_sent by account", "sms_sent by account"],
)
def test_a_key_only_read_never_reads_the_account_list(sql_env, call, tables):
    assert set(call_lineage(sql_env.build(call)).tables_read) == tables


# ---------------------------------------------------------------- derived columns read through
def test_the_derived_key_join_reads_slot_id_and_never_slot_key(sql_env):
    answer = sql_env.build(TRACK, variant="track").answer
    assert physical_lineage(answer) == {
        "analytics.fct_track_matches": {"slot_id"},
        "analytics.slots_mart": {"country_code", "slot_id"},
    }


def test_the_derived_key_call_reads_what_the_reference_draws(sql_env):
    lineage = call_lineage(sql_env.build(TRACK, variant="track"))
    assert lineage.tables_read == {
        "analytics.fct_track_matches": ["slot_id"],
        "analytics.slots_mart": ["country_code", "slot_id"],
    }
    for per_table in lineage.physical_lineage.values():
        for columns in per_table.values():
            assert "slot_key" not in columns


def test_a_derived_cohort_dimension_reads_its_clock_column_and_never_its_own_name(sql_env):
    lineage = call_lineage(sql_env.build(COHORT, variant="cohort"))
    assert "created_at" in lineage.tables_read["pigeon.users"]
    assert "created_at" in lineage.physical_lineage["user.signup_month"]["pigeon.users"]
    assert all("signup_month" not in cols for cols in lineage.tables_read.values())
    for per_table in lineage.physical_lineage.values():
        assert all("signup_month" not in cols for cols in per_table.values())


# ---------------------------------------------------------------- attributes that change over time
DATED_PLAN = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}


def test_a_lookup_through_a_dated_mapping_reads_both_ends_of_its_valid_pair(sql_env):
    # A version covers the moment by valid_from and valid_to
    lineage = physical_lineage(sql_env.build(DATED_PLAN, variant="dated").answer)
    assert {"valid_from", "valid_to", "user_id", "account_id"} <= set(
        lineage["pigeon.user_accounts"]
    )


def test_output_6_holds_the_valid_pair_of_a_dated_mapping(sql_env, package_lineage):
    # The walk reads each valid: pair at a moment
    six = package_lineage(sql_env.package("dated"))
    assert {"valid_from", "valid_to"} <= set(six["pigeon.user_accounts"])


# ---------------------------------------------------------------- the two fields agree
@pytest.mark.parametrize("name", list(CALLS))
def test_the_union_of_physical_lineage_over_the_columns_equals_tables_read(sql_env, name):
    lineage = call_lineage(sql_env.build(CALLS[name]))
    union: dict = {}
    for per_table in lineage.physical_lineage.values():
        for t, cols in per_table.items():
            union.setdefault(t, set()).update(cols)
    assert union == as_sets(lineage.tables_read)


@pytest.mark.parametrize("name", list(CALLS))
def test_physical_lineage_has_one_entry_per_result_column_in_their_order(sql_env, name):
    built = sql_env.build(CALLS[name])
    assert list(call_lineage(built).physical_lineage) == list(built.column_names)


@pytest.mark.parametrize("name", list(CALLS))
def test_tables_read_is_lineage_merged_over_every_statement(sql_env, name):
    built = sql_env.build(CALLS[name])
    expected = merged([built.answer] + [s.tree for s in built.statements])
    assert as_sets(call_lineage(built).tables_read) == expected


@pytest.mark.parametrize("name", list(CALLS))
def test_tables_and_columns_come_sorted(sql_env, name):
    lineage = call_lineage(sql_env.build(CALLS[name]))
    blocks = [lineage.tables_read] + list(lineage.physical_lineage.values())
    for block in blocks:
        assert list(block) == sorted(block)
        for cols in block.values():
            assert cols == sorted(cols)
            assert len(cols) == len(set(cols))


# ---------------------------------------------------------------- output 6
PIGEON_TABLES = {
    "pigeon.accounts",
    "pigeon.campaigns",
    "pigeon.credit_balances_daily",
    "pigeon.email_sends",
    "pigeon.sms_sends",
    "pigeon.users",
}

WALKED = {
    "key lines": [
        ("pigeon.accounts", "account_id"),
        ("pigeon.accounts", "owner_user_id"),
        ("pigeon.accounts", "billing_user_id"),
        ("pigeon.campaigns", "campaign_id"),
        ("pigeon.campaigns", "account_id"),
        ("pigeon.credit_balances_daily", "account_id"),
        ("pigeon.email_sends", "sender_user_id"),
        ("pigeon.email_sends", "campaign_id"),
        ("pigeon.sms_sends", "account_id"),
        ("pigeon.users", "user_id"),
        ("pigeon.users", "account_id"),
    ],
    "clocks": [
        ("pigeon.accounts", "created_at"),
        ("pigeon.credit_balances_daily", "balance_date"),
        ("pigeon.email_sends", "sent_at"),
        ("pigeon.sms_sends", "sent_at"),
        ("pigeon.users", "created_at"),
    ],
    "measure columns": [
        ("pigeon.sms_sends", "cost_usd"),
        ("pigeon.credit_balances_daily", "balance_usd"),
        ("pigeon.email_sends", "status"),
    ],
    "attributes": [
        ("pigeon.accounts", "account_name"),
        ("pigeon.accounts", "plan"),
        ("pigeon.accounts", "region"),
        ("pigeon.users", "country"),
        ("pigeon.users", "role"),
        ("pigeon.campaigns", "campaign_name"),
        ("pigeon.campaigns", "channel"),
    ],
}


def test_output_6_holds_the_table_of_every_pigeon_model(sql_env, package_lineage):
    assert set(package_lineage(sql_env.package())) >= PIGEON_TABLES


def test_output_6_holds_the_billing_user_id_that_no_plain_call_reads(sql_env, package_lineage):
    assert "billing_user_id" in package_lineage(sql_env.package())["pigeon.accounts"]


@pytest.mark.parametrize("kind", list(WALKED))
def test_output_6_holds_every_column_the_walk_reads(sql_env, kind, package_lineage):
    six = package_lineage(sql_env.package())
    for t, column in WALKED[kind]:
        assert column in six.get(t, frozenset()), (t, column)


@pytest.mark.parametrize("name", list(CALLS))
def test_output_4_of_every_call_is_within_output_6(sql_env, name, package_lineage):
    six = package_lineage(sql_env.package())
    for t, cols in call_lineage(sql_env.build(CALLS[name])).tables_read.items():
        assert t in six, t
        assert set(cols) <= set(six[t]), t


@pytest.mark.parametrize("variant, call", [("track", TRACK), ("cohort", COHORT)])
def test_output_4_with_a_derived_column_is_within_output_6(sql_env, variant, call, package_lineage):
    six = package_lineage(sql_env.package(variant))
    for t, cols in call_lineage(sql_env.build(call, variant=variant)).tables_read.items():
        assert set(cols) <= set(six[t]), t


def test_output_6_reads_the_derived_key_through_to_slot_id(sql_env, package_lineage):
    six = package_lineage(sql_env.package("track"))
    assert "slot_id" in six["analytics.fct_track_matches"]
    assert all("slot_key" not in cols for cols in six.values())


def test_output_6_never_names_a_derived_dimension(sql_env, package_lineage):
    six = package_lineage(sql_env.package("cohort"))
    assert "created_at" in six["pigeon.users"]
    assert all("signup_month" not in cols for cols in six.values())


def test_output_6_is_the_same_on_each_call(sql_env, package_lineage):
    assert package_lineage(sql_env.package()) == package_lineage(sql_env.package())
