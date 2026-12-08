"""A case that fails says so in a report a reader can use: the runner's own test.

Each test takes a case of the bank, changes what it expects so that the engine's reply no longer
meets it, and reads the report the runner makes of the failure.
"""

from __future__ import annotations

import copy

import pytest
from caselib import report
from caselib.session import Failed, Suite


def _a_query_case(suite: Suite) -> str:
    return next(
        case_id
        for case_id, case in suite.cases.items()
        if case["kind"] == "query"
        and (case.get("expect") or {}).get("rows")
        and not case.get("setup")
        and not case.get("caller_view")
        and suite.runs_here(case_id)[0]
    )


def test_a_failing_case_is_reported_with_its_question_what_was_expected_and_what_came(suite):
    case_id = _a_query_case(suite)
    kept = suite.cases[case_id]
    wrong = copy.deepcopy(kept)
    wrong["expect"]["rows"] = [*wrong["expect"]["rows"], wrong["expect"]["rows"][0]]
    suite.cases[case_id] = wrong
    try:
        with pytest.raises(Failed) as failed:
            suite.check_case(case_id)
    finally:
        suite.cases[case_id] = kept
    text = str(failed.value)
    assert text.startswith(f"FAIL  {case_id}   group {kept['group']}   warehouse ")
    assert "question" in text and "expected" in text and "got" in text
    suite.check_case(case_id)  # the case as written still passes


def test_the_header_of_a_report_needs_only_the_keys_every_case_has(suite):
    for case in suite.cases.values():
        lines = report.header("FAIL", case, "duckdb", suffix="::totals")
        assert lines[0] == f"FAIL  {case['id']}::totals   group {case['group']}   warehouse duckdb"


def test_a_failing_fact_is_reported_too(suite):
    case_id = _a_query_case(suite)
    text = report.fact_report(
        suite.cases[case_id], "totals", "a fact", ["a problem"], None, "duckdb"
    )
    assert text.startswith(f"FAIL  {case_id}::totals") and "a problem" in text
