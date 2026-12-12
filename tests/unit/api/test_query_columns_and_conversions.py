"""The public API: one name per result column, a composed count's anchor, and a conversion's two sides,
through `query` with no connection (a dry run, or a refusal decided before SQL is built).

Rules held:
- "Every column of a result has its own name. A call that would give two columns one name (a metric
  listed twice, a `by` entry twice, a composed column named like a `by` entry, like another column
  or like the grain's period column) is `invalid_request` at the second place, with the fix to
  rename or remove it." The grain's period column is named by the grain, `month`.
- "The call's window selects the base events; converted events are read from the base event's moment
  to `within` after it, window or not. So `time.measures[]` gives `window_applied` true for the base
  measure and false for the converted one". (`data_through` needs the warehouse: the smoke tests.)
- "A filter on the converted side of a conversion (`where: ["source = 'web'"]`, a dimension of the
  converted measure's table) is `not_available`, `unsupported`, and its `instead` says to define a
  metric that filters the converted measure and convert to that (`send` null); it does not offer
  `purchase.source` ... each `send` it carries is a call the engine would answer."
- "A conversion's `by`, `where` and `for` are read on the base side only." A `by` reference's
  routing entries name the base measure, never the converted one.

Package: Pigeon, and Pigeon with sign-ups, purchases and `purchase_rate: conversion(signups, purchases per
user, within 7 days)` (tests/unit/api/conftest.py). No expected number is set here."""

from __future__ import annotations

import json

import pytest

from semantic_rails import CallerView, QueryResult, query

WINDOW = {"from": "2026-01", "to": "2026-03"}


def _dry(pkg, call) -> QueryResult:
    result = query(pkg, call, dry_run=True)
    assert isinstance(result, QueryResult)
    return result


def _invalid_at(result: QueryResult) -> list[str]:
    assert result.verdict == "invalid_request", (result.verdict, result.reason)
    assert result.rows is None and result.sql is None
    for error in result.errors:
        assert error.at and error.problem and error.fix
    return [e.at for e in result.errors]


# ----------------------------------------------------------------
DUPLICATES = [
    (
        "a metric listed twice",
        {"metrics": ["emails_sent", "emails_sent"], "time": WINDOW},
        "metrics[1]",
    ),
    (
        "a by entry twice",
        {"metrics": ["emails_sent"], "by": ["account.plan", "account.plan"], "time": WINDOW},
        "by[1]",
    ),
    (
        "a composed column named like a by entry",
        {
            "metrics": ["emails_sent", {"account.plan": "emails_sent * 2"}],
            "by": ["account.plan"],
            "time": WINDOW,
        },
        "metrics[1]",
    ),
    (
        "a composed column named like a metric",
        {
            "metrics": ["emails_sent", "emails_delivered", {"emails_delivered": "emails_sent * 2"}],
            "time": WINDOW,
        },
        "metrics[2]",
    ),
    (
        "two composed columns of one name",
        {
            "metrics": ["emails_sent", {"twice": "emails_sent * 2"}, {"twice": "emails_sent * 3"}],
            "time": WINDOW,
        },
        "metrics[2]",
    ),
    (
        "a composed column named like a bare by entry",
        {
            "metrics": ["emails_sent", {"status": "emails_sent * 2"}],
            "by": ["status"],
            "time": WINDOW,
        },
        "metrics[1]",
    ),
    (
        "a composed column named like the grain's period column",
        {
            "metrics": ["emails_sent", {"month": "emails_sent * 2"}],
            "time": {**WINDOW, "grain": "month"},
        },
        "metrics[1]",
    ),
]


@pytest.mark.parametrize(
    "call, at", [(c, a) for _, c, a in DUPLICATES], ids=[i for i, _, _ in DUPLICATES]
)
def test_a_call_that_would_give_two_columns_one_name_is_invalid_request_at_the_second_place(
    pkg, call, at
):
    assert at in _invalid_at(query(pkg, call))


# the first place of each repeated name above, where the call writes one (the grain's column is not written)
FIRST_PLACES = {
    "a metric listed twice": "metrics[0]",
    "a by entry twice": "by[0]",
    "a composed column named like a by entry": "by[0]",
    "a composed column named like a metric": "metrics[1]",
    "two composed columns of one name": "metrics[1]",
    "a composed column named like a bare by entry": "by[0]",
}


@pytest.mark.parametrize("case", list(FIRST_PLACES))
def test_the_first_place_of_a_repeated_name_is_not_the_fault(pkg, case):
    (call,) = [c for i, c, _ in DUPLICATES if i == case]
    assert FIRST_PLACES[case] not in _invalid_at(query(pkg, call))


# ----------------------------------------------------------------
def test_a_count_of_an_attribute_beside_a_measure_is_anchored_on_that_measure(pkg):
    result = _dry(
        pkg, {"metrics": ["emails_sent", {"plans": "count_distinct(account.plan)"}], "time": WINDOW}
    )
    assert result.verdict == "composed", (result.verdict, result.reason, result.errors)
    entries = [e for e in result.routing if e.asked_by == "account.plan"]
    assert entries and {e.measure for e in entries} == {"emails_sent"}
    grouped = _dry(pkg, {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW})
    assert [(e.entity, e.used, e.chosen_by) for e in entries] == [
        (e.entity, e.used, e.chosen_by) for e in grouped.routing if e.asked_by == "account.plan"
    ]
    assert result.tables_read == grouped.tables_read


def test_a_count_of_an_attribute_asked_alone_is_counted_on_the_entitys_member_table(pkg):
    result = _dry(pkg, {"metrics": [{"plans": "count_distinct(account.plan)"}]})
    assert result.verdict == "composed", (result.verdict, result.reason, result.errors)
    # `tables_read` maps each table, "warehouse-qualified as in the SQL", to its columns
    assert list(result.tables_read) == ["pigeon.accounts"], result.tables_read
    assert list(result.physical_lineage["plans"]) == ["pigeon.accounts"]


def test_a_measure_inside_a_for_entry_does_not_anchor_a_composed_count(pkg):
    result = _dry(
        pkg,
        {
            "metrics": [{"plans": "count_distinct(account.plan)"}],
            "for": ["account with sms_sent > 1"],
        },
    )
    assert result.verdict == "composed", (result.verdict, result.reason, result.errors)
    assert "sms_sent" not in {e.measure for e in result.routing if e.asked_by == "account.plan"}


# ----------------------------------------------------------------
@pytest.mark.parametrize("grain", [None, "month"])
def test_a_conversions_window_applies_to_the_base_measure_and_not_to_the_converted_one(
    pkg_with_conversion, grain
):
    time = {**WINDOW, "grain": grain} if grain else WINDOW
    result = _dry(pkg_with_conversion, {"metrics": ["purchase_rate"], "time": time})
    assert result.verdict == "defined", (result.verdict, result.reason, result.errors)
    applied = {m.measure: m.window_applied for m in result.time.measures}
    assert (applied.get("signups"), applied.get("purchases")) == (True, False)


# ----------------------------------------------------------------
CONVERTED_SIDE = {"metrics": ["purchase_rate"], "where": ["source = 'web'"], "time": WINDOW}


@pytest.mark.parametrize("condition", ["source = 'web'", "user.country = source"])
def test_a_filter_on_the_converted_side_of_a_conversion_is_unsupported(
    pkg_with_conversion, condition
):
    result = query(pkg_with_conversion, {**CONVERTED_SIDE, "where": [condition]})
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    # "its `instead` says to define a metric that filters the converted measure and convert to that (`send`
    # null)": that entry is there; whatever else it offers is held by the test of every `send` below
    assert any(i.send is None for i in result.instead), result.instead


def test_the_refusal_does_not_offer_the_converted_tables_attribute(pkg_with_conversion):
    result = query(pkg_with_conversion, CONVERTED_SIDE)
    dumped = json.dumps(result.model_dump(mode="json"))
    assert "purchase.source" not in dumped


@pytest.mark.parametrize(
    "call",
    [CONVERTED_SIDE, {"metrics": ["purchase_rate"], "by": ["purchase.source"], "time": WINDOW}],
    ids=["where_on_the_converted_side", "by_on_the_converted_side"],
)
def test_every_send_a_conversion_refusal_carries_is_a_call_the_engine_answers(
    pkg_with_conversion, call
):
    result = query(pkg_with_conversion, call)
    assert result.verdict not in ("defined", "composed")
    for offer in [*result.options, *result.instead]:
        if offer.send is None:
            continue
        sent = query(pkg_with_conversion, {**call, **offer.send}, dry_run=True)
        assert sent.verdict in ("defined", "composed"), (offer.send, sent.verdict, sent.reason)


# ---------------------------------------------------------------- The base side
@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["purchase_rate"], "by": ["user.country"], "time": WINDOW},
        {"metrics": ["purchase_rate"], "where": ["user.country = 'US'"], "time": WINDOW},
    ],
    ids=["by", "where"],
)
def test_a_conversions_by_and_where_are_read_on_the_base_side_only(pkg_with_conversion, call):
    result = _dry(pkg_with_conversion, call)
    assert result.verdict == "defined", (result.verdict, result.reason, result.errors)
    asked = [
        e
        for e in result.routing
        if e.asked_by in ("user.country", "where[0]") or (e.asked_by or "").startswith("user")
    ]
    assert "purchases" not in {e.measure for e in asked}


def test_a_conversion_routes_every_key_on_both_measures(pkg_with_conversion):
    formula = "conversion(signups, purchases per user + account, within 7 days)"
    call = {"metrics": [{"rate": formula}], "time": WINDOW}
    result = _dry(pkg_with_conversion, call)
    assert result.verdict == "composed", result.message
    assert {(entry.measure, entry.asked_by) for entry in result.routing} == {
        (measure, key)
        for measure in ("signups", "purchases")
        for key in ("per user", "per account")
    }
    for key in ("user", "account"):
        hidden = CallerView(hidden_names=frozenset({key}))
        denied = query(pkg_with_conversion, call, caller_view=hidden, dry_run=True)
        assert denied.reason == "not_permitted" and denied.sql is None


@pytest.mark.parametrize("keys", ["user + source", "user + missing_key"])
def test_every_conversion_key_must_resolve_on_both_sides(pkg_with_conversion, keys):
    formula = f"conversion(signups, purchases per {keys}, within 7 days)"
    for pair in ("signups, purchases", "purchases, signups"):
        metric = {"rate": formula.replace("signups, purchases", pair)}
        result = _dry(pkg_with_conversion, {"metrics": [metric], "time": WINDOW})
        assert result.verdict == "not_available" and result.sql is None
