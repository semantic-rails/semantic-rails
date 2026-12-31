"""The grammar: `print_tree` gives the canonical one line, and parse, print, parse is stable.

- "Parse, print, parse is the same tree": `parse(print_tree(parse(t, f)), f) == parse(t, f)`, and
  `print_tree(parse(print_tree(x), f)) == print_tree(x)`, for every form and every text the grammar
  takes.
- "Spacing and brackets that change nothing change nothing".

The exact spacing of the canonical line beyond these promises is private, so no other printed text
is compared."""

from __future__ import annotations

import pytest
import yaml

from semantic_rails.grammar import parse, print_tree

# Every text here is taken by the grammar.
CORPUS = [
    # measure lines
    ("count()", "measure_line"),
    ("count() where status = 'delivered'", "measure_line"),
    ("count_distinct(account)", "measure_line"),
    ("count_distinct(campaign.account)", "measure_line"),
    ("sum(cost_usd) as usd", "measure_line"),
    ("last(balance_usd) as usd", "measure_line"),
    ("first(balance_usd)", "measure_line"),
    ("count() by paid_at", "measure_line"),
    ("percentile(latency_ms, 0.9)", "measure_line"),
    ("sum(round(cost_usd, 2))", "measure_line"),
    ("sum(cost_usd) where status = 'delivered' by paid_at as eur", "measure_line"),
    ("count() where multi_part = 'yes'", "measure_line"),
    # row values
    ("if(slot_id starts_with 'SLOT-', substr(slot_id, 6), slot_id)", "row_value"),
    ("date_trunc('month', created_at)", "row_value"),
    ("if(x < 0, 'neg', if(x = 0, 'zero', 'pos'))", "row_value"),
    ("if(x > 0, x, null)", "row_value"),
    ("coalesce(goods_amount, 0)", "row_value"),
    ("cast(amount, 'decimal(10,2)')", "row_value"),
    ("date_diff('day', started_at, ended_at)", "row_value"),
    ("date_add('day', 7, created_at)", "row_value"),
    ("(price - discount) * quantity", "row_value"),
    ("price - (discount - rebate)", "row_value"),
    ("-x", "row_value"),
    ("0.9", "row_value"),
    ("RegionCode", "row_value"),
    ("date_trunc('day', \"month\")", "row_value"),
    # metric lines
    ("emails_delivered / emails_sent as percent", "metric_line"),
    ("avg(credit_balance per account)", "metric_line"),
    ("avg(credit_balance per day)", "metric_line"),
    # call formulas
    ("emails_sent / sending_accounts", "call_formula"),
    ("emails_sent where status = 'bounced'", "call_formula"),
    ("rolling(emails_sent, 7 days)", "call_formula"),
    ("previous(emails_sent, 1 year)", "call_formula"),
    ("previous(ytd(emails_sent))", "call_formula"),
    ("running(emails_sent over all time)", "call_formula"),
    ("share(emails_sent across account.plan)", "call_formula"),
    ("conversion(sessions, orders per customer, within 7 days)", "call_formula"),
    ("conversion(sessions, orders per customer + store, within 7 days)", "call_formula"),
    ("percentile(sms_cost per account, 0.9)", "call_formula"),
    ("sum(max(credit_balance per account) per day)", "call_formula"),
    ("avg(sms_cost) * sms_sent", "call_formula"),
    ("requests / (1 / latency)", "call_formula"),
    ("a - (b - c)", "call_formula"),
    ("(a + b) * c", "call_formula"),
    ("a / (b * c)", "call_formula"),
    ("-(a + b)", "call_formula"),
    ("emails_sent - previous(emails_sent)", "call_formula"),
    ("count_distinct(user.country)", "call_formula"),
    # conditions
    ("status in ('bounced', 'failed')", "condition"),
    ("status not in ('bounced')", "condition"),
    ("region is not null", "condition"),
    ("not campaign.campaign_name starts_with 'test'", "condition"),
    ("(a = 1 or b = 2) and c = 3", "condition"),
    ("a = 1 or (b = 2 and c = 3)", "condition"),
    ("not (a = 1 and b = 2)", "condition"),
    ("sent_at >= 2026-01-01", "condition"),
    ("cost_usd > 0.5", "condition"),
    ("region = :region and plan = :plan", "row_condition"),
    ("account with (users where country = 'US' and role = 'admin') > 0", "for_entry"),
    ("account with (users where country = 'US') = 0 over all time", "for_entry"),
    ("account with (users where country = 'US') > 0 over window", "for_entry"),
    ("account with sms_sent > 1 over 2025-12", "for_entry"),
    ("account with sms_sent > 1 over window", "for_entry"),
    ("account with sms_sent > 1 over window", "call_for_entry"),
    ("account with any(user)", "call_for_entry"),
    ("account with not any(user) over all time", "call_for_entry"),
    ("account with any(user).country = 'US' over 2025-12", "call_for_entry"),
    ("account with not any(user where country = 'US' or not role is null)", "call_for_entry"),
    ("any(user).country", "reference"),
    ("account.any(user).country", "reference"),
    ("emails_sent desc", "order_entry"),
    ("2026-Q1", "period"),
    ("2026-06-30", "period"),
    ("currency + rate_date", "key_columns"),
    ("foreign user as owner", "key_line"),
    ("tag <-> account", "link_key"),
    ("email_sends -> account", "route_key"),
    ("through account as owner", "route_value"),
    ("as owner", "route_value"),
]
IDS = [f"{form}:{text}" for text, form in CORPUS]


@pytest.mark.parametrize("text, form", CORPUS, ids=IDS)
def test_parse_print_parse_gives_the_same_tree(text, form):
    tree = parse(text, form)
    assert parse(print_tree(tree), form) == tree


@pytest.mark.parametrize("text, form", CORPUS, ids=IDS)
def test_print_parse_print_gives_the_same_line(text, form):
    line = print_tree(parse(text, form))
    assert print_tree(parse(line, form)) == line


@pytest.mark.parametrize("text, form", CORPUS, ids=IDS)
def test_the_printed_tree_is_one_line_of_text(text, form):
    line = print_tree(parse(text, form))
    assert isinstance(line, str)
    assert line.strip()
    assert "\n" not in line


SAME = [
    # The example
    ("emails_sent/sending_accounts", "( emails_sent ) / sending_accounts", "call_formula"),
    ("emails_sent / sending_accounts", "(emails_sent/sending_accounts)", "call_formula"),
    ("emails_sent  /  sending_accounts", "((emails_sent) / (sending_accounts))", "call_formula"),
    ("a + b * c", "a + (b * c)", "call_formula"),
    ("a - b - c", "(a - b) - c", "call_formula"),
    ("avg(credit_balance per account)", "avg( credit_balance  per  account )", "call_formula"),
    ("rolling(emails_sent, 7 days)", "rolling( (emails_sent) ,7 days )", "call_formula"),
    (
        "emails_delivered / emails_sent as percent",
        "(emails_delivered)/(emails_sent) as percent",
        "metric_line",
    ),
    ("count() where status = 'delivered'", "count()  where  status='delivered'", "measure_line"),
    ("a = 1 and b = 2", "(a = 1) and (b = 2)", "condition"),
    ("price * quantity", "(price)*(quantity)", "row_value"),
    (
        "account with (users where country = 'US') > 0",
        "account with ( users  where country='US' )>0",
        "for_entry",
    ),
    (
        "account with any(user).country = 'US'",
        "account with any( user where user.country='US' )",
        "call_for_entry",
    ),
    (
        "account with not any(user).country = 'US'",
        "account with not (any(user).country = 'US')",
        "call_for_entry",
    ),
]


@pytest.mark.parametrize("a, b, form", SAME, ids=[f"{f}:{a}" for a, b, f in SAME])
def test_spacing_and_brackets_that_change_nothing_give_the_same_tree(a, b, form):
    assert parse(a, form) == parse(b, form)


@pytest.mark.parametrize("a, b, form", SAME, ids=[f"{f}:{a}" for a, b, f in SAME])
def test_spacing_and_brackets_that_change_nothing_give_the_same_canonical_line(a, b, form):
    # Two calls that differ only in spacing or redundant brackets give the same expr
    assert print_tree(parse(a, form)) == print_tree(parse(b, form))


@pytest.mark.parametrize(
    "a, b, form",
    [
        ("a - b - c", "a - (b - c)", "call_formula"),
        ("a / b / c", "a / (b / c)", "call_formula"),
        ("(a + b) * c", "a + b * c", "call_formula"),
        ("(a = 1 or b = 2) and c = 3", "a = 1 or (b = 2 and c = 3)", "condition"),
    ],
)
def test_brackets_that_change_the_meaning_change_the_tree_and_the_line(a, b, form):
    assert parse(a, form) != parse(b, form)
    assert print_tree(parse(a, form)) != print_tree(parse(b, form))


def test_the_canonical_line_of_a_composed_quotient_is_as_the_reference_draws_it():
    # {"emails_per_account": "emails_sent / sending_accounts"} has "expr": "emails_sent /
    # sending_accounts"
    assert (
        print_tree(parse("emails_sent/sending_accounts", "call_formula"))
        == "emails_sent / sending_accounts"
    )


# ---------------------------------------------------------------- Pigeon's lines
def _line_of(value) -> str:
    return value if isinstance(value, str) else value["is"]


def pigeon_measure_lines(texts: dict[str, str]) -> list[tuple[str, str]]:
    lines = []
    for path, text in sorted(texts.items()):
        if path.startswith("models/"):
            for name, value in (yaml.safe_load(text).get("measures") or {}).items():
                lines.append((name, _line_of(value)))
    return lines


def pigeon_metric_lines(texts: dict[str, str]) -> list[tuple[str, str]]:
    lines = []
    for path, text in sorted(texts.items()):
        if path.startswith("metrics/"):
            for name, value in yaml.safe_load(text).items():
                lines.append((name, _line_of(value)))
    return lines


def test_pigeon_has_the_measure_and_metric_lines_the_reference_lists(pigeon_texts):
    # Eight measures and three metrics
    measures = dict(pigeon_measure_lines(pigeon_texts))
    metrics = dict(pigeon_metric_lines(pigeon_texts))
    assert set(measures) == {
        "accounts",
        "users",
        "emails_sent",
        "emails_delivered",
        "sending_accounts",
        "sms_sent",
        "sms_cost",
        "credit_balance",
    }
    assert set(metrics) == {"delivery_rate", "avg_account_balance", "avg_daily_balance"}


def test_each_pigeon_measure_line_prints_as_the_file_has_it(pigeon_texts):
    for name, line in pigeon_measure_lines(pigeon_texts):
        assert print_tree(parse(line, "measure_line")) == line, name


def test_each_pigeon_metric_line_prints_as_the_file_has_it(pigeon_texts):
    for name, line in pigeon_metric_lines(pigeon_texts):
        assert print_tree(parse(line, "metric_line")) == line, name


@pytest.mark.parametrize("line", ["count()", "count_distinct(account)"])
def test_the_lines_the_reference_prints_in_its_worked_reply_print_as_written(line):
    assert print_tree(parse(line, "measure_line")) == line
