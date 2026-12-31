"""values_for: the values to bind for one rendered statement, in placeholder order.

- The module holds `slots_for`, which takes the view alone, and `values_for`, which takes the view
  and the placeholders.
- One value for a single value's one slot; for a list, the item its slot's `index` names; the values
  follow the order of the slots given, never the order of the view; each value comes back in its own
  type, a `uuid.UUID` as itself or as its canonical lower-case text ("it is bound as its canonical
  lower-case text").
- A value never reaches an error.

- the placeholders `render_statement` gives for `sms_sent` under a condition on account (region `EU`, and
  `[EU, NA]`) get the view's values in their order;"""

from __future__ import annotations

import re
import uuid

import pytest

from semantic_rails._view_slots import values_for
from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.compiler import build_statements
from semantic_rails.renderer import render_statement
from semantic_rails.seam import bind_view
from semantic_rails.sql_ast import StatementSet

SECRET = "Zq7731secret"  # a parameter value no Pigeon text holds
TENANT = uuid.UUID("3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c")
SMS_BY_ACCOUNT = {"metrics": ["sms_sent"], "by": ["account"]}


def on_account(where: str, params: dict) -> CallerView:
    return CallerView(row_conditions={"account": RowCondition(where=where, params=params)})


def slots_by_entity(package, routed, call: dict, view: CallerView, model: str) -> dict:
    """entity -> parameter name -> its slots, as bind_view hands them out for one model."""
    bound = bind_view(package, routed(package, call), view)
    return {c.entity: c.slots for c in bound.conditions if c.model == model}


def test_the_module_holds_both_functions():
    """The module "owns the naming both ways: slots_for(view) ... and values_for(view, parameters)".
    slots_for is not called here, but the seam's bind_view is to use it, so that it is there under
    that name, taking the view alone, is held; values_for takes the view and the placeholders of one
    rendered statement."""
    import inspect

    from semantic_rails import _view_slots

    def required(function) -> int:
        return len(
            [
                p
                for p in inspect.signature(function).parameters.values()
                if p.default is inspect.Parameter.empty
                and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            ]
        )

    assert (required(_view_slots.slots_for), required(_view_slots.values_for)) == (1, 2)


def test_a_single_value_is_given_for_its_one_slot(pigeon, routed):
    view = on_account("region = :region", {"region": SECRET})
    slots = slots_by_entity(pigeon, routed, SMS_BY_ACCOUNT, view, "sms_sends")["account"]["region"]
    assert list(values_for(view, slots)) == [SECRET]


def test_a_list_gives_the_item_each_slots_index_names(pigeon, routed):
    view = on_account("region = :region", {"region": ["EU", "NA", "APAC"]})
    slots = slots_by_entity(pigeon, routed, SMS_BY_ACCOUNT, view, "sms_sends")["account"]["region"]
    assert list(values_for(view, slots)) == ["EU", "NA", "APAC"]
    assert list(values_for(view, tuple(reversed(slots)))) == ["APAC", "NA", "EU"]


def test_a_list_is_read_once_however_many_slots_it_has(pigeon, routed, monkeypatch):
    from semantic_rails import _view_slots

    regions = [f"region {n}" for n in range(50)]
    view = on_account("region = :region", {"region": regions})
    slots = slots_by_entity(pigeon, routed, SMS_BY_ACCOUNT, view, "sms_sends")["account"]["region"]
    read, bound_form = [], _view_slots._bound_form
    monkeypatch.setattr(_view_slots, "_bound_form", lambda v: read.append(v) or bound_form(v))
    assert list(values_for(view, slots)) == regions
    assert len(read) == 1 + len(regions)  # the list, and each of its items


def test_the_values_follow_the_placeholders_not_the_view(pigeon, routed):
    view = CallerView(
        row_conditions={
            "user": RowCondition(
                where="role = :role and country = :country",
                params={"role": "admin", "country": "US"},
            ),
            "account": RowCondition(
                where="region = :region and plan = :plan",
                params={"region": ["EU", "NA"], "plan": "pro"},
            ),
        }
    )
    by_entity = slots_by_entity(pigeon, routed, {"metrics": ["emails_sent"]}, view, "email_sends")
    value_of = {}  # (attribute, index) -> the value its slot stands for
    slots = []
    for entity, condition in view.row_conditions.items():
        for name, value in condition.params.items():
            for slot in by_entity[entity][name]:
                value_of[(slot.attribute, slot.index)] = (
                    value if slot.index is None else value[slot.index]
                )
                slots.append(slot)
    assert len(value_of) == 5
    ordered = sorted(slots, key=lambda s: (s.attribute, s.index or 0))
    for placeholders in (ordered, ordered[::-1], ordered[2:] + ordered[:2], ordered + ordered[:1]):
        assert list(values_for(view, tuple(placeholders))) == [
            value_of[(s.attribute, s.index)] for s in placeholders
        ]


@pytest.mark.parametrize(
    "value",
    ["EU", 918273645, True, False, TENANT],
    ids=["str", "int", "bool_true", "bool_false", "uuid"],
)
def test_a_value_is_given_in_its_own_type(pigeon, routed, value):
    view = on_account("account_id = :v", {"v": value})
    slots = slots_by_entity(pigeon, routed, SMS_BY_ACCOUNT, view, "sms_sends")["account"]["v"]
    [given] = values_for(view, slots)
    if isinstance(value, uuid.UUID):  # "Bound as its canonical lower-case text"
        assert str(given) == str(value) == str(value).lower()
    else:
        assert type(given) is type(value) and given == value


def test_no_value_reaches_an_error(pigeon, routed):
    """Whatever it raises holds no value of the view."""
    view = on_account("region = :region", {"region": SECRET})
    [slot] = slots_by_entity(pigeon, routed, SMS_BY_ACCOUNT, view, "sms_sends")["account"]["region"]
    make = type(slot)
    foreign = make(
        attribute="rc9_9", type=slot.type, index=slot.index
    )  # no such entity in the view
    retyped = make(attribute=slot.attribute, type="integer", index=slot.index)  # the value is text
    indexed = make(attribute=slot.attribute, type=slot.type, index=3)  # the value is not a list
    for parameters in ((slot, foreign), (retyped,), (indexed,)):
        try:
            values_for(view, parameters)
        except Exception as error:
            seen = error
            while seen is not None:
                assert SECRET not in str(seen) and SECRET not in repr(seen)
                seen = seen.__cause__ or seen.__context__


# ================================================================
# Entry 108 of buildrun/cut-probes/uncovered-protected.md: "A statement whose placeholders and bound
# values do not line up is refused before connecting, naming no value." The placeholders are the
# real ones: the `parameters` render_statement gives for the answer of `sms_sent` under a condition
# on account ("one ParameterSlot per placeholder, in the order the text holds them").
VIEW_VALUES = {"single": "EU", "list": ["EU", "NA"]}
VIEW_WORDS = re.compile(r"\b(EU|NA)\b")


def rendered_parameters(pigeon, routed, now, view: CallerView) -> tuple:
    r = routed(pigeon, {"metrics": ["sms_sent"]})
    built = build_statements(pigeon, r, now=now, view=bind_view(pigeon, r, view))
    assert isinstance(built, StatementSet), built
    parameters = tuple(render_statement(built.answer, "duckdb").parameters)
    assert parameters, "a statement that reads a restricted table renders with parameters"
    return parameters


@pytest.mark.parametrize("shape", list(VIEW_VALUES))
def test_the_rendered_placeholders_get_the_views_values_in_their_order(pigeon, routed, now, shape):
    """One value for a single value's one slot; for a list, the item its slot's `index` names; in
    placeholder order. Every placeholder of this view is the one parameter `region`."""
    value = VIEW_VALUES[shape]
    view = on_account("region = :region", {"region": value})
    parameters = rendered_parameters(pigeon, routed, now, view)
    assert list(values_for(view, parameters)) == [
        value if p.index is None else value[p.index] for p in parameters
    ]


# (view shape, how the first placeholder is changed): each a slot that does not line up with the view
MISMATCHES = [
    ("single", "foreign_attribute"),
    ("single", "wrong_type"),
    ("single", "index_extra"),
    ("list", "foreign_attribute"),
    ("list", "wrong_type"),
    ("list", "index_past_the_end"),
    ("list", "index_missing"),
]


def _mismatched(slot, how: str, value):
    make = type(slot)
    if how == "foreign_attribute":  # Names no (entity, parameter) of the view (rc<i>_<j>)
        return make(attribute="rc9_9", type=slot.type, index=slot.index)
    if how == "wrong_type":  # the right slot, typed integer for a text value
        return make(attribute=slot.attribute, type="integer", index=slot.index)
    if how == "index_extra":  # an index on a single value's slot
        return make(attribute=slot.attribute, type=slot.type, index=0)
    if how == "index_past_the_end":
        return make(attribute=slot.attribute, type=slot.type, index=len(value))
    if how == "index_missing":  # no index on a list item's slot
        return make(attribute=slot.attribute, type=slot.type, index=None)
    raise AssertionError(how)


@pytest.mark.parametrize("shape, how", MISMATCHES, ids=[f"{s}-{h}" for s, h in MISMATCHES])
def test_placeholders_that_do_not_line_up_with_the_view_raise_and_name_no_value(
    pigeon, routed, now, shape, how
):
    """Each value is "checked by `sql_preparation.checked_slot_value`", and neither function "puts a
    value in a message, a log or an error". So a slot naming no (entity, parameter) of the view, the
    right slot with the wrong type, an index past the list's end, and an index missing or extra each
    make `values_for` raise (it gives no values, so nothing can be sent), and no value of the view
    is in the error."""
    value = VIEW_VALUES[shape]
    view = on_account("region = :region", {"region": value})
    parameters = rendered_parameters(pigeon, routed, now, view)
    broken = (_mismatched(parameters[0], how, value),) + parameters[1:]
    with pytest.raises(Exception) as caught:
        values_for(view, broken)
    seen = caught.value
    while seen is not None:
        assert not VIEW_WORDS.search(str(seen)) and not VIEW_WORDS.search(repr(seen)), type(
            seen
        ).__name__
        seen = seen.__cause__ or seen.__context__
