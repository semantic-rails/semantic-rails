"""The loader: the reader's codes through `load_package_texts`."""

from __future__ import annotations

import re

import pytest

TESTS_FILE = """emails_by_plan_q1:
  call:
    metrics: [emails_sent]
    by: [account.plan]
    time: {from: "2026-01", to: "2026-03"}
  expect:
    verdict: defined
"""


# ---------------------------------------------------------------- file_not_read
@pytest.mark.parametrize(
    "path",
    [
        "policies.yml",
        "caveats.yml",
        "segments.yml",
        "defaults.yml",
        "examples/emails.yml",
        "notes.yml",
        "package.yaml",
        "models/notes.md",
        "models/old/accounts.yml",
        "metrics/emails.json",
        "README.md",
    ],
)
def test_a_file_that_is_not_one_of_the_five_kinds_is_file_not_read_with_line_null(
    pigeon_texts, load, path
):
    pigeon_texts[path] = "a: 1\n"
    result = load(pigeon_texts)
    assert [(f.code, f.severity, f.line) for f in result.findings if f.file == path] == [
        ("file_not_read", "error", None)
    ]


def test_a_file_not_read_stops_the_load(pigeon_texts, load):
    pigeon_texts["policies.yml"] = "rules: []\n"
    assert load(pigeon_texts).loaded is None


def test_an_unreadable_unknown_file_is_still_file_not_read(pigeon_texts, load, found):
    pigeon_texts["policies.yml"] = "rules: [\n"
    assert [f.file for f in found(load(pigeon_texts), "file_not_read")] == ["policies.yml"]


# ---------------------------------------------------------------- tests_not_read
def test_a_tests_file_is_tests_not_read_an_info_finding_with_line_null(pigeon_texts, load):
    pigeon_texts["tests/emails.yml"] = TESTS_FILE
    result = load(pigeon_texts)
    assert [(f.code, f.severity, f.line) for f in result.findings] == [
        ("tests_not_read", "info", None)
    ]


def test_the_tests_not_read_finding_names_the_folder_tests_not_a_file_in_it(
    pigeon_texts, load, found
):
    # tests_not_read is one finding whose file is the folder tests
    pigeon_texts["tests/emails.yml"] = TESTS_FILE
    (finding,) = found(load(pigeon_texts), "tests_not_read")
    assert finding.file == "tests"


def test_several_files_under_tests_are_one_tests_not_read_finding(pigeon_texts, load):
    # One finding for the folder, not one for each file in it
    pigeon_texts["tests/emails.yml"] = TESTS_FILE
    pigeon_texts["tests/balances.yml"] = TESTS_FILE.replace(
        "emails_by_plan_q1", "emails_by_plan_again"
    )
    result = load(pigeon_texts)
    assert [(f.code, f.severity, f.file, f.line) for f in result.findings] == [
        ("tests_not_read", "info", "tests", None)
    ]
    assert result.loaded is not None


def test_a_package_with_a_tests_folder_loads(pigeon_texts, load):
    pigeon_texts["tests/emails.yml"] = TESTS_FILE
    result = load(pigeon_texts)
    assert result.loaded is not None and result.package is not None


def test_a_tests_file_is_not_read_so_a_fault_in_it_is_no_finding(pigeon_texts, load):
    pigeon_texts["tests/emails.yml"] = "t:\n  call: {group_by: [x]}\n  surprise: 1\n"
    assert {f.code for f in load(pigeon_texts).findings} == {"tests_not_read"}


def test_a_tests_file_does_not_enter_the_revision(pigeon_texts, load, pigeon_load):
    pigeon_texts["tests/emails.yml"] = TESTS_FILE
    assert load(pigeon_texts).loaded.revision == pigeon_load.loaded.revision


# ---------------------------------------------------------------- yaml_unreadable
@pytest.mark.parametrize(
    "path, old, new",
    [
        ("models/users.yml", "  user_id: primary user", "\tuser_id: primary user"),
        ("models/users.yml", "clocks: [created_at]", "clocks: [created_at"),
        ("graph.yml", "entities: [account, user, campaign]", "entities: [account, user, campaign"),
        ("package.yml", "schema: pigeon", "schema: 'pigeon"),
        (
            "metrics/emails.yml",
            "delivery_rate: emails_delivered",
            "delivery_rate: emails_delivered: x",
        ),
    ],
    ids=[
        "tab indentation",
        "unclosed bracket in a model",
        "unclosed bracket in graph",
        "unclosed quote",
        "a colon in a plain value",
    ],
)
def test_a_file_that_is_not_yaml_is_yaml_unreadable_with_line_null(
    pigeon_texts, load, edit, found, path, old, new
):
    edit(pigeon_texts, path, old, new)
    result = load(pigeon_texts)
    assert [(f.file, f.severity, f.line) for f in found(result, "yaml_unreadable")] == [
        (path, "error", None)
    ]
    assert result.loaded is None


# ---------------------------------------------------------------- anchors, aliases, merge keys
ANCHORS = [
    # (what, file, old, new, the needle of the line one finding must stand at, the needle of any other line)
    (
        "an anchor with no alias",
        "package.yml",
        "timezone: UTC",
        "timezone: &tz UTC",
        "timezone:",
        None,
    ),
    (
        "an anchor and its alias",
        "package.yml",
        "  empty_periods: none\n  snapshot_gaps: none\n",
        "  empty_periods: &n none\n  snapshot_gaps: *n\n",
        "empty_periods:",
        "snapshot_gaps:",
    ),
    (
        "an anchor and its alias in graph.yml",
        "graph.yml",
        "  user -> account: users\n  campaign -> account: campaigns\n",
        "  user -> account: &m users\n  campaign -> account: *m\n",
        "user -> account:",
        "campaign -> account:",
    ),
    (
        "an alias with no anchor",
        "models/campaigns.yml",
        "dimensions: [campaign_name, channel]",
        "dimensions: *d",
        "dimensions:",
        None,
    ),
    (
        "a merge key in a model",
        "models/campaigns.yml",
        "table: campaigns\n",
        "table: campaigns\n<<: {description: Campaigns.}\n",
        "<<:",
        None,
    ),
]


@pytest.mark.parametrize(
    "path, old, new, needle, other", [a[1:] for a in ANCHORS], ids=[a[0] for a in ANCHORS]
)
def test_an_anchor_an_alias_or_a_merge_key_in_a_package_file_is_yaml_unreadable_at_its_line(
    pigeon_texts, load, edit, line_of, found, path, old, new, needle, other
):
    # "One is the load error `yaml_unreadable` at its line". With an anchor and its alias the
    # anchor's line is held and the alias's taken beside it; an alias alone is held at its own line
    text = edit(pigeon_texts, path, old, new)
    result = load(pigeon_texts)
    got = [(f.file, f.severity, f.line) for f in found(result, "yaml_unreadable")]
    lines = {line_of(text, needle)} | ({line_of(text, other)} if other else set())
    assert got and all(g[:2] == (path, "error") for g in got), got
    assert line_of(text, needle) in {g[2] for g in got} and {g[2] for g in got} <= lines, got
    assert result.loaded is None


@pytest.mark.parametrize("path, old, new", [a[1:4] for a in ANCHORS], ids=[a[0] for a in ANCHORS])
def test_the_fix_for_an_anchor_an_alias_or_a_merge_key_is_to_write_the_value_out(
    pigeon_texts, load, edit, found, path, old, new
):
    # 'With the fix "write the value out where it is used"'
    edit(pigeon_texts, path, old, new)
    fixes = [f.fix for f in found(load(pigeon_texts), "yaml_unreadable")]
    assert fixes and all("write the value out where it is used" in fix.lower() for fix in fixes), (
        fixes
    )


# ---------------------------------------------------------------- repeated_key, in each kind of file
REPEATS = [
    ("package.yml", "timezone: UTC\n", "timezone: UTC\ntimezone: UTC\n", "timezone: UTC"),
    (
        "graph.yml",
        "  campaign -> account: campaigns\n",
        "  campaign -> account: campaigns\n  campaign -> account: campaigns\n",
        "campaign -> account",
    ),
    (
        "models/accounts.yml",
        "  owner_user_id: foreign user as owner\n",
        "  owner_user_id: foreign user as owner\n  owner_user_id: foreign user as billing\n",
        "owner_user_id",
    ),
    (
        "models/email_sends.yml",
        "  emails_sent: count()\n",
        "  emails_sent: count()\n  emails_sent: count()\n",
        "emails_sent: count()",
    ),
    (
        "metrics/balances.yml",
        "avg_daily_balance:\n",
        "avg_daily_balance: emails_sent\navg_daily_balance:\n",
        "avg_daily_balance",
    ),
]


@pytest.mark.parametrize("path, old, new, needle", REPEATS, ids=[r[0] for r in REPEATS])
def test_a_repeated_key_in_each_kind_of_file_is_repeated_key_at_its_second_line(
    pigeon_texts, load, edit, line_of, has, show, path, old, new, needle
):
    text = edit(pigeon_texts, path, old, new)
    result = load(pigeon_texts)
    assert has(result, "repeated_key", path, line_of(text, needle, nth=2)), show(result)


@pytest.mark.parametrize("path, old, new, needle", REPEATS, ids=[r[0] for r in REPEATS])
def test_a_repeated_key_fix_names_the_first_line(
    pigeon_texts, load, edit, line_of, found, path, old, new, needle
):
    text = edit(pigeon_texts, path, old, new)
    (finding,) = found(load(pigeon_texts), "repeated_key")
    first = line_of(text, needle, nth=1)
    # the number as a whole word, so a first line 1 is not passed by a fix that holds 10 or 2026
    assert re.search(rf"(?<!\d){first}(?!\d)", finding.fix), finding.fix


@pytest.mark.parametrize("written", ["user->account: users", "user  ->  account: users"])
def test_a_link_repeated_with_other_spacing_around_the_arrow_is_repeated_key(
    pigeon_texts, load, edit, line_of, has, show, written
):
    text = edit(
        pigeon_texts,
        "graph.yml",
        "  campaign -> account: campaigns\n",
        f"  campaign -> account: campaigns\n  {written}\n",
    )
    result = load(pigeon_texts)
    assert has(result, "repeated_key", "graph.yml", line_of(text, written)), show(result)


def test_a_route_repeated_with_other_spacing_around_the_arrow_is_repeated_key(
    pigeon_texts, load, edit, line_of, has, show
):
    text = edit(
        pigeon_texts,
        "graph.yml",
        "through user      # the sender's account, not the campaign's\n",
        "through user\n  email_sends->account: through campaign\n",
    )
    result = load(pigeon_texts)
    assert has(result, "repeated_key", "graph.yml", line_of(text, "email_sends->account")), show(
        result
    )


def test_a_key_of_several_columns_repeated_with_other_spacing_around_plus_is_repeated_key(
    pigeon_texts, load, edit, line_of, has, show
):
    text = edit(
        pigeon_texts,
        "models/sms_sends.yml",
        "  account_id: foreign account\n",
        "  account_id + sent_at: foreign account\n  account_id+sent_at: foreign account\n",
    )
    result = load(pigeon_texts)
    assert has(
        result, "repeated_key", "models/sms_sends.yml", line_of(text, "account_id+sent_at")
    ), show(result)


def test_a_repeated_key_stops_the_load(pigeon_texts, load, edit):
    edit(pigeon_texts, "package.yml", "timezone: UTC\n", "timezone: UTC\ntimezone: UTC\n")
    assert load(pigeon_texts).loaded is None
