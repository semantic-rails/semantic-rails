"""The router: the types that cross it."""

from __future__ import annotations

import dataclasses

import pytest
from pydantic import ValidationError

from semantic_rails.refusal import ByName, Option, Refusal, RoutingEntry, Way
from semantic_rails.routing import EntityWay, Hop, MomentRead, Reading, RoutedMeasure, WayChoice


def _through_user() -> EntityWay:
    return EntityWay(
        "email_sends",
        "account",
        (
            Hop("user", "user", "own_key", "email_sends", ("sender_user_id",), False),
            Hop("account", "account", "many_to_one", "users", ("account_id",), False),
        ),
    )


def test_way_choices_build():
    through_campaign = EntityWay(
        "email_sends",
        "account",
        (
            Hop("campaign", "campaign", "own_key", "email_sends", ("campaign_id",), False),
            Hop("account", "account", "many_to_one", "campaigns", ("account_id",), False),
        ),
    )
    row = WayChoice(
        "email_sends",
        "account",
        _through_user(),
        "package_route",
        (_through_user(), through_campaign),
        (),
        None,
    )
    assert row.way == _through_user()
    assert [h.name for h in row.way.hops] == ["user", "account"]


def test_any_refusal_builds_with_two_options():
    refusal = Refusal(
        "more_than_one_meaning",
        None,
        "any(user).country",
        "placeholder",
        options=(
            Option(send={"by": ["user.country"]}, means="x", overlapping=False),
            Option(send={"by": ["account.any(user).country"]}, means="y", overlapping=True),
        ),
    )
    assert [o.send for o in refusal.options] == [
        {"by": ["user.country"]},
        {"by": ["account.any(user).country"]},
    ]
    assert refusal.routing == () and refusal.errors == () and refusal.not_permitted is None


def test_a_ways_send_is_the_reference_as_text_and_never_a_call_fragment():
    # For a composed count a way's `send` "is the reference to write inside the brackets, in full:
    # `user.account`".
    way = Way(send="user.account", chain=["user", "account"], steps=["own key", "many to one"])
    assert way.model_dump(mode="json")["send"] == "user.account"
    with pytest.raises(ValidationError):
        Way(
            send={"metrics": [{"n": "count_distinct(user.account)"}]},
            chain=["user", "account"],
            steps=["own key", "many to one"],
        )
    option = Option(
        send={"metrics": [{"n": "count_distinct(user.account)"}]}, means="x", overlapping=False
    )
    assert option.send == {"metrics": [{"n": "count_distinct(user.account)"}]}


def test_routing_entry_dumps_the_drawn_keys_in_order():
    entry = RoutingEntry(
        measure="emails_sent",
        entity="account",
        asked_by="account.plan",
        used="user.account",
        chosen_by="package_route",
        ways=[
            Way(
                send="user.account.plan",
                chain=["user", "account"],
                steps=["own key", "many to one"],
            ),
            Way(
                send="campaign.account.plan",
                chain=["campaign", "account"],
                steps=["own key", "many to one"],
            ),
        ],
        by_name=[],
        to_set_one=None,
    )
    dumped = entry.model_dump(mode="json")
    assert list(dumped) == [
        "measure",
        "entity",
        "asked_by",
        "used",
        "chosen_by",
        "ways",
        "by_name",
        "to_set_one",
    ]
    assert list(dumped["ways"][0]) == ["send", "chain", "steps"]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(lambda: _through_user(), id="EntityWay"),
        pytest.param(lambda: _through_user().hops[0], id="Hop"),
        pytest.param(lambda: MomentRead("account.plan", "row_time", "sent_at"), id="MomentRead"),
        pytest.param(
            lambda: Refusal("not_available", "no_route", "user.country", "m"), id="Refusal"
        ),
    ],
)
def test_router_dataclasses_cannot_be_changed(value):
    built = value()
    field = dataclasses.fields(built)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(built, field, "changed")


@pytest.mark.parametrize(
    "model,kwargs",
    [
        pytest.param(ByName, dict(send="owner", kind="role", overlapping=False), id="ByName"),
        pytest.param(
            Way,
            dict(send=None, chain=["user", "account"], steps=["own key", "many to one"]),
            id="Way",
        ),
    ],
)
def test_reply_models_of_a_routing_refusal_are_frozen(model, kwargs):
    built = model(**kwargs)
    with pytest.raises(ValidationError):
        setattr(built, next(iter(kwargs)), "changed")


def test_by_name_kind_takes_only_role_or_any():
    with pytest.raises(ValidationError):
        ByName(send="owner", kind="link", overlapping=False)


def test_routing_entry_chosen_by_takes_only_the_five_words():
    with pytest.raises(ValidationError):
        RoutingEntry(
            measure="m",
            entity="e",
            asked_by="b",
            used=None,
            chosen_by="shortest",
            ways=[],
            by_name=[],
            to_set_one=None,
        )


def test_routed_measure_and_reading_build_by_position():
    reading = Reading(
        "account.plan",
        "account.plan",
        "by",
        "attribute",
        "account",
        "plan",
        _through_user(),
        "package_route",
        (_through_user(),),
        "accounts",
        ("plan",),
        False,
    )
    measure = RoutedMeasure(
        "emails_sent", "email_sends", "sent_at", "only_clock", True, (reading,), ()
    )
    assert measure.readings[0].supplier == "accounts"
    assert measure.moments == ()
