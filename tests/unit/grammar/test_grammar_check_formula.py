"""The grammar: `check_formula` enforces governed runtime aggregation on the formula tree.

The rules held:
- Each forbidden cell is refused, each allowed cell passes; a conversion operand that is not an
  event count is `unsupported`; the quotient rule.
- `allow:` narrows; the non-additive grouping rule (a `primary` key: only grouped by its entity; no
  key and no snapshot: always refused, with one `instead` whose `send` is null); the rule holds
  wherever the bare measure appears.
- `subject` is the operation as written, or the measure's name for the grouping rule; `instead` is
  not empty on a `forbidden_by_rule` refusal; the allowed forms it names.
- The refusals that need the call's `by` and grain (a `rolling` or `previous` unit finer than the
  grain or not dividing into it, `rolling` with no grain, nested time functions, `share(m across
  <column>)` without the column in `by`) are `not_available`, `unsupported`.
- An unknown name is `not_defined`; `avg(cost_usd)` is `raw_column` with subject `cost_usd`.
- A composed `count_distinct(<dimension>)` is in the distinct class.
- Pigeon's metrics load (`rolling(delivery_rate, 7 days)` is allowed).
- A metric given as a whole metric line (`MetricLine`) is read by its formula, as the formula
  checked and as an entry of `metrics`; a metric line never makes the check pass by being opaque."""

from __future__ import annotations

from decimal import Decimal

import pytest

from semantic_rails.grammar import (
    Arithmetic,
    ChainStep,
    Comparison,
    Conversion,
    DistinctCount,
    Governance,
    Lit,
    MeasureFacts,
    MetricLine,
    NameRef,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    check_formula,
    parse,
    print_tree,
)
from semantic_rails.refusal import Refusal


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


N = NameRef


def stat(name, formula, per=None, p=None):
    return Statistic(name, formula, ref(per) if per and per not in GRAINS else per, p)


def tf(name, formula, count=None, unit=None, over_all_time=False):
    return TimeFunction(name, formula, count, unit, over_all_time)


def op(sign, left, right):
    return Arithmetic(sign, left, right)


def num(value):
    return Lit("number", value)


GRAINS = {"day", "week", "month", "quarter", "year"}
STATS = {"avg", "min", "max", "median", "percentile"}
SUMMING_TIME = {"ytd", "qtd", "mtd", "running", "rolling"}
EVENT_OPS = frozenset({"sum"} | STATS | {"previous"} | SUMMING_TIME | {"share"})

EVENT_COUNT = Governance("event_count", EVENT_OPS, True, True)
EVENT_COUNT_KEYED = Governance("event_count", EVENT_OPS | {"conversion"}, True, True)
ADDITIVE_FLOW = Governance("additive_flow", EVENT_OPS, True, True)
# sum(m per <entity>) is allowed on a snapshot (it equals m)
SNAPSHOT = Governance("snapshot", frozenset(STATS | {"previous", "sum"}), True, False)
DISTINCT = Governance("distinct", frozenset(STATS | {"previous"}), False, False)
# Latency, allow: [avg, max, percentile, previous]
LATENCY = Governance("intensive", frozenset({"avg", "max", "percentile", "previous"}), False, False)
# weekly_actives: {is: sum(wau), allow: [avg, max, previous]}
WEEKLY_ACTIVES = Governance("non_additive", frozenset({"avg", "max", "previous"}), False, False)


def facts(name, governance, primary=None, snapshot_of=None, every=None):
    return MeasureFacts(name, governance, primary, snapshot_of, every)


# Pigeon (pigeon/models/*.yml)
MEASURES = {
    "accounts": facts("accounts", EVENT_COUNT_KEYED, primary="account"),
    "users": facts("users", EVENT_COUNT_KEYED, primary="user"),
    "emails_sent": facts("emails_sent", EVENT_COUNT),
    "emails_delivered": facts("emails_delivered", EVENT_COUNT),
    "sending_accounts": facts("sending_accounts", DISTINCT),
    "sms_sent": facts("sms_sent", EVENT_COUNT),
    "sms_cost": facts("sms_cost", ADDITIVE_FLOW),
    "credit_balance": facts(
        "credit_balance", SNAPSHOT, snapshot_of="account", every="balance_date"
    ),
    "latency": facts("latency", LATENCY),
    "requests": facts("requests", EVENT_COUNT),
    "weekly_actives": facts("weekly_actives", WEEKLY_ACTIVES, primary="page"),
    # conversion(sessions, orders per customer, within 7 days); each operand's table holds a primary
    # key line
    "sessions": facts("sessions", EVENT_COUNT_KEYED, primary="session"),
    "orders": facts("orders", EVENT_COUNT_KEYED, primary="order"),
}
# The same non-additive sum on a model with only foreign keys (the fixture)
UNKEYED = dict(MEASURES, weekly_actives=facts("weekly_actives", WEEKLY_ACTIVES))

METRICS = {  # pigeon/metrics/*.yml
    "delivery_rate": op("/", N("emails_delivered"), N("emails_sent")),
    "avg_account_balance": stat("avg", N("credit_balance"), "account"),
    "avg_daily_balance": stat("avg", N("credit_balance"), "day"),
}
COLUMNS = frozenset({"cost_usd", "balance_usd", "status", "segments", "sent_at", "plan", "country"})

CALL = {"by": (), "grain": "day"}  # a call with no grouping column, by day
LOAD = {"by": None, "grain": None}  # a metric at load


def check(formula, *, measures=MEASURES, metrics=METRICS, by=(), grain="day"):
    return check_formula(
        formula, measures=measures, metrics=metrics, columns=COLUMNS, by=by, grain=grain
    )


def strings_in(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in strings_in(k) + strings_in(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in strings_in(v)]
    return []


def instead_texts(refusal: Refusal) -> list[str]:
    return [
        s for entry in refusal.instead if entry.send is not None for s in strings_in(entry.send)
    ]


# ---------------------------------------------------------------- forbidden rows
FORBIDDEN = [
    ("sum(credit_balance per day)", stat("sum", N("credit_balance"), "day")),
    ("avg(credit_balance)", stat("avg", N("credit_balance"))),
    ("sum(credit_balance)", stat("sum", N("credit_balance"))),
    ("running(credit_balance)", tf("running", N("credit_balance"))),
    ("ytd(credit_balance)", tf("ytd", N("credit_balance"))),
    ("rolling(credit_balance, 7 days)", tf("rolling", N("credit_balance"), 7, "day")),
    ("share(credit_balance)", Share(N("credit_balance"))),
    (
        "sum(max(credit_balance per account) per day)",
        stat("sum", stat("max", N("credit_balance"), "account"), "day"),
    ),
    ("sum(sending_accounts per day)", stat("sum", N("sending_accounts"), "day")),
    ("avg(sending_accounts)", stat("avg", N("sending_accounts"))),
    ("running(sending_accounts)", tf("running", N("sending_accounts"))),
    ("share(sending_accounts)", Share(N("sending_accounts"))),
    ("avg(emails_sent)", stat("avg", N("emails_sent"))),
    ("latency * requests", op("*", N("latency"), N("requests"))),
    ("avg(latency) * requests", op("*", stat("avg", N("latency")), N("requests"))),
    ("requests / (1 / latency)", op("/", N("requests"), op("/", num(1), N("latency")))),
    (
        "requests / (1 / avg(latency))",
        op("/", N("requests"), op("/", num(1), stat("avg", N("latency")))),
    ),
    ("credit_balance * accounts", op("*", N("credit_balance"), N("accounts"))),
    ("median(latency)", stat("median", N("latency"))),
    ("sum(latency)", stat("sum", N("latency"))),
    ("running(latency)", tf("running", N("latency"))),
    ("sum(weekly_actives per day)", stat("sum", N("weekly_actives"), "day")),
    ("avg(weekly_actives per week)", stat("avg", N("weekly_actives"), "week")),
    ("max(weekly_actives per account)", stat("max", N("weekly_actives"), "account")),
    ("running(weekly_actives)", tf("running", N("weekly_actives"))),
    ("running(credit_balance * 2)", tf("running", op("*", N("credit_balance"), num(2)))),
    ("share(delivery_rate)", Share(N("delivery_rate"))),
    ("avg(delivery_rate)", stat("avg", N("delivery_rate"))),
    ("sum(delivery_rate per account)", stat("sum", N("delivery_rate"), "account")),
    ("sum(m1 per day), m1 = max(credit_balance per account)", stat("sum", N("max_balance"), "day")),
]
FORBIDDEN_METRICS = dict(METRICS, max_balance=stat("max", N("credit_balance"), "account"))
FIDS = [t for t, _ in FORBIDDEN]


@pytest.mark.parametrize("written, formula", FORBIDDEN, ids=FIDS)
def test_a_forbidden_operation_in_a_call_is_not_available_forbidden_by_rule(written, formula):
    refusal = check(formula, metrics=FORBIDDEN_METRICS)
    assert isinstance(refusal, Refusal)
    assert (refusal.verdict, refusal.reason) == ("not_available", "forbidden_by_rule")


@pytest.mark.parametrize("written, formula", FORBIDDEN, ids=FIDS)
def test_a_forbidden_operation_is_refused_the_same_through_a_metric(written, formula):
    # Wrapping an operation in a metric never hides it
    refusal = check(N("wrapped"), metrics=dict(FORBIDDEN_METRICS, wrapped=formula))
    assert isinstance(refusal, Refusal)
    assert (refusal.verdict, refusal.reason) == ("not_available", "forbidden_by_rule")


@pytest.mark.parametrize("written, formula", FORBIDDEN, ids=FIDS)
def test_a_forbidden_operation_in_a_metric_at_load_is_refused_too(written, formula):
    # The check runs on every metric at load, with the same reason
    refusal = check(formula, metrics=FORBIDDEN_METRICS, **LOAD)
    assert isinstance(refusal, Refusal)
    assert refusal.reason == "forbidden_by_rule"


@pytest.mark.parametrize("written, formula", FORBIDDEN, ids=FIDS)
def test_a_forbidden_by_rule_refusal_carries_instead_a_subject_and_a_message(written, formula):
    # "Instead is not empty on a forbidden_by_rule refusal"; 6.5
    refusal = check(formula, metrics=FORBIDDEN_METRICS)
    assert len(refusal.instead) >= 1
    assert refusal.subject
    assert refusal.message.strip()


@pytest.mark.parametrize(
    "written, formula",
    [
        ("sum(credit_balance per day)", stat("sum", N("credit_balance"), "day")),
        ("avg(credit_balance)", stat("avg", N("credit_balance"))),
        ("share(credit_balance)", Share(N("credit_balance"))),
        ("sum(sending_accounts per day)", stat("sum", N("sending_accounts"), "day")),
        ("avg(emails_sent)", stat("avg", N("emails_sent"))),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_the_subject_of_a_forbidden_operation_is_the_operation_as_written(written, formula):
    # Subject is "the operation as the caller or author wrote it". check_formula has the tree, not
    # the text, so the operation comes back as the grammar prints it; the exact spacing of that line
    # is private, so it is compared with print_tree
    assert check(formula).subject == print_tree(formula)


def test_avg_of_a_snapshot_offers_the_per_account_and_per_day_forms_instead():
    # avg(credit_balance) row-level: instead offers per account and per day
    texts = instead_texts(check(stat("avg", N("credit_balance"))))
    assert any("avg(credit_balance per account)" in t for t in texts)
    assert any("avg(credit_balance per day)" in t for t in texts)


def test_avg_of_an_event_count_names_the_per_account_and_per_day_forms_instead():
    # "The reply names avg(emails_sent per account) and avg(emails_sent per day)"
    texts = instead_texts(check(stat("avg", N("emails_sent"))))
    assert any("avg(emails_sent per account)" in t for t in texts)
    assert any("avg(emails_sent per day)" in t for t in texts)


def test_the_instead_of_a_daily_sum_of_balances_names_the_allowed_forms():
    # The rendered text: credit_balance, avg(credit_balance per day), avg(credit_balance per
    # account)
    texts = instead_texts(check(stat("sum", N("credit_balance"), "day")))
    assert any("avg(credit_balance per day)" in t for t in texts)
    assert any("avg(credit_balance per account)" in t for t in texts)


# ---------------------------------------------------------------- allowed rows
ALLOWED = [
    ("credit_balance", N("credit_balance")),
    ("avg(credit_balance per account)", stat("avg", N("credit_balance"), "account")),
    ("avg(credit_balance per day)", stat("avg", N("credit_balance"), "day")),
    ("sum(credit_balance per account)", stat("sum", N("credit_balance"), "account")),
    ("previous(credit_balance)", tf("previous", N("credit_balance"))),
    ("avg(sending_accounts per day)", stat("avg", N("sending_accounts"), "day")),
    ("max(emails_sent per day)", stat("max", N("emails_sent"), "day")),
    ("sum(emails_sent)", stat("sum", N("emails_sent"))),
    ("avg(sms_cost)", stat("avg", N("sms_cost"))),
    ("median(sms_cost)", stat("median", N("sms_cost"))),
    ("percentile(sms_cost, 0.9)", stat("percentile", N("sms_cost"), None, Decimal("0.9"))),
    ("avg(sms_cost per account)", stat("avg", N("sms_cost"), "account")),
    ("avg(sms_cost) * sms_sent", op("*", stat("avg", N("sms_cost")), N("sms_sent"))),
    ("emails_sent / sending_accounts", op("/", N("emails_sent"), N("sending_accounts"))),
    ("credit_balance / accounts", op("/", N("credit_balance"), N("accounts"))),
    ("latency", N("latency")),
    ("latency / previous(latency)", op("/", N("latency"), tf("previous", N("latency")))),
    ("avg(latency)", stat("avg", N("latency"))),
    ("max(latency per day)", stat("max", N("latency"), "day")),
    ("running(emails_sent)", tf("running", N("emails_sent"))),
    ("running(emails_sent * 2)", tf("running", op("*", N("emails_sent"), num(2)))),
    ("ytd(sms_cost)", tf("ytd", N("sms_cost"))),
    ("share(sms_cost)", Share(N("sms_cost"))),
    ("rolling(emails_sent, 7 days)", tf("rolling", N("emails_sent"), 7, "day")),
    ("previous(ytd(emails_sent))", tf("previous", tf("ytd", N("emails_sent")))),
    (
        "emails_sent - previous(emails_sent)",
        op("-", N("emails_sent"), tf("previous", N("emails_sent"))),
    ),
    ("delivery_rate", N("delivery_rate")),
    ("rolling(delivery_rate, 7 days)", tf("rolling", N("delivery_rate"), 7, "day")),
    ("avg_account_balance", N("avg_account_balance")),
    ("avg_daily_balance", N("avg_daily_balance")),
    ("avg(weekly_actives)", stat("avg", N("weekly_actives"))),
    ("max(weekly_actives per page)", stat("max", N("weekly_actives"), "page")),
    ("previous(sending_accounts)", tf("previous", N("sending_accounts"))),
    (
        "conversion(sessions, orders per customer, within 7 days)",
        Conversion("sessions", "orders", ("customer",), 7, "day"),
    ),
    (
        "emails_sent where status = 'bounced'",
        NameRef("emails_sent", Comparison(ref("status"), "=", Lit("text", "bounced"))),
    ),
]
AIDS = [t for t, _ in ALLOWED]


@pytest.mark.parametrize("written, formula", ALLOWED, ids=AIDS)
def test_an_allowed_operation_in_a_call_gives_none(written, formula):
    assert check(formula) is None


@pytest.mark.parametrize("written, formula", ALLOWED, ids=AIDS)
def test_an_allowed_operation_gives_none_the_same_through_a_metric(written, formula):
    assert check(N("wrapped"), metrics=dict(METRICS, wrapped=formula)) is None


@pytest.mark.parametrize("written, formula", ALLOWED, ids=AIDS)
def test_an_allowed_operation_in_a_metric_at_load_gives_none(written, formula):
    assert check(formula, **LOAD) is None


def test_a_statistic_per_day_of_a_snapshot_passes_at_a_coarser_grain():
    # The snapshot row: stat(m per <grain>) is allowed; avg(credit_balance per day) for January is
    # an allowed case
    assert check(stat("max", N("credit_balance"), "day"), grain="month") is None


def test_pigeon_metrics_all_pass_at_load():
    # avg_account_balance and avg_daily_balance are allowed by 6.2
    for name, formula in METRICS.items():
        assert check(formula, **LOAD) is None, name


# ---------------------------------------------------------------- unsupported
@pytest.mark.parametrize(
    "written, formula",
    [
        ("avg(ytd(emails_sent) per account)", stat("avg", tf("ytd", N("emails_sent")), "account")),
        (
            "max(rolling(emails_sent, 7 days) per day)",
            stat("max", tf("rolling", N("emails_sent"), 7, "day"), "day"),
        ),
        ("avg(previous(sms_cost))", stat("avg", tf("previous", N("sms_cost")))),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_a_time_function_inside_a_statistic_is_unsupported(written, formula):
    # A time function inside a statistic stays unsupported
    refusal = check(formula)
    assert (refusal.verdict, refusal.reason) == ("not_available", "unsupported")


@pytest.mark.parametrize(
    "written, formula",
    [
        (
            "conversion(sms_cost, sms_sent per account, within 7 days)",
            Conversion("sms_cost", "sms_sent", ("account",), 7, "day"),
        ),
        (
            "conversion(sending_accounts, emails_sent per account, within 1 day)",
            Conversion("sending_accounts", "emails_sent", ("account",), 1, "day"),
        ),
        (
            "conversion(sessions, credit_balance per customer, within 7 days)",
            Conversion("sessions", "credit_balance", ("customer",), 7, "day"),
        ),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_a_conversion_operand_that_is_not_an_event_count_is_unsupported(written, formula):
    # "Operand of conversion": unsupported for every class but the event count
    refusal = check(formula)
    assert (refusal.verdict, refusal.reason) == ("not_available", "unsupported")


# ---------------------------------------------------------------- raw_column, not_defined
@pytest.mark.parametrize(
    "formula",
    [N("cost_usd"), stat("avg", N("cost_usd")), op("/", N("cost_usd"), N("sms_sent"))],
    ids=["cost_usd", "avg(cost_usd)", "cost_usd / sms_sent"],
)
def test_a_column_name_in_a_formula_is_raw_column_with_the_column_as_subject(formula):
    # avg(cost_usd) is raw_column, subject cost_usd
    refusal = check(formula)
    assert (refusal.verdict, refusal.reason, refusal.subject) == (
        "not_available",
        "raw_column",
        "cost_usd",
    )


def test_a_name_that_is_neither_a_definition_nor_a_column_is_not_defined():
    # {"metrics": ["hours_to_first_email"]} is not_defined with that subject
    refusal = check(N("hours_to_first_email"))
    assert (refusal.verdict, refusal.reason, refusal.subject) == (
        "not_available",
        "not_defined",
        "hours_to_first_email",
    )


# ---------------------------------------------------------------- the non-additive grouping rule
def test_a_non_additive_measure_with_a_primary_key_answers_grouped_by_that_key():
    # With primary_entity="page", the bare measure passes with by page
    assert check(N("weekly_actives"), by=(ref("page"),), grain=None) is None


@pytest.mark.parametrize(
    "by",
    [(), (ref("account"),), (ref("country"),), (ref("account", "plan"),)],
    ids=["no grouping", "account", "country", "account.plan"],
)
def test_a_non_additive_measure_with_a_primary_key_is_refused_at_any_other_grouping(by):
    refusal = check(N("weekly_actives"), by=by, grain=None)
    assert (refusal.verdict, refusal.reason) == ("not_available", "forbidden_by_rule")
    # For the grouping rule the subject is the measure's name
    assert refusal.subject == "weekly_actives"


def test_the_grouping_refusal_names_the_grouping_by_the_key_entity_instead():
    # Instead names "the grouping that would answer ({"by": ["page"]})"
    refusal = check(N("weekly_actives"), by=(ref("account"),), grain=None)
    assert any(
        entry.send is not None and entry.send.get("by") == ["page"] for entry in refusal.instead
    )


@pytest.mark.parametrize(
    "by", [(), (ref("page"),), (ref("account"),)], ids=["no grouping", "page", "account"]
)
def test_a_non_additive_measure_with_no_primary_key_and_no_snapshot_is_refused_at_every_grouping(
    by,
):
    # Then check_formula refuses the bare measure whatever by holds
    refusal = check(N("weekly_actives"), measures=UNKEYED, by=by, grain=None)
    assert (refusal.verdict, refusal.reason) == ("not_available", "forbidden_by_rule")


def test_the_grouping_refusal_names_an_allowed_statistic_of_the_measure_instead():
    # Instead names "the statistics allow: does permit that answer at the call's grouping (max(m per
    # page), or the row-level avg(m))"; weekly_actives allows avg, max, previous
    refusal = check(N("weekly_actives"), by=(ref("account"),), grain=None)
    texts = instead_texts(refusal)
    assert any("weekly_actives per page" in t or "avg(weekly_actives)" in t for t in texts)


def test_with_no_primary_key_one_instead_entry_has_send_null():
    # One entry with send null tells the author to declare the primary key
    refusal = check(N("weekly_actives"), measures=UNKEYED, by=(ref("page"),), grain=None)
    assert sum(1 for entry in refusal.instead if entry.send is None) == 1


@pytest.mark.parametrize(
    "formula",
    [
        op("*", N("weekly_actives"), num(2)),
        op("/", N("weekly_actives"), N("requests")),
        tf("previous", N("weekly_actives")),
    ],
    ids=["weekly_actives * 2", "weekly_actives / requests", "previous(weekly_actives)"],
)
def test_the_grouping_rule_holds_wherever_the_bare_measure_appears(formula):
    # "In a formula, in a metric, in a for entry and in having". The call has a grain, so previous()
    # has a period to step back by
    refusal = check(formula, by=(ref("account"),), grain="day")
    assert refusal.reason == "forbidden_by_rule"


def test_the_grouping_rule_holds_through_a_metric():
    refusal = check(
        N("wrapped"),
        metrics=dict(METRICS, wrapped=op("*", N("weekly_actives"), num(2))),
        by=(ref("account"),),
        grain=None,
    )
    assert refusal.reason == "forbidden_by_rule"


@pytest.mark.parametrize("measures", [MEASURES, UNKEYED], ids=["primary key", "no key"])
def test_with_by_none_a_metric_at_load_skips_the_grouping_rule(measures):
    # "With by=None (a metric at load) the grouping rule is not applied"
    assert check(N("weekly_actives"), measures=measures, **LOAD) is None


def test_on_a_model_with_no_primary_key_every_per_form_of_a_non_additive_measure_is_refused():
    # "On a model with no primary key every per form is forbidden and only the row-level statistics
    # remain"
    per_page = check(stat("max", N("weekly_actives"), "page"), measures=UNKEYED)
    row_level = check(stat("avg", N("weekly_actives")), measures=UNKEYED)
    assert per_page.reason == "forbidden_by_rule"
    assert row_level is None


# ----------------------------------------------------------------
def test_check_formula_gives_the_same_answer_twice_and_changes_none_of_its_arguments():
    formula = stat("sum", N("credit_balance"), "day")
    measures, metrics = dict(MEASURES), dict(METRICS)
    first = check(formula, measures=measures, metrics=metrics)
    second = check(formula, measures=measures, metrics=metrics)
    assert first == second
    assert measures == MEASURES and metrics == METRICS


@pytest.mark.parametrize("formula", [f for _, f in FORBIDDEN[:6]] + [f for _, f in ALLOWED[:6]])
def test_check_formula_never_raises(formula):
    # check_formula raises nothing
    result = check(formula, metrics=FORBIDDEN_METRICS)
    assert result is None or isinstance(result, Refusal)


# ---------------------------------------------------------------- a composed distinct count
STATUSES = DistinctCount(ref("status"))
ACCOUNTS_COUNTED = DistinctCount(ref("account"))  # an entity
OWNERS_COUNTED = DistinctCount(ref("owner"))  # a role
CAMPAIGN_ACCOUNTS_COUNTED = DistinctCount(ref("campaign", "account"))  # a chain


def check_no_columns(formula):
    # the dimension is not a defined name; no column list is passed, so raw_column cannot arise
    return check_formula(
        formula, measures=MEASURES, metrics=METRICS, columns=(), by=(), grain="day"
    )


@pytest.mark.parametrize(
    "written, formula",
    [
        ("share(count_distinct(status))", Share(STATUSES)),
        ("running(count_distinct(status))", tf("running", STATUSES)),
        ("sum(count_distinct(status) per day)", stat("sum", STATUSES, "day")),
        ("avg(count_distinct(status))", stat("avg", STATUSES)),
        # An entity, a role and a chain
        ("share(count_distinct(account))", Share(ACCOUNTS_COUNTED)),
        ("sum(count_distinct(account) per day)", stat("sum", ACCOUNTS_COUNTED, "day")),
        ("running(count_distinct(owner))", tf("running", OWNERS_COUNTED)),
        ("avg(count_distinct(campaign.account))", stat("avg", CAMPAIGN_ACCOUNTS_COUNTED)),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_an_operation_the_distinct_class_forbids_is_forbidden_on_a_composed_distinct_count(
    written, formula
):
    # count_distinct(<dimension>) in a call is in the distinct class, "so every runtime operation
    # 6.2 forbids for that class is forbidden on it"
    refusal = check_no_columns(formula)
    assert (refusal.verdict, refusal.reason) == ("not_available", "forbidden_by_rule")


@pytest.mark.parametrize(
    "written, formula",
    [
        ("avg(count_distinct(status) per day)", stat("avg", STATUSES, "day")),
        ("previous(count_distinct(status))", tf("previous", STATUSES)),
        # An entity, a role and a chain
        ("avg(count_distinct(account) per day)", stat("avg", ACCOUNTS_COUNTED, "day")),
        ("previous(count_distinct(owner))", tf("previous", OWNERS_COUNTED)),
        ("previous(count_distinct(campaign.account))", tf("previous", CAMPAIGN_ACCOUNTS_COUNTED)),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_an_operation_the_distinct_class_allows_passes_on_a_composed_distinct_count(
    written, formula
):
    assert check_no_columns(formula) is None


# ---------------------------------------------------------------- Refusals that need the call
# Each is not_available, unsupported, with the instead the parts give


@pytest.mark.parametrize(
    "written, formula, grain",
    [
        (
            "rolling(emails_sent, 7 days) at month grain",
            tf("rolling", N("emails_sent"), 7, "day"),
            "month",
        ),
        (
            "rolling(emails_sent, 1 month) at week grain",
            tf("rolling", N("emails_sent"), 1, "month"),
            "week",
        ),
        (
            "previous(emails_sent, 1 day) at month grain",
            tf("previous", N("emails_sent"), 1, "day"),
            "month",
        ),
        (
            "rolling(emails_sent, 7 days) with no grain",
            tf("rolling", N("emails_sent"), 7, "day"),
            None,
        ),
        ("ytd(running(emails_sent))", tf("ytd", tf("running", N("emails_sent"))), "day"),
        (
            "previous(previous(ytd(emails_sent)))",
            tf("previous", tf("previous", tf("ytd", N("emails_sent")))),
            "day",
        ),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_a_time_function_the_call_cannot_compute_is_unsupported(written, formula, grain):
    refusal = check(formula, grain=grain)
    assert (refusal.verdict, refusal.reason) == ("not_available", "unsupported")


def test_share_across_a_column_the_call_does_not_group_by_is_unsupported_and_offers_the_column_in_by():
    refusal = check(
        Share(N("emails_sent"), ref("account", "plan")), by=(ref("user", "country"),), grain=None
    )
    assert (refusal.verdict, refusal.reason) == ("not_available", "unsupported")
    assert any(
        entry.send is not None and "account.plan" in entry.send.get("by", [])
        for entry in refusal.instead
    )


# ---------------------------------------------------------------- a whole metric line
# "check_formula reads a metric given as a whole metric line (MetricLine) by its formula, for the formula
# checked and for every entry of metrics. A metric line can never make the check pass by being opaque."
@pytest.mark.parametrize("written, formula", FORBIDDEN[:6], ids=FIDS[:6])
def test_a_forbidden_operation_is_refused_when_the_metric_that_holds_it_is_a_whole_metric_line(
    written, formula
):
    refusal = check(N("wrapped"), metrics=dict(METRICS, wrapped=MetricLine(formula, "usd")))
    assert isinstance(refusal, Refusal)
    assert (refusal.verdict, refusal.reason) == ("not_available", "forbidden_by_rule")


@pytest.mark.parametrize("written, formula", FORBIDDEN[:6], ids=FIDS[:6])
def test_a_forbidden_operation_is_refused_when_the_formula_checked_is_a_whole_metric_line(
    written, formula
):
    refusal = check(MetricLine(formula, None), **LOAD)
    assert isinstance(refusal, Refusal)
    assert refusal.reason == "forbidden_by_rule"


@pytest.mark.parametrize("written, formula", ALLOWED[:6], ids=AIDS[:6])
def test_an_allowed_operation_gives_none_through_a_whole_metric_line(written, formula):
    assert check(N("wrapped"), metrics=dict(METRICS, wrapped=MetricLine(formula, None))) is None
    assert check(MetricLine(formula, None), **LOAD) is None


def test_a_metric_line_read_two_metrics_deep_is_still_read_by_its_formula():
    # Names are expanded all the way down, metric lines included
    metrics = dict(
        METRICS,
        inner=MetricLine(stat("max", N("credit_balance"), "account"), "usd"),
        outer=MetricLine(stat("sum", N("inner"), "day"), None),
    )
    assert check(N("outer"), metrics=metrics).reason == "forbidden_by_rule"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("at(accounts, missing)", "unsupported"),
        ("at(accounts, page, page)", "unsupported"),
        ("at(weekly_actives)", "forbidden_by_rule"),
        ("rank(rank(accounts asc) desc)", "unsupported"),
        ("sum(rank(accounts asc) per page)", "unsupported"),
        ("at(1)", "unsupported"),
    ],
)
def test_parent_and_rank_fail_closed(text, reason):
    refusal = check(parse(text, "call_formula"), by=[Reference((ChainStep("page"),))])
    assert refusal is not None and refusal.reason == reason


@pytest.mark.parametrize(
    "expression",
    [
        "emails_sent + 10",
        "10 - emails_sent",
        "1 / emails_sent",
        "emails_sent * emails_delivered",
        "emails_sent / (emails_delivered + 1)",
        "delivery_rate * emails_sent",
        "delivery_rate + delivery_rate",
        "emails_sent / delivery_rate",
        "sum(1 / emails_sent per account)",
    ],
)
def test_window_requires_additive_operands_through_named_metrics(expression):
    metrics = dict(METRICS, wrapped=parse(expression, "metric_line"))
    tree = parse("rolling(wrapped, 7 days)", "call_formula")
    for scope in (CALL, LOAD):
        refusal = check(tree, metrics=metrics, **scope)
        assert refusal.reason == "forbidden_by_rule"
        assert refusal.subject == "rolling(wrapped, 7 days)"
        assert "window totals" in refusal.instead[0].means


@pytest.mark.parametrize(
    "expression",
    [
        "running(-delivery_rate * (10 + 90))",
        "qtd(emails_delivered / (emails_sent + sms_sent))",
        "rolling((emails_sent - emails_delivered) / emails_sent, 7 days)",
        "running(sum(emails_sent per account))",
        "mtd((emails_sent + sms_sent) / -2)",
        "ytd(emails_sent / (2 + 3))",
        "previous(1 / emails_sent)",
    ],
)
def test_window_keeps_scaling_and_linear_totals(expression):
    assert check(parse(expression, "call_formula")) is None


def test_quotient_refusal_prepends_named_metric_and_valid_avg():
    refusal = check(parse("sum(delivery_rate per day)", "call_formula"))
    assert refusal is not None and refusal.reason == "forbidden_by_rule"
    assert refusal.instead[0].send == {"metrics": ["delivery_rate"]}
    assert refusal.instead[0].means == "delivery_rate as defined"
    assert refusal.instead[1].send == {
        "metrics": [{"avg_delivery_rate_per_day": "avg(delivery_rate per day)"}]
    }
    assert check(parse("avg(delivery_rate per day)", "call_formula")) is None

    # Row-level statistic on a named quotient metric prepends the metric itself without per-avg.
    row_refusal = check(parse("avg(delivery_rate)", "call_formula"))
    assert row_refusal is not None and row_refusal.reason == "forbidden_by_rule"
    assert row_refusal.instead[0].send == {"metrics": ["delivery_rate"]}
    assert row_refusal.instead[0].means == "delivery_rate as defined"
    assert all("avg(delivery_rate" not in s for s in instead_texts(row_refusal))

    # Inline quotient prepends valid avg(...) when allowed.
    inline = check(parse("sum(emails_delivered / emails_sent per day)", "call_formula"))
    assert inline is not None and inline.reason == "forbidden_by_rule"
    assert inline.instead[0].send == {
        "metrics": [
            {
                "avg_emails_delivered_emails_sent_per_day": (
                    "avg(emails_delivered / emails_sent per day)"
                )
            }
        ]
    }

    # When a leaf measure's allow: omits avg, avg(<metric> per day) is not suggested.
    no_avg = Governance("event_count", EVENT_OPS - {"avg"}, True, True)
    narrow = dict(MEASURES, emails_delivered=facts("emails_delivered", no_avg))
    narrow_refusal = check(parse("sum(delivery_rate per day)", "call_formula"), measures=narrow)
    assert narrow_refusal is not None and narrow_refusal.reason == "forbidden_by_rule"
    assert narrow_refusal.instead[0].send == {"metrics": ["delivery_rate"]}
    assert all("avg(delivery_rate" not in s for s in instead_texts(narrow_refusal))
