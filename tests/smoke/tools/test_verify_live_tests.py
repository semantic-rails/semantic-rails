"""The check after a live run, on result files as pytest writes them."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "verify_live_tests.py"
WAREHOUSES = ["snowflake", "databricks", "motherduck", "bigquery", "athena"]
WHOLE = [f"test_{n}" for n in range(12)]


@pytest.fixture
def verify(tmp_path):
    """The script's exit code and words for a run of `tests` on DuckDB and of `hosted`, a
    {test: outcome}, on a warehouse."""

    def run(warehouse, tests, hosted, select=""):
        cases = [f'<testcase name="{name}[duckdb]"/>' for name in tests]
        cases.append('<testcase name="test_with_nothing_run"/>' if tests else "")
        for name, outcome in hosted.items():
            told = f"<{outcome}/>" if outcome else ""
            cases.append(f'<testcase name="{name}[{warehouse}]">{told}</testcase>')
        results = tmp_path / "results.xml"
        results.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")
        command = [sys.executable, str(SCRIPT), str(results), warehouse, "--select", select]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        return done.returncode, done.stdout + done.stderr

    return run


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_a_whole_run_and_a_targeted_one_pass(verify, warehouse):
    assert verify(warehouse, WHOLE, dict.fromkeys(WHOLE)) == (
        0,
        f"every {warehouse} test ran; 0 skipped\n",
    )
    assert verify(warehouse, WHOLE[:1], {"test_0": None}, "test_0")[0] == 0


@pytest.mark.parametrize("warehouse", WAREHOUSES)
@pytest.mark.parametrize("select", ["", "test_0"])
def test_a_run_with_nothing_on_the_warehouse_fails(verify, warehouse, select):
    code, said = verify(warehouse, WHOLE, {}, select)  # its tests were not collected
    assert code == 1 and f"0 {warehouse} tests ran, of 12 expected" in said
    code, said = verify(warehouse, [], {}, select)  # nothing was collected at all
    assert code == 1 and f"0 {warehouse} tests ran, of 0 expected" in said


@pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
def test_one_test_that_did_not_pass_fails_the_run(verify, outcome):
    code, said = verify("bigquery", WHOLE, {**dict.fromkeys(WHOLE), "test_3": outcome})
    assert code == 1 and "11 bigquery tests ran, of 12 expected" in said
    assert "not run: ['test_3[bigquery]']" in said


def test_a_whole_run_with_a_test_too_few_fails(verify):
    code, said = verify("databricks", WHOLE[1:], dict.fromkeys(WHOLE[1:]))
    assert code == 1 and "11 databricks tests ran, of 11 expected and at least 12" in said
