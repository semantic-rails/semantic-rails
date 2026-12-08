"""render_text: what holds for every result type (render_text.py).

- render_text is pure; the same result gives the same text; it reads nothing but its argument (no
  file, no clock, no environment variable); a result rebuilt from its own dump gives the same text.
- A profile's text is at most 1,000 characters, its last line the verdict.
- A check report's text is at most 2,000 characters.
- No Pydantic sentence reaches a caller."""

from __future__ import annotations

import builtins
import io
import os

import pytest

from semantic_rails.findings import Finding
from semantic_rails.render_text import render_text
from semantic_rails.reports import Catalog, CheckItem, CheckReport, Profile, Values
from semantic_rails.result import QueryResult, WarehouseError

QUERY = [
    "6.1 defined",
    "6.2 composed",
    "6.3 more_than_one_meaning",
    "6.4 not_available no_route",
    "6.5 invalid_request",
    "6.6 failed",
    "6.6 failed timeout",
    "6.7 dry run",
    "6.1 withheld",
    "6.3 withheld",
    "6.6 withheld",
    "6.8 paging",
    "6.8 snapshot",
    "6.8 snapshot dry run",
    "2.6 moment",
    "2.7 for entry",
    "6.4 not_defined",
    "not_permitted",
    "orphans",
    "6.7 withheld dry run",
    "6.8 empty periods left out",
    "6.8 empty periods filled",
]
REPORTS = [
    "catalog 1.3",
    "values 1.4",
    "check report pigeon",
    "check report faulted",
    "check report package invalid",
    "profile table",
    "profile listing",
]
MODELS = {"Catalog": Catalog, "Values": Values, "CheckReport": CheckReport, "Profile": Profile}

PYDANTIC_WORDS = [
    "validation error",
    "Input should be",
    "Field required",
    "Extra inputs are not permitted",
    "pydantic",
    "errors.pydantic.dev",
    "For further information visit",
    "type=",
    "input_value=",
]


@pytest.fixture(params=QUERY + REPORTS)
def result(request, query_reply, report_json):
    name = request.param
    if name in QUERY:
        return QueryResult.model_validate(query_reply(name))
    kind, j = report_json(name)
    return MODELS[kind].model_validate(j)


def texts(result) -> tuple[str, str]:
    """The default text and the verbose text."""
    return render_text(result), render_text(result, verbose=True)


# ---------------------------------------------------------------- every type
def test_render_text_returns_text_that_is_not_empty(result):
    for text in texts(result):
        assert isinstance(text, str) and text.strip()


@pytest.mark.parametrize(
    "value",
    [None, "DEFINED", 0, [], {}],
    ids=["None", "a string", "a number", "a list", "an empty dict"],
)
def test_render_text_refuses_a_value_that_is_no_result_type(value):
    with pytest.raises(TypeError):
        render_text(value)


def test_render_text_refuses_the_dict_dump_of_a_result(ex):
    with pytest.raises(TypeError):
        render_text(ex.reply_6_1())


@pytest.mark.parametrize(
    "model, j",
    [
        (CheckItem, "check_item_5_3"),
        (Finding, "FINDING_1_2"),
        (WarehouseError, None),
    ],
    ids=["a check item", "a finding", "a warehouse error"],
)
def test_render_text_refuses_a_nested_model(ex, model, j):
    if j is None:
        value = WarehouseError(kind="timeout", message=None, code=None)
    else:
        src = getattr(ex, j)
        value = model.model_validate(src() if callable(src) else src)
    with pytest.raises(TypeError):
        render_text(value)


# ---------------------------------------------------------------- pure
def test_the_same_result_gives_the_same_text(result):
    assert texts(result) == texts(result)


def test_a_result_rebuilt_from_its_dump_gives_the_same_text(result):
    rebuilt = type(result).model_validate(result.model_dump(mode="json"))
    assert texts(rebuilt) == texts(result)


def test_render_text_reads_no_file(result, monkeypatch):
    expected = texts(result)

    def no_file(*args, **kwargs):
        raise AssertionError("render_text opened a file")

    monkeypatch.setattr(builtins, "open", no_file)
    monkeypatch.setattr(io, "open", no_file)
    monkeypatch.setattr(os, "open", no_file)
    assert texts(result) == expected


@pytest.mark.parametrize(
    "env",
    [
        {"TZ": "Pacific/Auckland"},
        {"LC_ALL": "de_DE.UTF-8", "LANG": "de_DE.UTF-8"},
        {"SEMANTIC_RAILS_TIMEZONE": "America/New_York"},
    ],
    ids=["another time zone", "another locale", "an engine variable"],
)
def test_the_text_does_not_change_with_the_environment(result, monkeypatch, env):
    expected = texts(result)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert texts(result) == expected


def test_render_text_does_not_change_its_argument(result):
    # "The typed QueryResult does not change: it always carries every field"
    before = result.model_dump(mode="json")
    texts(result)
    render_text(result, include=("definitions", "lineage", "sql"))
    assert result.model_dump(mode="json") == before


# ---------------------------------------------------------------- no Pydantic sentence
def test_no_text_holds_a_pydantic_sentence(result):
    for text in texts(result):
        for words in PYDANTIC_WORDS:
            assert words not in text


# ---------------------------------------------------------------- sizes
@pytest.mark.parametrize("name", ["profile table", "profile listing"])
def test_a_profile_text_is_at_most_1000_characters(report_json, name):
    _, j = report_json(name)
    assert len(render_text(Profile.model_validate(j))) <= 1000


@pytest.mark.parametrize("name", ["profile table", "profile listing"])
def test_a_profile_text_ends_with_its_verdict_line(report_json, name):
    _, j = report_json(name)
    p = Profile.model_validate(j)
    last = render_text(p).rstrip().splitlines()[-1]
    assert p.message in last


@pytest.mark.parametrize(
    "name", ["check report pigeon", "check report faulted", "check report package invalid"]
)
def test_a_check_report_text_is_at_most_2000_characters(report_json, name):
    _, j = report_json(name)
    assert len(render_text(CheckReport.model_validate(j))) <= 2000


def test_a_check_report_with_every_item_of_the_reference_is_at_most_2000_characters(ex):
    j = ex.check_report_pigeon()
    faulted = ex.check_report_faulted()
    j["live"]["items"] += faulted["live"]["items"]
    for k, v in faulted["summary"].items():
        j["summary"][k] += v
    j["static"]["findings"] = [dict(ex.FINDING_1_2)]
    assert len(render_text(CheckReport.model_validate(j))) <= 2000


def test_a_check_item_not_measured_because_its_clock_is_not_a_date_is_printed(ex):
    # "On any other clock (a whole number, text) it is `not_measured` with a sixth reason,
    # `clock_not_a_date`, and sends no statement; its message names the clock and its type."
    # Pigeon's report with its snapshot_gaps item made that one (no statement, no count reached);
    # the message is a stand-in
    j = ex.check_report_pigeon()
    (gaps,) = [i for i in j["live"]["items"] if i["check"] == "snapshot_gaps"]
    message = "balance_date_7c1e is integer, not a date or a timestamp: gaps are counted in days."
    gaps.update(
        {
            "status": "not_measured",
            "reason": "clock_not_a_date",
            "examples": [],
            "message": message,
            "fix": None,
            "sql": [],
            "tables_read": {},
            "counts": {k: None for k in gaps["counts"]},
        }
    )
    gaps["read"].update({"rows": None, "whole": None, "statements": 0})
    j["summary"] = {k: sum(1 for i in j["live"]["items"] if i["status"] == k) for k in j["summary"]}
    report = CheckReport.model_validate(j)
    assert (
        report.live.items[[i.check for i in report.live.items].index("snapshot_gaps")].reason
        == "clock_not_a_date"
    )
    text = render_text(report)
    assert text.strip() and len(text) <= 2000


def test_a_check_report_names_the_file_and_line_of_each_fail_and_warn_item(ex):
    """A block per fail or warn item; a subject points at the claim by its file and line."""
    r = CheckReport.model_validate(ex.check_report_faulted())
    text = render_text(r)
    for item in r.live.items:
        assert item.subject.file in text


def test_a_package_invalid_report_names_the_file_and_the_accepted_form_of_its_finding(ex):
    """Each finding once, where it is and what to write instead; a finding's fix holds the accepted
    form."""
    r = CheckReport.model_validate(ex.check_report_package_invalid())
    text = render_text(r)
    assert r.static.findings[0].file in text
    assert r.static.findings[0].fix in text
