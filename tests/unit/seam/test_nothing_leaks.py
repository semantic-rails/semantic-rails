"""Nothing leaks: what the seam returns names no model, no table, no value and no unwritten hidden name.

- A refusal never names a condition, a value, a model, or a hidden name the call did not write; it
  names only what the caller wrote and the filtered entity; the fix says "the model that holds
  sms_cost", not its name. The table-name rule.
- The view's fault texts "name the view's own words and never a table or a model".
- A test may check a sentence names no table and holds no Pydantic wording; no Pydantic sentence
  reaches a caller. Model names that are also names the call or view wrote (Pigeon's measures
  `accounts` and `users`) are allowed where the caller wrote them."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.seam import check_view, permit

MODEL_AND_TABLE_NAMES = [
    "accounts",
    "users",
    "campaigns",
    "email_sends",
    "sms_sends",
    "credit_balances_daily",
]
PYDANTIC_WORDS = [
    "Input should",
    "Field required",
    "Extra inputs",
    "validation error",
    "type=",
    "pydantic.dev",
]
SECRET = "Zq7731secret"  # a parameter value no Pigeon text holds


def leaks(text: str, *, written: set[str] = frozenset(), values: tuple = (SECRET,)) -> list[str]:
    found = []
    for name in MODEL_AND_TABLE_NAMES:
        if name not in written and re.search(rf"\b{re.escape(name)}\b", text):
            found.append(name)
    if "pigeon." in text:
        found.append("pigeon.")
    found += [str(v) for v in values if str(v) in text]
    found += [w for w in PYDANTIC_WORDS if w in text]
    return found


def user_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={
            "user": RowCondition(where="country = :country", params={"country": SECRET})
        },
        **kw,
    )


def account_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={
            "account": RowCondition(where="region = :region", params={"region": SECRET})
        },
        **kw,
    )


# ------------------------------------------------------------------ permit


@pytest.mark.parametrize(
    "name", ["sms_cost", "sms_sent", "accounts", "credit_balance", "avg_account_balance"]
)
def test_a_cannot_reach_refusal_names_no_model_table_or_value(pigeon, parsed, name):
    out = permit(pigeon, parsed({"metrics": [name]}), user_condition())
    assert out is not None and out.cause == "cannot_reach"
    assert leaks(out.fix, written={name}) == []
    assert all(leaks(n, written={name}) == [] for n in out.names)


def test_a_cannot_reach_refusal_names_no_hidden_name_the_call_did_not_write(pigeon, parsed):
    """sms_cost and sms_sent share a table; hiding one must not surface it in a refusal about the other."""
    out = permit(
        pigeon,
        parsed({"metrics": ["sms_sent"]}),
        user_condition(hidden_names=frozenset({"sms_cost"})),
    )
    assert out is not None and out.cause == "cannot_reach"
    assert "sms_cost" not in out.fix
    assert list(out.names) == ["sms_sent"]


def test_a_no_single_way_refusal_names_no_model_table_or_value(pigeon_no_routes, parsed):
    out = permit(pigeon_no_routes, parsed({"metrics": ["emails_sent"]}), account_condition())
    assert out is not None and out.cause == "no_single_way"
    assert leaks(out.fix, written={"emails_sent"}) == []


def test_a_no_single_way_refusal_through_a_dated_link_names_no_model(pigeon_users_dated, parsed):
    out = permit(pigeon_users_dated, parsed({"metrics": ["emails_sent"]}), account_condition())
    assert out is not None and out.cause == "no_single_way"
    assert leaks(out.fix, written={"emails_sent"}) == []


def test_a_hidden_name_refusal_names_no_hidden_name_the_call_did_not_write(pigeon, parsed):
    view = CallerView(
        hidden_names=frozenset({"sms_cost", "delivery_rate", "account.region", "owner"})
    )
    out = permit(pigeon, parsed({"metrics": ["sms_cost", "sms_sent"]}), view)
    assert out is not None and out.cause == "hidden_name"
    for unwritten in ["delivery_rate", "account.region", "owner"]:
        assert unwritten not in out.fix
        assert unwritten not in out.names
    assert leaks(out.fix, written={"sms_cost"}) == []


def test_a_refusal_of_a_metric_hidden_by_what_it_reads_names_no_name_the_call_did_not_write(
    pigeon, parsed
):
    """Names hold the metric as the call wrote it and never the name that hid it."""
    view = CallerView(hidden_names=frozenset({"emails_delivered", "sms_cost", "account.region"}))
    out = permit(pigeon, parsed({"metrics": ["delivery_rate", "sms_sent"]}), view)
    assert out is not None and out.cause == "hidden_name"
    assert list(out.names) == ["delivery_rate"]
    for unwritten in ["emails_delivered", "sms_cost", "account.region"]:
        assert unwritten not in out.fix
    assert leaks(out.fix, written={"delivery_rate"}) == []


def test_a_hidden_name_refusal_under_a_condition_names_no_value(pigeon, parsed):
    view = user_condition(hidden_names=frozenset({"emails_sent"}))
    out = permit(pigeon, parsed({"metrics": ["sms_sent", "emails_sent"]}), view)
    assert out is not None and out.cause == "hidden_name"
    assert leaks(out.fix, written={"emails_sent"}) == []


def test_a_refusal_never_holds_the_condition_text(pigeon, parsed):
    view = CallerView(
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
    )
    out = permit(pigeon, parsed({"metrics": ["sms_cost"]}), view)
    assert "country = :country" not in out.fix
    assert ":country" not in out.fix


# ------------------------------------------------------------------ check_view

FAULTY_VIEWS = {
    "unknown_entity": CallerView(
        row_conditions={"customer": RowCondition(where="tier = :tier", params={"tier": SECRET})}
    ),
    "beyond_entity": CallerView(
        row_conditions={
            "account": RowCondition(where="country = :country", params={"country": SECRET})
        }
    ),
    "missing_parameter": CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={})}
    ),
    "unused_parameter": CallerView(
        row_conditions={
            "account": RowCondition(
                where="region = :region", params={"region": "EU", "plan": SECRET}
            )
        }
    ),
    "empty_list": CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={"region": []})}
    ),
    "not_in_grammar": CallerView(
        row_conditions={
            "account": RowCondition(where="region == :region", params={"region": SECRET})
        }
    ),
}


@pytest.mark.parametrize("name", sorted(FAULTY_VIEWS))
def test_no_view_fault_names_a_model_a_table_a_value_or_pydantic_wording(pigeon, name):
    errors = check_view(pigeon, FAULTY_VIEWS[name])
    assert errors
    for e in errors:
        for text in (e.at, e.problem, e.fix):
            assert leaks(text) == [], (e.at, text)


# "No value is ever in ... a message or an error"
UNBINDABLE = {
    "float": (987654.321, ("987654.321",)),
    "decimal": (Decimal("987654.321"), ("987654.321",)),
    "date": (dt.date(2031, 12, 30), ("2031-12-30", "2031")),
    "datetime": (dt.datetime(2031, 12, 30, 9, 41), ("2031-12-30", "2031", "09:41")),
    "mixed_list": ([SECRET, 918273645], (SECRET, "918273645")),
}


@pytest.mark.parametrize("name", sorted(UNBINDABLE))
def test_a_value_band_1_cannot_bind_is_never_in_its_fault(pigeon, name):
    value, texts = UNBINDABLE[name]
    errors = check_view(
        pigeon,
        CallerView(
            row_conditions={
                "account": RowCondition(where="region = :region", params={"region": value})
            }
        ),
    )
    assert errors
    for e in errors:
        for text in (e.at, e.problem, e.fix):
            assert leaks(text, values=texts) == [], (e.at, text)


def test_a_view_fault_on_a_dated_attribute_names_no_model(pigeon_users_dated):
    errors = check_view(pigeon_users_dated, user_condition())
    assert errors
    for e in errors:
        assert leaks(e.problem) == [] and leaks(e.fix) == []


def test_a_literal_fault_names_no_table(pigeon):
    """The problem names the condition, which the embedder wrote; no table may appear beside it."""
    errors = check_view(
        pigeon,
        CallerView(row_conditions={"account": RowCondition(where="region = 'EU'", params={})}),
    )
    assert errors
    for e in errors:
        assert leaks(e.problem, values=()) == [] and leaks(e.fix, values=()) == []
