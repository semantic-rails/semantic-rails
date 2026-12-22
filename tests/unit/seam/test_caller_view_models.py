"""The seam's public models: CallerView and RowCondition, and the seam's three frozen dataclasses.

- Both models are Pydantic models, `extra="forbid"`, `frozen=True`, built by keyword
  (`RowCondition(where="region = :region", params={"region": "EU"})`); the defaults of the
  fields of CallerView; `shared` takes "accept" or "none" only, and `hidden_as` "not_permitted" or
  "not_defined", which a dump writes only when it is not the default; a parameter value is one of the
  types of `Value`, a list of them matched with "in"; Pydantic checks the view's structure when it
  is built.
- A model's JSON is its own dump, with keys in the order its fields are written.
- A cache keys on the view's JSON dump, so the dump reads back to the same view.
- A CallerView dumps deterministically, `hidden_names` sorted by a field serializer.
- The seam's internal types are frozen dataclasses."""

from __future__ import annotations

import dataclasses
import datetime as dt
import uuid
from decimal import Decimal

import pytest
from pydantic import ValidationError

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.routing import EntityWay, Hop
from semantic_rails.seam import BoundView, ConditionReach, TableCondition

REGION = RowCondition(where="region = :region", params={"region": "EU"})
TENANT = uuid.UUID("3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c")


def test_row_condition_is_built_by_keyword_and_keeps_its_where_and_params():
    assert REGION.where == "region = :region"
    assert REGION.params == {"region": "EU"}


def test_an_empty_caller_view_has_the_defaults():
    view = CallerView()
    assert view.hidden_names == frozenset()
    assert view.row_conditions == {}
    assert view.shared == "accept"
    assert view.sees_sql is True
    assert view.hidden_as == "not_permitted"


def test_caller_view_dumps_its_four_keys_in_the_drawn_order():
    view = CallerView(row_conditions={"account": REGION}, shared="none", sees_sql=False)
    dumped = view.model_dump(mode="json")
    assert list(dumped) == ["hidden_names", "row_conditions", "shared", "sees_sql"]
    assert dumped["row_conditions"] == {
        "account": {"where": "region = :region", "params": {"region": "EU"}}
    }
    assert dumped["shared"] == "none"
    assert dumped["sees_sql"] is False


def test_an_empty_caller_view_dumps_empty_values():
    assert CallerView().model_dump(mode="json") == {
        "hidden_names": [],
        "row_conditions": {},
        "shared": "accept",
        "sees_sql": True,
    }


def test_row_condition_dumps_where_then_params():
    assert list(REGION.model_dump(mode="json")) == ["where", "params"]


@pytest.mark.parametrize(
    "view",
    [
        CallerView(),
        CallerView(hidden_names=frozenset({"sms_cost", "account.region"})),
        CallerView(hidden_names=frozenset({"sms_cost"}), hidden_as="not_defined"),
        CallerView(
            row_conditions={
                "account": REGION,
                "user": RowCondition(where="country = :country", params={"country": "US"}),
            }
        ),
        CallerView(
            row_conditions={
                "account": RowCondition(where="region = :region", params={"region": ["EU", "NA"]})
            }
        ),
        CallerView(shared="none", sees_sql=False),
    ],
    ids=[
        "empty",
        "hidden",
        "hidden_as_not_defined",
        "two_conditions",
        "list_value",
        "shared_none_no_sql",
    ],
)
def test_a_caller_view_reads_back_from_its_json_dump(view):
    assert CallerView.model_validate(view.model_dump(mode="json")) == view


def test_hidden_names_given_as_a_list_are_held_as_a_frozenset():
    view = CallerView.model_validate({"hidden_names": ["sms_cost", "delivery_rate"]})
    assert isinstance(view.hidden_names, frozenset)
    assert view.hidden_names == frozenset({"sms_cost", "delivery_rate"})


def test_hidden_names_dump_sorted():
    # A field serializer on CallerView dumps hidden_names sorted
    names = ["sms_cost", "account.region", "delivery_rate", "user", "owner", "emails_sent"]
    view = CallerView(hidden_names=frozenset(names))
    assert view.model_dump(mode="json")["hidden_names"] == sorted(names)
    assert (
        view.model_dump_json()
        == CallerView(hidden_names=frozenset(reversed(names))).model_dump_json()
    )


@pytest.mark.parametrize(
    "model, data",
    [
        (CallerView, {"hidden": ["sms_cost"]}),
        (CallerView, {"row_filters": {}}),
        (CallerView, {"shared_models": ["sms_sends"]}),
        (CallerView, {"sees_sql": True, "roles": ["regional"]}),
        (
            RowCondition,
            {"where": "region = :region", "params": {"region": "EU"}, "entity": "account"},
        ),
    ],
    ids=["hidden", "row_filters", "shared_models", "roles", "row_condition_entity"],
)
def test_an_unknown_key_is_refused(model, data):
    with pytest.raises(ValidationError) as caught:
        model.model_validate(data)
    assert {e["type"] for e in caught.value.errors()} == {"extra_forbidden"}


@pytest.mark.parametrize("value", ["tighten", "override", "all", "", True, None])
def test_shared_takes_accept_or_none_only(value):
    with pytest.raises(ValidationError):
        CallerView.model_validate({"shared": value})


@pytest.mark.parametrize("value", ["accept", "none"])
def test_shared_accepts_its_two_words(value):
    assert CallerView(shared=value).shared == value


@pytest.mark.parametrize(
    "data",
    [{"where": "region = :region"}, {"params": {"region": "EU"}}, {}],
    ids=["no_params", "no_where", "neither"],
)
def test_row_condition_needs_where_and_params(data):
    with pytest.raises(ValidationError):
        RowCondition.model_validate(data)


# Scalar gains uuid.UUID; a float, a Decimal, a date, a datetime, a list of bool and a list of mixed
# types are faults check_view finds, "while the RowCondition model itself still takes them"
@pytest.mark.parametrize(
    "value",
    [
        "EU",
        7,
        1.5,
        True,
        dt.date(2026, 1, 1),
        dt.datetime(2026, 1, 1, 9, 30),
        Decimal("2.50"),
        ["EU", "NA"],
        [1, 2, 3],
        TENANT,
        [TENANT, uuid.UUID(int=7)],
        [True, False],
        ["EU", 7],
    ],
    ids=[
        "str",
        "int",
        "float",
        "bool",
        "date",
        "datetime",
        "decimal",
        "list_str",
        "list_int",
        "uuid",
        "list_uuid",
        "list_bool",
        "list_mixed",
    ],
)
def test_a_parameter_value_may_be_any_scalar_or_a_list_of_them(value):
    condition = RowCondition(where="region = :region", params={"region": value})
    assert condition.params["region"] == value


@pytest.mark.parametrize(
    "value",
    ["EU", 7, True, TENANT, str(TENANT)],
    ids=["str", "int", "bool", "uuid", "str_that_looks_like_a_uuid"],
)
def test_a_parameter_value_keeps_its_own_python_type(value):
    """The slot type is the value's own Python type, so the model changes none: True stays a bool, a
    uuid.UUID stays one, and a str that looks like a UUID stays a str."""
    held = RowCondition(where="account_id = :id", params={"id": value}).params["id"]
    assert type(held) is type(value)
    assert held == value


def test_the_items_of_a_list_keep_their_own_python_types():
    held = RowCondition(where="account_id = :id", params={"id": [True, 1, "1", TENANT]}).params[
        "id"
    ]
    assert [type(item) for item in held] == [bool, int, str, uuid.UUID]


@pytest.mark.parametrize(
    "value", [None, {"a": 1}, [["EU"]], [None]], ids=["null", "map", "nested_list", "list_of_null"]
)
def test_a_parameter_value_outside_value_is_refused_when_built(value):
    with pytest.raises(ValidationError):
        RowCondition(where="region = :region", params={"region": value})


@pytest.mark.parametrize(
    "field, value",
    [
        ("hidden_names", frozenset({"x"})),
        ("row_conditions", {}),
        ("shared", "none"),
        ("sees_sql", False),
    ],
)
def test_a_caller_view_cannot_be_changed_after_it_is_built(field, value):
    view = CallerView()
    with pytest.raises(ValidationError):
        setattr(view, field, value)


@pytest.mark.parametrize("field, value", [("where", "plan = :plan"), ("params", {})])
def test_a_row_condition_cannot_be_changed_after_it_is_built(field, value):
    with pytest.raises(ValidationError):
        setattr(REGION, field, value)


def test_two_views_built_alike_are_equal():
    a = CallerView(hidden_names=frozenset({"sms_cost"}), row_conditions={"account": REGION})
    b = CallerView(
        hidden_names=frozenset({"sms_cost"}),
        row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})},
    )
    assert a == b


# ------------------------------------------------------------------ the seam's internal types

OWN_KEY = EntityWay(
    "sms_sends",
    "account",
    (Hop("account", "account", "own_key", "sms_sends", ("account_id",), False),),
)


def test_condition_reach_is_frozen():
    cell = ConditionReach(
        model="sms_sends", entity="account", reaches=True, way=OWN_KEY, shared=False, cause=None
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        cell.reaches = False  # type: ignore[misc]


def test_table_condition_is_frozen():
    cond = TableCondition(model="sms_sends", entity="account", way=OWN_KEY, where=None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        cond.entity = "user"  # type: ignore[misc]


def test_table_condition_has_a_fifth_field_slots_empty_unless_given():
    # "A fifth field with a default: slots ..., read-only, empty by default"
    assert [f.name for f in dataclasses.fields(TableCondition)] == [
        "model",
        "entity",
        "way",
        "where",
        "slots",
    ]
    assert TableCondition(model="sms_sends", entity="account", way=OWN_KEY, where=None).slots == {}
    assert TableCondition("sms_sends", "account", OWN_KEY, None).slots == {}


def test_the_empty_slots_of_a_table_condition_cannot_be_changed():
    cond = TableCondition(model="sms_sends", entity="account", way=OWN_KEY, where=None)
    with pytest.raises(TypeError):
        cond.slots["region"] = ()  # type: ignore[index]


def test_bound_view_is_frozen_and_compares_by_value():
    cond = TableCondition(model="sms_sends", entity="account", way=OWN_KEY, where=None)
    a = BoundView(conditions=(cond,), unconditioned=(), applied=("account",))
    b = BoundView(
        conditions=(TableCondition("sms_sends", "account", OWN_KEY, None),),
        unconditioned=(),
        applied=("account",),
    )
    assert a == b
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.applied = ()  # type: ignore[misc]
