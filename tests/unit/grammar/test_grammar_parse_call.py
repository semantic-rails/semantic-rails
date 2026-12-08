"""The grammar, its call part: `Call` reads each string with the grammar, and `parse_call` gives the
parsed call.

The rules held:
- A defined name is `NameRef(name)` and not composed; a `{name: formula}` entry is composed;
  `count_distinct(<dimension>)` may be composed in a call.
- `by` entries are references, `where` and `having` conditions, `for` entries `ForEntry`, `order`
  entries `OrderEntry`; `from` and `to` are period literals, both ends included; `clock` is a clock
  by its own name.
- `now` is an ISO date-time or a date; one with no offset is UTC; a date alone is its first instant
  in UTC; `ParsedTime.now` is an aware datetime in UTC.
- The rows a grammar or a `Call` validator finds: `like`, a function the grammar does not know, a
  period literal it cannot read, `from` without `to`, `fill` with no `grain`, a `now` it cannot
  read. What a refused call becomes in a reply is tested through `query`, so here only the refusal
  by `Call.model_validate` is asserted.
- Brackets round a measure with no `where` in a `for` entry are refused as the old spelling is.
- A `for` entry's `where` stands inside brackets with the measure; the old spelling, `... <number>
  where <condition>`, "is refused wherever a `for` entry is read (a call, ...)"."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from pydantic import ValidationError

from semantic_rails.call import Call, ParsedCall, ParsedMetric, ParsedTime, parse_call
from semantic_rails.grammar import (
    Arithmetic,
    ChainStep,
    Comparison,
    DistinctCount,
    ForEntry,
    Lit,
    NameRef,
    OrderEntry,
    Period,
    Reference,
    parse,
)

UTC = dt.UTC


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


def month(text: str, first: dt.date, last: dt.date) -> Period:
    return Period(text, "month", first, last)


# The call with all ten keys and all six keys of time
FULL_CALL = {
    "metrics": [
        "emails_sent",
        "sending_accounts",
        {"emails_per_account": "emails_sent / sending_accounts"},
    ],
    "by": ["account.plan"],
    "where": ["campaign.channel = 'newsletter'"],
    "for": ["account with sms_sent > 1 over window"],
    "having": ["emails_sent > 100"],
    "time": {
        "from": "2026-01",
        "to": "2026-06",
        "grain": "month",
        "clock": "sent_at",
        "fill": "zero",
        "now": "2026-07-01T00:00:00Z",
    },
    "order": ["emails_sent desc"],
    "limit": 50,
    "offset": 0,
    "dry_run": False,
}


# ---------------------------------------------------------------- the worked calls
def test_the_call_of_the_reference_parses_into_the_tree_the_reference_draws():
    call = Call.model_validate(
        {
            "metrics": ["emails_sent"],
            "by": ["account.plan"],
            "time": {"from": "2026-01", "to": "2026-03"},
        }
    )
    assert parse_call(call) == ParsedCall(
        metrics=(ParsedMetric("emails_sent", NameRef("emails_sent"), False),),
        by=(ref("account", "plan"),),
        where=(),
        for_=(),
        having=(),
        time=ParsedTime(
            month("2026-01", dt.date(2026, 1, 1), dt.date(2026, 1, 31)),
            month("2026-03", dt.date(2026, 3, 1), dt.date(2026, 3, 31)),
            None,
            None,
            None,
            None,
        ),
        order=(),
        limit=50,
        offset=0,
        dry_run=False,
    )


def test_a_composition_is_a_composed_parsed_metric_and_a_defined_name_is_not():
    # composed_62.
    call = Call.model_validate(
        {
            "metrics": [
                "emails_sent",
                "sending_accounts",
                {"emails_per_account": "emails_sent / sending_accounts"},
            ],
            "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
        }
    )
    assert parse_call(call).metrics == (
        ParsedMetric("emails_sent", NameRef("emails_sent"), False),
        ParsedMetric("sending_accounts", NameRef("sending_accounts"), False),
        ParsedMetric(
            "emails_per_account",
            Arithmetic("/", NameRef("emails_sent"), NameRef("sending_accounts")),
            True,
        ),
    )


def test_a_composed_distinct_count_of_a_dimension_parses_in_a_call():
    # {"statuses": "count_distinct(status)"}
    call = Call.model_validate(
        {"metrics": [{"statuses": "count_distinct(status)"}], "by": ["account.plan"]}
    )
    assert parse_call(call).metrics == (
        ParsedMetric("statuses", DistinctCount(ref("status")), True),
    )


# ---------------------------------------------------------------- the full call
@pytest.fixture
def full() -> ParsedCall:
    return parse_call(Call.model_validate(FULL_CALL))


def test_the_full_call_reads_its_by_as_references(full):
    assert full.by == (ref("account", "plan"),)


def test_the_full_call_reads_its_where_as_conditions(full):
    assert full.where == (Comparison(ref("campaign", "channel"), "=", Lit("text", "newsletter")),)


def test_the_full_call_reads_its_for_as_for_entries_with_their_scope(full):
    assert full.for_ == (ForEntry("account", "sms_sent", ">", 1, None, "window"),)


def test_the_full_call_reads_its_having_as_conditions_on_result_columns(full):
    assert full.having == (Comparison(ref("emails_sent"), ">", Lit("number", 100)),)


def test_the_full_call_reads_its_order_as_order_entries(full):
    assert full.order == (OrderEntry("emails_sent", True),)


def test_the_full_call_reads_its_time(full):
    assert full.time == ParsedTime(
        month("2026-01", dt.date(2026, 1, 1), dt.date(2026, 1, 31)),
        month("2026-06", dt.date(2026, 6, 1), dt.date(2026, 6, 30)),
        "month",
        ref("sent_at"),
        "zero",
        dt.datetime(2026, 7, 1, tzinfo=UTC),
    )


def test_the_full_call_keeps_its_paging_and_dry_run(full):
    assert (full.limit, full.offset, full.dry_run) == (50, 0, False)


def test_a_call_with_no_time_has_no_parsed_time_and_the_default_paging():
    parsed = parse_call(Call.model_validate({"metrics": ["accounts"], "by": ["user.country"]}))
    assert parsed.time is None
    assert (parsed.limit, parsed.offset, parsed.dry_run) == (50, 0, False)


@pytest.mark.parametrize(
    "start, end, first, last",
    [
        ("2026", "2026", dt.date(2026, 1, 1), dt.date(2026, 12, 31)),
        ("2026-Q1", "2026-Q2", dt.date(2026, 1, 1), dt.date(2026, 6, 30)),
        ("2026-01", "2026-03-15", dt.date(2026, 1, 1), dt.date(2026, 3, 15)),
        ("2026-01-05", "2026-01-11", dt.date(2026, 1, 5), dt.date(2026, 1, 11)),
    ],
)
def test_from_and_to_are_periods_whose_days_are_both_included(start, end, first, last):
    # Both ends included; from and to may differ in size; a week is its first day
    parsed = parse_call(
        Call.model_validate({"metrics": ["emails_sent"], "time": {"from": start, "to": end}})
    )
    assert (parsed.time.start.text, parsed.time.end.text) == (start, end)
    assert (parsed.time.start.first_day, parsed.time.end.last_day) == (first, last)


# ---------------------------------------------------------------- now
@pytest.mark.parametrize(
    "now",
    [
        "2026-07-01T00:00:00Z",
        "2026-07-01T00:00:00",  # no offset: UTC
        "2026-07-01",  # a date alone: its first instant in UTC
        "2026-07-01T02:00:00+02:00",  # the same instant with an offset
    ],
)
def test_now_is_read_as_an_aware_datetime_in_utc(now):
    parsed = parse_call(Call.model_validate({"metrics": ["emails_sent"], "time": {"now": now}}))
    assert parsed.time.now == dt.datetime(2026, 7, 1, tzinfo=UTC)
    assert parsed.time.now.tzinfo == UTC
    assert parsed.time.now.utcoffset() == dt.timedelta(0)


def test_a_call_that_sends_no_now_has_none():
    parsed = parse_call(
        Call.model_validate(
            {"metrics": ["emails_sent"], "time": {"from": "2026-01", "to": "2026-03"}}
        )
    )
    assert parsed.time.now is None


# ---------------------------------------------------------------- the grammar inside the call
@pytest.mark.parametrize(
    "change",
    [
        {"where": ["name like 'X%'"]},  # like_refused
        {"where": ["status = "]},  # text the grammar cannot read
        {"having": ["emails_sent >"]},
        {"for": ["account sms_sent > 1"]},  # not the for form
        {"for": ["account with users > 0 where country = 'US'"]},  # The old spelling
        {"for": ["account with users = 0 where country = 'US' over all time"]},
        {"for": ["account with (users) > 0"]},  # Brackets, no where
        {"order": ["emails_sent descending"]},
        {"by": ["account..plan"]},
        {"metrics": [{"n": "stddev(sms_cost)"}]},  # unknown_function
        {"metrics": [{"n": "emails_sent year to date"}]},  # time_word
        {"metrics": [{"a": "emails_sent", "b": "sms_sent"}]},  # a composition has one key
        {"time": {"from": "last 3 months", "to": "2026-06"}},  # a period it cannot read
        {"time": {"from": "2026-13", "to": "2026-06"}},
        {"time": {"from": "2026-01"}},  # from without to
        {"time": {"to": "2026-06"}},  # to without from
        {"time": {"from": "2026-01", "to": "2026-06", "fill": "zero"}},  # fill with no grain
        {"time": {"now": "yesterday"}},  # now it cannot read
        {"time": {"now": "2026-07-01 at noon"}},
    ],
    ids=[
        "like",
        "unfinished_where",
        "unfinished_having",
        "for_without_with",
        "for_where_after_the_number",
        "for_where_after_the_number_with_a_scope",
        "for_brackets_with_no_where",
        "order_word",
        "empty_step_in_by",
        "unknown_function",
        "time_word",
        "two_keys",
        "relative_period",
        "month_13",
        "from_without_to",
        "to_without_from",
        "fill_without_grain",
        "now_word",
        "now_prose",
    ],
)
def test_a_call_whose_string_the_grammar_or_a_validator_refuses_does_not_validate(change):
    # Validators on Call call parse for each string and check composition, from/to, fill and now.
    parse("emails_sent", "call_formula")
    with pytest.raises(ValidationError):
        Call.model_validate({"metrics": ["emails_sent"], **change})


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": [{"bounced": "emails_sent where status = 'bounced'"}]},
        {
            "metrics": [{"change": "emails_sent - previous(emails_sent)"}],
            "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
        },
        {"metrics": [{"avg_daily": "avg(credit_balance per day)"}]},
        {"metrics": ["emails_sent"], "where": ["not campaign.campaign_name starts_with 'test'"]},
        {
            "metrics": ["accounts"],
            "for": [
                "account with (users where country = 'US' and role = 'admin') > 0",
                "account with (users where country = 'US') = 0 over all time",
            ],
        },
        {"metrics": ["emails_sent"], "by": ["any(user).country"]},
    ],
    ids=[
        "row_condition_on_a_measure",
        "period_comparison",
        "per_statistic",
        "text_word",
        "for_entries",
        "any_in_by",
    ],
)
def test_the_forms_the_reference_writes_in_a_call_validate(call):
    # Each validates, and parse_call raises nothing on it
    assert isinstance(parse_call(Call.model_validate(call)), ParsedCall)


def test_a_for_entry_with_a_where_parses_into_the_tree_it_always_had():
    # "The parsed tree of a `for` entry does not change"
    parsed = parse_call(
        Call.model_validate(
            {
                "metrics": ["accounts"],
                "for": ["account with (users where country = 'US') > 0 over window"],
            }
        )
    )
    assert parsed.for_ == (
        ForEntry(
            "account", "users", ">", 0, Comparison(ref("country"), "=", Lit("text", "US")), "window"
        ),
    )


def test_a_for_entry_number_with_a_point_is_a_decimal():
    # Never a float
    parsed = parse_call(
        Call.model_validate({"metrics": ["accounts"], "for": ["account with sms_cost >= 1.5"]})
    )
    assert parsed.for_[0].number == Decimal("1.5")
    assert type(parsed.for_[0].number) is Decimal
