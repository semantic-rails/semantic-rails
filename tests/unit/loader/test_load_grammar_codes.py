"""The loader: the grammar and one-file rules through `load_package_texts`, each at its file and line,
with what its fix names; and the one-file forms that load."""

from __future__ import annotations

import re

import pytest

from semantic_rails.grammar import CallNode, ChainStep, If, Lit, Reference, TextMatch
from semantic_rails.package_model import ClockDef, DerivedColumn, KeyLine

ES, SMS, CB, ACC = (
    "models/email_sends.yml",
    "models/sms_sends.yml",
    "models/credit_balances_daily.yml",
    "models/accounts.yml",
)
EM, BAL, GRAPH, PKG = "metrics/emails.yml", "metrics/balances.yml", "graph.yml", "package.yml"


def ref(*names: str) -> Reference:
    return Reference(tuple(ChainStep(n) for n in names))


def sms_long(extra: str, line: str = "sum(cost_usd) as usd") -> tuple:
    return (SMS, "  sms_cost: sum(cost_usd) as usd\n", f"  sms_cost:\n    is: {line}\n{extra}")


def credit_long(extra: str, line: str = "last(balance_usd) as usd") -> tuple:
    return (
        CB,
        "  credit_balance: last(balance_usd) as usd\n",
        f"  credit_balance:\n    is: {line}\n{extra}",
    )


ROLLUP = """rollups:
  sms_daily:
    grain: day
    clock: {clock}
    date: day_start
    keys: [{keys}]
    dimensions: [{dims}]
    measures: {{{measures}}}
"""


def sms_rollup(
    clock="sent_at", keys="account_id", dims="segments", measures="sms_sent: sms_sent"
) -> tuple:
    return (
        SMS,
        "measures:\n",
        ROLLUP.format(clock=clock, keys=keys, dims=dims, measures=measures) + "measures:\n",
    )


# (id, (path, old, new), code, needle for the line, a token the fix names or None)
CASES = [
    # count() takes nothing
    (
        "count of an entity",
        (ES, "emails_sent: count()", "emails_sent: count(account)"),
        "count_takes_nothing",
        "emails_sent:",
        "count_distinct(account)",
    ),
    (
        "count star",
        (ES, "emails_sent: count()", "emails_sent: count(*)"),
        "count_takes_nothing",
        "emails_sent:",
        "count()",
    ),
    (
        "count one",
        (ES, "emails_sent: count()", "emails_sent: count(1)"),
        "count_takes_nothing",
        "emails_sent:",
        "count()",
    ),
    (
        "count distinct",
        (ES, "emails_sent: count()", "emails_sent: count(distinct account)"),
        "count_takes_nothing",
        "emails_sent:",
        "count_distinct",
    ),
    # the closed list of calls
    (
        "try_cast",
        (SMS, "sum(cost_usd)", "sum(try_cast(cost_usd, 'double'))"),
        "unknown_function",
        "sms_cost:",
        "cast",
    ),
    (
        "an unknown call",
        (SMS, "sum(cost_usd)", "sum(sqrt2(cost_usd))"),
        "unknown_function",
        "sms_cost:",
        "sqrt",
    ),
    (
        "an unknown aggregate",
        (SMS, "sum(cost_usd)", "total(cost_usd)"),
        "unknown_function",
        "sms_cost:",
        "sum",
    ),
    (
        "a metric composing count_distinct",
        (EM, "as percent\n", "as percent\nstatuses: count_distinct(status)\n"),
        "unknown_function",
        "statuses:",
        "count_distinct(status)",
    ),
    (
        "round with three arguments",
        (SMS, "sum(cost_usd)", "sum(round(cost_usd, 2, 3))"),
        "bad_call",
        "sms_cost:",
        "round(",
    ),
    (
        "coalesce with one argument",
        (SMS, "sum(cost_usd)", "sum(coalesce(cost_usd))"),
        "bad_call",
        "sms_cost:",
        "coalesce(",
    ),
    (
        "power with one argument",
        (SMS, "sum(cost_usd)", "sum(power(cost_usd))"),
        "bad_call",
        "sms_cost:",
        "power(",
    ),
    (
        "cast to a type not in the list",
        (SMS, "sum(cost_usd)", "sum(cast(cost_usd, 'text'))"),
        "bad_call",
        "sms_cost:",
        "cast(",
    ),
    (
        "decimal precision over 38",
        (SMS, "sum(cost_usd)", "sum(cast(cost_usd, 'decimal(40,2)'))"),
        "bad_call",
        "sms_cost:",
        "decimal",
    ),
    (
        "date_diff unit fortnight",
        (SMS, "sum(cost_usd)", "sum(date_diff('fortnight', sent_at, sent_at))"),
        "bad_call",
        "sms_cost:",
        "date_diff(",
    ),
    (
        "date_trunc to an hour",
        (SMS, "sum(cost_usd)", "sum(date_diff('day', date_trunc('hour', sent_at), sent_at))"),
        "bad_call",
        "sms_cost:",
        "date_trunc(",
    ),
    (
        "if with two arguments",
        (SMS, "sum(cost_usd)", "sum(if(cost_usd > 0, cost_usd))"),
        "bad_call",
        "sms_cost:",
        "if(",
    ),
    # words the grammar does not read
    (
        "not additive in a line",
        (SMS, "sum(cost_usd) as usd", "sum(cost_usd), not additive"),
        "unknown_word",
        "sms_cost:",
        "allow",
    ),
    (
        "like",
        (ES, "where status = 'delivered'", "where status like 'deliv%'"),
        "like_refused",
        "emails_delivered:",
        "starts_with",
    ),
    (
        "ilike",
        (ES, "where status = 'delivered'", "where status ilike '%ered'"),
        "like_refused",
        "emails_delivered:",
        "ends_with",
    ),
    (
        "not like",
        (ES, "where status = 'delivered'", "where status not like '%liver%'"),
        "like_refused",
        "emails_delivered:",
        "contains",
    ),
    (
        "a letter warehouses fold differently",
        (ES, "where status = 'delivered'", "where status contains 'straße'"),
        "text_word_letter",
        "emails_delivered:",
        "in (",
    ),
    (
        "year to date",
        (EM, "as percent\n", "as percent\nsent_ytd: emails_sent year to date\n"),
        "time_word",
        "sent_ytd:",
        "ytd(emails_sent)",
    ),
    (
        "month to date",
        (EM, "as percent\n", "as percent\nsent_mtd: emails_sent month to date\n"),
        "time_word",
        "sent_mtd:",
        "mtd(",
    ),
    (
        "running total",
        (EM, "as percent\n", "as percent\nsent_running: emails_sent running total\n"),
        "time_word",
        "sent_running:",
        "running(",
    ),
    (
        "a unit that is not one",
        (SMS, "as usd", "as dollars"),
        "unknown_unit",
        "sms_cost:",
        "percent",
    ),
    ("an upper-case currency", (SMS, "as usd", "as USD"), "unknown_unit", "sms_cost:", "usd"),
    # Reserved words
    (
        "a measure named with a grain word",
        (SMS, "sms_sent: count()", "week: count()"),
        "reserved_word",
        "week:",
        None,
    ),
    (
        "a measure named with a grammar word",
        (SMS, "sms_sent: count()", "within: count()"),
        "reserved_word",
        "within:",
        None,
    ),
    (
        "a metric named with a function name",
        (EM, "as percent\n", "as percent\nrolling: emails_sent * 2\n"),
        "reserved_word",
        "rolling:",
        None,
    ),
    (
        "a dimension under a grammar word",
        (SMS, "dimensions: [segments]", "dimensions: [segments, month]"),
        "reserved_word",
        "dimensions:",
        "derived",
    ),
    (
        "a clock under a grammar word",
        (SMS, "clocks: [sent_at]", "clocks: [day]"),
        "reserved_word",
        "clocks:",
        "derived",
    ),
    (
        "a key column under a grammar word",
        (SMS, "account_id: foreign account", "by: foreign account"),
        "reserved_word",
        "by: foreign",
        "derived",
    ),
    # The key line the accepted form may be written generically (`<kind> <entity>[ as <role>]`), so
    # no token is required
    (
        "a key line with no entity",
        (SMS, "account_id: foreign account", "account_id: foreign"),
        "bad_key_line",
        "account_id:",
        None,
    ),
    (
        "a key line with a stray word",
        (SMS, "account_id: foreign account", "account_id: foreign account owner"),
        "bad_key_line",
        "account_id:",
        "as",
    ),
    (
        "a key line with an unknown kind",
        (SMS, "account_id: foreign account", "account_id: secondary account"),
        "bad_key_line",
        "account_id:",
        None,
    ),
    (
        "a comma between key columns",
        (SMS, "account_id: foreign account", "account_id, sent_at: foreign account"),
        "bad_key_line",
        "account_id, sent_at:",
        "+",
    ),
    (
        "a role name in capitals",
        (ACC, "as billing", "as Billing"),
        "bad_name",
        "billing_user_id:",
        None,
    ),
    (
        "a role on a primary key",
        (ACC, "account_id: primary account", "account_id: primary account as main"),
        "role_on_primary",
        "account_id:",
        None,
    ),
    # graph.yml lines
    (
        "an arrow that is not one",
        (GRAPH, "user -> account: users", "user => account: users"),
        "bad_arrow",
        "user => account",
        "->",
    ),
    (
        "a backwards arrow",
        (GRAPH, "user -> account: users", "account <- user: users"),
        "bad_arrow",
        "account <- user",
        "<->",
    ),
    (
        "a route naming any",
        (GRAPH, "through user      #", "through any(user)      #"),
        "route_names_any",
        "email_sends -> account",
        None,
    ),
    # Snapshot tables
    (
        "sum on a snapshot",
        (CB, "last(balance_usd) as usd", "sum(balance_usd) as usd"),
        "snapshot_sum",
        "credit_balance:",
        "last(balance_usd)",
    ),
    (
        "avg on a snapshot",
        (CB, "last(balance_usd)", "avg(balance_usd)"),
        "snapshot_bare_statistic",
        "credit_balance:",
        "last(",
    ),
    (
        "min on a snapshot",
        (CB, "last(balance_usd)", "min(balance_usd)"),
        "snapshot_bare_statistic",
        "credit_balance:",
        None,
    ),
    (
        "max on a snapshot",
        (CB, "last(balance_usd)", "max(balance_usd)"),
        "snapshot_bare_statistic",
        "credit_balance:",
        None,
    ),
    (
        "median on a snapshot",
        (CB, "last(balance_usd)", "median(balance_usd)"),
        "snapshot_bare_statistic",
        "credit_balance:",
        None,
    ),
    (
        "percentile on a snapshot",
        (CB, "last(balance_usd)", "percentile(balance_usd, 0.9)"),
        "snapshot_bare_statistic",
        "credit_balance:",
        None,
    ),
    (
        "count on a snapshot",
        (CB, "last(balance_usd) as usd", "count()"),
        "snapshot_count",
        "credit_balance:",
        "count_distinct(account)",
    ),
    (
        "last off a snapshot",
        (SMS, "sum(cost_usd)", "last(cost_usd)"),
        "last_needs_snapshot",
        "sms_cost:",
        "snapshot",
    ),
    (
        "first off a snapshot",
        (SMS, "sum(cost_usd)", "first(cost_usd)"),
        "last_needs_snapshot",
        "sms_cost:",
        "snapshot",
    ),
    (
        "snapshot of an entity not held",
        (CB, "{of: account,", "{of: user,"),
        "snapshot_of_not_held",
        "snapshot:",
        "account",
    ),
    (
        "snapshot member has a composite key",
        (CB, "account_id: foreign account", "account_id + region_id: foreign account"),
        "snapshot_composite_key",
        "snapshot:",
        "one column",
    ),
    (
        "snapshot every not a clock",
        (CB, "every: balance_date}", "every: balance_day}"),
        "snapshot_every_not_clock",
        "snapshot:",
        "balance_date",
    ),
    (
        "gaps off a snapshot",
        sms_long("    gaps: carry_forward\n"),
        "gaps_not_snapshot",
        "gaps:",
        None,
    ),
    (
        "empty on a statistic",
        sms_long("    empty: zero\n", "avg(cost_usd) as usd"),
        "empty_not_summable",
        "empty:",
        "remove empty:",
    ),
    (
        "empty on a count",
        (ES, "  emails_sent: count()\n", "  emails_sent:\n    is: count()\n    empty: blank\n"),
        "empty_not_summable",
        "empty:",
        "remove empty:",
    ),
    # clocks
    (
        "by a clock the table does not list",
        (SMS, "sum(cost_usd) as usd", "sum(cost_usd) by paid_at as usd"),
        "unknown_clock",
        "sms_cost:",
        "sent_at",
    ),
    # the measure's where, and count_distinct
    (
        "a measure where reaches another table on the right",
        (ES, "where status = 'delivered'", "where status = campaign.channel"),
        "measure_where_reads_other_table",
        "emails_delivered:",
        "for",
    ),
    (
        "a measure where on a reached entity",
        (ES, "where status = 'delivered'", "where campaign.channel = 'email'"),
        "measure_where_reads_other_table",
        "emails_delivered:",
        "for",
    ),
    (
        "a measure where on an entity in place of its key column",
        (ES, "where status = 'delivered'", "where user is not null"),
        "measure_where_names_entity",
        "emails_delivered:",
        "sender_user_id in place of user",
    ),
    (
        "a measure where on an entity inside or and not",
        (
            ES,
            "where status = 'delivered'",
            "where status = 'delivered' or not campaign in ('a', 'b')",
        ),
        "measure_where_names_entity",
        "emails_delivered:",
        "campaign_id in place of campaign",
    ),
    (
        "count_distinct of a key column",
        (ES, "count_distinct(account)", "count_distinct(sender_user_id)"),
        "count_distinct_key_column",
        "sending_accounts:",
        "count_distinct(user)",
    ),
    (
        "count_distinct of the other key column",
        (ES, "count_distinct(account)", "count_distinct(campaign_id)"),
        "count_distinct_key_column",
        "sending_accounts:",
        "count_distinct(campaign)",
    ),
    (
        "count_distinct of an undeclared column",
        (ES, "count_distinct(account)", "count_distinct(subject)"),
        "count_distinct_undeclared_column",
        "sending_accounts:",
        "dimensions",
    ),
    # Allow narrows only allow: [sum] on a snapshot is no widening: its own tests are below LOADS,
    # on Pigeon without the two metrics that take avg of the measure
    (
        "allow running on a snapshot",
        credit_long("    allow: [running]\n"),
        "allow_cannot_widen",
        "allow:",
        None,
    ),
    (
        "allow share on a snapshot",
        credit_long("    allow: [share]\n"),
        "allow_cannot_widen",
        "allow:",
        None,
    ),
    (
        "allow conversion on an additive flow",
        sms_long("    allow: [sum, conversion]\n"),
        "allow_cannot_widen",
        "allow:",
        None,
    ),
    (
        "a non-additive sum allowing running",
        sms_long("    allow: [avg, running]\n"),
        "allow_cannot_widen",
        "allow:",
        "sum",
    ),
    (
        "a non-additive sum allowing share",
        sms_long("    allow: [max, share]\n"),
        "allow_cannot_widen",
        "allow:",
        "sum",
    ),
    (
        "allow sum on a distinct count",
        (
            ES,
            "  sending_accounts: count_distinct(account)\n",
            "  sending_accounts:\n    is: count_distinct(account)\n    allow: [sum]\n",
        ),
        "allow_cannot_widen",
        "allow:",
        None,
    ),
    # derived
    (
        "derived reads itself on the right of a comparison",
        (SMS, "keys:\n", "derived:\n  cents: if(cost_usd >= cents, 1, 0)\nkeys:\n"),
        "derived_reads_derived",
        "cents:",
        None,
    ),
    (
        "derived comparison reads another table",
        (SMS, "keys:\n", "derived:\n  flag: if(cost_usd = account.plan, 1, 0)\nkeys:\n"),
        "bad_call",
        "flag:",
        "if(",
    ),
    (
        "derived reads derived",
        (SMS, "keys:\n", "derived:\n  cents: cost_usd * 100\n  whole_cents: round(cents)\nkeys:\n"),
        "derived_reads_derived",
        "whole_cents:",
        "cost_usd",
    ),
    (
        "derived reads itself",
        (SMS, "keys:\n", "derived:\n  cents: cents * 100\nkeys:\n"),
        "derived_reads_derived",
        "cents:",
        None,
    ),
]

# Cases that need two edits of one file: (id, [(path, old, new), ...], code, needle, fix token)
TWO_EDITS = [
    (
        "two plain keys of one entity",
        [
            (ACC, "owner_user_id: foreign user as owner", "owner_user_id: foreign user"),
            (ACC, "billing_user_id: foreign user as billing", "billing_user_id: foreign user"),
        ],
        "two_plain_keys",
        "billing_user_id:",
        "as",
    ),
    (
        "a derived expression as a clock",
        [
            (SMS, "keys:\n", "derived:\n  sent_day: date_trunc('day', sent_at)\nkeys:\n"),
            (SMS, "clocks: [sent_at]", "clocks: [sent_day]"),
        ],
        "derived_not_allowed_here",
        "clocks:",
        "sent_at",
    ),
    (
        "a derived expression in valid",
        [
            (SMS, "keys:\n", "derived:\n  valid_end: coalesce(ended_at, sent_at)\nkeys:\n"),
            (SMS, "clocks: [sent_at]", "clocks: [sent_at]\nvalid: [sent_at, valid_end]"),
        ],
        "derived_not_allowed_here",
        "valid:",
        None,
    ),
    (
        "a derived expression as snapshot every",
        [
            (CB, "keys:\n", "derived:\n  bal_day: date_trunc('day', balance_date)\nkeys:\n"),
            (CB, "every: balance_date}", "every: bal_day}"),
        ],
        "derived_not_allowed_here",
        "snapshot:",
        "balance_date",
    ),
    (
        "a derived column as a rollup key",
        [(SMS, "keys:\n", "derived:\n  acct: lower(account_id)\nkeys:\n"), sms_rollup(keys="acct")],
        "derived_not_allowed_here",
        "keys: [acct]",
        None,
    ),
    (
        "a derived column as a rollup dimension",
        [
            (SMS, "keys:\n", "derived:\n  segs: segments * 1\nkeys:\n"),
            (SMS, "dimensions: [segments]", "dimensions: [segments, segs]"),
            sms_rollup(dims="segs"),
        ],
        "derived_not_allowed_here",
        "dimensions: [segs]",
        None,
    ),
    (
        "a rollup clock the model does not list",
        [sms_rollup(clock="paid_at")],
        "unknown_clock",
        "clock: paid_at",
        "sent_at",
    ),
    (
        "a rollup key the model does not have",
        [sms_rollup(keys="user_id")],
        "rollup_not_in_model",
        "keys: [user_id]",
        "account_id",
    ),
    (
        "a rollup dimension the model does not have",
        [sms_rollup(dims="country")],
        "rollup_not_in_model",
        "dimensions: [country]",
        "segments",
    ),
    (
        "a rollup measure the model does not have",
        [sms_rollup(measures="emails_sent: emails_sent")],
        "rollup_not_in_model",
        "measures: {emails_sent",
        "sms_sent",
    ),
    (
        "a rollup storing a non-additive sum",
        [sms_long("    allow: [avg, max]\n"), sms_rollup(measures="sms_cost: sms_cost")],
        "rollup_measure_not_summable",
        "measures: {sms_cost",
        None,
    ),
    (
        "a primary key on a dated table",
        [(ACC, "clocks: [created_at]", "clocks: [created_at]\nvalid: [valid_from, valid_to]")],
        "primary_with_valid",
        None,
        "unique",
    ),
]


@pytest.mark.parametrize(
    "change, code, needle, token", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_each_one_file_rule_gives_its_code_at_the_line(
    pigeon_texts, load, edit, line_of, has, show, change, code, needle, token
):
    path, old, new = change
    text = edit(pigeon_texts, path, old, new)
    result = load(pigeon_texts)
    assert has(result, code, path, line_of(text, needle)), show(result)


@pytest.mark.parametrize(
    "change, code, needle, token", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_each_one_file_rule_fix_names_the_accepted_form(
    pigeon_texts, load, edit, found, change, code, needle, token
):
    edit(pigeon_texts, *change)
    findings = [f for f in found(load(pigeon_texts), code) if f.file == change[0]]
    assert findings
    for finding in findings:
        assert finding.fix.strip()
        if token:
            assert token in finding.fix, (code, finding.fix)


@pytest.mark.parametrize(
    "change, code, needle, token", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_each_one_file_rule_is_an_error_that_stops_the_load(
    pigeon_texts, load, edit, found, change, code, needle, token
):
    edit(pigeon_texts, *change)
    result = load(pigeon_texts)
    assert all(f.severity == "error" for f in found(result, code))
    assert result.loaded is None


@pytest.mark.parametrize(
    "changes, code, needle, token", [c[1:] for c in TWO_EDITS], ids=[c[0] for c in TWO_EDITS]
)
def test_each_rule_needing_two_edits_gives_its_code_at_the_line(
    pigeon_texts, load, edit, line_of, has, found, show, changes, code, needle, token
):
    for change in changes:
        edit(pigeon_texts, *change)
    path = changes[0][0]
    result = load(pigeon_texts)
    if needle is None:  # Either is the fault
        lines = {
            line_of(pigeon_texts[path], "account_id: primary"),
            line_of(pigeon_texts[path], "valid:"),
        }
        assert any(f.file == path and f.line in lines for f in found(result, code)), show(result)
    else:
        assert has(result, code, path, line_of(pigeon_texts[path], needle)), show(result)
    if token:
        assert any(token in f.fix for f in found(result, code)), [
            f.fix for f in found(result, code)
        ]
    assert result.loaded is None


# ---------------------------------------------------------------- the snapshot_sum example
def test_the_reference_finding_example_snapshot_sum_at_line_7_with_its_fix(
    pigeon_texts, load, edit, found
):
    edit(pigeon_texts, CB, "last(balance_usd) as usd", "sum(balance_usd) as usd")
    (finding,) = found(load(pigeon_texts), "snapshot_sum")
    assert (finding.severity, finding.file, finding.line) == ("error", CB, 7)
    assert finding.fix == "credit_balance: last(balance_usd) as usd"


# ---------------------------------------------------------------- what a warehouse cannot take
@pytest.mark.parametrize(
    "line",
    ["sum(length(trim(cost_usd)))", "sum(date_diff('week', sent_at, sent_at))"],
    ids=["trim", "date_diff week"],
)
def test_a_call_clickhouse_cannot_take_is_bad_call_there(pigeon_texts, load, edit, has, show, line):
    edit(pigeon_texts, PKG, "warehouse: duckdb", "warehouse: clickhouse")
    edit(pigeon_texts, SMS, "sum(cost_usd)", line)
    result = load(pigeon_texts)
    assert has(result, "bad_call", SMS, 8), show(result)


@pytest.mark.parametrize(
    "line",
    ["sum(length(trim(cost_usd)))", "sum(date_diff('week', sent_at, sent_at))"],
    ids=["trim", "date_diff week"],
)
def test_the_same_call_loads_on_duckdb(pigeon_texts, load, edit, line):
    edit(pigeon_texts, SMS, "sum(cost_usd)", line)
    assert load(pigeon_texts).findings == ()


# ---------------------------------------------------------------- forms that load
LOADS = [
    (
        "count_distinct of a declared dimension",
        [(ES, "count_distinct(account)", "count_distinct(status)")],
    ),
    (
        "count_distinct pinned by a prefix",
        [(ES, "count_distinct(account)", "count_distinct(campaign.account)")],
    ),
    (
        "count_distinct of a role",
        [(ACC, "accounts: count()", "accounts: count()\n  owners: count_distinct(owner)")],
    ),
    (
        "a measure where on a dimension named like an entity",
        [
            (ES, "dimensions: [status]", "dimensions: [status, user]"),
            (ES, "where status = 'delivered'", "where user is not null"),
        ],
    ),
    ("by the one clock", [(SMS, "sum(cost_usd) as usd", "sum(cost_usd) by sent_at as usd")]),
    (
        "where, by and as in that order",
        [(SMS, "sum(cost_usd) as usd", "sum(cost_usd) where segments > 1 by sent_at as usd")],
    ),
    ("first on a snapshot", [(CB, "last(balance_usd)", "first(balance_usd)")]),
    ("count_distinct on a snapshot", [(CB, "last(balance_usd) as usd", "count_distinct(account)")]),
    ("gaps on a snapshot measure", [credit_long("    gaps: carry_forward\n")]),
    ("empty on a snapshot measure", [credit_long("    empty: zero\n")]),
    ("empty on a sum", [sms_long("    allow: []\n    empty: zero\n")]),
    ("allow narrowing a sum", [sms_long("    allow: [avg, max, previous]\n")]),
    ("allow empty", [sms_long("    allow: []\n")]),
    (
        "each unit word",
        [
            (SMS, "as usd", "as ratio"),
            (ES, "emails_sent: count()", "emails_sent: count() as count"),
            (
                ES,
                "emails_delivered: count() where status = 'delivered'",
                "emails_delivered: count() where status = 'delivered' as number",
            ),
        ],
    ),
    ("another currency", [(SMS, "as usd", "as eur")]),
    (
        "each text word",
        [
            (
                ES,
                "where status = 'delivered'",
                "where status starts_with 'deliv' and not status ends_with 'x' or status contains 'liver'",
            )
        ],
    ),
    (
        "in, not in, is null",
        [
            (
                ES,
                "where status = 'delivered'",
                "where status in ('delivered', 'opened') and status not in ('x') and status is not null",
            )
        ],
    ),
    (
        "every call of the closed list",
        [
            (
                SMS,
                "sum(cost_usd)",
                "sum(abs(ceil(ceiling(floor(exp(ln(sqrt(log(round(power(coalesce(nullif(cost_usd, 0), 0), 2), 2)))))))))"
                " + length(concat(lower(upper(trim(replace(substr(segments, 1, 2), 'a', 'b')))), substring(segments, 2)))"
                " + date_diff('day', date_add('month', 1, sent_at), date_trunc('week', sent_at))"
                " + cast(segments, 'double') + if(segments > 1, 1, null))",
            )
        ],
    ),
    (
        "a derived dimension",
        [
            (ACC, "keys:\n", "derived:\n  signup_month: date_trunc('month', created_at)\nkeys:\n"),
            (
                ACC,
                "dimensions: [account_name, plan, region]",
                "dimensions: [account_name, plan, region, signup_month]",
            ),
        ],
    ),
    (
        "a derived rename as a clock",
        [
            (SMS, "keys:\n", "derived:\n  sent_time: sent_at\nkeys:\n"),
            (SMS, "clocks: [sent_at]", "clocks: [sent_time]"),
        ],
    ),
    (
        "a quoted grammar-word column renamed",
        [
            (SMS, "keys:\n", "derived:\n  send_month: '\"month\"'\nkeys:\n"),
            (SMS, "dimensions: [segments]", "dimensions: [segments, send_month]"),
        ],
    ),
    (
        "a measure on a derived column",
        [
            (SMS, "keys:\n", "derived:\n  cents: cost_usd * 100\nkeys:\n"),
            (SMS, "sum(cost_usd) as usd", "sum(cents) where cents > 0"),
        ],
    ),
    ("a warehouse column in capitals as a clock", [(SMS, "clocks: [sent_at]", "clocks: [SentAt]")]),
    (
        "a pinned clock on a table of two",
        [
            (SMS, "clocks: [sent_at]", "clocks: [sent_at, delivered_at]"),
            (SMS, "sms_sent: count()", "sms_sent: count() by sent_at"),
            (SMS, "sum(cost_usd) as usd", "sum(cost_usd) by delivered_at as usd"),
        ],
    ),
    (
        "a rollup of sums and counts",
        [sms_rollup(measures="sms_sent: sms_sent, sms_cost: cost_total")],
    ),
]


@pytest.mark.parametrize("changes", [c[1] for c in LOADS], ids=[c[0] for c in LOADS])
def test_a_form_the_spec_allows_loads_with_no_finding(pigeon_texts, load, edit, show, changes):
    for change in changes:
        edit(pigeon_texts, *change)
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded is not None


# A key column with the name of its entity or role is that entity to count_distinct, and a column
# to a measure's where.
@pytest.mark.parametrize("key", ["foreign code", "foreign batch as code"], ids=["entity", "role"])
def test_a_key_column_named_like_what_it_carries_is_counted_and_read(load, show, key):
    entity = key.split()[1]
    files = {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": f"entities: [{entity}]\n",
        "models/uses.yml": f"table: uses\nkeys: {{code: {key}}}\nmeasures:\n"
        "  codes: count_distinct(code)\n  coded: count() where code is not null\n",
        "models/members.yml": f"table: members\nkeys: {{id: primary {entity}}}\n",
    }
    result = load(files)
    assert result.findings == (), show(result)


def test_a_key_column_named_like_another_entity_is_still_refused(load, has, show):
    files = {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [batch, code]\n",
        "models/uses.yml": "table: uses\nkeys:\n  code: foreign batch\n  code_id: foreign code\n"
        "measures:\n  codes: count_distinct(code)\n",
    }
    result = load(files)
    assert has(result, "count_distinct_key_column", "models/uses.yml", 6), show(result)


def uses(keys: list[str], where: str, extra: str = "") -> dict[str, str]:
    """A package with one table of these key lines, and one measure with this where."""
    lines = "".join(f"  {key}\n" for key in keys)
    return {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [user]\n",
        "models/uses.yml": f"table: uses\nkeys:\n{lines}measures:\n  uses: count() where {where}\n"
        + extra,
    }


# the key lines, the name in the where, and what the fix starts with
IN_A_WHERE = {
    "plain": (["user_id: foreign user"], "user", "user_id in place of user;"),
    "primary": (["user_id: primary user"], "user", "user_id in place of user;"),
    "role": (["agent_id: foreign user as agent"], "agent", "agent_id in place of agent;"),
    "entity behind its one role": (
        ["agent_id: foreign user as agent"],
        "user",
        "agent_id in place of user;",
    ),
    "entity with a plain key beside a role": (
        ["agent_id: foreign user as agent", "user_id: foreign user"],
        "user",
        "user_id in place of user;",
    ),
    "entity behind two roles": (
        ["agent_id: foreign user as agent", "site_no + owner_no: foreign user as owner"],
        "user",
        "the key of the role meant, in place of user: agent_id (the agent) or "
        "site_no + owner_no (the owner);",
    ),
}


@pytest.mark.parametrize("keys, name, fix", IN_A_WHERE.values(), ids=IN_A_WHERE)
def test_a_measure_where_on_what_a_key_carries_names_the_key_column(load, show, keys, name, fix):
    result = load(uses(keys, f"{name} is not null and {name} != 3"))
    (finding,) = [f for f in result.findings if f.code == "measure_where_names_entity"]
    assert (finding.severity, finding.line) == ("error", 4 + len(keys)), show(result)
    assert finding.fix.startswith(fix), finding.fix
    replacement = fix.split(" in place of ")[0]
    if " " not in replacement:
        written = f"{replacement} is not null and {replacement} != 3"
        assert not has_errors(load(uses(keys, written)))


def has_errors(result) -> bool:
    return any(finding.severity == "error" for finding in result.findings)


@pytest.mark.parametrize(
    "keys, name",
    [
        (["site_no + user_no: foreign user"], "user"),
        (["site_no + user_no: foreign user as agent"], "agent"),
        (["site_no + user_no: foreign user as agent"], "user"),
    ],
    ids=["entity", "role", "entity behind its role"],
)
def test_the_tests_offered_for_a_key_of_several_columns_load(load, show, keys, name):
    result = load(uses(keys, f"{name} is not null"))
    (finding,) = [f for f in result.findings if f.code == "measure_where_names_entity"]
    offered = re.findall(r"\([^()]* null\)", finding.fix)
    assert offered == [
        "(site_no is not null and user_no is not null)",
        "(site_no is null or user_no is null)",
    ], finding.fix
    for test in offered:
        for written in (test, f"not {test} or site_no = 3"):
            rewritten = load(uses(keys, written))
            assert not has_errors(rewritten), show(rewritten)


@pytest.mark.parametrize(
    "derived",
    ["user_id: user", "user_id: upper(user)", "user_id: coalesce(User, 'none')"],
    ids=["a rename", "an expression", "in another case"],
)
def test_a_measure_where_may_read_a_column_that_a_derived_line_reads(load, show, derived):
    extra = f"derived:\n  {derived}\n"
    result = load(uses(["user_id: foreign user"], "user is not null", extra))
    assert not has_errors(result), show(result)


def test_a_derived_line_that_cannot_be_read_is_the_one_fault(load, show):
    extra = "derived:\n  user_id: upper(user\n"
    result = load(uses(["user_id: foreign user"], "user is not null", extra))
    codes = [finding.code for finding in result.findings if finding.severity == "error"]
    assert codes and "measure_where_names_entity" not in codes, show(result)


# ---------------------------------------------------------------- what the forms that load become
def test_count_distinct_of_a_declared_dimension_is_in_the_distinct_class(pigeon_texts, load, edit):
    edit(pigeon_texts, ES, "count_distinct(account)", "count_distinct(status)")
    assert (
        load(pigeon_texts).loaded.measures["sending_accounts"].governance.measure_class
        == "distinct"
    )


def test_empty_is_blank_or_zero_and_changes_the_revision_only_when_set(
    pigeon_texts, load, edit, has, show, pigeon_load
):
    edit(pigeon_texts, *credit_long("    empty: zero\n"))
    result = load(dict(pigeon_texts))
    assert result.loaded.measures["credit_balance"].empty == "zero"
    assert result.loaded.measures["sms_cost"].empty is None
    assert result.loaded.revision != pigeon_load.loaded.revision
    edit(pigeon_texts, CB, "    empty: zero\n", "")  # the long form alone is the same package
    assert load(dict(pigeon_texts)).loaded.revision == pigeon_load.loaded.revision
    edit(
        pigeon_texts,
        CB,
        "    is: last(balance_usd) as usd\n",
        "    is: last(balance_usd) as usd\n    empty: scoped_zero\n",
    )
    refused = load(pigeon_texts)
    assert has(refused, "bad_value", CB, 9), show(refused)


def test_a_sum_whose_allow_leaves_out_sum_is_non_additive(pigeon_texts, load, edit):
    edit(pigeon_texts, *sms_long("    allow: [avg, max, previous]\n"))
    measure = load(pigeon_texts).loaded.measures["sms_cost"]
    assert measure.governance.measure_class == "non_additive"
    assert measure.allow == ("avg", "max", "previous")
    assert (measure.governance.across_groups, measure.governance.across_periods) == (False, False)


def test_allow_never_widens_what_the_class_allows(pigeon_texts, load, edit, pigeon_load):
    edit(pigeon_texts, *sms_long("    allow: [sum, avg, previous]\n"))
    narrowed = load(pigeon_texts).loaded.measures["sms_cost"].governance.allows
    assert narrowed <= pigeon_load.loaded.measures["sms_cost"].governance.allows
    assert narrowed == frozenset({"sum", "avg", "previous"})


# ---------------------------------------------------------------- allow: [sum] on a snapshot measure
# Allow: [sum] on a snapshot measure loads and means sum(m per <entity>) only. The list holds
# wherever the measure appears ("in a call, in a metric, ..."), so Pigeon as it is does not load
# with it: metrics/balances.yml takes avg(credit_balance per account) and avg(credit_balance per
# day). The package that loads is Pigeon without those two metrics.
def test_allow_sum_on_a_snapshot_measure_loads_once_no_metric_takes_another_operation_of_it(
    pigeon_texts, load, edit, show
):
    edit(pigeon_texts, *credit_long("    allow: [sum]\n"))
    del pigeon_texts[BAL]
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert result.loaded is not None


def test_allow_sum_on_a_snapshot_measure_with_no_metric_against_it_keeps_only_sum_and_the_snapshot_class(
    pigeon_texts, load, edit
):
    edit(pigeon_texts, *credit_long("    allow: [sum]\n"))
    del pigeon_texts[BAL]
    governance = load(pigeon_texts).loaded.measures["credit_balance"].governance
    assert (governance.measure_class, governance.allows) == ("snapshot", frozenset({"sum"}))


def test_allow_sum_on_a_snapshot_measure_lets_a_metric_sum_it_per_entity(
    pigeon_texts, load, edit, show
):
    # "Sum is allowed as sum(m per <entity>) only, so allow: [sum] ... means exactly that"
    edit(pigeon_texts, *credit_long("    allow: [sum]\n"))
    pigeon_texts[BAL] = "total_balance: sum(credit_balance per account)\n"
    result = load(pigeon_texts)
    assert result.findings == (), show(result)


def test_allow_sum_on_pigeons_snapshot_measure_refuses_pigeons_own_average_metrics(
    pigeon_texts, load, edit, found, show
):
    # Each of the two metrics is a finding, forbidden_by_rule ("A metric that breaks a rule is a
    # load error with the same reason"), at its own place in metrics/balances.yml:
    # avg_account_balance on line 1; avg_daily_balance, a long form, on its key line or its is:
    # line. allow: [sum] itself is no fault, so nothing else is found
    edit(pigeon_texts, *credit_long("    allow: [sum]\n"))
    result = load(pigeon_texts)
    assert result.loaded is None
    assert result.findings and all(
        (f.code, f.severity, f.file) == ("forbidden_by_rule", "error", BAL) for f in result.findings
    ), show(result)
    places = {(f.file, f.line) for f in found(result, "forbidden_by_rule")}
    assert (BAL, 1) in places, show(result)
    assert places & {(BAL, 2), (BAL, 3)}, show(result)
    assert places <= {(BAL, 1), (BAL, 2), (BAL, 3)}, show(result)


def test_a_pinned_clock_is_kept_on_the_measure(pigeon_texts, load, edit):
    edit(pigeon_texts, SMS, "clocks: [sent_at]", "clocks: [sent_at, delivered_at]")
    edit(pigeon_texts, SMS, "sms_sent: count()", "sms_sent: count() by sent_at")
    edit(pigeon_texts, SMS, "sum(cost_usd) as usd", "sum(cost_usd) by delivered_at as usd")
    measures = load(pigeon_texts).loaded.measures
    assert (measures["sms_sent"].pinned_clock, measures["sms_cost"].pinned_clock) == (
        "sent_at",
        "delivered_at",
    )


def test_a_derived_dimension_is_a_derived_column_of_its_model(pigeon_texts, load, edit, line_of):
    text = edit(
        pigeon_texts,
        ACC,
        "keys:\n",
        "derived:\n  signup_month: date_trunc('month', created_at)\nkeys:\n",
    )
    edit(
        pigeon_texts,
        ACC,
        "dimensions: [account_name, plan, region]",
        "dimensions: [account_name, plan, region, signup_month]",
    )
    model = load(pigeon_texts).loaded.models["accounts"]
    assert model.derived["signup_month"] == DerivedColumn(
        "signup_month",
        CallNode("date_trunc", (Lit("text", "month"), ref("created_at"))),
        line_of(text, "signup_month:"),
    )
    assert "signup_month" in model.dimensions


def test_a_derived_key_of_the_reference_loads_with_its_tree(pigeon_texts, load, edit, line_of):
    edit(
        pigeon_texts,
        GRAPH,
        "entities: [account, user, campaign]",
        "entities: [account, user, campaign, slot]",
    )
    pigeon_texts["models/slots.yml"] = (
        "table: slots_mart\nkeys:\n  slot_id: primary slot\ndimensions: [slot_name]\n"
    )
    matches = (
        "table: matches\nderived:\n  slot_key: if(slot_id starts_with 'SLOT-', substr(slot_id, 6), slot_id)\n"
        "keys:\n  slot_key: foreign slot\nmeasures:\n  matches: count()\n"
    )
    pigeon_texts["models/matches.yml"] = matches
    result = load(pigeon_texts)
    assert result.findings == ()
    model = result.loaded.models["matches"]
    assert model.derived["slot_key"].value == If(
        TextMatch(ref("slot_id"), "starts_with", "SLOT-"),
        CallNode("substr", (ref("slot_id"), Lit("number", 6))),
        ref("slot_id"),
    )
    assert model.keys == (
        KeyLine(("slot_key",), "foreign", "slot", None, line_of(matches, "slot_key: foreign")),
    )


def test_a_key_of_several_columns_keeps_its_columns_in_order(pigeon_texts, load, edit, line_of):
    edit(
        pigeon_texts,
        GRAPH,
        "entities: [account, user, campaign]",
        "entities: [account, user, campaign, daily_rate]",
    )
    rates = (
        "table: fx_rates\nkeys:\n  currency + rate_date: primary daily_rate\nclocks: [rate_date]\n"
    )
    pigeon_texts["models/fx_rates.yml"] = rates
    result = load(pigeon_texts)
    assert result.findings == ()
    assert result.loaded.models["fx_rates"].keys == (
        KeyLine(("currency", "rate_date"), "primary", "daily_rate", None, 3),
    )


def test_a_warehouse_column_keeps_its_spelling_in_a_key_line(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        GRAPH,
        "entities: [account, user, campaign]",
        "entities: [account, user, campaign, customer_account]",
    )
    pigeon_texts["models/crm.yml"] = "table: crm\nkeys:\n  CAID: foreign customer_account\n"
    result = load(pigeon_texts)
    assert result.findings == ()
    assert result.loaded.models["crm"].keys == (
        KeyLine(("CAID",), "foreign", "customer_account", None, 3),
    )


def test_a_derived_rename_used_as_a_clock_is_a_clock_of_the_table(pigeon_texts, load, edit):
    edit(pigeon_texts, SMS, "keys:\n", "derived:\n  sent_time: sent_at\nkeys:\n")
    edit(pigeon_texts, SMS, "clocks: [sent_at]", "clocks: [sent_time]")
    assert load(pigeon_texts).loaded.models["sms_sends"].clocks == (ClockDef("sent_time", None),)


def test_count_distinct_of_any_is_refused(pigeon_texts, load, edit):
    # "count_distinct(any(user)) is refused: any() is for by only"
    edit(pigeon_texts, ES, "count_distinct(account)", "count_distinct(any(user))")
    result = load(pigeon_texts)
    assert result.loaded is None
    assert any(f.file == ES and f.line == 10 for f in result.findings)


def test_a_warehouse_column_in_capitals_under_dimensions_loads(pigeon_texts, load, edit, show):
    # ModelFile.dimensions is list[ColumnName], so a warehouse column keeps its spelling
    edit(pigeon_texts, SMS, "dimensions: [segments]", "dimensions: [segments, RegionCode]")
    result = load(pigeon_texts)
    assert result.findings == (), show(result)
    assert "RegionCode" in result.loaded.models["sms_sends"].dimensions
