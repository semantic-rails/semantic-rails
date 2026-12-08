"""The loader: the route census, which refuses metrics and warns on measures."""

from __future__ import annotations

import pytest

ES, SMS, EM, GRAPH = (
    "models/email_sends.yml",
    "models/sms_sends.yml",
    "metrics/emails.yml",
    "graph.yml",
)
ROUTE_BLOCK = (
    "\n# Where there is more than one way, the way the business means.\nroutes:\n"
    "  email_sends -> account: through user      # the sender's account, not the campaign's\n"
)
THROUGH_USER = "email_sends -> account: through user"
THROUGH_CAMPAIGN = "email_sends -> account: through campaign"


@pytest.fixture
def no_route(pigeon_texts, edit):
    edit(pigeon_texts, GRAPH, ROUTE_BLOCK, "\n")
    return pigeon_texts


def add_metric(texts, line: str) -> str:
    texts[EM] = texts[EM] + line + "\n"
    return texts[EM]


# ---------------------------------------------------------------- a measure is warned about
def test_pigeon_without_its_route_loads(no_route, load):
    result = load(no_route)
    assert result.loaded is not None and result.package is not None


def test_pigeon_without_its_route_has_exactly_one_finding_the_route_needed_warning(no_route, load):
    result = load(no_route)
    assert [(f.code, f.severity, f.file, f.line) for f in result.findings] == [
        ("route_needed", "warning", ES, 10)
    ]


def test_the_measure_warning_fix_names_the_routes_line_to_add(no_route, load):
    (finding,) = load(no_route).findings
    assert "email_sends -> account" in finding.fix


def test_the_measure_warning_reaches_the_public_package(no_route, load):
    result = load(no_route)
    assert result.package.findings == result.findings


def test_a_measure_whose_prefix_pins_its_way_needs_no_route(no_route, load, edit):
    edit(no_route, ES, "count_distinct(account)", "count_distinct(user.account)")
    assert load(no_route).findings == ()


def test_a_measure_whose_table_holds_the_entity_needs_no_route(no_route, load, edit):
    # Own key; sms_sends holds account_id
    edit(
        no_route,
        SMS,
        "  sms_sent: count()",
        "  sms_sent: count()\n  sms_accounts: count_distinct(account)",
    )
    findings = load(no_route).findings
    assert [(f.code, f.file) for f in findings] == [("route_needed", ES)]


# ---------------------------------------------------------------- a metric is refused
@pytest.fixture
def metric_over_it(no_route):
    text = add_metric(no_route, "emails_per_sending_account: emails_sent / sending_accounts")
    return no_route, text


def test_a_metric_over_the_unrouted_measure_does_not_load(metric_over_it, load):
    texts, _ = metric_over_it
    result = load(texts)
    assert (result.loaded, result.package) == (None, None)


def test_the_metric_is_the_error_route_needed_at_its_file_and_line(
    metric_over_it, load, line_of, show
):
    texts, text = metric_over_it
    result = load(texts)
    errors = [(f.code, f.file, f.line) for f in result.findings if f.severity == "error"]
    assert errors == [("route_needed", EM, line_of(text, "emails_per_sending_account:"))], show(
        result
    )


def test_the_metric_error_fix_holds_both_routes_lines(metric_over_it, load):
    texts, _ = metric_over_it
    (error,) = [f for f in load(texts).findings if f.severity == "error"]
    assert THROUGH_USER in error.fix and THROUGH_CAMPAIGN in error.fix


def test_the_measure_warning_stands_beside_the_metric_error(metric_over_it, load):
    texts, _ = metric_over_it
    warnings = [(f.code, f.file, f.line) for f in load(texts).findings if f.severity == "warning"]
    assert warnings == [("route_needed", ES, 10)]


def test_the_same_metric_with_the_route_restored_loads(pigeon_texts, load):
    add_metric(pigeon_texts, "emails_per_sending_account: emails_sent / sending_accounts")
    result = load(pigeon_texts)
    assert result.findings == () and "emails_per_sending_account" in result.loaded.metrics


def test_two_unrouted_metrics_are_both_reported(no_route, load, line_of):
    add_metric(no_route, "emails_per_sending_account: emails_sent / sending_accounts")
    text = add_metric(no_route, "senders_per_day: avg(sending_accounts per day)")
    errors = sorted(
        f.line
        for f in load(no_route).findings
        if f.code == "route_needed" and f.severity == "error"
    )
    assert errors == [
        line_of(text, "emails_per_sending_account:"),
        line_of(text, "senders_per_day:"),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "sent_per_account: avg(emails_sent per account)",
        "sends_by_account:\n  is: emails_sent\n  for: [account with sms_sent > 1]",
        "eu_emails: emails_sent where account.region = 'EU'",
    ],
    ids=["a per account statistic", "an account in for", "an attribute of account in a where"],
)
def test_a_metric_reaching_the_entity_another_way_needs_the_route_too(
    no_route, load, line_of, has, show, line
):
    text = add_metric(no_route, line)
    result = load(no_route)
    assert has(result, "route_needed", EM, line_of(text, line.split(":")[0] + ":")), show(result)
    assert result.loaded is None


def test_a_metric_over_a_measure_whose_prefix_pins_the_way_loads(no_route, load, edit):
    edit(no_route, ES, "count_distinct(account)", "count_distinct(campaign.account)")
    add_metric(no_route, "emails_per_sending_account: emails_sent / sending_accounts")
    assert load(no_route).findings == ()


# ---------------------------------------------------------------- no way at all
NO_WAY = "us_sms:\n  is: sms_sent\n  for: [user with (users where country = 'US') > 0]"


def test_a_metric_reaching_an_entity_by_no_way_is_no_way_at_its_line(
    pigeon_texts, load, line_of, has, show
):
    text = add_metric(pigeon_texts, NO_WAY)
    result = load(pigeon_texts)
    assert has(result, "no_way", EM, line_of(text, "us_sms:")), show(result)
    assert result.loaded is None


def test_a_metric_whose_where_reads_an_attribute_by_no_way_is_no_way_at_its_line(
    pigeon_texts, load, line_of, has, show
):
    # "An attribute read in its where" is a reach the census counts; the SMS table has no plain way
    # to user
    text = add_metric(pigeon_texts, "us_sms: sms_sent where user.country = 'US'")
    result = load(pigeon_texts)
    assert has(result, "no_way", EM, line_of(text, "us_sms:")), show(result)
    assert result.loaded is None


def test_the_same_where_with_a_way_loads(pigeon_texts, load, show):
    add_metric(pigeon_texts, "eu_emails: emails_sent where account.region = 'EU'")
    result = load(pigeon_texts)
    assert result.findings == (), show(result)


def test_no_way_fix_names_the_readings_by_role(pigeon_texts, load, found):
    add_metric(pigeon_texts, NO_WAY)
    (finding,) = found(load(pigeon_texts), "no_way")
    assert "owner" in finding.fix and "billing" in finding.fix


def test_no_way_is_an_error(pigeon_texts, load, found):
    add_metric(pigeon_texts, NO_WAY)
    assert [f.severity for f in found(load(pigeon_texts), "no_way")] == ["error"]


def test_a_route_by_role_settles_a_metric_that_had_no_way(pigeon_texts, load, edit, show):
    add_metric(pigeon_texts, NO_WAY)
    edit(
        pigeon_texts,
        GRAPH,
        "through user      #",
        "through user\n  sms_sends -> user: through account as owner      #",
    )
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
