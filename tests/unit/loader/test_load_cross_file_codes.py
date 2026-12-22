"""The loader: the cross-file rules through `load_package_texts`, each at its file and line, with what
its fix names; and the cross-file forms that load."""

from __future__ import annotations

import pytest

from semantic_rails.grammar import ChainStep, Comparison, ForEntry, Lit, Reference
from semantic_rails.package_model import ClockDef

ES, SMS, CB, ACC, USERS, CAMP = (
    "models/email_sends.yml",
    "models/sms_sends.yml",
    "models/credit_balances_daily.yml",
    "models/accounts.yml",
    "models/users.yml",
    "models/campaigns.yml",
)
EM, BAL, GRAPH = "metrics/emails.yml", "metrics/balances.yml", "graph.yml"
NO_ROUTE = (
    GRAPH,
    "\n# Where there is more than one way, the way the business means.\nroutes:\n"
    "  email_sends -> account: through user      # the sender's account, not the campaign's\n",
    "\n",
)


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


def metric(line: str) -> tuple:
    return (EM, "as percent\n", f"as percent\n{line}\n")


def new_file(path: str, text: str) -> tuple:
    return (path, None, text)


def apply(texts, changes):
    for path, old, new in changes:
        if old is None:
            texts[path] = new
        else:
            assert texts[path].count(old) == 1, f"test fault: {old!r} not once in {path}"
            texts[path] = texts[path].replace(old, new)


ENTITY_MAP = (
    GRAPH,
    "entities: [account, user, campaign]",
    "entities:\n  account: {disallowed_names: [acct, client]}\n  user: {}\n  campaign: {}",
)

# (id, changes, code, file, needle in that file, a token the fix names or None)
CASES = [
    (
        "a key naming an entity graph.yml does not list",
        [(SMS, "account_id: foreign account", "account_id: foreign acount")],
        "unknown_entity",
        SMS,
        "account_id:",
        "account",
    ),
    (
        "a foreign key of a different column count than the primary",
        [
            (
                GRAPH,
                "entities: [account, user, campaign]",
                "entities: [account, user, campaign, daily_rate]",
            ),
            new_file(
                "models/fx_rates.yml",
                "table: fx_rates\nkeys:\n  currency + rate_date: primary daily_rate\n",
            ),
            new_file(
                "models/fx_uses.yml", "table: fx_uses\nkeys:\n  currency: foreign daily_rate\n"
            ),
        ],
        "key_column_count",
        "models/fx_uses.yml",
        "currency:",
        "currency + rate_date",
    ),
    (
        "a route keyed by an entity",
        [(GRAPH, "through user      #", "through user\n  account -> user: as owner      #")],
        "route_left_not_model",
        GRAPH,
        "account -> user",
        None,
    ),
    (
        "a role named as an entity",
        [(ACC, "as billing", "as campaign")],
        "role_name_taken",
        ACC,
        "billing_user_id:",
        None,
    ),
    (
        "a role named as a model",
        [(ACC, "as billing", "as users")],
        "role_name_taken",
        ACC,
        "billing_user_id:",
        None,
    ),
    (
        "a borrowed clock reached by no plain way",
        [(CAMP, "dimensions:", "clocks: [user.created_at]\ndimensions:")],
        "borrowed_clock_no_way",
        CAMP,
        "clocks:",
        None,
    ),
    (
        "a borrowed clock reached by two plain ways",
        [NO_ROUTE, (ES, "clocks: [sent_at]", "clocks: [sent_at, account.created_at]")],
        "borrowed_clock_several_ways",
        ES,
        "clocks:",
        "campaign",
    ),
    (
        "a borrowed clock its table does not list",
        [(SMS, "clocks: [sent_at]", "clocks: [sent_at, account.closed_at]")],
        "borrowed_clock_not_listed",
        SMS,
        "clocks:",
        "created_at",
    ),
    (
        "a link whose model holds no plain primary or unique key of its left side",
        [(GRAPH, "user -> account: users", "user -> account: email_sends")],
        "link_keys_not_held",
        GRAPH,
        "user -> account",
        None,
    ),
    (
        "a second model relating the same pair",
        [
            new_file(
                "models/memberships.yml",
                "table: memberships\nkeys:\n  user_id: foreign user\n  account_id: foreign account\n",
            ),
            (
                GRAPH,
                "  campaign -> account: campaigns\n",
                "  campaign -> account: campaigns\n  account <-> user: memberships\n",
            ),
        ],
        "link_defined_twice",
        GRAPH,
        "account <-> user",
        "role",
    ),
    (
        "a route that matches no way",
        [
            (
                GRAPH,
                "through user      #",
                "through user\n  sms_sends -> user: through campaign      #",
            )
        ],
        "route_not_one_way",
        GRAPH,
        "sms_sends -> user",
        None,
    ),
    (
        "a route over the model's own key",
        [
            (
                GRAPH,
                "through user      #",
                "through user\n  sms_sends -> account: through user      #",
            )
        ],
        "route_over_own_key",
        GRAPH,
        "sms_sends -> account",
        "role",
    ),
    (
        "a column name in a metric",
        [metric("per_status: status / emails_sent")],
        "raw_column",
        EM,
        "per_status:",
        "emails_sent",
    ),
    (
        "a column with its table in a metric",
        [metric("per_status: emails_sent / email_sends.status")],
        "raw_column",
        EM,
        "per_status:",
        "emails_sent",
    ),
    (
        "a name nothing defines",
        [(EM, "emails_delivered / emails_sent", "emails_delivered / emails_snet")],
        "unknown_name",
        EM,
        "delivery_rate:",
        "emails_sent",
    ),
    # Unknown names in a metric's where, each with the closest name in its fix
    (
        "an unknown attribute in a metric's where",
        [metric("eu_emails: emails_sent where account.regoin = 'EU'")],
        "unknown_name",
        EM,
        "eu_emails:",
        "region",
    ),
    (
        "an unknown dimension in a metric's where",
        [metric("bounced: emails_sent where statuz = 'bounced'")],
        "unknown_name",
        EM,
        "bounced:",
        "status",
    ),
    (
        "an unknown entity in a metric's where",
        [metric("eu_emails: emails_sent where acount.region = 'EU'")],
        "unknown_name",
        EM,
        "eu_emails:",
        "account",
    ),
    (
        "a measure defined in two models",
        [(SMS, "  sms_sent: count()", "  sms_sent: count()\n  emails_sent: count()")],
        "name_defined_twice",
        None,
        None,
        None,
    ),
    (
        "a metric defined in two files",
        [(BAL, "avg_account_balance:", "delivery_rate: emails_sent * 2\navg_account_balance:")],
        "name_defined_twice",
        None,
        None,
        None,
    ),
    (
        "a metric with a measure's name",
        [metric("sms_sent: emails_sent * 2")],
        "name_defined_twice",
        None,
        None,
        None,
    ),
    (
        "a metric named as a dimension",
        [metric("plan: emails_sent * 2")],
        "name_collision",
        EM,
        "plan:",
        None,
    ),
    (
        "a metric named as an attribute",
        [metric("country: emails_sent * 2")],
        "name_collision",
        EM,
        "country:",
        None,
    ),
    (
        "a metric named as an entity",
        [metric("account: emails_sent * 2")],
        "name_collision",
        EM,
        "account:",
        None,
    ),
    (
        "a metric named as a role",
        [metric("owner: emails_sent * 2")],
        "name_collision",
        EM,
        "owner:",
        None,
    ),
    (
        "a metric named as a clock",
        [metric("sent_at: emails_sent * 2")],
        "name_collision",
        EM,
        "sent_at:",
        None,
    ),
    (
        "a measure named as a dimension",
        [(SMS, "  sms_sent: count()", "  segments: count()")],
        "name_collision",
        SMS,
        "  segments: count()",
        None,
    ),
    (
        "a disallowed measure name",
        [ENTITY_MAP, (SMS, "  sms_sent: count()", "  acct: count()")],
        "disallowed_name",
        SMS,
        "acct:",
        "account",
    ),
    (
        "a disallowed metric name",
        [ENTITY_MAP, metric("client: emails_sent * 2")],
        "disallowed_name",
        EM,
        "client:",
        "account",
    ),
    (
        "a disallowed role name",
        [ENTITY_MAP, (ACC, "as billing", "as acct")],
        "disallowed_name",
        ACC,
        "billing_user_id:",
        "account",
    ),
    (
        "a disallowed dimension name",
        [ENTITY_MAP, (SMS, "dimensions: [segments]", "dimensions: [segments, acct]")],
        "disallowed_name",
        SMS,
        "dimensions:",
        "account",
    ),
    (
        "a disallowed derived name",
        [ENTITY_MAP, (SMS, "keys:\n", "derived:\n  client: lower(segments)\nkeys:\n")],
        "disallowed_name",
        SMS,
        "client:",
        "account",
    ),
    (
        "a conversion operand on a table with no primary key",
        [metric("send_to_sms: conversion(emails_sent, sms_sent per account, within 7 days)")],
        "conversion_needs_primary",
        EM,
        "send_to_sms:",
        "primary",
    ),
    (
        "a summing operation over days of a snapshot",
        [metric("naive: sum(credit_balance per day)")],
        "forbidden_by_rule",
        EM,
        "naive:",
        "credit_balance",
    ),
    (
        "a row-level average of a snapshot",
        [metric("bare: avg(credit_balance)")],
        "forbidden_by_rule",
        EM,
        "bare:",
        "per",
    ),
    (
        "a row-level sum of a snapshot",
        [metric("bare_sum: sum(credit_balance)")],
        "forbidden_by_rule",
        EM,
        "bare_sum:",
        None,
    ),
    (
        "a running total of a snapshot",
        [metric("run: running(credit_balance)")],
        "forbidden_by_rule",
        EM,
        "run:",
        None,
    ),
    (
        "a year to date of a snapshot",
        [metric("to_date: ytd(credit_balance)")],
        "forbidden_by_rule",
        EM,
        "to_date:",
        None,
    ),
    (
        "a rolling sum of a snapshot",
        [metric("week_sum: rolling(credit_balance, 7 days)")],
        "forbidden_by_rule",
        EM,
        "week_sum:",
        None,
    ),
    (
        "a running total that adds an offset every period",
        [metric("overstated: running(emails_sent + 10)")],
        "forbidden_by_rule",
        EM,
        "overstated:",
        "window totals",
    ),
    (
        "a share of a snapshot",
        [metric("part: share(credit_balance)")],
        "forbidden_by_rule",
        EM,
        "part:",
        None,
    ),
    (
        "a statistic nested in a statistic",
        [metric("two_stage: sum(max(credit_balance per account) per day)")],
        "forbidden_by_rule",
        EM,
        "two_stage:",
        None,
    ),
    (
        "a statistic nested through a metric",
        [metric("peak: max(credit_balance per account)\nsum_of_peaks: sum(peak per day)")],
        "forbidden_by_rule",
        EM,
        "sum_of_peaks:",
        None,
    ),
    (
        "a daily sum of a distinct count",
        [metric("daily_sum: sum(sending_accounts per day)")],
        "forbidden_by_rule",
        EM,
        "daily_sum:",
        None,
    ),
    (
        "a row-level average of an event count",
        [metric("avg_sent: avg(emails_sent)")],
        "forbidden_by_rule",
        EM,
        "avg_sent:",
        "per",
    ),
    (
        "a time function nested in another",
        [metric("odd: ytd(running(emails_sent))")],
        "nested_time_function",
        EM,
        "odd:",
        "previous",
    ),
    (
        "a time function inside a statistic",
        [metric("inside: avg(ytd(emails_sent) per account)")],
        "unsupported",
        EM,
        "inside:",
        None,
    ),
    (
        "an additive flow as a conversion operand",
        [
            (
                GRAPH,
                "entities: [account, user, campaign]",
                "entities: [account, user, campaign, sms]",
            ),
            (
                SMS,
                "  account_id: foreign account",
                "  sms_id: primary sms\n  account_id: foreign account",
            ),
            metric("odd_conversion: conversion(sms_cost, accounts per account, within 7 days)"),
        ],
        "unsupported",
        EM,
        "odd_conversion:",
        None,
    ),
]


@pytest.mark.parametrize(
    "changes, code, file, needle, token", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_each_cross_file_rule_gives_its_code_at_the_line(
    pigeon_texts, load, line_of, has, found, show, changes, code, file, needle, token
):
    apply(pigeon_texts, changes)
    result = load(pigeon_texts)
    if file is None:  # name_defined_twice: either place may carry it; the finding names both
        assert found(result, code), show(result)
    else:
        assert has(result, code, file, line_of(pigeon_texts[file], needle)), show(result)
    assert result.loaded is None


@pytest.mark.parametrize(
    "changes, code, file, needle, token", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_each_cross_file_rule_fix_names_the_accepted_form(
    pigeon_texts, load, found, changes, code, file, needle, token
):
    apply(pigeon_texts, changes)
    findings = found(load(pigeon_texts), code)
    assert findings and all(f.fix.strip() and f.severity == "error" for f in findings)
    if token:
        assert any(token in f.fix for f in findings), [f.fix for f in findings]


# ---------------------------------------------------------------- rules whose place is one of two
def test_a_second_primary_table_is_two_primary_tables_at_one_of_the_two_key_lines(
    pigeon_texts, load, found, show
):
    pigeon_texts["models/accounts_copy.yml"] = (
        "table: accounts_v2\nkeys:\n  account_id: primary account\n"
    )
    result = load(pigeon_texts)
    places = {(f.file, f.line) for f in found(result, "two_primary_tables")}
    assert places and places <= {(ACC, 3), ("models/accounts_copy.yml", 3)}, show(result)
    assert any("unique" in f.fix for f in found(result, "two_primary_tables"))


def test_an_attribute_offered_by_two_tables_is_attribute_defined_twice(
    pigeon_texts, load, found, line_of, show
):
    profiles = (
        "table: account_profiles\nkeys:\n  account_id: unique account\ndimensions: [plan, tier]\n"
    )
    pigeon_texts["models/account_profiles.yml"] = profiles
    result = load(pigeon_texts)
    places = {(f.file, f.line) for f in found(result, "attribute_defined_twice")}
    assert places and places <= {(ACC, 7), ("models/account_profiles.yml", 4)}, show(result)


@pytest.mark.parametrize(
    "changes, places",
    [
        (
            [(SMS, "  sms_sent: count()", "  sms_sent: count()\n  emails_sent: count()")],
            {(ES, 8), (SMS, 8)},
        ),
        (
            [(BAL, "avg_account_balance:", "delivery_rate: emails_sent * 2\navg_account_balance:")],
            {(EM, 1), (BAL, 1)},
        ),
        ([metric("sms_sent: emails_sent * 2")], {(SMS, 7), (EM, 2)}),
    ],
    ids=["a measure in two models", "a metric in two files", "a measure and a metric"],
)
def test_a_name_defined_twice_is_found_at_one_of_its_two_places(
    pigeon_texts, load, found, show, changes, places
):
    apply(pigeon_texts, changes)
    result = load(pigeon_texts)
    found_places = {(f.file, f.line) for f in found(result, "name_defined_twice")}
    assert found_places and found_places <= places, show(result)


def test_a_metric_cycle_is_metric_cycle_at_a_metric_of_the_loop(pigeon_texts, load, found, show):
    apply(pigeon_texts, [metric("loop_a: loop_b * 2\nloop_b: loop_a * 2")])
    result = load(pigeon_texts)
    places = {(f.file, f.line) for f in found(result, "metric_cycle")}
    assert places and places <= {(EM, 2), (EM, 3)}, show(result)
    assert all("loop_a" in f.fix and "loop_b" in f.fix for f in found(result, "metric_cycle"))


def test_a_borrowed_clock_that_is_itself_borrowed_is_borrowed_clock_borrowed(
    pigeon_texts, load, has, line_of, show
):
    # <chain>.<clock> names a clock the entity's primary table lists as its own; campaigns lists
    # created_at only as a clock it borrows (account.created_at)
    apply(
        pigeon_texts,
        [
            (CAMP, "dimensions:", "clocks: [account.created_at]\ndimensions:"),
            (ES, "clocks: [sent_at]", "clocks: [sent_at, campaign.created_at]"),
        ],
    )
    result = load(pigeon_texts)
    assert has(result, "borrowed_clock_borrowed", ES, line_of(pigeon_texts[ES], "clocks:")), show(
        result
    )
    assert result.loaded is None


def test_the_borrowed_clock_borrowed_fix_writes_the_chain_through_to_the_owning_table(
    pigeon_texts, load, found
):
    # The fix is the chain written through to the table that owns the column
    apply(
        pigeon_texts,
        [
            (CAMP, "dimensions:", "clocks: [account.created_at]\ndimensions:"),
            (ES, "clocks: [sent_at]", "clocks: [sent_at, campaign.created_at]"),
        ],
    )
    findings = found(load(pigeon_texts), "borrowed_clock_borrowed")
    assert findings
    assert all("campaign.account.created_at" in f.fix for f in findings), [f.fix for f in findings]


# ----------------------------------------------------------------
def test_an_unknown_entity_in_a_metrics_for_entry_is_unknown_name_naming_the_closest(
    pigeon_texts, load, found, line_of, show
):
    # "an unknown entity in a for entry, is the load error unknown_name, with the closest names"; the metric
    # is a long form, so the finding sits on its key line or on its for line. The metric's own name holds no
    # "account", so the closest name is in the fix only when the fix names it
    apply(
        pigeon_texts,
        [
            metric(
                "sms_side_emails:\n  is: emails_sent\n  for: [acount with sms_sent > 1 over window]"
            )
        ],
    )
    result = load(pigeon_texts)
    findings = [f for f in found(result, "unknown_name") if f.file == EM]
    assert findings, show(result)
    lines = {line_of(pigeon_texts[EM], "sms_side_emails:"), line_of(pigeon_texts[EM], "for:")}
    assert all(f.line in lines and f.severity == "error" for f in findings), show(result)
    assert any("account" in f.fix for f in findings), [f.fix for f in findings]
    assert result.loaded is None


@pytest.mark.parametrize(
    "path, code",
    [
        ("models/Notes.yml", "bad_name"),
        ("models/sms-notes.yml", "bad_name"),
        ("models/month.yml", "reserved_word"),
    ],
    ids=["capitals", "a hyphen", "a grammar word"],
)
def test_a_model_file_whose_name_breaks_the_name_rule_is_a_finding_on_that_file(
    pigeon_texts, load, found, show, path, code
):
    # "A model's name is its file's name and is held to the name rule (bad_name, reserved_word)"
    pigeon_texts[path] = "table: notes\ndimensions: [title]\n"
    result = load(pigeon_texts)
    assert [f.severity for f in found(result, code) if f.file == path] == ["error"], show(result)
    assert result.loaded is None


# ---------------------------------------------------------------- warnings: pass_through_metric
def test_a_pass_through_metric_is_a_warning_and_the_package_loads(pigeon_texts, load, show):
    apply(pigeon_texts, [metric("emails_sent_metric: emails_sent")])
    result = load(pigeon_texts)
    assert [(f.code, f.severity, f.file, f.line) for f in result.findings] == [
        ("pass_through_metric", "warning", EM, 2)
    ], show(result)
    assert "emails_sent_metric" in result.loaded.metrics


def test_a_metric_of_one_measure_with_for_is_not_a_pass_through(pigeon_texts, load, show):
    apply(
        pigeon_texts,
        [
            metric(
                "emails_from_sms_accounts:\n  is: emails_sent\n  for: [account with sms_sent > 1 over window]"
            )
        ],
    )
    result = load(pigeon_texts)
    assert result.findings == (), show(result)


def test_a_metric_for_entry_is_kept_on_the_metric(pigeon_texts, load):
    apply(
        pigeon_texts,
        [
            metric(
                "emails_from_sms_accounts:\n  is: emails_sent\n  for: [account with sms_sent > 1 over window]"
            )
        ],
    )
    metric_def = load(pigeon_texts).loaded.metrics["emails_from_sms_accounts"]
    assert metric_def.for_ == (ForEntry("account", "sms_sent", ">", 1, None, "window"),)


# ---------------------------------------------------------------- unused_entity
# "An entity in `graph.yml` that no model's key line names is the load warning `unused_entity`,
# naming the entity and the fix "remove it from graph.yml, or give a model a key for it". It is a
# warning: the package loads. An entity with no `primary` table that foreign keys name is clean."
ONE_MORE_ENTITY = (
    GRAPH,
    "entities: [account, user, campaign]",
    "entities: [account, user, campaign, slot]",
)
ENTITY_MAP_WITH_ONE_MORE = (
    GRAPH,
    "entities: [account, user, campaign]",
    "entities:\n  account: {}\n  user: {}\n  campaign: {}\n  slot: {}",
)


def test_an_entity_no_key_line_names_is_the_warning_unused_entity_and_the_package_loads(
    pigeon_texts, load, show
):
    apply(pigeon_texts, [ONE_MORE_ENTITY])
    result = load(pigeon_texts)
    assert [(f.code, f.severity, f.file) for f in result.findings] == [
        ("unused_entity", "warning", GRAPH)
    ], show(result)
    assert result.loaded is not None and result.package is not None
    assert "slot" in result.loaded.graph.entities


def test_the_unused_entity_warning_names_the_entity_and_graph_yml_in_its_fix(
    pigeon_texts, load, found
):
    apply(pigeon_texts, [ONE_MORE_ENTITY])
    (finding,) = found(load(pigeon_texts), "unused_entity")
    assert "slot" in finding.problem + " " + finding.fix  # "naming the entity"
    assert "graph.yml" in finding.fix  # "remove it from graph.yml, or give a model a key"
    assert finding.problem.strip()


@pytest.mark.parametrize(
    "change", [ONE_MORE_ENTITY, ENTITY_MAP_WITH_ONE_MORE], ids=["a list", "a map"]
)
def test_the_unused_entity_warning_sits_on_the_line_that_writes_the_entity(
    pigeon_texts, load, found, change
):
    # `line` is "the 1-based line of the key or value at fault"
    apply(pigeon_texts, [change])
    (finding,) = found(load(pigeon_texts), "unused_entity")
    assert finding.line is not None
    assert "slot" in pigeon_texts[GRAPH].splitlines()[finding.line - 1]


def test_the_unused_entity_warning_reaches_the_public_package(pigeon_texts, load):
    apply(pigeon_texts, [ONE_MORE_ENTITY])
    result = load(pigeon_texts)
    assert [f.code for f in result.package.findings] == ["unused_entity"]
    assert result.package.findings == result.findings


def test_each_unused_entity_is_a_warning_of_its_own(pigeon_texts, load, found):
    apply(
        pigeon_texts,
        [
            (
                GRAPH,
                "entities: [account, user, campaign]",
                "entities: [account, user, campaign, slot, sponsor]",
            )
        ],
    )
    result = load(pigeon_texts)
    findings = found(result, "unused_entity")
    assert len(findings) == 2 and result.loaded is not None
    named = [f.problem + " " + f.fix for f in findings]
    assert any("slot" in text for text in named) and any("sponsor" in text for text in named)


def test_an_entity_with_no_primary_table_that_a_foreign_key_names_is_clean(
    pigeon_texts, load, show
):
    # "An entity with no `primary` table that foreign keys name is clean" ("An entity needs no table
    # that holds it as primary; it then has a key and no attributes")
    apply(
        pigeon_texts,
        [
            ONE_MORE_ENTITY,
            (
                SMS,
                "  account_id: foreign account\n",
                "  account_id: foreign account\n  slot_id: foreign slot\n",
            ),
        ],
    )
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded.graph.entities["slot"].primary_model is None


def test_pigeon_has_no_unused_entity(pigeon_load):
    # Every one of Pigeon's three entities is named by a key line
    assert "unused_entity" not in [f.code for f in pigeon_load.findings]


VENUE_WITH_A_DISALLOWED_NAME = (
    GRAPH,
    "entities: [account, user, campaign]",
    "entities:\n  account: {}\n  user: {}\n  campaign: {}\n  venue: {disallowed_names: [vid]}",
)
DIMENSION_VID = (SMS, "dimensions: [segments]", "dimensions: [segments, vid]")


def test_an_unused_entity_that_also_has_an_error_gets_the_warning_beside_the_error(
    pigeon_texts, load, show
):
    apply(pigeon_texts, [VENUE_WITH_A_DISALLOWED_NAME, DIMENSION_VID])
    result = load(pigeon_texts)
    assert result.loaded is None, show(result)
    found = {(f.code, f.severity, f.file) for f in result.findings}
    assert ("disallowed_name", "error", SMS) in found, show(result)
    assert ("unused_entity", "warning", GRAPH) in found, show(result)


def test_the_error_and_the_warning_on_one_entity_each_name_it(pigeon_texts, load, show):
    apply(pigeon_texts, [VENUE_WITH_A_DISALLOWED_NAME, DIMENSION_VID])
    result = load(pigeon_texts)
    for code in ("disallowed_name", "unused_entity"):
        (finding,) = [f for f in result.findings if f.code == code]
        assert "venue" in finding.problem + " " + finding.fix, show(result)


def test_the_unused_entity_warning_is_the_same_with_or_without_the_error(pigeon_texts, load, show):
    apply(pigeon_texts, [VENUE_WITH_A_DISALLOWED_NAME])
    alone = [
        (f.code, f.severity, f.file, f.line)
        for f in load(dict(pigeon_texts)).findings
        if f.code == "unused_entity"
    ]
    apply(pigeon_texts, [DIMENSION_VID])
    beside = [
        (f.code, f.severity, f.file, f.line)
        for f in load(pigeon_texts).findings
        if f.code == "unused_entity"
    ]
    assert alone == beside and len(alone) == 1


# ---------------------------------------------------------------- A where in a for entry
FOR_NEW = "account with (users where country = 'US') > 0 over window"
FOR_OLD = (
    "account with users > 0 where country = 'US' over window"  # the same entry, in the old spelling
)


def us_account_emails(entry: str) -> tuple:
    return metric(f'us_account_emails:\n  is: emails_sent\n  for:\n    - "{entry}"')


def test_a_metric_for_entry_with_its_where_in_brackets_loads_into_the_tree_it_always_had(
    pigeon_texts, load, show
):
    # "The parsed tree of a `for` entry does not change"
    apply(pigeon_texts, [us_account_emails(FOR_NEW)])
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded.metrics["us_account_emails"].for_ == (
        ForEntry(
            "account", "users", ">", 0, Comparison(ref("country"), "=", Lit("text", "US")), "window"
        ),
    )


def test_a_metric_for_entry_with_its_where_after_the_number_is_a_load_error_whose_fix_shows_it_rewritten(
    pigeon_texts, load, line_of, codes, show
):
    apply(pigeon_texts, [us_account_emails(FOR_OLD)])
    result = load(pigeon_texts)
    assert result.loaded is None, show(result)
    text = pigeon_texts[EM]
    lines = {
        line_of(text, "us_account_emails:"),
        line_of(text, "for:"),
        line_of(text, '- "account with'),
    }
    findings = [f for f in result.findings if f.file == EM and f.line in lines]
    assert findings, show(result)
    assert all((f.severity, f.code) == ("error", "unknown_word") for f in findings), show(result)
    squeezed = "".join(FOR_NEW.split())
    assert any(squeezed in "".join(f.fix.split()) for f in findings), [f.fix for f in findings]


# "Brackets round a measure with no `where` in a `for` entry (`account with (users) > 0`) are
# refused as the old spelling is, with the fix showing the entry without brackets".
FOR_BRACKETED = "account with (users) > 0 over window"
FOR_PLAIN = "account with users > 0 over window"


def test_a_metric_for_entry_with_brackets_and_no_where_is_a_load_error_whose_fix_shows_it_without_them(
    pigeon_texts, load, line_of, codes, show
):
    # "Or with brackets and no `where`, is the load error `unknown_word`"
    apply(pigeon_texts, [us_account_emails(FOR_BRACKETED)])
    result = load(pigeon_texts)
    assert result.loaded is None, show(result)
    text = pigeon_texts[EM]
    lines = {
        line_of(text, "us_account_emails:"),
        line_of(text, "for:"),
        line_of(text, '- "account with'),
    }
    findings = [f for f in result.findings if f.file == EM and f.line in lines]
    assert findings, show(result)
    assert all((f.severity, f.code) == ("error", "unknown_word") for f in findings), show(result)
    squeezed = "".join(FOR_PLAIN.split())
    assert any(squeezed in "".join(f.fix.split()) for f in findings), [f.fix for f in findings]


def test_a_metric_for_entry_with_no_where_and_no_brackets_loads(pigeon_texts, load, show):
    # the one spelling of that meaning: it loads, into a tree with no where
    apply(pigeon_texts, [us_account_emails(FOR_PLAIN)])
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded.metrics["us_account_emails"].for_ == (
        ForEntry("account", "users", ">", 0, None, "window"),
    )


# ---------------------------------------------------------------- metric forms that load
ALLOWED = [
    "prior: previous(ytd(emails_sent))",
    "year_ago: previous(emails_sent, 1 year)",
    "sms_check: avg(sms_cost) * sms_sent",
    "rolling_rate: rolling(delivery_rate, 7 days)",
    "bounced: emails_sent where status = 'bounced'",
    "busiest_day: max(emails_sent per day)",
    "daily_senders: avg(sending_accounts per day)",
    "cost_per_account: avg(sms_cost per account)",
    "median_cost: median(sms_cost)",
    "p90_cost: percentile(sms_cost, 0.9)",
    "share_sent: share(emails_sent)",
    "balance_per_account: credit_balance / accounts",
    "running_sent: running(emails_sent over all time)",
    "q_sent: qtd(emails_sent) + mtd(emails_sent)",
]


@pytest.mark.parametrize("line", ALLOWED, ids=[a.split(":")[0] for a in ALLOWED])
def test_a_metric_the_rules_allow_loads_with_no_finding(pigeon_texts, load, show, line):
    apply(pigeon_texts, [metric(line)])
    result = load(pigeon_texts)
    assert result.findings == (), show(result)


def test_a_metric_may_read_an_internal_measure(pigeon_texts, load, show):
    apply(
        pigeon_texts,
        [(ES, "  emails_sent: count()", "  emails_sent:\n    is: count()\n    internal: true")],
    )
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded.measures["emails_sent"].internal is True


def test_a_metric_reading_a_metric_loads(pigeon_texts, load, show):
    apply(pigeon_texts, [metric("delivery_rate_change: delivery_rate - previous(delivery_rate)")])
    assert load(pigeon_texts).findings == ()


def test_a_borrowed_clock_by_a_plain_way_loads_as_a_borrowed_clock(pigeon_texts, load, show):
    apply(pigeon_texts, [(CAMP, "dimensions:", "clocks: [account.created_at]\ndimensions:")])
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded.models["campaigns"].clocks == (
        ClockDef("account.created_at", ref("account", "created_at")),
    )


def test_a_disallowed_name_in_other_letter_case_as_a_dimension_is_disallowed_name(
    pigeon_texts, load, has, line_of, show
):
    # "Using a disallowed name, in any letter case, as the name of ... a dimension"; ACCT is a valid
    # ColumnName, so the type does not refuse it first
    apply(
        pigeon_texts, [ENTITY_MAP, (SMS, "dimensions: [segments]", "dimensions: [segments, ACCT]")]
    )
    result = load(pigeon_texts)
    assert has(result, "disallowed_name", SMS, line_of(pigeon_texts[SMS], "dimensions:")), show(
        result
    )


def test_repeated_composite_key_column_is_informational(load):
    result = load(
        {
            "package.yml": "warehouse: duckdb\nschema: shop\n",
            "graph.yml": "entities: [slot]\n",
            "models/slots.yml": "table: slots\nkeys:\n  a + b: primary slot\n",
            "models/visits.yml": "table: visits\nkeys:\n  u + u: foreign slot\n",
        }
    )
    assert result.package is not None
    (note,) = result.findings
    assert (note.code, note.severity, note.file, note.line) == (
        "repeated_key_column",
        "info",
        "models/visits.yml",
        3,
    )
