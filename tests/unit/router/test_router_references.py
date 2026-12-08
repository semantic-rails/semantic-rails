"""The router: `resolve_reference`.

Holds: a prefix chooses (`user.account.plan` and `campaign.account.plan` from `email_sends` give two
different ways, each `caller_chain`); own key wins (a key-only reading from a model that holds the
plain key has one `own_key` hop and `supplier` is that model); `any()` is for `by` only (in `where`
it is an `invalid_request` refusal); the short form `any(user)` refused from `email_sends` with the
plain name and the long form offered; a `Reading` or a typed `Refusal` for every reference at every
place, never an exception; the same answer twice."""

from __future__ import annotations

import dataclasses

import pytest

from semantic_rails.refusal import Refusal
from semantic_rails.routing import EntityWay, Hop, Reading, resolve_reference

THROUGH_USER = EntityWay(
    "email_sends",
    "account",
    (
        Hop("user", "user", "own_key", "email_sends", ("sender_user_id",), False),
        Hop("account", "account", "many_to_one", "users", ("account_id",), False),
    ),
)
THROUGH_CAMPAIGN = EntityWay(
    "email_sends",
    "account",
    (
        Hop("campaign", "campaign", "own_key", "email_sends", ("campaign_id",), False),
        Hop("account", "account", "many_to_one", "campaigns", ("account_id",), False),
    ),
)
BOTH = {THROUGH_USER, THROUGH_CAMPAIGN}

PLACES = ("by", "where", "for", "measure", "per", "clock")
PIGEON_MODELS = (
    "accounts",
    "users",
    "campaigns",
    "email_sends",
    "sms_sends",
    "credit_balances_daily",
)
REFERENCES = (
    "account",
    "user",
    "campaign",
    "account.plan",
    "user.account.plan",
    "campaign.account.plan",
    "owner.country",
    "billing.country",
    "account.owner.country",
    "user.account.owner.country",
    "any(user).country",
    "account.any(user).country",
    "any(campaign).channel",
    "user.country",
    "campaign.channel",
    "status",
    "segments",
    "sent_at",
    "created_at",
    "plan",
    "country",
    "campaigns.channel",
    "hours_to_first_email",
    "any(owner).country",
)


def _reading(pkg, model, text, build, place="by") -> Reading:
    got = resolve_reference(pkg, model, build.ref(text), place=place)
    assert isinstance(got, Reading), got
    return got


def _refusal(pkg, model, text, build, place="by") -> Refusal:
    got = resolve_reference(pkg, model, build.ref(text), place=place)
    assert isinstance(got, Refusal), got
    return got


# ---------------------------------------------------------------- a prefix chooses
@pytest.mark.parametrize(
    "text,way", [("user.account.plan", THROUGH_USER), ("campaign.account.plan", THROUGH_CAMPAIGN)]
)
def test_a_prefix_chooses_the_way_to_an_attribute(pigeon, build, text, way):
    got = _reading(pigeon, "email_sends", text, build)
    assert dataclasses.replace(got, ways=()) == Reading(
        reference=text,
        name=text,
        place="by",
        reads="attribute",
        entity="account",
        attribute="plan",
        way=way,
        chosen_by="caller_chain",
        ways=(),
        supplier="accounts",
        columns=("plan",),
        overlapping=False,
    )


def test_the_two_prefixes_give_two_different_ways(pigeon, build):
    a = _reading(pigeon, "email_sends", "user.account.plan", build)
    b = _reading(pigeon, "email_sends", "campaign.account.plan", build)
    assert a.way != b.way
    assert a.chosen_by == b.chosen_by == "caller_chain"


def test_a_reading_lists_every_plain_way_to_its_entity(pigeon, build):
    assert set(_reading(pigeon, "email_sends", "campaign.account.plan", build).ways) == BOTH


def test_with_no_prefix_the_package_route_is_used(pigeon, build):
    got = _reading(pigeon, "email_sends", "account.plan", build)
    assert (got.way, got.chosen_by, got.supplier, got.columns) == (
        THROUGH_USER,
        "package_route",
        "accounts",
        ("plan",),
    )


def test_with_no_prefix_and_no_route_two_ways_is_more_than_one_meaning(pigeon_no_routes, build):
    got = _refusal(pigeon_no_routes, "email_sends", "account.plan", build)
    assert got.verdict == "more_than_one_meaning"


# ---------------------------------------------------------------- own key wins
@pytest.mark.parametrize(
    "model,text,column",
    [
        ("email_sends", "user", "sender_user_id"),
        ("email_sends", "campaign", "campaign_id"),
        ("sms_sends", "account", "account_id"),
        ("users", "account", "account_id"),
        ("credit_balances_daily", "account", "account_id"),
    ],
)
@pytest.mark.parametrize("place", ["by", "for", "measure"])
def test_a_key_only_read_of_a_held_key_reads_that_model_alone(
    pigeon, build, model, text, column, place
):
    own = EntityWay(model, text, (Hop(text, text, "own_key", model, (column,), False),))
    assert _reading(pigeon, model, text, build, place) == Reading(
        reference=text,
        name=text,
        place=place,
        reads="key",
        entity=text,
        attribute=None,
        way=own,
        chosen_by="own_key",
        ways=(own,),
        supplier=model,
        columns=(column,),
        overlapping=False,
    )


def test_a_key_only_read_along_a_way_reads_the_nearest_model_carrying_the_key(pigeon, build):
    # email_sends by account reads users for the key; the account list is not read
    got = _reading(pigeon, "email_sends", "account", build)
    assert (
        got.reads,
        got.entity,
        got.attribute,
        got.way,
        got.chosen_by,
        got.supplier,
        got.columns,
    ) == ("key", "account", None, THROUGH_USER, "package_route", "users", ("account_id",))


def test_a_key_only_read_of_an_entity_with_no_table_works(pigeon_no_accounts, build):
    got = _reading(pigeon_no_accounts, "sms_sends", "account", build)
    assert (got.reads, got.chosen_by, got.supplier) == ("key", "own_key", "sms_sends")


# ---------------------------------------------------------------- what a measure counts
def test_a_measures_own_entity_uses_the_package_route(pigeon, build):
    got = _reading(pigeon, "email_sends", "account", build, place="measure")
    assert (got.way, got.chosen_by) == (THROUGH_USER, "package_route")


def test_a_measure_prefix_pins_another_way(pigeon, build):
    got = _reading(pigeon, "email_sends", "campaign.account", build, place="measure")
    assert (got.reads, got.entity, got.way, got.chosen_by, got.supplier) == (
        "key",
        "account",
        THROUGH_CAMPAIGN,
        "measure_prefix",
        "campaigns",
    )


# ---------------------------------------------------------------- attributes, dimensions, clocks
def test_an_attribute_is_read_from_the_entitys_primary_table(pigeon, build):
    got = _reading(pigeon, "email_sends", "campaign.channel", build)
    assert (got.reads, got.entity, got.attribute, got.supplier, got.columns, got.chosen_by) == (
        "attribute",
        "campaign",
        "channel",
        "campaigns",
        ("channel",),
        "own_key",
    )


def test_a_dimension_of_the_counted_table_reads_its_own_column(pigeon, build):
    got = _reading(pigeon, "email_sends", "status", build)
    assert (got.reads, got.entity, got.way, got.supplier, got.columns, got.overlapping) == (
        "dimension",
        None,
        None,
        "email_sends",
        ("status",),
        False,
    )


def test_a_clock_of_the_counted_table_is_read_as_a_clock(pigeon, build):
    got = _reading(pigeon, "email_sends", "sent_at", build, place="clock")
    assert (got.reads, got.supplier, got.columns, got.way) == (
        "clock",
        "email_sends",
        ("sent_at",),
        None,
    )


def test_a_reading_echoes_the_place_it_was_asked_at(pigeon, build):
    for place in ("by", "where", "for"):
        assert _reading(pigeon, "email_sends", "account.plan", build, place).place == place


def test_a_key_on_a_derived_column_reads_the_derived_column(key_shapes, build):
    got = _reading(key_shapes, "matches", "slot", build)
    assert (got.reads, got.chosen_by, got.supplier) == ("key", "own_key", "matches")
    assert [h.columns for h in got.way.hops] == [("slot_key",)]


# ---------------------------------------------------------------- roles
def test_a_tables_own_role_is_read_when_named(pigeon, build):
    role = EntityWay(
        "accounts", "user", (Hop("owner", "user", "role", "accounts", ("owner_user_id",), False),)
    )
    assert _reading(pigeon, "accounts", "owner.country", build) == Reading(
        reference="owner.country",
        name="owner.country",
        place="by",
        reads="attribute",
        entity="user",
        attribute="country",
        way=role,
        chosen_by="caller_chain",
        ways=(),
        supplier="users",
        columns=("country",),
        overlapping=False,
    )


@pytest.mark.parametrize(
    "role,column", [("owner", "owner_user_id"), ("billing", "billing_user_id")]
)
def test_a_role_of_a_reached_entity_starts_from_the_way_to_that_entity(pigeon, build, role, column):
    got = _reading(pigeon, "sms_sends", f"{role}.country", build)
    assert [(h.name, h.kind, h.model, h.columns) for h in got.way.hops] == [
        ("account", "own_key", "sms_sends", ("account_id",)),
        (role, "role", "accounts", (column,)),
    ]


def test_a_role_follows_the_way_rule_4_picks_to_its_table(pigeon, build):
    got = _reading(pigeon, "email_sends", "owner.country", build)
    assert [(h.name, h.kind) for h in got.way.hops] == [
        ("user", "own_key"),
        ("account", "many_to_one"),
        ("owner", "role"),
    ]


def test_a_chain_written_in_full_may_land_again_on_an_entity_it_passed(pigeon, build):
    got = _reading(pigeon, "email_sends", "user.account.owner.country", build)
    assert [h.entity for h in got.way.hops] == ["user", "account", "user"]
    assert got.chosen_by == "caller_chain"


def test_a_short_role_name_two_reachable_entities_have_is_more_than_one_meaning(two_starts, build):
    got = _refusal(two_starts, "events", "owner.country", build)
    assert got.verdict == "more_than_one_meaning" and got.reason is None
    assert sorted(o.send["by"][0] for o in got.options) == [
        "account.owner.country",
        "team.owner.country",
    ]


@pytest.mark.parametrize(
    "text,hops",
    [
        ("owner.country", [("owner", "role", "tickets", ("assignee_user_id",))]),
        (
            "account.owner.country",
            [
                ("account", "own_key", "tickets", ("account_id",)),
                ("owner", "role", "accounts", ("owner_user_id",)),
            ],
        ),
    ],
)
def test_a_tables_own_role_wins_the_short_name_and_the_reached_role_takes_the_long(
    two_starts, build, text, hops
):
    got = _reading(two_starts, "tickets", text, build)
    assert [(h.name, h.kind, h.model, h.columns) for h in got.way.hops] == hops


def test_the_long_role_name_resolves_where_the_short_one_has_two_meanings(two_starts, build):
    got = _reading(two_starts, "events", "account.owner.country", build)
    assert [(h.name, h.kind) for h in got.way.hops] == [("account", "own_key"), ("owner", "role")]


def test_a_role_without_its_name_is_never_used(pigeon, build):
    got = _refusal(pigeon, "accounts", "user.country", build)
    assert (got.verdict, got.reason) == ("not_available", "no_route")


# ---------------------------------------------------------------- any()
def test_any_in_by_reads_members_by_name_in_its_long_form(pigeon, build):
    got = _reading(pigeon, "accounts", "any(user).country", build)
    assert (
        got.name,
        got.reads,
        got.entity,
        got.attribute,
        got.supplier,
        got.columns,
        got.overlapping,
    ) == ("account.any(user).country", "attribute", "user", "country", "users", ("country",), True)
    assert got.way.hops[-1].kind == "any"


def test_any_across_a_bridge_reads_the_far_side(bridge, build):
    got = _reading(bridge, "accounts", "any(tag).tag_name", build)
    assert (got.name, got.entity, got.supplier, got.overlapping) == (
        "account.any(tag).tag_name",
        "tag",
        "tags",
        True,
    )


def test_any_never_starts_from_a_role_a_routes_line_names(pigeon_role_routes, build):
    # "A default role on accounts, then members reached from an account: the role never sets the
    # start"
    got = _reading(pigeon_role_routes, "accounts", "any(user).country", build)
    assert "role" not in [h.kind for h in got.way.hops]
    assert got.name == "account.any(user).country"


def test_any_never_reads_a_role(pigeon, build):
    assert isinstance(
        resolve_reference(pigeon, "accounts", build.ref("any(owner).country"), place="by"), Refusal
    )


@pytest.mark.parametrize(
    "text,plain,long",
    [
        ("any(user).country", "user.country", "account.any(user).country"),
        ("any(campaign).channel", "campaign.channel", "account.any(campaign).channel"),
    ],
)
def test_any_short_form_of_an_entity_the_table_reaches_offers_plain_and_long_forms(
    pigeon, build, text, plain, long
):
    got = _refusal(pigeon, "email_sends", text, build)
    assert (got.verdict, got.reason, got.subject) == ("more_than_one_meaning", None, text)
    assert [(o.send, o.overlapping) for o in got.options] == [
        ({"by": [plain]}, False),
        ({"by": [long]}, True),
    ]


def test_any_that_could_hang_off_two_entities_lists_both_long_forms(two_starts, build):
    got = _refusal(two_starts, "events", "any(user).country", build)
    assert got.verdict == "more_than_one_meaning"
    assert sorted(o.send["by"][0] for o in got.options) == [
        "account.any(user).country",
        "team.any(user).country",
    ]
    assert all(o.overlapping for o in got.options)


def test_any_written_in_its_long_form_resolves_where_the_short_one_hangs_off_two(two_starts, build):
    got = _reading(two_starts, "events", "account.any(user).country", build)
    assert got.overlapping and got.name == "account.any(user).country"


@pytest.mark.parametrize("text", ["any(user).country", "account.any(user).country"])
def test_any_in_where_is_an_invalid_request(pigeon, build, text):
    got = _refusal(pigeon, "accounts", text, build, place="where")
    assert got.verdict == "invalid_request" and got.reason is None


# ---------------------------------------------------------------- call faults the router finds
@pytest.mark.parametrize(
    "model,text,place",
    [
        ("email_sends", "campaigns.channel", "by"),
        ("email_sends", "campaigns.channel", "where"),
        ("sms_sends", "credit_balances_daily.balance_date", "by"),
    ],
)
def test_a_model_name_where_an_entity_is_due_is_an_invalid_request(
    pigeon, build, model, text, place
):
    assert _refusal(pigeon, model, text, build, place).verdict == "invalid_request"


def test_an_attribute_of_an_entity_no_model_holds_is_not_defined(pigeon_no_accounts, build):
    got = _refusal(pigeon_no_accounts, "sms_sends", "account.plan", build)
    assert (got.verdict, got.reason, got.subject) == (
        "not_available",
        "not_defined",
        "account.plan",
    )


def test_a_reference_with_no_way_and_readings_by_name_is_no_route(pigeon, build):
    got = _refusal(pigeon, "sms_sends", "user", build)
    assert (got.verdict, got.reason) == ("not_available", "no_route")


# ---------------------------------------------------------------- never an exception; the same twice
@pytest.mark.parametrize("model", PIGEON_MODELS)
@pytest.mark.parametrize("place", PLACES)
def test_every_reference_at_every_place_gives_a_reading_or_a_refusal(pigeon, build, model, place):
    for text in REFERENCES:
        got = resolve_reference(pigeon, model, build.ref(text), place=place)
        assert isinstance(got, (Reading, Refusal)), (text, got)
        if isinstance(got, Reading):
            assert got.place == place
        else:
            assert got.verdict in ("more_than_one_meaning", "not_available", "invalid_request")
            assert (got.reason is not None) == (got.verdict == "not_available")


TABLES = ("email_sends", "sms_sends", "credit_balances_daily", "pigeon.")


def test_a_refusals_message_is_a_sentence_that_names_no_table(pigeon, build):
    # A test may check a sentence is not empty, names no table, and holds no Pydantic wording.
    # Tables whose name is also a measure or an English word (accounts, users, campaigns) are not
    # checked, nor a name the call itself wrote.
    for model in PIGEON_MODELS:
        for text in REFERENCES:
            got = resolve_reference(pigeon, model, build.ref(text), place="by")
            if isinstance(got, Refusal):
                assert got.message.strip()
                assert "Input should" not in got.message and "validation error" not in got.message
                assert not [t for t in TABLES if t in got.message and t not in text], (model, text)


def test_resolve_reference_gives_equal_answers_on_equal_arguments(pigeon, build):
    first = [resolve_reference(pigeon, "email_sends", build.ref(t), place="by") for t in REFERENCES]
    second = [
        resolve_reference(pigeon, "email_sends", build.ref(t), place="by")
        for t in reversed(REFERENCES)
    ]
    assert first == list(reversed(second))


def test_a_model_the_package_does_not_have_is_a_key_error(pigeon, build):
    with pytest.raises(KeyError):
        resolve_reference(pigeon, "no_such_model", build.ref("account"), place="by")
