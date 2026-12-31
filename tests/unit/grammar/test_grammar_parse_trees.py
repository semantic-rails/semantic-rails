"""The rules held, each from the text alone.

- The measure line (`count()`, `count_distinct(<entity | role | chain | dimension>)`, `sum`, `avg`,
  `min`, `max`, `median`, `percentile(.., p)`, `last`, `first`), its suffixes `where`, `by`, `as` in
  that order, and the closed calls of a row value (`if`, `substr`, `date_trunc`, `cast`, `coalesce`,
  `date_diff`, `date_add`, `round`, ...), `null` as a call argument.
- Conditions (comparison, `in`, `not in`, `is null`, `is not null`, the text words, `not`, `and`,
  `or`, brackets); a literal is text, number, boolean or a period.
- The formula of a metric and of a call (arithmetic and its precedence, `where` on a name,
  statistics with `per` an entity, a chain or a grain, the time functions, `share`, `conversion`,
  `count_distinct(<dimension>)` in a call only), and `metric_line` with `as <unit>`.
- A warehouse column keeps its own spelling.
- A tab inside a quoted value of a condition is kept as a tab.
- The `for` scope words, period literals, order entries.
- A caller's row condition, every value a named parameter.
- A number with no point is an int, with one a Decimal, never a float; the parser does not resolve
  names (`count_distinct(account)` is a one-step Reference)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from semantic_rails.grammar import (
    And,
    AnyEntry,
    Arithmetic,
    CallNode,
    ChainStep,
    Comparison,
    Conversion,
    DistinctCount,
    ForEntry,
    GrammarError,
    If,
    InList,
    IsNull,
    KeySpec,
    LinkKey,
    Lit,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Not,
    Or,
    OrderEntry,
    Parameter,
    Period,
    Reference,
    RouteKey,
    RouteValue,
    Share,
    Statistic,
    TextMatch,
    TimeFunction,
    parse,
)


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


def text(value: str) -> Lit:
    return Lit("text", value)


def num(value) -> Lit:
    return Lit("number", value)


def m(function, argument=None, p=None, where=None, by=None, unit=None) -> MeasureLine:
    return MeasureLine(function, argument, p, where, by, unit)


# ---------------------------------------------------------------- measure lines
MEASURE_LINES = [
    # Pigeon's own lines
    ("count()", m("count")),
    (
        "count() where status = 'delivered'",
        m("count", where=Comparison(ref("status"), "=", text("delivered"))),
    ),
    ("count_distinct(account)", m("count_distinct", ref("account"))),
    ("sum(cost_usd) as usd", m("sum", ref("cost_usd"), unit="usd")),
    ("last(balance_usd) as usd", m("last", ref("balance_usd"), unit="usd")),
    # count() by paid_at
    ("count() by paid_at", m("count", by=ref("paid_at"))),
    # The meaning table
    ("count_distinct(campaign.account)", m("count_distinct", ref("campaign", "account"))),
    ("count_distinct(owner)", m("count_distinct", ref("owner"))),
    ("count_distinct(country)", m("count_distinct", ref("country"))),
    ("avg(latency_ms)", m("avg", ref("latency_ms"))),
    ("min(latency_ms)", m("min", ref("latency_ms"))),
    ("max(latency_ms)", m("max", ref("latency_ms"))),
    ("median(latency_ms)", m("median", ref("latency_ms"))),
    ("percentile(latency_ms, 0.9)", m("percentile", ref("latency_ms"), p=Decimal("0.9"))),
    ("first(balance_usd)", m("first", ref("balance_usd"))),
    ("sum(round(cost_usd, 2))", m("sum", CallNode("round", (ref("cost_usd"), num(2))))),
    # the three suffixes, in their fixed order
    (
        "sum(cost_usd) where status = 'delivered' by paid_at as eur",
        m(
            "sum",
            ref("cost_usd"),
            where=Comparison(ref("status"), "=", text("delivered")),
            by=ref("paid_at"),
            unit="eur",
        ),
    ),
    ("count() as count", m("count", unit="count")),
]


@pytest.mark.parametrize("line, tree", MEASURE_LINES, ids=[t for t, _ in MEASURE_LINES])
def test_a_measure_line_parses_into_its_measure_line_tree(line, tree):
    assert parse(line, "measure_line") == tree


def test_count_distinct_of_a_name_is_a_one_step_reference_the_parser_does_not_resolve():
    # "account" in count_distinct(account) and "status" in a where are both a one-step Reference;
    # which is an entity and which a column is the loader's to decide
    entity = parse("count_distinct(account)", "measure_line")
    dimension = parse("count_distinct(status)", "measure_line")
    assert entity.argument == ref("account")
    assert dimension.argument == ref("status")


# ---------------------------------------------------------------- row values
ROW_VALUES = [
    # slot_key and signup_month
    (
        "if(slot_id starts_with 'SLOT-', substr(slot_id, 6), slot_id)",
        If(
            TextMatch(ref("slot_id"), "starts_with", "SLOT-"),
            CallNode("substr", (ref("slot_id"), num(6))),
            ref("slot_id"),
        ),
    ),
    ("date_trunc('month', created_at)", CallNode("date_trunc", (text("month"), ref("created_at")))),
    (
        "if(plan = 'free', 'free', 'paid')",
        If(Comparison(ref("plan"), "=", text("free")), text("free"), text("paid")),
    ),
    (
        "if(segments > 1, 'yes', 'no')",
        If(Comparison(ref("segments"), ">", num(1)), text("yes"), text("no")),
    ),
    ("lower(plan)", CallNode("lower", (ref("plan"),))),
    # Null as a call's argument; coalesce for a blank that means none
    ("if(x > 0, x, null)", If(Comparison(ref("x"), ">", num(0)), ref("x"), Lit("null", None))),
    ("coalesce(goods_amount, 0)", CallNode("coalesce", (ref("goods_amount"), num(0)))),
    ("nullif(a, b)", CallNode("nullif", (ref("a"), ref("b")))),
    # Nested if for more branches
    (
        "if(x < 0, 'neg', if(x = 0, 'zero', 'pos'))",
        If(
            Comparison(ref("x"), "<", num(0)),
            text("neg"),
            If(Comparison(ref("x"), "=", num(0)), text("zero"), text("pos")),
        ),
    ),
    # The quoted unit, grain or type is a Lit of kind text
    ("cast(amount, 'integer')", CallNode("cast", (ref("amount"), text("integer")))),
    ("cast(amount, 'decimal(10,2)')", CallNode("cast", (ref("amount"), text("decimal(10,2)")))),
    (
        "date_diff('day', started_at, ended_at)",
        CallNode("date_diff", (text("day"), ref("started_at"), ref("ended_at"))),
    ),
    (
        "date_add('day', 7, created_at)",
        CallNode("date_add", (text("day"), num(7), ref("created_at"))),
    ),
    ("round(cost_usd)", CallNode("round", (ref("cost_usd"),))),
    ("now()", CallNode("now", ())),
    ("now", ref("now")),
    ("power(a, b)", CallNode("power", (ref("a"), ref("b")))),
    ("concat(a, b, c)", CallNode("concat", (ref("a"), ref("b"), ref("c")))),
    ("replace(t, 'a', 'b')", CallNode("replace", (ref("t"), text("a"), text("b")))),
    ("substring(t, 2, 3)", CallNode("substring", (ref("t"), num(2), num(3)))),
    # operands: a column, a number, a text, a boolean
    ("cost_usd", ref("cost_usd")),
    ("6", num(6)),
    ("0.9", Lit("number", Decimal("0.9"))),
    ("'x'", text("x")),
    ("true", Lit("boolean", True)),
    ("false", Lit("boolean", False)),
    # arithmetic, negation and brackets
    ("-x", Negative(ref("x"))),
    ("price * quantity", Arithmetic("*", ref("price"), ref("quantity"))),
    (
        "(price - discount) * quantity",
        Arithmetic("*", Arithmetic("-", ref("price"), ref("discount")), ref("quantity")),
    ),
    # A warehouse column keeps its own spelling
    ("RegionCode", ref("RegionCode")),
]


@pytest.mark.parametrize("value, tree", ROW_VALUES, ids=[t for t, _ in ROW_VALUES])
def test_a_row_value_parses_into_its_row_value_tree(value, tree):
    assert parse(value, "row_value") == tree


def test_every_call_name_in_a_row_value_is_lower_case_in_the_tree():
    tree = parse("upper(trim(name))", "row_value")
    assert tree == CallNode("upper", (CallNode("trim", (ref("name"),)),))


def test_a_number_written_without_a_point_is_an_int_and_with_one_a_decimal_never_a_float():
    whole = parse("6", "row_value")
    pointed = parse("0.9", "row_value")
    assert type(whole.value) is int
    assert type(pointed.value) is Decimal


def test_a_warehouse_column_that_is_a_grammar_word_is_read_in_double_quotes():
    # A column named like a grammar word is written in double quotes inside a row expression; it
    # parses, and reads one column
    tree = parse("date_trunc('day', \"month\")", "row_value")
    assert isinstance(tree, CallNode)
    assert tree.name == "date_trunc"
    assert isinstance(tree.args[1], Reference)
    assert len(tree.args[1].steps) == 1
    # the step names the warehouse column; whether the tree keeps the quotes is the parser's own
    assert tree.args[1].steps[0].name.strip('"') == "month"


def test_a_warehouse_column_with_other_characters_is_read_in_double_quotes_as_one_column():
    # A column whose name "has other characters" is written in double quotes
    tree = parse('lower("region-code")', "row_value")
    assert isinstance(tree, CallNode)
    assert isinstance(tree.args[0], Reference)
    assert [step.name.strip('"') for step in tree.args[0].steps] == ["region-code"]


# ---------------------------------------------------------------- conditions
CONDITIONS = [
    ("status = 'delivered'", Comparison(ref("status"), "=", text("delivered"))),
    (
        "campaign.channel = 'newsletter'",
        Comparison(ref("campaign", "channel"), "=", text("newsletter")),
    ),
    (
        "campaign.account.plan = 'pro'",
        Comparison(ref("campaign", "account", "plan"), "=", text("pro")),
    ),
    ("segments != 1", Comparison(ref("segments"), "!=", num(1))),
    ("segments < 2", Comparison(ref("segments"), "<", num(2))),
    ("segments <= 2", Comparison(ref("segments"), "<=", num(2))),
    ("segments > 2", Comparison(ref("segments"), ">", num(2))),
    ("segments >= 2", Comparison(ref("segments"), ">=", num(2))),
    ("cost_usd > 0.5", Comparison(ref("cost_usd"), ">", Lit("number", Decimal("0.5")))),
    ("shared = true", Comparison(ref("shared"), "=", Lit("boolean", True))),
    ("sent_at >= 2026-01-01", Comparison(ref("sent_at"), ">=", Lit("period", "2026-01-01"))),
    ("status in ('bounced', 'failed')", InList(ref("status"), (text("bounced"), text("failed")))),
    ("status not in ('bounced')", InList(ref("status"), (text("bounced"),), negated=True)),
    # Unknown and blank values
    ("region is null", IsNull(ref("region"))),
    ("region is not null", IsNull(ref("region"), negated=True)),
    ("region IS NULL", IsNull(ref("region"))),
    ("region iS NoT NuLl", IsNull(ref("region"), negated=True)),
    # The text words
    (
        "account.account_name contains 'Otter'",
        TextMatch(ref("account", "account_name"), "contains", "Otter"),
    ),
    ("name starts_with 'X'", TextMatch(ref("name"), "starts_with", "X")),
    ("name ends_with 'X'", TextMatch(ref("name"), "ends_with", "X")),
    (
        "not campaign.campaign_name starts_with 'test'",
        Not(TextMatch(ref("campaign", "campaign_name"), "starts_with", "test")),
    ),
    # and, or, not, brackets
    (
        "country = 'US' and role = 'admin'",
        And(
            (
                Comparison(ref("country"), "=", text("US")),
                Comparison(ref("role"), "=", text("admin")),
            )
        ),
    ),
    (
        "a = 1 and b = 2 and c = 3",
        And(
            (
                Comparison(ref("a"), "=", num(1)),
                Comparison(ref("b"), "=", num(2)),
                Comparison(ref("c"), "=", num(3)),
            )
        ),
    ),
    ("a = 1 or b = 2", Or((Comparison(ref("a"), "=", num(1)), Comparison(ref("b"), "=", num(2))))),
    (
        "(a = 1 or b = 2) and c = 3",
        And(
            (
                Or((Comparison(ref("a"), "=", num(1)), Comparison(ref("b"), "=", num(2)))),
                Comparison(ref("c"), "=", num(3)),
            )
        ),
    ),
    ("not status = 'bounced'", Not(Comparison(ref("status"), "=", text("bounced")))),
    # A having entry names a result column
    ("emails_sent > 100", Comparison(ref("emails_sent"), ">", num(100))),
    # The not-null bullet: the condition says "and <name> is not null"
    (
        "status != 'bounced' and status is not null",
        And(
            (Comparison(ref("status"), "!=", text("bounced")), IsNull(ref("status"), negated=True))
        ),
    ),
]


@pytest.mark.parametrize("condition, tree", CONDITIONS, ids=[t for t, _ in CONDITIONS])
def test_a_condition_parses_into_its_condition_tree(condition, tree):
    assert parse(condition, "condition") == tree


# "A tab inside a quoted value of a condition is kept as a tab."
@pytest.mark.parametrize(
    "condition, tree",
    [
        ("status = 'a\tb'", Comparison(ref("status"), "=", text("a\tb"))),
        ("status in ('a\tb', 'c')", InList(ref("status"), (text("a\tb"), text("c")))),
        ("name contains '\t'", TextMatch(ref("name"), "contains", "\t")),
    ],
    ids=["comparison", "in_list", "text_word"],
)
def test_a_tab_inside_a_quoted_value_of_a_condition_is_kept_as_a_tab(condition, tree):
    assert parse(condition, "condition") == tree


# ---------------------------------------------------------------- row conditions
ROW_CONDITIONS = [
    ("region = :region", Comparison(ref("region"), "=", Parameter("region"))),
    ("account_name contains :q", TextMatch(ref("account_name"), "contains", Parameter("q"))),
    (
        "region = :region and plan = :plan",
        And(
            (
                Comparison(ref("region"), "=", Parameter("region")),
                Comparison(ref("plan"), "=", Parameter("plan")),
            )
        ),
    ),
]


@pytest.mark.parametrize("condition, tree", ROW_CONDITIONS, ids=[t for t, _ in ROW_CONDITIONS])
def test_a_row_condition_parses_with_every_value_a_named_parameter(condition, tree):
    assert parse(condition, "row_condition") == tree


@pytest.mark.parametrize(
    "condition",
    [
        "region = 'EU'",
        "account_id = 5",
        "region = :region and plan = 'pro'",
        "region in ('EU', 'US')",
    ],
)
def test_a_row_condition_holding_a_literal_value_is_refused(condition):
    # A condition that "holds a literal value" is a fault of the view; row_condition gives a
    # Condition with every value a Parameter (fail-closed)
    with pytest.raises(GrammarError):
        parse(condition, "row_condition")


def test_a_named_parameter_is_refused_in_a_condition_that_is_not_a_row_condition():
    # Parameter is ":name, in a caller's row condition only"
    with pytest.raises(GrammarError):
        parse("region = :region", "condition")


# ---------------------------------------------------------------- formulas
CALL_FORMULAS = [
    ("emails_sent", NameRef("emails_sent")),
    (
        "emails_sent / sending_accounts",
        Arithmetic("/", NameRef("emails_sent"), NameRef("sending_accounts")),
    ),
    (
        "emails_delivered / emails_sent",
        Arithmetic("/", NameRef("emails_delivered"), NameRef("emails_sent")),
    ),
    (
        "emails_sent where status = 'bounced'",
        NameRef("emails_sent", Comparison(ref("status"), "=", text("bounced"))),
    ),
    ("rolling(emails_sent, 7 days)", TimeFunction("rolling", NameRef("emails_sent"), 7, "day")),
    ("previous(emails_sent, 1 year)", TimeFunction("previous", NameRef("emails_sent"), 1, "year")),
    (
        "avg(credit_balance per account)",
        Statistic("avg", NameRef("credit_balance"), ref("account"), None),
    ),
    ("avg(credit_balance per day)", Statistic("avg", NameRef("credit_balance"), "day", None)),
    # The other forms
    ("previous(emails_sent)", TimeFunction("previous", NameRef("emails_sent"))),
    (
        "previous(ytd(emails_sent))",
        TimeFunction("previous", TimeFunction("ytd", NameRef("emails_sent"))),
    ),
    ("ytd(emails_sent)", TimeFunction("ytd", NameRef("emails_sent"))),
    ("qtd(emails_sent)", TimeFunction("qtd", NameRef("emails_sent"))),
    ("mtd(emails_sent)", TimeFunction("mtd", NameRef("emails_sent"))),
    ("running(emails_sent)", TimeFunction("running", NameRef("emails_sent"))),
    (
        "running(emails_sent over all time)",
        TimeFunction("running", NameRef("emails_sent"), over_all_time=True),
    ),
    ("rolling(emails_sent, 1 day)", TimeFunction("rolling", NameRef("emails_sent"), 1, "day")),
    (
        "previous(emails_sent, 2 quarters)",
        TimeFunction("previous", NameRef("emails_sent"), 2, "quarter"),
    ),
    ("rolling(emails_sent, 3 months)", TimeFunction("rolling", NameRef("emails_sent"), 3, "month")),
    ("rolling(emails_sent, 2 weeks)", TimeFunction("rolling", NameRef("emails_sent"), 2, "week")),
    ("share(emails_sent)", Share(NameRef("emails_sent"))),
    (
        "share(emails_sent across account.plan)",
        Share(NameRef("emails_sent"), ref("account", "plan")),
    ),
    (
        "conversion(sessions, orders per customer, within 7 days)",
        Conversion("sessions", "orders", ("customer",), 7, "day"),
    ),
    (
        "conversion(sessions, orders per customer+store + region, within 7 days)",
        Conversion("sessions", "orders", ("customer", "store", "region"), 7, "day"),
    ),
    (
        "conversion(sessions, orders per customer, within 30 minutes)",
        Conversion("sessions", "orders", ("customer",), 30, "minute"),
    ),
    (
        "conversion(sessions, orders per customer, within 1 hour)",
        Conversion("sessions", "orders", ("customer",), 1, "hour"),
    ),
    ("avg(emails_sent)", Statistic("avg", NameRef("emails_sent"), None, None)),
    ("max(emails_sent per day)", Statistic("max", NameRef("emails_sent"), "day", None)),
    ("median(sms_cost)", Statistic("median", NameRef("sms_cost"), None, None)),
    (
        "percentile(sms_cost, 0.9)",
        Statistic("percentile", NameRef("sms_cost"), None, Decimal("0.9")),
    ),
    (
        "percentile(sms_cost per account, 0.9)",
        Statistic("percentile", NameRef("sms_cost"), ref("account"), Decimal("0.9")),
    ),
    (
        "min(credit_balance per user.account)",
        Statistic("min", NameRef("credit_balance"), ref("user", "account"), None),
    ),
    ("sum(credit_balance per week)", Statistic("sum", NameRef("credit_balance"), "week", None)),
    ("avg(weekly_actives per month)", Statistic("avg", NameRef("weekly_actives"), "month", None)),
    ("avg(x per quarter)", Statistic("avg", NameRef("x"), "quarter", None)),
    ("avg(x per year)", Statistic("avg", NameRef("x"), "year", None)),
    (
        "sum(max(credit_balance per account) per day)",
        Statistic(
            "sum", Statistic("max", NameRef("credit_balance"), ref("account"), None), "day", None
        ),
    ),
    (
        "avg(sms_cost) * sms_sent",
        Arithmetic("*", Statistic("avg", NameRef("sms_cost"), None, None), NameRef("sms_sent")),
    ),
    (
        "emails_sent - previous(emails_sent)",
        Arithmetic("-", NameRef("emails_sent"), TimeFunction("previous", NameRef("emails_sent"))),
    ),
    ("emails_sent * 100", Arithmetic("*", NameRef("emails_sent"), num(100))),
    (
        "requests / (1 / latency)",
        Arithmetic("/", NameRef("requests"), Arithmetic("/", num(1), NameRef("latency"))),
    ),
    ("-emails_sent", Negative(NameRef("emails_sent"))),
    # precedence: formula := term { + - term }, term := factor { * / factor }
    ("a + b * c", Arithmetic("+", NameRef("a"), Arithmetic("*", NameRef("b"), NameRef("c")))),
    ("a * b + c", Arithmetic("+", Arithmetic("*", NameRef("a"), NameRef("b")), NameRef("c"))),
    ("a - b - c", Arithmetic("-", Arithmetic("-", NameRef("a"), NameRef("b")), NameRef("c"))),
    ("a / b / c", Arithmetic("/", Arithmetic("/", NameRef("a"), NameRef("b")), NameRef("c"))),
    ("(a + b) * c", Arithmetic("*", Arithmetic("+", NameRef("a"), NameRef("b")), NameRef("c"))),
    # A distinct count of a dimension, composed in a call
    ("count_distinct(status)", DistinctCount(ref("status"))),
    ("count_distinct(user.country)", DistinctCount(ref("user", "country"))),
    # A call composes count_distinct of an entity, a role or a chain as well as of a dimension; the
    # parser does not resolve the name, so each is the same node
    ("count_distinct(account)", DistinctCount(ref("account"))),
    ("count_distinct(owner)", DistinctCount(ref("owner"))),
    ("count_distinct(campaign.account)", DistinctCount(ref("campaign", "account"))),
]


@pytest.mark.parametrize("formula, tree", CALL_FORMULAS, ids=[t for t, _ in CALL_FORMULAS])
def test_a_call_formula_parses_into_its_formula_tree(formula, tree):
    assert parse(formula, "call_formula") == tree


METRIC_LINES = [
    # pigeon/metrics/*.yml
    (
        "emails_delivered / emails_sent as percent",
        MetricLine(Arithmetic("/", NameRef("emails_delivered"), NameRef("emails_sent")), "percent"),
    ),
    (
        "avg(credit_balance per account)",
        MetricLine(Statistic("avg", NameRef("credit_balance"), ref("account"), None), None),
    ),
    (
        "avg(credit_balance per day)",
        MetricLine(Statistic("avg", NameRef("credit_balance"), "day", None), None),
    ),
    (
        "sms_cost / sms_sent as usd",
        MetricLine(Arithmetic("/", NameRef("sms_cost"), NameRef("sms_sent")), "usd"),
    ),
    ("emails_sent", MetricLine(NameRef("emails_sent"), None)),
    (
        "emails_delivered / emails_sent as ratio",
        MetricLine(Arithmetic("/", NameRef("emails_delivered"), NameRef("emails_sent")), "ratio"),
    ),
]


@pytest.mark.parametrize("line, tree", METRIC_LINES, ids=[t for t, _ in METRIC_LINES])
def test_a_metric_line_parses_into_a_metric_line_with_its_unit(line, tree):
    assert parse(line, "metric_line") == tree


def test_a_composed_count_distinct_parses_in_a_call_and_is_refused_in_a_metric_file():
    # Only a call composes count_distinct(<dimension>); in a metric file it is unknown_function,
    # whose fix is the measure line to write in the model
    assert parse("count_distinct(status)", "call_formula") == DistinctCount(ref("status"))
    with pytest.raises(GrammarError) as caught:
        parse("count_distinct(status)", "metric_line")
    assert caught.value.code == "unknown_function"
    assert "count_distinct(status)" in caught.value.fix


# ---------------------------------------------------------------- for entries
FOR_ENTRIES = [
    ("account with sms_sent > 1", ForEntry("account", "sms_sent", ">", 1, None, None)),
    (
        "account with sms_sent > 1 over window",
        ForEntry("account", "sms_sent", ">", 1, None, "window"),
    ),
    (
        "account with (users where country = 'US' and role = 'admin') > 0",
        ForEntry(
            "account",
            "users",
            ">",
            0,
            And(
                (
                    Comparison(ref("country"), "=", text("US")),
                    Comparison(ref("role"), "=", text("admin")),
                )
            ),
            None,
        ),
    ),
    (
        "account with (users where country = 'US') = 0 over all time",
        ForEntry(
            "account", "users", "=", 0, Comparison(ref("country"), "=", text("US")), "all_time"
        ),
    ),
    (
        "account with (users where country = 'US') > 0 over window",
        ForEntry("account", "users", ">", 0, Comparison(ref("country"), "=", text("US")), "window"),
    ),
    (
        "account with (users where country = 'US') > 1 over 2025-12",
        ForEntry(
            "account",
            "users",
            ">",
            1,
            Comparison(ref("country"), "=", text("US")),
            Period("2025-12", "month", dt.date(2025, 12, 1), dt.date(2025, 12, 31)),
        ),
    ),
    (
        "account with sms_sent > 1 over 2025-12",
        ForEntry(
            "account",
            "sms_sent",
            ">",
            1,
            None,
            Period("2025-12", "month", dt.date(2025, 12, 1), dt.date(2025, 12, 31)),
        ),
    ),
    (
        "account with sms_cost >= 1.5",
        ForEntry("account", "sms_cost", ">=", Decimal("1.5"), None, None),
    ),
    ("user with emails_sent != 0", ForEntry("user", "emails_sent", "!=", 0, None, None)),
]


@pytest.mark.parametrize("entry, tree", FOR_ENTRIES, ids=[t for t, _ in FOR_ENTRIES])
def test_a_for_entry_parses_into_entity_measure_comparison_number_where_and_scope(entry, tree):
    assert parse(entry, "for_entry") == tree


def _country(op="="):
    name = Reference((ChainStep("user"), ChainStep("country")))
    return Comparison(name, op, Lit("text", "US"))


ANY_ENTRIES = [
    ("any(user)", ">", None, None),
    ("not any(user) over all time", "=", None, "all_time"),
    ("any(user).country = 'US'", ">", _country(), None),
    ("any(user).country != 'US' over window", ">", _country("!="), "window"),
    ("not any(user).country = 'US'", "=", _country(), None),
    ("not not any(user).country = 'US'", ">", _country(), None),
    ("any(user where user.country = 'US')", ">", _country(), None),
    ("not any(user where not user.country = 'US')", "=", Not(_country()), None),
]


@pytest.mark.parametrize("test, op, where, scope", ANY_ENTRIES, ids=[t for t, *_ in ANY_ENTRIES])
def test_an_entry_of_any_member_reads_as_a_count_above_0_or_at_0(test, op, where, scope):
    tree = parse(f"account with {test}", "call_for_entry")
    assert tree == AnyEntry("account", "any(user)", op, 0, where, scope, "user")


@pytest.mark.parametrize("entry, tree", FOR_ENTRIES, ids=[t for t, _ in FOR_ENTRIES])
def test_a_call_reads_an_entry_of_a_measure_as_a_package_does(entry, tree):
    assert parse(entry, "call_for_entry") == tree


# ---------------------------------------------------------------- references
REFERENCES = [
    ("account", ref("account")),
    ("status", ref("status")),
    ("account.plan", ref("account", "plan")),
    ("user.account.plan", ref("user", "account", "plan")),
    ("campaign.account.plan", ref("campaign", "account", "plan")),
    ("owner.country", ref("owner", "country")),
    ("order.ordered_at", ref("order", "ordered_at")),
    # any_user_country
    ("any(user).country", Reference((ChainStep("user", any=True), ChainStep("country")))),
    (
        "account.any(user).country",
        Reference((ChainStep("account"), ChainStep("user", any=True), ChainStep("country"))),
    ),
    (
        "any(order).any(item).product_type",
        Reference(
            (ChainStep("order", any=True), ChainStep("item", any=True), ChainStep("product_type"))
        ),
    ),
    (
        "owner.any(order).store",
        Reference((ChainStep("owner"), ChainStep("order", any=True), ChainStep("store"))),
    ),
    ("RegionCode", ref("RegionCode")),
]


@pytest.mark.parametrize("reference, tree", REFERENCES, ids=[t for t, _ in REFERENCES])
def test_a_reference_parses_into_its_steps_in_the_order_written(reference, tree):
    assert parse(reference, "reference") == tree


# ---------------------------------------------------------------- order entries
@pytest.mark.parametrize(
    "entry, tree",
    [
        ("emails_sent desc", OrderEntry("emails_sent", True)),
        ("emails_sent asc", OrderEntry("emails_sent", False)),
        ("emails_sent", OrderEntry("emails_sent", False)),
    ],
)
def test_an_order_entry_reads_its_column_and_direction_with_asc_the_default(entry, tree):
    assert parse(entry, "order_entry") == tree


# ---------------------------------------------------------------- periods
PERIODS = [
    ("2026", Period("2026", "year", dt.date(2026, 1, 1), dt.date(2026, 12, 31))),
    ("2026-Q1", Period("2026-Q1", "quarter", dt.date(2026, 1, 1), dt.date(2026, 3, 31))),
    ("2026-Q4", Period("2026-Q4", "quarter", dt.date(2026, 10, 1), dt.date(2026, 12, 31))),
    ("2026-01", Period("2026-01", "month", dt.date(2026, 1, 1), dt.date(2026, 1, 31))),
    ("2026-03", Period("2026-03", "month", dt.date(2026, 3, 1), dt.date(2026, 3, 31))),
    ("2026-06", Period("2026-06", "month", dt.date(2026, 6, 1), dt.date(2026, 6, 30))),
    ("2026-02", Period("2026-02", "month", dt.date(2026, 2, 1), dt.date(2026, 2, 28))),
    ("2024-02", Period("2024-02", "month", dt.date(2024, 2, 1), dt.date(2024, 2, 29))),
    ("2026-06-30", Period("2026-06-30", "day", dt.date(2026, 6, 30), dt.date(2026, 6, 30))),
    # A week is written as its first day
    ("2026-01-05", Period("2026-01-05", "day", dt.date(2026, 1, 5), dt.date(2026, 1, 5))),
]


@pytest.mark.parametrize("literal, tree", PERIODS, ids=[t for t, _ in PERIODS])
def test_a_period_literal_gives_its_size_and_both_days_included(literal, tree):
    assert parse(literal, "period") == tree


@pytest.mark.parametrize(
    "literal",
    [
        "last 3 months",
        "2026-13",
        "2026-Q5",
        "2026-02-30",
        "2026-W02",
        "26-01",
        "2026/01",
        "",
    ],
)
def test_a_period_literal_the_grammar_cannot_read_is_refused(literal):
    # Absolute literals only, no relative literal, no week literal
    with pytest.raises(GrammarError):
        parse(literal, "period")


# ---------------------------------------------------------------- keys, links, routes
@pytest.mark.parametrize(
    "value, tree",
    [
        ("primary account", KeySpec("primary", "account", None)),
        ("foreign user as owner", KeySpec("foreign", "user", "owner")),
        ("foreign user as billing", KeySpec("foreign", "user", "billing")),
        ("unique account", KeySpec("unique", "account", None)),
        ("unique user as sender", KeySpec("unique", "user", "sender")),
        ("foreign customer_account", KeySpec("foreign", "customer_account", None)),
        # daily_rate_key
        ("primary daily_rate", KeySpec("primary", "daily_rate", None)),
    ],
)
def test_a_key_line_value_parses_into_kind_entity_and_role(value, tree):
    assert parse(value, "key_line") == tree


@pytest.mark.parametrize(
    "columns, tree",
    [
        ("account_id", ("account_id",)),
        ("currency + rate_date", ("currency", "rate_date")),
        ("currency+rate_date", ("currency", "rate_date")),
        # A warehouse column keeps its own spelling (CAID: foreign customer_account)
        ("CAID", ("CAID",)),
    ],
)
def test_the_left_of_a_key_line_gives_its_columns_in_order(columns, tree):
    assert parse(columns, "key_columns") == tree


@pytest.mark.parametrize(
    "key, tree",
    [
        ("user -> account", LinkKey("user", "account", "->")),
        ("campaign -> account", LinkKey("campaign", "account", "->")),
        ("tag <-> account", LinkKey("tag", "account", "<->")),
        ("user->account", LinkKey("user", "account", "->")),
    ],
)
def test_a_link_key_parses_into_source_target_and_arrow(key, tree):
    assert parse(key, "link_key") == tree


@pytest.mark.parametrize(
    "key, tree",
    [
        ("email_sends -> account", RouteKey("email_sends", "account")),
        ("accounts -> user", RouteKey("accounts", "user")),
        ("email_sends->account", RouteKey("email_sends", "account")),
    ],
)
def test_a_route_key_parses_into_model_and_entity(key, tree):
    assert parse(key, "route_key") == tree


@pytest.mark.parametrize(
    "value, tree",
    [
        ("through user", RouteValue(("user",), None)),
        ("through order.customer", RouteValue(("order", "customer"), None)),
        ("through sender", RouteValue(("sender",), None)),
        # owner_route
        ("as owner", RouteValue((), "owner")),
        ("through account as owner", RouteValue(("account",), "owner")),
    ],
)
def test_a_route_value_parses_into_the_names_between_and_the_role(value, tree):
    assert parse(value, "route_value") == tree


# ---------------------------------------------------------------- the warehouse
@pytest.mark.parametrize("value", ["trim(name)", "date_diff('week', started_at, ended_at)"])
@pytest.mark.parametrize("warehouse", [None, "duckdb", "postgres"])
def test_a_call_every_warehouse_named_can_take_parses_with_or_without_the_warehouse(
    value, warehouse
):
    tree = parse(value, "row_value", warehouse=warehouse)
    assert isinstance(tree, CallNode)


@pytest.mark.parametrize(
    "value, form",
    [
        ("trim(name)", "row_value"),
        ("date_diff('week', started_at, ended_at)", "row_value"),
        ("sum(length(trim(name)))", "measure_line"),
    ],
)
def test_a_call_clickhouse_cannot_take_is_bad_call_when_the_warehouse_is_clickhouse(value, form):
    # Trim and a week unit of date_diff are bad_call on ClickHouse
    with pytest.raises(GrammarError) as caught:
        parse(value, form, warehouse="clickhouse")
    assert caught.value.code == "bad_call"


def test_with_no_warehouse_only_the_portable_checks_run():
    # With None only the portable checks run, so trim parses
    assert parse("trim(name)", "row_value") == CallNode("trim", (ref("name"),))
