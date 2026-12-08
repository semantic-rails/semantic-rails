"""The loader: the package revision."""

from __future__ import annotations

import re

import pytest


def revision_of(load, texts) -> str:
    result = load(texts)
    assert result.loaded is not None, [(f.code, f.file, f.line) for f in result.findings]
    return result.loaded.revision


def test_the_revision_is_12_lower_case_hex_characters(pigeon_load):
    assert re.fullmatch(r"[0-9a-f]{12}", pigeon_load.loaded.revision)


def test_sha256_is_64_lower_case_hex_characters_starting_with_the_revision(pigeon_load):
    loaded = pigeon_load.loaded
    assert re.fullmatch(r"[0-9a-f]{64}", loaded.sha256) and loaded.sha256[:12] == loaded.revision


def test_the_public_package_carries_the_same_revision(pigeon_load):
    assert pigeon_load.package.revision == pigeon_load.loaded.revision


def test_loading_the_same_texts_twice_gives_the_same_revision(pigeon_texts, load):
    assert revision_of(load, dict(pigeon_texts)) == revision_of(load, dict(pigeon_texts))


def test_the_root_does_not_change_the_revision(pigeon_texts, load):
    assert (
        load(dict(pigeon_texts), root="a/pigeon").loaded.revision
        == load(dict(pigeon_texts), root="b/pigeon").loaded.revision
    )


# (id, [(path, old, new), ...]) : changes of form only
SAME = [
    (
        "a comment added",
        [("models/email_sends.yml", "measures:\n", "# what is counted\nmeasures:  # three\n")],
    ),
    ("blank lines added", [("models/sms_sends.yml", "clocks:", "\n\nclocks:")]),
    (
        "spacing after a colon",
        [("metrics/emails.yml", "delivery_rate: emails", "delivery_rate:     emails")],
    ),
    (
        "spacing inside a formula",
        [("metrics/emails.yml", "emails_delivered / emails_sent", "emails_delivered/emails_sent")],
    ),
    (
        "brackets that change nothing",
        [
            (
                "metrics/emails.yml",
                "emails_delivered / emails_sent",
                "( emails_delivered ) / emails_sent",
            )
        ],
    ),
    (
        "a flow list written as a block list",
        [
            (
                "models/accounts.yml",
                "dimensions: [account_name, plan, region]",
                "dimensions:\n  - account_name\n  - plan\n  - region",
            )
        ],
    ),
    (
        "a flow map written as a block map",
        [
            (
                "models/credit_balances_daily.yml",
                "snapshot: {of: account, every: balance_date}",
                "snapshot:\n  of: account\n  every: balance_date",
            )
        ],
    ),
    (
        "quotes around a value",
        [
            (
                "models/sms_sends.yml",
                "sms_cost: sum(cost_usd) as usd",
                'sms_cost: "sum(cost_usd) as usd"',
            )
        ],
    ),
    (
        "top-level keys in another order",
        [
            ("models/users.yml", "table: users\n", ""),
            ("models/users.yml", "measures:\n", "table: users\nmeasures:\n"),
        ],
    ),
    (
        "package.yml keys in another order",
        [
            ("package.yml", "package: pigeon\n", ""),
            ("package.yml", "fill:\n", "package: pigeon\nfill:\n"),
        ],
    ),
    (
        "a connection map added",
        [
            (
                "package.yml",
                "schema: pigeon\n",
                "schema: pigeon\nconnection: {path: pigeon.duckdb}\n",
            )
        ],
    ),
    (
        "an indentation of four",
        [
            (
                "models/campaigns.yml",
                "  campaign_id: primary campaign\n  account_id: foreign account",
                "    campaign_id: primary campaign\n    account_id: foreign account",
            )
        ],
    ),
]

CHANGED = [
    (
        "a measure's condition",
        [("models/email_sends.yml", "status = 'delivered'", "status = 'bounced'")],
    ),
    ("a measure's unit", [("models/sms_sends.yml", "as usd", "as eur")]),
    ("a measure's function", [("models/sms_sends.yml", "sum(cost_usd)", "max(cost_usd)")]),
    (
        "a dimension added",
        [("models/sms_sends.yml", "dimensions: [segments]", "dimensions: [segments, carrier]")],
    ),
    (
        "a clock added",
        [("models/sms_sends.yml", "clocks: [sent_at]", "clocks: [sent_at, delivered_at]")],
    ),
    (
        "a metric's formula",
        [
            (
                "metrics/emails.yml",
                "emails_delivered / emails_sent",
                "emails_sent / emails_delivered",
            )
        ],
    ),
    (
        "a metric added",
        [("metrics/emails.yml", "as percent\n", "as percent\nbounce_free: emails_delivered * 2\n")],
    ),
    ("a route changed", [("graph.yml", "through user ", "through campaign ")]),
    ("a key's role", [("models/accounts.yml", "as billing", "as payer")]),
    ("a table name", [("models/campaigns.yml", "table: campaigns", "table: marketing.campaigns")]),
    (
        "the snapshot gaps",
        [
            (
                "models/credit_balances_daily.yml",
                "every: balance_date}",
                "every: balance_date, gaps: carry_forward}",
            )
        ],
    ),
    (
        "an allow list",
        [
            (
                "models/sms_sends.yml",
                "  sms_cost: sum(cost_usd) as usd",
                "  sms_cost:\n    is: sum(cost_usd) as usd\n    allow: [sum, avg]",
            )
        ],
    ),
]


def apply(texts, changes):
    for path, old, new in changes:
        assert texts[path].count(old) == 1, f"test fault: {old!r} not once in {path}"
        texts[path] = texts[path].replace(old, new)
    return texts


@pytest.mark.parametrize("changes", [c[1] for c in SAME], ids=[c[0] for c in SAME])
def test_a_change_of_form_only_leaves_the_revision_the_same(pigeon_texts, load, changes):
    before = revision_of(load, dict(pigeon_texts))
    assert revision_of(load, apply(pigeon_texts, changes)) == before


@pytest.mark.parametrize("changes", [c[1] for c in CHANGED], ids=[c[0] for c in CHANGED])
def test_a_change_of_definition_changes_the_revision(pigeon_texts, load, changes):
    before = revision_of(load, dict(pigeon_texts))
    assert revision_of(load, apply(pigeon_texts, changes)) != before


def test_two_connection_maps_give_the_same_revision(pigeon_texts, load):
    one = apply(
        dict(pigeon_texts),
        [("package.yml", "schema: pigeon\n", "schema: pigeon\nconnection: {path: a.duckdb}\n")],
    )
    two = apply(
        dict(pigeon_texts),
        [("package.yml", "schema: pigeon\n", "schema: pigeon\nconnection: {path: b.duckdb}\n")],
    )
    assert revision_of(load, one) == revision_of(load, two)


def test_a_tests_file_leaves_the_revision_the_same(pigeon_texts, load):
    before = revision_of(load, dict(pigeon_texts))
    pigeon_texts["tests/emails.yml"] = (
        "t:\n  call: {metrics: [emails_sent]}\n  expect: {verdict: defined}\n"
    )
    assert revision_of(load, pigeon_texts) == before
