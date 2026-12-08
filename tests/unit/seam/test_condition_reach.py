"""condition_reach: does a model reach a filtered entity, and by which way.

- A table reaches a filtered entity E by its own plain key of E, or along `->` links from the many
  side to the one side. A role key never carries a condition; nothing is read backwards.
- The way a condition takes is the package's, never the caller's: the `routes` line for that table and E when
  it uses only plain links, else the single plain way. With several plain ways and no such line, or a line that
  ends with `as <role>`, the table does not reach E for the condition (cause `no_single_way`).
- `shared: true` is read only for a table that cannot reach; the view's `shared="none"` treats no
  model as shared. ConditionReach.shared is "the model is shared: true and the view accepts shared";
  `cause` is set only when the model neither reaches nor is shared.
- Pigeon's table: under a condition on account every model reaches, `email_sends` by `through user`;
  under a condition on user only `users` and `email_sends` reach, the other four give
  `cannot_reach`."""

from __future__ import annotations

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.routing import EntityWay, Hop
from semantic_rails.seam import ConditionReach, condition_reach

MODELS = ["accounts", "users", "campaigns", "sms_sends", "credit_balances_daily", "email_sends"]

THROUGH_USER = EntityWay(
    "email_sends",
    "account",
    (
        Hop("user", "user", "own_key", "email_sends", ("sender_user_id",), False),
        Hop("account", "account", "many_to_one", "users", ("account_id",), False),
    ),
)


def own_key(model: str, entity: str, column: str) -> EntityWay:
    return EntityWay(model, entity, (Hop(entity, entity, "own_key", model, (column,), False),))


ACCOUNT_WAYS = {
    "users": own_key("users", "account", "account_id"),
    "campaigns": own_key("campaigns", "account", "account_id"),
    "sms_sends": own_key("sms_sends", "account", "account_id"),
    "credit_balances_daily": own_key("credit_balances_daily", "account", "account_id"),
    "email_sends": THROUGH_USER,
}


def account_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})},
        **kw,
    )


def user_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})},
        **kw,
    )


# ------------------------------------------------------------------ the Pigeon table, condition on account


@pytest.mark.parametrize("model", MODELS)
def test_every_pigeon_model_reaches_account(pigeon, account_view, model):
    cell = condition_reach(pigeon, model, "account", account_view)
    assert isinstance(cell, ConditionReach)
    assert (cell.model, cell.entity) == (model, "account")
    assert cell.reaches is True
    assert cell.cause is None
    assert cell.way is not None


@pytest.mark.parametrize("model", sorted(ACCOUNT_WAYS))
def test_the_way_each_pigeon_model_takes_to_account(pigeon, account_view, model):
    assert condition_reach(pigeon, model, "account", account_view).way == ACCOUNT_WAYS[model]


def test_email_sends_reaches_account_by_the_package_route_through_user(pigeon, account_view):
    way = condition_reach(pigeon, "email_sends", "account", account_view).way
    assert way == THROUGH_USER
    assert [h.name for h in way.hops] == ["user", "account"]


def test_accounts_is_its_own_table_under_a_condition_on_account(pigeon, account_view):
    way = condition_reach(pigeon, "accounts", "account", account_view).way
    assert (way.model, way.entity) == ("accounts", "account")
    assert len(way.hops) == 1
    hop = way.hops[0]
    assert (hop.entity, hop.kind, hop.model, hop.columns, hop.dated) == (
        "account",
        "own_key",
        "accounts",
        ("account_id",),
        False,
    )


@pytest.mark.parametrize("model", MODELS)
def test_no_pigeon_model_is_shared(pigeon, account_view, model):
    assert condition_reach(pigeon, model, "account", account_view).shared is False


# ------------------------------------------------------------------ the Pigeon table, condition on user


@pytest.mark.parametrize("model, column", [("users", "user_id"), ("email_sends", "sender_user_id")])
def test_users_and_email_sends_reach_user_by_their_own_key(pigeon, user_view, model, column):
    cell = condition_reach(pigeon, model, "user", user_view)
    assert cell.reaches is True
    assert cell.cause is None
    assert len(cell.way.hops) == 1
    hop = cell.way.hops[0]
    assert (hop.entity, hop.kind, hop.model, hop.columns) == ("user", "own_key", model, (column,))


def test_email_sends_reaches_user_by_its_own_key_alone(pigeon, user_view):
    assert condition_reach(pigeon, "email_sends", "user", user_view).way == own_key(
        "email_sends", "user", "sender_user_id"
    )


@pytest.mark.parametrize("model", ["accounts", "campaigns", "sms_sends", "credit_balances_daily"])
def test_the_other_four_models_cannot_reach_user(pigeon, user_view, model):
    cell = condition_reach(pigeon, model, "user", user_view)
    assert (cell.model, cell.entity) == (model, "user")
    assert cell.reaches is False
    assert cell.way is None
    assert cell.shared is False
    assert cell.cause == "cannot_reach"


def test_accounts_does_not_reach_user_through_its_role_keys(pigeon, user_view):
    """accounts holds owner_user_id and billing_user_id as roles: a role key never carries a condition."""
    cell = condition_reach(pigeon, "accounts", "user", user_view)
    assert cell.reaches is False
    assert cell.cause == "cannot_reach"


def test_a_routes_line_that_ends_with_a_role_never_carries_a_condition(
    pigeon_owner_route, user_view
):
    cell = condition_reach(pigeon_owner_route, "accounts", "user", user_view)
    assert cell.reaches is False
    assert cell.way is None
    assert cell.shared is False
    assert cell.cause == "no_single_way"


# ------------------------------------------------------------------ a condition on campaign


def campaign_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={
            "campaign": RowCondition(where="channel = :channel", params={"channel": "email"})
        },
        **kw,
    )


@pytest.mark.parametrize("model", ["accounts", "sms_sends", "credit_balances_daily"])
def test_a_model_with_no_plain_way_to_campaign_cannot_reach_it(pigeon, model):
    """No plain way to campaign from these three; any(campaign) is a reading by name only."""
    cell = condition_reach(pigeon, model, "campaign", campaign_condition())
    assert (cell.reaches, cell.way, cell.shared, cell.cause) == (False, None, False, "cannot_reach")


@pytest.mark.parametrize(
    "model, column", [("campaigns", "campaign_id"), ("email_sends", "campaign_id")]
)
def test_campaigns_and_email_sends_reach_campaign_by_their_own_key(pigeon, model, column):
    cell = condition_reach(pigeon, model, "campaign", campaign_condition())
    assert cell.reaches is True
    assert cell.cause is None
    assert cell.way == own_key(model, "campaign", column)


# ------------------------------------------------------------------ the package's way, never the view's


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(
    "other",
    [
        account_condition(hidden_names=frozenset({"sms_cost", "account.region"})),
        account_condition(sees_sql=False),
        account_condition(shared="none"),
    ],
    ids=["hidden_names", "no_sql", "shared_none"],
)
def test_hidden_names_sees_sql_and_shared_none_do_not_change_a_reaching_way(
    pigeon, account_view, other, model
):
    assert condition_reach(pigeon, model, "account", other) == condition_reach(
        pigeon, model, "account", account_view
    )


def test_the_same_question_gives_the_same_answer_twice(pigeon, account_view):
    first = [condition_reach(pigeon, m, "account", account_view) for m in MODELS]
    second = [condition_reach(pigeon, m, "account", account_view) for m in reversed(MODELS)]
    assert first == list(reversed(second))


# ------------------------------------------------------------------ no single way


def test_without_the_routes_line_email_sends_has_no_single_way_to_account(
    pigeon_no_routes, account_view
):
    cell = condition_reach(pigeon_no_routes, "email_sends", "account", account_view)
    assert cell.reaches is False
    assert cell.way is None
    assert cell.shared is False
    assert cell.cause == "no_single_way"


@pytest.mark.parametrize(
    "model", ["accounts", "users", "campaigns", "sms_sends", "credit_balances_daily"]
)
def test_without_the_routes_line_the_models_with_one_way_still_reach_account(
    pigeon_no_routes, account_view, model
):
    cell = condition_reach(pigeon_no_routes, model, "account", account_view)
    assert cell.reaches is True
    assert cell.cause is None


def test_without_the_routes_line_email_sends_still_reaches_user_by_its_own_key(
    pigeon_no_routes, user_view
):
    cell = condition_reach(pigeon_no_routes, "email_sends", "user", user_view)
    assert cell.reaches is True
    assert cell.way == own_key("email_sends", "user", "sender_user_id")


def test_a_way_through_a_dated_link_does_not_reach(pigeon_users_dated, account_view):
    """Users has valid:, so user -> account is a dated link; email_sends' only way to account (the
    route through user) crosses it, and does not reach under a condition."""
    cell = condition_reach(pigeon_users_dated, "email_sends", "account", account_view)
    assert cell.reaches is False
    assert cell.way is None
    assert cell.cause == "no_single_way"


def test_a_way_by_a_models_own_plain_key_is_not_touched_by_a_dated_table_elsewhere(
    pigeon_users_dated, account_view
):
    cell = condition_reach(pigeon_users_dated, "sms_sends", "account", account_view)
    assert cell.reaches is True
    assert cell.way == own_key("sms_sends", "account", "account_id")


# ------------------------------------------------------------------ shared only tightens


def test_a_shared_model_that_cannot_reach_counts_as_shared_when_the_view_accepts(pigeon_sms_shared):
    cell = condition_reach(pigeon_sms_shared, "sms_sends", "user", user_condition(shared="accept"))
    assert cell.reaches is False
    assert cell.way is None
    assert cell.shared is True
    assert cell.cause is None


def test_a_shared_model_that_cannot_reach_is_cannot_reach_when_the_view_says_none(
    pigeon_sms_shared,
):
    cell = condition_reach(pigeon_sms_shared, "sms_sends", "user", user_condition(shared="none"))
    assert cell.reaches is False
    assert cell.shared is False
    assert cell.cause == "cannot_reach"


@pytest.mark.parametrize("shared", ["accept", "none"])
def test_a_shared_model_that_reaches_is_still_read_by_its_way(pigeon_sms_shared, shared):
    cell = condition_reach(
        pigeon_sms_shared, "sms_sends", "account", account_condition(shared=shared)
    )
    assert cell.reaches is True
    assert cell.way == own_key("sms_sends", "account", "account_id")
    assert cell.cause is None


@pytest.mark.parametrize("model", ["accounts", "campaigns", "credit_balances_daily"])
def test_marking_one_model_shared_changes_no_other_model(pigeon_sms_shared, model):
    cell = condition_reach(pigeon_sms_shared, model, "user", user_condition())
    assert cell.shared is False
    assert cell.cause == "cannot_reach"
