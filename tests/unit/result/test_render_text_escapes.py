"""render_text: a control character in a value or a name is printed as a visible escape
(render_text.py).

Rules held, for the default text and, of a query result, the verbose text too:
- The text holds no C0 character but the line breaks render_text itself writes, and no C1 character: it has
  exactly as many line breaks as the text of the same result whose value has no control character in it.
- The typed result is unchanged by being rendered and holds the value itself."""

from __future__ import annotations

import json

import pytest

from semantic_rails.render_text import render_text
from semantic_rails.reports import CheckReport, Profile, Values
from semantic_rails.result import QueryResult

MARK = "INJECTED"
CONTROLS = {
    "line break": "\n",
    "tab": "\t",
    "escape code": "\x1b[31m",
    "bell": "\x07",
    "carriage return": "\r",
    "C1 next line": "\x85",
    "C1 CSI": "\x9b",
}
VISIBLE = {"\n": "\\n", "\t": "\\t", "\x1b": "\\x1b"}


def _query(ex, text):
    j = ex.reply_6_1()
    j["rows"][2][0] = f"pro{text}"
    return QueryResult.model_validate(j)


def _values(ex, text):
    j = ex.values_1_4()
    j["values"][2]["value"] = f"pro{text}"
    return Values.model_validate(j)


def _profile_name(ex, text):
    j = ex.profile_table()
    j["columns"][0]["name"] = f"account{text}"
    return Profile.model_validate(j)


def _profile_value(ex, text):
    j = ex.profile_table()
    j["columns"][1]["values"] = [{"value": f"day{text}", "count": 1}]
    return Profile.model_validate(j)


def _check_value(ex, text):
    j = ex.check_report_faulted()
    j["live"]["items"][1]["examples"][0]["key"] = f"9001{text}"
    return CheckReport.model_validate(j)


def _check_name(ex, text):
    j = ex.check_report_pigeon()
    j["live"]["items"][0]["subject"]["text"] = f"account_id: primary account{text}"
    return CheckReport.model_validate(j)


PLACES = {
    "a row of a query result": _query,
    "a value of a values page": _values,
    "a column name of a profile": _profile_name,
    "a value of a profile": _profile_value,
    "an example key of a check item": _check_value,
    "the subject line of a check item": _check_name,
}


DRAWN = ["a row of a query result", "a value of a values page", "a column name of a profile"]


def _printed(place: str) -> bool:
    return place in DRAWN


def _texts(result) -> list[str]:
    texts = [render_text(result)]
    if isinstance(result, QueryResult):
        texts.append(render_text(result, verbose=True))
    return texts


def _raw_controls(text: str) -> list[str]:
    return [repr(c) for c in text if (ord(c) < 0x20 and c != "\n") or 0x7F < ord(c) < 0xA0]


@pytest.mark.parametrize("control", list(CONTROLS.values()), ids=list(CONTROLS))
@pytest.mark.parametrize("place", list(PLACES))
def test_the_text_holds_no_control_character_but_the_line_breaks_render_text_writes(
    ex, place, control
):
    shaped = _texts(PLACES[place](ex, control + MARK))
    plain = _texts(PLACES[place](ex, MARK))
    for text, reference in zip(shaped, plain, strict=False):
        assert _raw_controls(text) == []
        assert text.count("\n") == reference.count("\n")


@pytest.mark.parametrize("control", list(CONTROLS.values()), ids=list(CONTROLS))
@pytest.mark.parametrize("place", list(PLACES))
def test_what_follows_a_control_character_never_starts_a_line_and_is_still_printed(
    ex, place, control
):
    plain = _texts(PLACES[place](ex, MARK))
    for text, reference in zip(_texts(PLACES[place](ex, control + MARK)), plain, strict=False):
        assert (MARK in text) == (MARK in reference)
        assert [line for line in text.split("\n") if line.lstrip().startswith(MARK)] == []


@pytest.mark.parametrize("place", DRAWN)
def test_a_value_or_a_name_the_spec_draws_as_printed_is_printed(ex, place):
    # what the three tests around this one read is there to read (added by the audit)
    for text in _texts(PLACES[place](ex, MARK)):
        assert MARK in text


@pytest.mark.parametrize(
    "control", ["\n", "\t", "\x1b[31m"], ids=["line break", "tab", "escape code"]
)
@pytest.mark.parametrize("place", list(PLACES))
def test_a_line_break_a_tab_and_an_escape_code_print_as_escapes(ex, place, control):
    plain = _texts(PLACES[place](ex, MARK))
    for text, reference in zip(_texts(PLACES[place](ex, control + MARK)), plain, strict=False):
        if _printed(place) or MARK in reference:
            assert VISIBLE[control[0]] + control[1:] + MARK in text


@pytest.mark.parametrize("control", list(CONTROLS.values()), ids=list(CONTROLS))
@pytest.mark.parametrize("place", list(PLACES))
def test_the_typed_result_holds_the_value_itself_before_and_after_it_is_rendered(
    ex, place, control
):
    result = PLACES[place](ex, control + MARK)
    before = result.model_dump(mode="json")
    _texts(result)
    assert result.model_dump(mode="json") == before
    assert json.dumps(control + MARK)[1:-1] in json.dumps(before)
