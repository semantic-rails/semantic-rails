"""The loader: what holds for every load, whatever the files hold."""

from __future__ import annotations

import pytest

from semantic_rails.package_model import LoadResult

# Each case: a copy of Pigeon with faults in it. (path, old, new): replace old by new in that file;
# old None: set the whole file to new (a new file); new None: drop the file.
BROKEN = {
    "one fault in every kind of file": [
        ("package.yml", "warehouse: duckdb", "warehose: duckdb"),
        ("graph.yml", "user -> account: users", "user => account: users"),
        ("models/sms_sends.yml", "dimensions: [segments]", "dimensions: segments"),
        ("models/credit_balances_daily.yml", "last(balance_usd)", "sum(balance_usd)"),
        ("metrics/emails.yml", "emails_delivered / emails_sent", "emails_delivered / emails_snet"),
    ],
    "several faults in one model file": [
        (
            "models/accounts.yml",
            "dimensions: [account_name, plan, region]",
            "dimensions: plan\ntimes: [created_at]",
        ),
        ("models/accounts.yml", "accounts: count()", "accounts: count(account)"),
    ],
    "a reader fault beside a grammar fault": [
        ("models/users.yml", "clocks: [created_at]", "clocks: [created_at"),
        ("models/email_sends.yml", "count_distinct(account)", "count_distinct(sender_user_id)"),
    ],
    "an unread file, a test folder and a fault": [
        ("policies.yml", None, "rules: []\n"),
        (
            "tests/emails.yml",
            None,
            "t:\n  call: {metrics: [emails_sent]}\n  expect: {verdict: defined}\n",
        ),
        ("models/sms_sends.yml", "as usd", "as dollars"),
    ],
    "a repeated key and a cross-file fault": [
        (
            "models/campaigns.yml",
            "account_id: foreign account",
            "account_id: foreign account\n  account_id: foreign acount",
        ),
        ("metrics/balances.yml", "avg(credit_balance per account)", "sum(credit_balance per day)"),
    ],
    "a model file the graph needs dropped": [
        ("models/campaigns.yml", "table: campaigns\n", None),
    ],
}


def apply(texts: dict, edits) -> dict:
    for path, old, new in edits:
        if old is None:
            texts[path] = new
        elif new is None:
            del texts[path]
        else:
            assert texts[path].count(old) == 1, f"test fault: {old!r} not once in {path}"
            texts[path] = texts[path].replace(old, new)
    return texts


@pytest.fixture(params=list(BROKEN), ids=list(BROKEN))
def broken(request, pigeon_texts, load):
    texts = apply(pigeon_texts, BROKEN[request.param])
    return texts, load(texts)


def test_every_finding_is_well_formed(broken, well_formed):
    texts, result = broken
    assert result.findings
    for finding in result.findings:
        well_formed(finding, texts)


def test_findings_come_ordered_by_file_then_line(broken):
    _, result = broken
    order = [(f.file, -1 if f.line is None else f.line) for f in result.findings]
    files = [f.file for f in result.findings]
    assert files == sorted(files)
    for i in range(len(order) - 1):
        if (
            order[i][0] == order[i + 1][0]
            and result.findings[i].line is not None
            and result.findings[i + 1].line is not None
        ):
            assert order[i][1] <= order[i + 1][1], order


def test_a_package_with_an_error_finding_does_not_load(broken):
    _, result = broken
    assert any(f.severity == "error" for f in result.findings)
    assert (result.loaded, result.package) == (None, None)


def test_every_fault_of_one_kind_of_file_comes_in_one_reply(pigeon_texts, load, has, line_of, show):
    texts = apply(pigeon_texts, BROKEN["one fault in every kind of file"])
    result = load(texts)
    assert has(result, "unknown_key", "package.yml", 2), show(result)
    assert has(result, "bad_arrow", "graph.yml", 10), show(result)
    assert has(result, "bad_value", "models/sms_sends.yml", 5), show(result)
    assert has(result, "snapshot_sum", "models/credit_balances_daily.yml", 7), show(result)
    assert has(result, "unknown_name", "metrics/emails.yml", 1), show(result)


def test_several_faults_of_one_file_come_in_one_reply(pigeon_texts, load, has, show):
    texts = apply(pigeon_texts, BROKEN["several faults in one model file"])
    result = load(texts)
    lines = texts["models/accounts.yml"].splitlines()
    assert has(result, "bad_value", "models/accounts.yml", lines.index("dimensions: plan") + 1), (
        show(result)
    )
    assert has(
        result, "unknown_key", "models/accounts.yml", lines.index("times: [created_at]") + 1
    ), show(result)
    assert has(
        result,
        "count_takes_nothing",
        "models/accounts.yml",
        lines.index("  accounts: count(account)") + 1,
    ), show(result)


def test_a_reader_fault_in_one_file_does_not_hide_a_fault_in_another(pigeon_texts, load, has, show):
    texts = apply(pigeon_texts, BROKEN["a reader fault beside a grammar fault"])
    result = load(texts)
    assert has(result, "yaml_unreadable", "models/users.yml", None), show(result)
    assert has(result, "count_distinct_key_column", "models/email_sends.yml", 10), show(result)


def test_no_finding_problem_or_fix_holds_pydantic_wording(broken, codes):
    _, result = broken
    for finding in result.findings:
        for word in codes.pydantic_words:
            assert word not in finding.problem and word not in finding.fix, (finding.code, word)


# ---------------------------------------------------------------- warnings and info load
def test_a_warning_alone_lets_the_package_load_and_reaches_the_public_package(
    pigeon_texts, load, edit
):
    edit(
        pigeon_texts,
        "metrics/emails.yml",
        "as percent\n",
        "as percent\nemails_sent_metric: emails_sent\n",
    )
    result = load(pigeon_texts)
    assert [(f.code, f.severity) for f in result.findings] == [("pass_through_metric", "warning")]
    assert result.loaded is not None
    assert result.package.findings == result.findings


def test_an_info_finding_alone_lets_the_package_load_and_reaches_the_public_package(
    pigeon_texts, load
):
    pigeon_texts["tests/emails.yml"] = (
        "t:\n  call: {metrics: [emails_sent]}\n  expect: {verdict: defined}\n"
    )
    result = load(pigeon_texts)
    assert {f.code for f in result.findings} == {"tests_not_read"}
    assert result.loaded is not None
    assert result.package.findings == result.findings


def test_the_public_package_never_holds_an_error(pigeon_texts, load, edit):
    edit(
        pigeon_texts,
        "metrics/emails.yml",
        "as percent\n",
        "as percent\nemails_sent_metric: emails_sent\n",
    )
    pigeon_texts["tests/emails.yml"] = (
        "t:\n  call: {metrics: [emails_sent]}\n  expect: {verdict: defined}\n"
    )
    package = load(pigeon_texts).package
    assert package is not None
    assert {f.severity for f in package.findings} <= {"warning", "info"}


# ---------------------------------------------------------------- never raises
ODD = {
    "no file at all": {},
    "one empty package.yml": {"package.yml": ""},
    "package.yml that is a list": {"package.yml": "- a\n- b\n"},
    "package.yml that is a number": {"package.yml": "42\n"},
    "package.yml that is not yaml": {"package.yml": "warehouse: [duckdb\n"},
    "a binary text": {"package.yml": "\x00\x01\x02\xff"},
    "a recursive alias": {"package.yml": "a: &x [*x]\n"},
    "a python tag": {"package.yml": "!!python/object/apply:os.system ['true']\n"},
    "a deep nest": {"graph.yml": "links: " + "[" * 200 + "]" * 200 + "\n"},
    "an empty key": {"": "x"},
    "a path outside the package": {"../package.yml": "warehouse: duckdb\n"},
    "an absolute path": {"/package.yml": "warehouse: duckdb\n"},
    "a backslash path": {"models\\a.yml": "table: a\n"},
    "a model with null everywhere": {"models/a.yml": "table: ~\nkeys: ~\nclocks: ~\nmeasures: ~\n"},
    "a measure line of punctuation": {"models/a.yml": 'table: a\nmeasures:\n  m: "((((,,,))))"\n'},
    "a very long measure line": {
        "models/a.yml": "table: a\nmeasures:\n  m: " + "count() + " * 300 + "x\n"
    },
    "a metrics file that is a string": {"metrics/a.yml": "just text\n"},
    "graph.yml keys that are numbers": {"graph.yml": "1: 2\n3: [4]\n"},
}


@pytest.mark.parametrize("name", list(ODD))
def test_load_package_texts_never_raises(name, load):
    assert isinstance(load(dict(ODD[name])), LoadResult)


@pytest.mark.parametrize(
    "path", ["package.yml", "graph.yml", "models/accounts.yml", "metrics/emails.yml"]
)
@pytest.mark.parametrize(
    "text",
    ["", "~", "42", "- a\n", "'x'", "{", "a: b: c", "\t\t"],
    ids=["empty", "null", "number", "list", "string", "brace", "nested colon", "tabs"],
)
def test_load_package_texts_never_raises_on_pigeon_with_one_file_replaced(
    pigeon_texts, load, path, text
):
    pigeon_texts[path] = text
    assert isinstance(load(pigeon_texts), LoadResult)


@pytest.mark.parametrize("name", list(ODD))
def test_a_result_that_did_not_load_has_an_error_finding(name, load):
    result = load(dict(ODD[name]))
    if result.loaded is None:
        assert any(f.severity == "error" for f in result.findings)
    else:
        assert result.package is not None


def test_a_loaded_result_has_no_error_finding(pigeon_load):
    assert all(f.severity != "error" for f in pigeon_load.findings)
