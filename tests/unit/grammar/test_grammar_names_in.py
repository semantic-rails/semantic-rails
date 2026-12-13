"""The grammar: `names_in` lists the defined names a formula reads.

The rules held:
- `base_definitions` in order of first use, no duplicates; for `count_distinct(<dimension>)` it
  holds the dimension as the call wrote it (`["status"]`).
- Metric names are expanded all the way down.
- A cycle of metrics is `metric_cycle`."""

from __future__ import annotations

import pytest

from semantic_rails.grammar import (
    Arithmetic,
    ChainStep,
    Comparison,
    Conversion,
    DistinctCount,
    GrammarError,
    Lit,
    NameRef,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    names_in,
)


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


N = NameRef

DELIVERY_RATE = Arithmetic(
    "/", N("emails_delivered"), N("emails_sent")
)  # pigeon/metrics/emails.yml
AVG_ACCOUNT_BALANCE = Statistic("avg", N("credit_balance"), ref("account"), None)
AVG_DAILY_BALANCE = Statistic("avg", N("credit_balance"), "day", None)
PIGEON_METRICS = {
    "delivery_rate": DELIVERY_RATE,
    "avg_account_balance": AVG_ACCOUNT_BALANCE,
    "avg_daily_balance": AVG_DAILY_BALANCE,
}


@pytest.mark.parametrize(
    "formula, names",
    [
        (N("emails_sent"), ("emails_sent",)),
        # base_definitions ["emails_sent", "sending_accounts"]
        (
            Arithmetic("/", N("emails_sent"), N("sending_accounts")),
            ("emails_sent", "sending_accounts"),
        ),
        (
            Arithmetic("/", N("sending_accounts"), N("emails_sent")),
            ("sending_accounts", "emails_sent"),
        ),
        (
            Arithmetic("-", N("emails_sent"), TimeFunction("previous", N("emails_sent"))),
            ("emails_sent",),
        ),
        (
            Arithmetic("+", N("emails_sent"), Arithmetic("/", N("emails_sent"), N("sms_sent"))),
            ("emails_sent", "sms_sent"),
        ),
        (
            Arithmetic("*", Statistic("avg", N("sms_cost"), None, None), N("sms_sent")),
            ("sms_cost", "sms_sent"),
        ),
        (Arithmetic("*", N("emails_sent"), Lit("number", 100)), ("emails_sent",)),
        (TimeFunction("rolling", N("emails_sent"), 7, "day"), ("emails_sent",)),
        (Share(N("emails_sent"), ref("account", "plan")), ("emails_sent",)),
        (AVG_ACCOUNT_BALANCE, ("credit_balance",)),
        (AVG_DAILY_BALANCE, ("credit_balance",)),
        (Conversion("sessions", "orders", ("customer",), 7, "day"), ("sessions", "orders")),
        # A row condition on a measure and a per target name no definition
        (
            NameRef("emails_sent", Comparison(ref("status"), "=", Lit("text", "bounced"))),
            ("emails_sent",),
        ),
        (Statistic("avg", N("sms_cost"), ref("user", "account"), None), ("sms_cost",)),
        # For count_distinct(<dimension>), the dimension as the call wrote it
        (DistinctCount(ref("status")), ("status",)),
        (DistinctCount(ref("user", "country")), ("user.country",)),
    ],
)
def test_names_in_lists_each_defined_name_once_in_order_of_first_use(formula, names):
    assert names_in(formula) == names


def test_without_metrics_a_metric_name_is_listed_as_it_is():
    assert names_in(N("delivery_rate")) == ("delivery_rate",)


def test_with_metrics_a_metric_is_opened_down_to_the_measures_it_reads():
    got = names_in(N("delivery_rate"), PIGEON_METRICS)
    assert "emails_delivered" in got and "emails_sent" in got
    assert got.index("emails_delivered") < got.index("emails_sent")
    assert len(got) == len(set(got))


def test_metrics_are_opened_all_the_way_down():
    metrics = dict(
        PIGEON_METRICS,
        rate_change=Arithmetic(
            "-", N("delivery_rate"), TimeFunction("previous", N("delivery_rate"))
        ),
    )
    got = names_in(N("rate_change"), metrics)
    assert "emails_delivered" in got and "emails_sent" in got
    assert len(got) == len(set(got))


def test_a_measure_read_directly_and_through_a_metric_is_listed_once():
    got = names_in(Arithmetic("/", N("emails_sent"), N("delivery_rate")), PIGEON_METRICS)
    assert got.count("emails_sent") == 1
    assert got[0] == "emails_sent"


def test_names_in_is_the_same_on_a_second_call():
    formula = Arithmetic("/", N("delivery_rate"), N("sms_sent"))
    assert names_in(formula, PIGEON_METRICS) == names_in(formula, PIGEON_METRICS)


@pytest.mark.parametrize(
    "metrics, start",
    [
        ({"a": N("b"), "b": N("a")}, "a"),
        ({"a": Arithmetic("+", N("emails_sent"), N("a"))}, "a"),
        (
            {
                "a": N("b"),
                "b": TimeFunction("previous", N("c")),
                "c": Arithmetic("/", N("a"), N("emails_sent")),
            },
            "a",
        ),
    ],
)
def test_metrics_that_name_each_other_in_a_loop_are_metric_cycle(metrics, start):
    with pytest.raises(GrammarError) as caught:
        names_in(N(start), metrics)
    assert caught.value.code == "metric_cycle"
    assert caught.value.fix.strip()
