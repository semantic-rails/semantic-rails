"""bind_view: what each model a routed call reads is read through, once permit has passed.

The seam, entry function `bind_view`, returning a BoundView: `conditions` (every model the call
reads that reaches a filtered entity, as TableCondition), `unconditioned` (models read with no
condition: shared, or read only for attributes), `applied` (sorted entity names: the reply's
`caller_view.row_conditions_applied`). The caller's chain never chooses the way; fail closed ("for
emails_sent by account.plan [under a condition on user] it is None, and bind_view puts the account
model in unconditioned").

- the way a condition takes is the package's, never the caller's; on Pigeon `email_sends` is
  restricted by the sender's account (the route through user), whether the call groups by
  `account.plan` or by `campaign.account.plan`.
- Every table read that reaches E is read through E's condition; item 4: a table that cannot reach
  E, read only for attributes of visible rows, is read without a condition.
- `shared: true` never loosens a table that reaches; a shared table that cannot reach is read whole
  when the view accepts shared.
- `row_conditions_applied` is sorted, names the entities whose conditions restricted at least one
  table read, and is empty when the view had conditions but none applied.
- TableCondition.where is the parsed RowCondition.where, a Condition, which is the grammar's
  `parse(text, "row_condition")`; the way is the one condition_reach gives.
- On a warehouse that binds nothing (ClickHouse) a view with a row condition comes back from
  `bind_view` as a `Refusal`, `not_available`, `unsupported`, before anything is built; PostgreSQL
  binds, so `bind_view` gives there what it gives on DuckDB."""

from __future__ import annotations

import re
import uuid

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.grammar import parse
from semantic_rails.refusal import Refusal
from semantic_rails.routing import EntityWay, Hop
from semantic_rails.seam import BoundView, TableCondition, bind_view, condition_reach

THROUGH_USER = EntityWay(
    "email_sends",
    "account",
    (
        Hop("user", "user", "own_key", "email_sends", ("sender_user_id",), False),
        Hop("account", "account", "many_to_one", "users", ("account_id",), False),
    ),
)


def conditions_on(bound: BoundView, model: str) -> list[TableCondition]:
    return [c for c in bound.conditions if c.model == model]


def both_conditions(**kw) -> CallerView:
    return CallerView(
        row_conditions={
            "account": RowCondition(where="region = :region", params={"region": "EU"}),
            "user": RowCondition(where="country = :country", params={"country": "US"}),
        },
        **kw,
    )


def user_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})},
        **kw,
    )


# ------------------------------------------------------------------ the caller's chain never chooses the way


def test_email_sends_has_the_same_condition_whether_grouped_by_account_plan_or_campaign_account_plan(
    pigeon, routed, account_view
):
    a = bind_view(
        pigeon, routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan"]}), account_view
    )
    b = bind_view(
        pigeon,
        routed(pigeon, {"metrics": ["emails_sent"], "by": ["campaign.account.plan"]}),
        account_view,
    )
    assert conditions_on(a, "email_sends") == conditions_on(b, "email_sends")
    assert len(conditions_on(a, "email_sends")) == 1


@pytest.mark.parametrize(
    "by",
    [[], ["account.plan"], ["campaign.account.plan"], ["user.account.plan"]],
    ids=["no_by", "account_plan", "campaign_account_plan", "user_account_plan"],
)
def test_email_sends_is_read_through_the_package_route_to_account(pigeon, routed, account_view, by):
    bound = bind_view(pigeon, routed(pigeon, {"metrics": ["emails_sent"], "by": by}), account_view)
    [cond] = conditions_on(bound, "email_sends")
    assert (cond.entity, cond.way) == ("account", THROUGH_USER)


# ------------------------------------------------------------------ what a TableCondition holds


def test_a_table_condition_holds_the_parsed_row_condition(pigeon, routed, account_view):
    bound = bind_view(
        pigeon, routed(pigeon, {"metrics": ["sms_sent"], "by": ["account"]}), account_view
    )
    [cond] = conditions_on(bound, "sms_sends")
    assert cond.entity == "account"
    assert cond.where == parse("region = :region", "row_condition")


@pytest.mark.parametrize(
    "measure, model",
    [
        ("sms_sent", "sms_sends"),
        ("accounts", "accounts"),
        ("users", "users"),
        ("credit_balance", "credit_balances_daily"),
        ("emails_sent", "email_sends"),
    ],
)
def test_the_counted_model_is_read_through_the_way_condition_reach_gives(
    pigeon, routed, account_view, measure, model
):
    bound = bind_view(pigeon, routed(pigeon, {"metrics": [measure]}), account_view)
    [cond] = conditions_on(bound, model)
    assert cond.way == condition_reach(pigeon, model, "account", account_view).way
    assert model not in bound.unconditioned


def test_a_model_reaching_two_filtered_entities_carries_both_conditions(pigeon, routed):
    bound = bind_view(pigeon, routed(pigeon, {"metrics": ["emails_sent"]}), both_conditions())
    assert sorted(c.entity for c in conditions_on(bound, "email_sends")) == ["account", "user"]


# ------------------------------------------------------------------ fail closed: attributes only


def test_under_a_condition_on_user_the_account_model_read_for_its_plan_is_unconditioned(
    pigeon, routed, user_view
):
    bound = bind_view(
        pigeon, routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan"]}), user_view
    )
    assert "accounts" in bound.unconditioned
    assert conditions_on(bound, "accounts") == []
    [cond] = conditions_on(bound, "email_sends")
    assert cond.entity == "user"
    assert cond.way == condition_reach(pigeon, "email_sends", "user", user_view).way
    assert bound.applied == ("user",)


def test_under_a_condition_on_account_the_account_model_read_for_its_plan_is_conditioned(
    pigeon, routed, account_view
):
    bound = bind_view(
        pigeon, routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan"]}), account_view
    )
    assert "accounts" not in bound.unconditioned
    assert [c.entity for c in conditions_on(bound, "accounts")] == ["account"]


def test_no_model_is_both_conditioned_and_unconditioned(pigeon, routed, user_view):
    bound = bind_view(
        pigeon,
        routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan", "campaign.channel"]}),
        user_view,
    )
    assert {"accounts", "campaigns"} <= set(bound.unconditioned)
    assert not {c.model for c in bound.conditions} & set(bound.unconditioned)


def test_the_model_of_a_measure_inside_a_for_entry_is_read_through_the_condition(
    pigeon, routed, account_view
):
    """A measure inside a for entry is queried, so its table is read through the condition like the
    counted table."""
    bound = bind_view(
        pigeon,
        routed(pigeon, {"metrics": ["emails_sent"], "for": ["account with sms_sent > 1"]}),
        account_view,
    )
    [cond] = conditions_on(bound, "sms_sends")
    assert (cond.entity, cond.way) == (
        "account",
        condition_reach(pigeon, "sms_sends", "account", account_view).way,
    )
    assert "sms_sends" not in bound.unconditioned


# ------------------------------------------------------------------ applied


@pytest.mark.parametrize("measure", ["sms_sent", "accounts", "credit_balance", "emails_sent"])
def test_applied_names_the_condition_that_restricted_a_table(pigeon, routed, account_view, measure):
    assert bind_view(pigeon, routed(pigeon, {"metrics": [measure]}), account_view).applied == (
        "account",
    )


def test_applied_is_sorted(pigeon, routed):
    view = CallerView(
        row_conditions={
            "user": RowCondition(where="country = :country", params={"country": "US"}),
            "account": RowCondition(where="region = :region", params={"region": "EU"}),
        }
    )
    assert bind_view(pigeon, routed(pigeon, {"metrics": ["emails_sent"]}), view).applied == (
        "account",
        "user",
    )


@pytest.mark.parametrize(
    "view",
    [
        CallerView(),
        CallerView(hidden_names=frozenset({"sms_cost"})),
        CallerView(sees_sql=False),
        CallerView(shared="none"),
    ],
    ids=["empty", "hidden_only", "no_sql", "shared_none"],
)
def test_a_view_with_no_condition_binds_nothing(pigeon, routed, view):
    bound = bind_view(
        pigeon, routed(pigeon, {"metrics": ["emails_sent"], "by": ["account.plan"]}), view
    )
    assert bound.conditions == ()
    assert bound.applied == ()


# ------------------------------------------------------------------ shared


def test_a_shared_table_that_cannot_reach_is_unconditioned_and_applies_no_condition(
    pigeon_sms_shared, routed
):
    bound = bind_view(
        pigeon_sms_shared,
        routed(pigeon_sms_shared, {"metrics": ["sms_cost"]}),
        user_condition(shared="accept"),
    )
    assert "sms_sends" in bound.unconditioned
    assert conditions_on(bound, "sms_sends") == []
    assert bound.applied == ()


@pytest.mark.parametrize("shared", ["accept", "none"])
def test_a_shared_table_that_reaches_is_read_through_the_condition(
    pigeon_sms_shared, routed, shared
):
    view = CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})},
        shared=shared,
    )
    bound = bind_view(pigeon_sms_shared, routed(pigeon_sms_shared, {"metrics": ["sms_cost"]}), view)
    [cond] = conditions_on(bound, "sms_sends")
    assert cond.entity == "account"
    assert "sms_sends" not in bound.unconditioned
    assert bound.applied == ("account",)


# ------------------------------------------------------------------ slots: typed from the values

TENANT, OTHER_TENANT = (
    uuid.UUID("3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c"),
    uuid.UUID("a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"),
)
SMS_BY_ACCOUNT = {"metrics": ["sms_sent"], "by": ["account"]}


def slots_of(cond: TableCondition) -> dict[str, list[tuple]]:
    return {
        name: [(s.attribute, s.type, s.index) for s in slots] for name, slots in cond.slots.items()
    }


def on_account(where: str, params: dict) -> CallerView:
    return CallerView(row_conditions={"account": RowCondition(where=where, params=params)})


def test_a_single_value_has_one_slot_with_no_index(pigeon, routed, account_view):
    [cond] = conditions_on(
        bind_view(pigeon, routed(pigeon, SMS_BY_ACCOUNT), account_view), "sms_sends"
    )
    assert slots_of(cond) == {"region": [("rc0_0", "string", None)]}


@pytest.mark.parametrize(
    "value, slot_type",
    [
        ("EU", "string"),
        (7, "integer"),
        (0, "integer"),
        (1, "integer"),
        (True, "boolean"),
        (False, "boolean"),
        (TENANT, "uuid"),
        (str(TENANT), "string"),
    ],
    ids=[
        "str",
        "int",
        "int_zero",
        "int_one",
        "bool_true",
        "bool_false",
        "uuid",
        "str_that_looks_like_a_uuid",
    ],
)
def test_the_slot_type_is_the_values_own_python_type(pigeon, routed, value, slot_type):
    """bool is tested before int, so True is boolean and 1 is integer; a str is never read as a UUID."""
    view = on_account("account_id = :v", {"v": value})
    [cond] = conditions_on(bind_view(pigeon, routed(pigeon, SMS_BY_ACCOUNT), view), "sms_sends")
    assert slots_of(cond) == {"v": [("rc0_0", slot_type, None)]}


@pytest.mark.parametrize(
    "value, slot_type",
    [
        (["EU", "NA", "APAC"], "string"),
        ([7, 11], "integer"),
        ([TENANT, OTHER_TENANT], "uuid"),
        (["EU"], "string"),
    ],
    ids=["three_strings", "two_integers", "two_uuids", "one_string"],
)
def test_a_list_has_one_slot_per_item_indexed_from_0(pigeon, routed, value, slot_type):
    view = on_account("account_id = :v", {"v": value})
    [cond] = conditions_on(bind_view(pigeon, routed(pigeon, SMS_BY_ACCOUNT), view), "sms_sends")
    assert slots_of(cond) == {"v": [("rc0_0", slot_type, index) for index in range(len(value))]}


def test_a_slot_is_named_by_the_sorted_place_of_its_entity_and_of_its_parameter(pigeon, routed):
    """rc<i>_<j>: i by the view's row_conditions keys sorted, j by that condition's params keys sorted,
    whatever order the view, the condition or its params write them in."""
    view = CallerView(
        row_conditions={
            "user": RowCondition(
                where="role = :role and country = :country",
                params={"role": "admin", "country": "US"},
            ),
            "campaign": RowCondition(where="channel = :channel", params={"channel": "email"}),
            "account": RowCondition(
                where="region = :region and plan = :plan", params={"region": "EU", "plan": "pro"}
            ),
        }
    )
    bound = bind_view(pigeon, routed(pigeon, {"metrics": ["emails_sent"]}), view)
    assert {c.entity: slots_of(c) for c in conditions_on(bound, "email_sends")} == {
        "account": {"plan": [("rc0_0", "string", None)], "region": [("rc0_1", "string", None)]},
        "campaign": {"channel": [("rc1_0", "string", None)]},
        "user": {"country": [("rc2_0", "string", None)], "role": [("rc2_1", "string", None)]},
    }


def test_a_condition_has_the_same_slots_on_every_model_it_is_read_through(pigeon, routed):
    view = on_account("region = :region and plan = :plan", {"region": ["EU", "NA"], "plan": "pro"})
    bound = bind_view(
        pigeon,
        routed(pigeon, {"metrics": ["emails_sent", "sms_sent"], "by": ["account.plan"]}),
        view,
    )
    assert len({c.model for c in bound.conditions}) > 1
    for cond in bound.conditions:
        assert slots_of(cond) == {
            "plan": [("rc0_0", "string", None)],
            "region": [("rc0_1", "string", 0), ("rc0_1", "string", 1)],
        }, cond.model


def test_every_slot_name_is_a_valid_attribute_name(pigeon, routed):
    """ "It is valid under sql_preparation.ATTRIBUTE_NAME", that is [a-z][a-z0-9_]{0,63}; no dot."""
    bound = bind_view(pigeon, routed(pigeon, {"metrics": ["emails_sent"]}), both_conditions())
    attributes = [
        s.attribute for c in bound.conditions for slots in c.slots.values() for s in slots
    ]
    assert attributes
    assert all(re.fullmatch(r"[a-z][a-z0-9_]{0,63}", a) for a in attributes), attributes


def test_the_slots_of_a_bound_condition_cannot_be_changed(pigeon, routed, account_view):
    [cond] = conditions_on(
        bind_view(pigeon, routed(pigeon, SMS_BY_ACCOUNT), account_view), "sms_sends"
    )
    with pytest.raises(TypeError):
        cond.slots["region"] = ()  # type: ignore[index]


# ------------------------------------------------------------------ a warehouse that binds, and one that does not


@pytest.mark.parametrize(
    "call",
    [SMS_BY_ACCOUNT, {"metrics": ["emails_sent"], "by": ["account.plan"]}],
    ids=["key_only", "lookup"],
)
def test_on_postgresql_a_row_condition_binds_as_it_does_on_duckdb(
    pigeon, pigeon_postgres, routed, account_view, call
):
    """PostgreSQL binds parameters, so a row condition runs there as on DuckDB."""
    on_postgres = bind_view(pigeon_postgres, routed(pigeon_postgres, call), account_view)
    assert isinstance(on_postgres, BoundView)
    assert on_postgres == bind_view(pigeon, routed(pigeon, call), account_view)
    assert on_postgres.applied == ("account",)


def test_on_clickhouse_a_row_condition_is_refused_as_unsupported_and_nothing_is_bound(
    pigeon_clickhouse, routed
):
    """Refused by bind_view, as a Refusal, before any statement is built; ClickHouse is the warehouse
    that binds nothing. The sentence holds no value of the condition."""
    view = on_account("region = :region", {"region": "Zq7731secret"})
    out = bind_view(pigeon_clickhouse, routed(pigeon_clickhouse, SMS_BY_ACCOUNT), view)
    assert isinstance(out, Refusal)
    assert (out.verdict, out.reason) == ("not_available", "unsupported")
    assert out.message.strip() and "Zq7731secret" not in out.message


@pytest.mark.parametrize(
    "view",
    [CallerView(), CallerView(hidden_names=frozenset({"sms_cost"})), CallerView(sees_sql=False)],
    ids=["empty", "hidden_only", "no_sql"],
)
def test_on_clickhouse_a_view_with_no_row_condition_binds(pigeon_clickhouse, routed, view):
    """A view with hidden names only, or sees_sql false only, carries no row condition."""
    bound = bind_view(pigeon_clickhouse, routed(pigeon_clickhouse, SMS_BY_ACCOUNT), view)
    assert isinstance(bound, BoundView)
    assert (bound.conditions, bound.applied) == ((), ())


# ------------------------------------------------------------------ the same answer twice


def test_the_same_routed_call_and_view_bind_the_same_way_twice(pigeon, routed, account_view):
    call = {"metrics": ["emails_sent", "sms_sent"], "by": ["account.plan"]}
    assert bind_view(pigeon, routed(pigeon, call), account_view) == bind_view(
        pigeon, routed(pigeon, call), account_view
    )
