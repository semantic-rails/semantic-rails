"""A caller's row condition in the statements: parameters, never values, and the columns it reads.

- Values reach the warehouse only as bound parameters, never in the SQL text; a statement under a
  caller's row condition carries its values as parameters.
- Every table read that reaches the filtered entity is read through the condition, in every
  statement of the call (the answer, the totals, data_through, the counts).
- With a caller's view, `tables_read` and `physical_lineage` include the columns the condition
  reads.

- PostgreSQL binds parameters, so a statement under a row condition is built and rendered there as
  on DuckDB (ClickHouse, which binds nothing, is refused by the seam before anything is built:
  tests/unit/seam/test_bind_view.py and tests/unit/api/test_query_caller_view.py)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import uuid

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.compiler import build_statements
from semantic_rails.lineage import call_lineage, physical_lineage
from semantic_rails.refusal import Refusal
from semantic_rails.renderer import render_statement
from semantic_rails.seam import TableCondition
from semantic_rails.sql_ast import StatementSet

ON_ACCOUNT = CallerView(
    row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})}
)
ON_USER = CallerView(
    row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
)

UNDER_ACCOUNT = {
    "accounts": {"metrics": ["accounts"]},
    "sms_cost": {"metrics": ["sms_cost"]},
    "sms_sent by account": {"metrics": ["sms_sent"], "by": ["account"]},
    "emails_sent by account.plan": {"metrics": ["emails_sent"], "by": ["account.plan"]},
    "emails_sent by campaign.account.plan": {
        "metrics": ["emails_sent"],
        "by": ["campaign.account.plan"],
    },
    "emails_sent by month": {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    },
    "credit_balance by week": {
        "metrics": ["credit_balance"],
        "time": {"from": "2026-01-05", "to": "2026-03-01", "grain": "week"},
    },
}
UNDER_USER = {
    "emails_sent": {"metrics": ["emails_sent"]},
    "emails_sent by month": {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    },
}


def trees(built):
    return [built.answer] + [s.tree for s in built.statements]


def holds_value(sql: str, value: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(value)}(?![A-Za-z0-9_])", sql) is not None


@pytest.mark.parametrize("name", list(UNDER_ACCOUNT))
def test_every_statement_under_a_condition_on_account_carries_parameters(sql_env, name):
    built = sql_env.build(UNDER_ACCOUNT[name], view=ON_ACCOUNT)
    for tree in trees(built):
        assert render_statement(tree, "duckdb").parameters != ()


@pytest.mark.parametrize("name", list(UNDER_ACCOUNT))
def test_no_statement_under_a_condition_on_account_holds_its_value(sql_env, name):
    built = sql_env.build(UNDER_ACCOUNT[name], view=ON_ACCOUNT)
    for tree in trees(built):
        assert not holds_value(render_statement(tree, "duckdb").sql, "EU")


@pytest.mark.parametrize("name", list(UNDER_ACCOUNT))
def test_every_statement_under_a_condition_on_account_reads_the_column_the_condition_names(
    sql_env, name
):
    # No statement (total, data_through, page, counts) skips it
    built = sql_env.build(UNDER_ACCOUNT[name], view=ON_ACCOUNT)
    for tree in trees(built):
        assert "region" in physical_lineage(tree).get("pigeon.accounts", frozenset())


@pytest.mark.parametrize("name", list(UNDER_USER))
def test_every_statement_under_a_condition_on_user_carries_parameters_and_not_the_value(
    sql_env, name
):
    built = sql_env.build(UNDER_USER[name], view=ON_USER)
    for tree in trees(built):
        rendered = render_statement(tree, "duckdb")
        assert rendered.parameters != ()
        assert not holds_value(rendered.sql, "US")


def test_a_condition_with_a_list_of_values_writes_none_of_them(sql_env):
    # "A list is matched with in"; "two regions become a list"
    view = CallerView(
        row_conditions={
            "account": RowCondition(where="region = :region", params={"region": ["EU", "APAC"]})
        }
    )
    built = sql_env.build({"metrics": ["sms_cost"]}, view=view)
    for tree in trees(built):
        rendered = render_statement(tree, "duckdb")
        assert rendered.parameters != ()
        assert not holds_value(rendered.sql, "EU")
        assert not holds_value(rendered.sql, "APAC")


def test_the_same_call_with_no_view_carries_no_parameters(sql_env):
    built = sql_env.build({"metrics": ["sms_sent"], "by": ["account"]})
    for tree in trees(built):
        assert render_statement(tree, "duckdb").parameters == ()


def test_lineage_under_a_condition_on_account_lists_the_column_it_reads(sql_env):
    lineage = call_lineage(
        sql_env.build({"metrics": ["sms_sent"], "by": ["account"]}, view=ON_ACCOUNT)
    )
    assert "region" in lineage.tables_read["pigeon.accounts"]
    assert "region" in lineage.physical_lineage["sms_sent"]["pigeon.accounts"]


def test_lineage_under_a_condition_on_user_lists_the_column_it_reads(sql_env):
    lineage = call_lineage(sql_env.build({"metrics": ["emails_sent"]}, view=ON_USER))
    assert "country" in lineage.tables_read["pigeon.users"]
    assert "country" in lineage.physical_lineage["emails_sent"]["pigeon.users"]


# ---------------------------------------------------------------- PostgreSQL binds
@pytest.mark.parametrize("name", list(UNDER_ACCOUNT))
def test_on_postgresql_every_statement_under_a_condition_carries_parameters_and_never_the_value(
    sql_env, name
):
    built = sql_env.build(UNDER_ACCOUNT[name], warehouse="postgres", view=ON_ACCOUNT)
    for tree in trees(built):
        rendered = render_statement(tree, "postgres")
        assert rendered.parameters != ()
        assert not holds_value(rendered.sql, "EU")


def test_on_postgresql_a_statement_under_a_condition_reads_the_column_the_condition_names(sql_env):
    built = sql_env.build(
        {"metrics": ["sms_sent"], "by": ["account"]}, warehouse="postgres", view=ON_ACCOUNT
    )
    for tree in trees(built):
        assert "region" in physical_lineage(tree).get("pigeon.accounts", frozenset())


# ---------------------------------------------------------------- placeholders come from the slots
NOW = dt.datetime(2026, 7, 1, 12, 0, tzinfo=dt.UTC)
BINDING = ("duckdb", "postgres")
TENANT = uuid.UUID("3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c")
SMS_BY_ACCOUNT = {"metrics": ["sms_sent"], "by": ["account"]}


def placeholders(tree, warehouse: str = "duckdb") -> list[tuple]:
    """Each placeholder of the rendered text, in its order, as (attribute, type, index)."""
    return [(s.attribute, s.type, s.index) for s in render_statement(tree, warehouse).parameters]


def on_account(where: str, params: dict) -> CallerView:
    return CallerView(row_conditions={"account": RowCondition(where=where, params=params)})


@pytest.mark.parametrize("warehouse", BINDING)
@pytest.mark.parametrize("name", list(UNDER_ACCOUNT))
def test_every_placeholder_of_every_statement_is_the_one_slot_of_the_one_value(
    sql_env, name, warehouse
):
    # one condition, on account, with one parameter and one value: the slot rc0_0, of type string
    built = sql_env.build(UNDER_ACCOUNT[name], warehouse=warehouse, view=ON_ACCOUNT)
    for tree in trees(built):
        assert set(placeholders(tree, warehouse)) == {("rc0_0", "string", None)}


@pytest.mark.parametrize("warehouse", BINDING)
def test_a_list_is_one_placeholder_per_item_in_item_order(sql_env, warehouse):
    view = on_account("region = :region", {"region": ["EU", "APAC", "NA"]})
    built = sql_env.build({"metrics": ["sms_cost"]}, warehouse=warehouse, view=view)
    one_read = [("rc0_0", "string", 0), ("rc0_0", "string", 1), ("rc0_0", "string", 2)]
    for tree in trees(built):
        found = placeholders(tree, warehouse)
        assert found and len(found) % 3 == 0
        assert found == one_read * (len(found) // 3)


@pytest.mark.parametrize("warehouse", BINDING)
@pytest.mark.parametrize(
    "value, slot_type",
    [
        ("Atlantis-7c1e", "string"),
        (918273645, "integer"),
        (True, "boolean"),
        (TENANT, "uuid"),
        (str(TENANT), "string"),
    ],
    ids=["str", "int", "bool", "uuid", "str_that_looks_like_a_uuid"],
)
def test_a_placeholder_has_the_type_of_its_value_and_the_text_never_holds_the_value(
    sql_env, value, slot_type, warehouse
):
    built = sql_env.build(
        SMS_BY_ACCOUNT, warehouse=warehouse, view=on_account("account_id = :v", {"v": value})
    )
    for tree in trees(built):
        rendered = render_statement(tree, warehouse)
        assert {(s.attribute, s.type, s.index) for s in rendered.parameters} == {
            ("rc0_0", slot_type, None)
        }
        if not isinstance(value, bool):
            assert str(value) not in rendered.sql


@pytest.mark.parametrize("warehouse", BINDING)
def test_two_conditions_keep_their_own_slots_in_one_statement(sql_env, warehouse):
    view = CallerView(
        row_conditions={
            "user": RowCondition(where="country = :country", params={"country": "US"}),
            "account": RowCondition(where="region = :region", params={"region": ["EU", "APAC"]}),
        }
    )
    built = sql_env.build({"metrics": ["emails_sent"]}, warehouse=warehouse, view=view)
    for tree in trees(built):
        assert set(placeholders(tree, warehouse)) == {
            ("rc0_0", "string", 0),
            ("rc0_0", "string", 1),
            ("rc1_0", "string", None),
        }


def _with_slots(bound, slots_for_condition):
    return dataclasses.replace(
        bound, conditions=tuple(slots_for_condition(c) for c in bound.conditions)
    )


NO_SLOTS = {
    "an_empty_mapping": lambda c: dataclasses.replace(c, slots={}),
    "the_four_fields_alone": lambda c: TableCondition(c.model, c.entity, c.way, c.where),
    "an_empty_tuple": lambda c: dataclasses.replace(c, slots={name: () for name in c.slots}),
    "slots_under_another_name": lambda c: dataclasses.replace(
        c, slots={"another_" + name: slots for name, slots in c.slots.items()}
    ),
}


@pytest.mark.parametrize("how", list(NO_SLOTS))
@pytest.mark.parametrize(
    "call",
    [SMS_BY_ACCOUNT, {"metrics": ["emails_sent"], "by": ["account.plan"]}],
    ids=["key_only", "lookup"],
)
def test_a_parameter_with_no_slots_is_refused_as_unsupported_never_guessed_and_nothing_is_raised(
    sql_env, call, how
):
    stripped = _with_slots(sql_env.bound(call, ON_ACCOUNT), NO_SLOTS[how])
    out = build_statements(sql_env.package(), sql_env.route(call), now=NOW, view=stripped)
    assert isinstance(out, Refusal)
    assert (out.verdict, out.reason) == ("not_available", "unsupported")
    assert out.message.strip() and not holds_value(out.message, "EU")


def test_the_builder_lowers_a_parameter_from_the_slots_it_is_given_and_makes_none_itself(sql_env):
    def renamed(c):
        return dataclasses.replace(
            c,
            slots={
                name: tuple(
                    type(s)(attribute="zz_given", type=s.type, index=s.index) for s in slots
                )
                for name, slots in c.slots.items()
            },
        )

    given = _with_slots(sql_env.bound(SMS_BY_ACCOUNT, ON_ACCOUNT), renamed)
    built = build_statements(sql_env.package(), sql_env.route(SMS_BY_ACCOUNT), now=NOW, view=given)
    assert isinstance(built, StatementSet)
    for tree in trees(built):
        assert set(placeholders(tree)) == {("zz_given", "string", None)}
