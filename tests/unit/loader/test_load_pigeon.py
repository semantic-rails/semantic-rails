"""The loader: Pigeon loads into the loader's types."""

from __future__ import annotations

import re

import pytest

from semantic_rails.grammar import (
    Arithmetic,
    ChainStep,
    Comparison,
    Governance,
    Lit,
    MeasureLine,
    NameRef,
    Reference,
    Statistic,
)
from semantic_rails.package_model import (
    ClockDef,
    EntityDef,
    EntityGraph,
    KeyLine,
    LinkDef,
    LoadedPackage,
    LoadResult,
    MeasureDef,
    ModelDef,
    Package,
    RouteDef,
    SnapshotDef,
)


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


EVENT_COUNT = Governance(
    "event_count",
    frozenset(
        {
            "sum",
            "avg",
            "min",
            "max",
            "median",
            "percentile",
            "previous",
            "ytd",
            "qtd",
            "mtd",
            "running",
            "rolling",
            "share",
        }
    ),
    True,
    True,
)

MODELS = {
    "accounts": ModelDef(
        name="accounts",
        file="models/accounts.yml",
        table="accounts",
        keys=(
            KeyLine(("account_id",), "primary", "account", None, 3),
            KeyLine(("owner_user_id",), "foreign", "user", "owner", 4),
            KeyLine(("billing_user_id",), "foreign", "user", "billing", 5),
        ),
        derived={},
        clocks=(ClockDef("created_at", None),),
        dimensions=("account_name", "plan", "region"),
        measures=("accounts",),
        snapshot=None,
        valid=None,
        shared=False,
        rollups={},
        description=None,
    ),
    "users": ModelDef(
        name="users",
        file="models/users.yml",
        table="users",
        keys=(
            KeyLine(("user_id",), "primary", "user", None, 3),
            KeyLine(("account_id",), "foreign", "account", None, 4),
        ),
        derived={},
        clocks=(ClockDef("created_at", None),),
        dimensions=("country", "role"),
        measures=("users",),
        snapshot=None,
        valid=None,
        shared=False,
        rollups={},
        description=None,
    ),
    "campaigns": ModelDef(
        name="campaigns",
        file="models/campaigns.yml",
        table="campaigns",
        keys=(
            KeyLine(("campaign_id",), "primary", "campaign", None, 3),
            KeyLine(("account_id",), "foreign", "account", None, 4),
        ),
        derived={},
        clocks=(),
        dimensions=("campaign_name", "channel"),
        measures=(),
        snapshot=None,
        valid=None,
        shared=False,
        rollups={},
        description=None,
    ),
    "email_sends": ModelDef(
        name="email_sends",
        file="models/email_sends.yml",
        table="email_sends",
        keys=(
            KeyLine(("sender_user_id",), "foreign", "user", None, 3),
            KeyLine(("campaign_id",), "foreign", "campaign", None, 4),
        ),
        derived={},
        clocks=(ClockDef("sent_at", None),),
        dimensions=("status",),
        measures=("emails_sent", "emails_delivered", "sending_accounts"),
        snapshot=None,
        valid=None,
        shared=False,
        rollups={},
        description=None,
    ),
    "sms_sends": ModelDef(
        name="sms_sends",
        file="models/sms_sends.yml",
        table="sms_sends",
        keys=(KeyLine(("account_id",), "foreign", "account", None, 3),),
        derived={},
        clocks=(ClockDef("sent_at", None),),
        dimensions=("segments",),
        measures=("sms_sent", "sms_cost"),
        snapshot=None,
        valid=None,
        shared=False,
        rollups={},
        description=None,
    ),
    "credit_balances_daily": ModelDef(
        name="credit_balances_daily",
        file="models/credit_balances_daily.yml",
        table="credit_balances_daily",
        keys=(KeyLine(("account_id",), "foreign", "account", None, 3),),
        derived={},
        clocks=(ClockDef("balance_date", None),),
        dimensions=(),
        measures=("credit_balance",),
        snapshot=SnapshotDef("account", "balance_date", None, 5),
        valid=None,
        shared=False,
        rollups={},
        description=None,
    ),
}

PIGEON_GRAPH = EntityGraph(
    entities={
        "account": EntityDef(
            "account",
            (),
            "accounts",
            (),
            {"account_name": "accounts", "plan": "accounts", "region": "accounts"},
        ),
        "user": EntityDef("user", (), "users", (), {"country": "users", "role": "users"}),
        "campaign": EntityDef(
            "campaign", (), "campaigns", (), {"campaign_name": "campaigns", "channel": "campaigns"}
        ),
    },
    links=(
        LinkDef("user", "account", "->", "users", "many_to_one", False, None, 10),
        LinkDef("campaign", "account", "->", "campaigns", "many_to_one", False, None, 11),
    ),
    routes=(RouteDef("email_sends", "account", ("user",), None, 15),),
)

# (measure, model, file, line, line as written after the name, unit, class, across_groups, across_periods)
MEASURES = [
    ("accounts", "accounts", "models/accounts.yml", 9, "count()", None, "event_count", True, True),
    ("users", "users", "models/users.yml", 8, "count()", None, "event_count", True, True),
    (
        "emails_sent",
        "email_sends",
        "models/email_sends.yml",
        8,
        "count()",
        None,
        "event_count",
        True,
        True,
    ),
    (
        "emails_delivered",
        "email_sends",
        "models/email_sends.yml",
        9,
        "count() where status = 'delivered'",
        None,
        "event_count",
        True,
        True,
    ),
    (
        "sending_accounts",
        "email_sends",
        "models/email_sends.yml",
        10,
        "count_distinct(account)",
        None,
        "distinct",
        False,
        False,
    ),
    (
        "sms_sent",
        "sms_sends",
        "models/sms_sends.yml",
        7,
        "count()",
        None,
        "event_count",
        True,
        True,
    ),
    (
        "sms_cost",
        "sms_sends",
        "models/sms_sends.yml",
        8,
        "sum(cost_usd) as usd",
        "usd",
        "additive_flow",
        True,
        True,
    ),
    (
        "credit_balance",
        "credit_balances_daily",
        "models/credit_balances_daily.yml",
        7,
        "last(balance_usd) as usd",
        "usd",
        "snapshot",
        True,
        False,
    ),
]


# ---------------------------------------------------------------- the counts
def test_pigeon_loads_with_no_finding(pigeon_load):
    assert pigeon_load.findings == ()


def test_pigeon_load_result_holds_the_loaded_package_and_the_public_package(pigeon_load):
    assert isinstance(pigeon_load, LoadResult)
    assert isinstance(pigeon_load.loaded, LoadedPackage)
    assert isinstance(pigeon_load.package, Package)


def test_pigeon_has_six_models(pigeon_load):
    assert sorted(pigeon_load.loaded.models) == sorted(MODELS)


def test_pigeon_has_eight_measures(pigeon_load):
    assert sorted(pigeon_load.loaded.measures) == sorted(m[0] for m in MEASURES)


def test_pigeon_has_three_metrics(pigeon_load):
    assert sorted(pigeon_load.loaded.metrics) == [
        "avg_account_balance",
        "avg_daily_balance",
        "delivery_rate",
    ]


def test_pigeon_has_three_entities_in_graph_yml_order(pigeon_load):
    assert list(pigeon_load.loaded.graph.entities) == ["account", "user", "campaign"]


def test_pigeon_has_two_links_and_one_route(pigeon_load):
    assert (len(pigeon_load.loaded.graph.links), len(pigeon_load.loaded.graph.routes)) == (2, 1)


# ---------------------------------------------------------------- each value its file writes
@pytest.mark.parametrize("name", list(MODELS))
def test_each_pigeon_model_loads_as_its_file_writes_it(pigeon_load, name):
    assert pigeon_load.loaded.models[name] == MODELS[name]


def test_the_pigeon_entity_graph_is_the_one_the_reference_draws(pigeon_load):
    assert pigeon_load.loaded.graph == PIGEON_GRAPH


@pytest.mark.parametrize("name", ["account", "user", "campaign"])
def test_each_pigeon_entity_is_held_as_primary_by_its_member_table(pigeon_load, name):
    assert pigeon_load.loaded.graph.entities[name] == PIGEON_GRAPH.entities[name]


def test_emails_delivered_loads_as_the_reference_draws_it(pigeon_load):
    assert pigeon_load.loaded.measures["emails_delivered"] == MeasureDef(
        name="emails_delivered",
        model="email_sends",
        tree=MeasureLine(
            "count",
            None,
            None,
            Comparison(ref("status"), "=", Lit("text", "delivered")),
            None,
            None,
        ),
        text="count() where status = 'delivered'",
        governance=EVENT_COUNT,
        allow=None,
        pinned_clock=None,
        unit=None,
        internal=False,
        gaps=None,
        description=None,
        tags=(),
        file="models/email_sends.yml",
        line=9,
    )


@pytest.mark.parametrize(
    "name, model, file, line, text, unit, cls, groups, periods",
    MEASURES,
    ids=[m[0] for m in MEASURES],
)
def test_each_pigeon_measure_has_its_model_file_line_and_unit(
    pigeon_load, name, model, file, line, text, unit, cls, groups, periods
):
    measure = pigeon_load.loaded.measures[name]
    assert (measure.name, measure.model, measure.file, measure.line, measure.unit) == (
        name,
        model,
        file,
        line,
        unit,
    )


@pytest.mark.parametrize(
    "name, model, file, line, text, unit, cls, groups, periods",
    MEASURES,
    ids=[m[0] for m in MEASURES],
)
def test_each_pigeon_measure_text_is_its_line_as_the_file_writes_it(
    pigeon_load, name, model, file, line, text, unit, cls, groups, periods
):
    assert pigeon_load.loaded.measures[name].text == text


@pytest.mark.parametrize(
    "name, model, file, line, text, unit, cls, groups, periods",
    MEASURES,
    ids=[m[0] for m in MEASURES],
)
def test_each_pigeon_measure_has_the_class_the_reference_infers(
    pigeon_load, name, model, file, line, text, unit, cls, groups, periods
):
    assert pigeon_load.loaded.measures[name].governance.measure_class == cls


@pytest.mark.parametrize(
    "name, model, file, line, text, unit, cls, groups, periods",
    MEASURES,
    ids=[m[0] for m in MEASURES],
)
def test_each_pigeon_measure_may_be_added_up_as_the_reference_says(
    pigeon_load, name, model, file, line, text, unit, cls, groups, periods
):
    governance = pigeon_load.loaded.measures[name].governance
    assert (governance.across_groups, governance.across_periods) == (groups, periods)


def test_emails_sent_allows_every_operation_but_conversion(pigeon_load):
    # email_sends has no primary key line, so conversion is not allowed
    assert pigeon_load.loaded.measures["emails_sent"].governance == EVENT_COUNT


@pytest.mark.parametrize(
    "name, model_has_primary_key",
    [
        ("accounts", True),
        ("users", True),
        ("emails_sent", False),
        ("emails_delivered", False),
        ("sms_sent", False),
    ],
    ids=["accounts", "users", "emails_sent", "emails_delivered", "sms_sent"],
)
def test_an_event_count_allows_conversion_only_when_its_model_has_a_primary_key_line(
    pigeon_load, name, model_has_primary_key
):
    # A conversion operand's table needs a primary key line
    assert (
        "conversion" in pigeon_load.loaded.measures[name].governance.allows
    ) is model_has_primary_key


@pytest.mark.parametrize("name", ["sms_cost", "credit_balance", "sending_accounts"])
def test_a_measure_that_is_not_an_event_count_never_allows_conversion(pigeon_load, name):
    # Conversion is unsupported for every class but the event count
    assert "conversion" not in pigeon_load.loaded.measures[name].governance.allows


@pytest.mark.parametrize("name", [m[0] for m in MEASURES])
def test_no_pigeon_measure_is_internal_pinned_or_narrowed(pigeon_load, name):
    measure = pigeon_load.loaded.measures[name]
    assert (measure.internal, measure.pinned_clock, measure.allow, measure.gaps, measure.tags) == (
        False,
        None,
        None,
        None,
        (),
    )


def test_sending_accounts_counts_the_entity_account(pigeon_load):
    assert pigeon_load.loaded.measures["sending_accounts"].tree == MeasureLine(
        "count_distinct", ref("account"), None, None, None, None
    )


def test_sms_cost_and_credit_balance_trees_are_those_of_the_reference(pigeon_load):
    measures = pigeon_load.loaded.measures
    assert measures["sms_cost"].tree == MeasureLine("sum", ref("cost_usd"), None, None, None, "usd")
    assert measures["credit_balance"].tree == MeasureLine(
        "last", ref("balance_usd"), None, None, None, "usd"
    )


def test_delivery_rate_loads_as_a_quotient_in_percent(pigeon_load):
    metric = pigeon_load.loaded.metrics["delivery_rate"]
    assert metric.tree == Arithmetic("/", NameRef("emails_delivered"), NameRef("emails_sent"))
    assert (metric.unit, metric.file, metric.line) == ("percent", "metrics/emails.yml", 1)


def test_delivery_rate_text_is_its_line_without_the_unit(pigeon_load):
    assert pigeon_load.loaded.metrics["delivery_rate"].text == "emails_delivered / emails_sent"


def test_avg_account_balance_is_a_statistic_per_account(pigeon_load):
    metric = pigeon_load.loaded.metrics["avg_account_balance"]
    assert metric.tree == Statistic("avg", NameRef("credit_balance"), ref("account"), None)
    assert (metric.unit, metric.file, metric.line, metric.description) == (
        None,
        "metrics/balances.yml",
        1,
        None,
    )


def test_avg_daily_balance_long_form_is_a_statistic_per_day_with_its_description(pigeon_load):
    metric = pigeon_load.loaded.metrics["avg_daily_balance"]
    assert metric.tree == Statistic("avg", NameRef("credit_balance"), "day", None)
    assert (metric.file, metric.line) == ("metrics/balances.yml", 2)
    assert metric.description == "The average day's total credit balance across all accounts."


@pytest.mark.parametrize("name", ["delivery_rate", "avg_account_balance", "avg_daily_balance"])
def test_no_pigeon_metric_is_internal_or_filtered(pigeon_load, name):
    metric = pigeon_load.loaded.metrics[name]
    assert (metric.internal, metric.for_, metric.tags) == (False, (), ())


# ---------------------------------------------------------------- the package settings
def test_pigeon_package_settings_are_those_package_yml_writes(pigeon_load):
    loaded = pigeon_load.loaded
    assert (loaded.name, loaded.warehouse, loaded.schema, loaded.timezone, loaded.week_start) == (
        "pigeon",
        "duckdb",
        "pigeon",
        "UTC",
        "monday",
    )
    assert (loaded.empty_periods, loaded.empty_periods_set_by, loaded.snapshot_gaps) == (
        "none",
        "package",
        "none",
    )


def test_pigeon_names_no_connection(pigeon_load):
    assert pigeon_load.loaded.connection is None


def test_the_public_package_carries_the_loaded_values(pigeon_load):
    package, loaded = pigeon_load.package, pigeon_load.loaded
    assert (package.name, package.revision, package.warehouse, package.timezone) == (
        loaded.name,
        loaded.revision,
        loaded.warehouse,
        loaded.timezone,
    )
    assert package.findings == ()


def test_the_revision_is_12_lower_case_hex_characters_starting_sha256(pigeon_load):
    loaded = pigeon_load.loaded
    assert re.fullmatch(r"[0-9a-f]{12}", loaded.revision)
    assert re.fullmatch(r"[0-9a-f]{64}", loaded.sha256)
    assert loaded.sha256.startswith(loaded.revision)


def test_empty_periods_set_by_is_default_when_package_yml_writes_no_fill(pigeon_texts, edit, load):
    edit(pigeon_texts, "package.yml", "fill:\n  empty_periods: none\n  snapshot_gaps: none\n", "")
    loaded = load(pigeon_texts).loaded
    assert (loaded.empty_periods, loaded.empty_periods_set_by, loaded.snapshot_gaps) == (
        "none",
        "default",
        "none",
    )


def test_timezone_and_week_start_default_to_utc_and_monday(pigeon_texts, edit, load):
    edit(pigeon_texts, "package.yml", "timezone: UTC\nweek_start: monday\n", "")
    loaded = load(pigeon_texts).loaded
    assert (loaded.timezone, loaded.week_start) == ("UTC", "monday")


def test_the_package_name_defaults_to_the_last_part_of_root(pigeon_texts, edit, load):
    edit(pigeon_texts, "package.yml", "package: pigeon\n", "")
    result = load(pigeon_texts, root="projects/semantic/shop")
    assert (result.loaded.name, result.package.name) == ("shop", "shop")


def test_week_start_sunday_and_a_dotted_schema_load(pigeon_texts, edit, load):
    edit(pigeon_texts, "package.yml", "week_start: monday", "week_start: sunday")
    edit(pigeon_texts, "package.yml", "schema: pigeon", "schema: analytics.pigeon")
    loaded = load(pigeon_texts).loaded
    assert (loaded.week_start, loaded.schema) == ("sunday", "analytics.pigeon")


def test_fill_zero_and_carry_forward_are_read(pigeon_texts, edit, load):
    edit(pigeon_texts, "package.yml", "empty_periods: none", "empty_periods: zero")
    edit(pigeon_texts, "package.yml", "snapshot_gaps: none", "snapshot_gaps: carry_forward")
    loaded = load(pigeon_texts).loaded
    assert (loaded.empty_periods, loaded.snapshot_gaps) == ("zero", "carry_forward")


def test_a_table_gaps_override_is_kept_on_its_snapshot(pigeon_texts, edit, load):
    edit(
        pigeon_texts,
        "models/credit_balances_daily.yml",
        "every: balance_date}",
        "every: balance_date, gaps: carry_forward}",
    )
    snapshot = load(pigeon_texts).loaded.models["credit_balances_daily"].snapshot
    assert snapshot == SnapshotDef("account", "balance_date", "carry_forward", 5)
