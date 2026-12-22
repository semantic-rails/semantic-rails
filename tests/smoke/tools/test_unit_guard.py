"""The test tools' own test: what the unit guard and the unit budget of tests/conftest.py cover.

Each test runs pytest in a process of its own on a small tree written for it: this folder's
`tests/conftest.py` and `pytest.ini`, copied as they are, one smoke test and a few unit tests. So what is
held is the conftest every test of this suite runs under, and nothing here depends on the order this
session runs in.

Rules held:
- A session fixture that a smoke test set up, and whose teardown waits (as stopping a server does), is
  finished outside the guard: the unit test that ran last passes, with no error at its teardown.
- The time that fixture takes to stop is no unit test's: it is not in the unit budget.
- Unit tests that together go over the budget get a warning, shown on GitHub too, and still pass.
- The guard still covers a unit test's own work: a unit test that sleeps in its own call fails, even when
  it catches the guard's exception; so does one whose own fixture opens a file for writing; and a unit test
  that does neither, in the same run, passes.
- A unit test that imports duckdb, or a part of it, fails also when a test before it has loaded duckdb. The
  tests after it have the duckdb that was loaded."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
import types
import xml.etree.ElementTree as ET

import pytest

pytestmark = pytest.mark.smoke

ROOT = pathlib.Path(__file__).resolve().parents[3]
STOPPING_TAKES = 0.6  # seconds the stand-in server takes to stop
BUDGET = 0.3  # The unit budget of the small tree: under what stopping takes

# what tests/smoke/surfaces/conftest.py does with its MCP servers: a session fixture starts them, and at the
# end of the session it waits for each to exit
SMOKE_TEST = f"""
import time

import pytest


@pytest.fixture(scope="session")
def server():
    yield "started"
    time.sleep({STOPPING_TAKES})      # stopping a server waits for it to exit


def test_a_smoke_test_starts_a_server(server):
    assert server == "started"
"""

PURE_UNIT_TEST = """
def test_a_pure_unit_test_runs_last():
    assert 1 + 1 == 2
"""

IMPURE_UNIT_TESTS = """
import time

import pytest


def test_it_sleeps_in_its_own_call_and_catches_what_the_guard_raises():
    try:
        time.sleep(0)
    except AssertionError:
        pass


@pytest.fixture
def scratch_file(request):
    path = request.config.rootpath / "written_by_a_unit_fixture.txt"
    with open(path, "w") as handle:
        handle.write("x")
    return path


def test_its_own_fixture_writes_a_file(scratch_file):
    assert True


def test_a_pure_unit_test_in_the_same_run():
    assert 1 + 1 == 2
"""


LOADS_DUCKDB = """
import sys

import duckdb.sqltypes


def _loaded():
    return {name: module for name, module in sys.modules.items() if name.split(".")[0] == "duckdb"}


LOADED = _loaded()
"""

IMPORTS_DUCKDB = """
def test_it_imports_duckdb():
    import duckdb


def test_it_imports_a_part_of_duckdb():
    try:
        from duckdb.sqltypes import BIGINT
    except AssertionError:
        pass


def test_it_imports_nothing():
    pass
"""


PYTEST_INI = """[pytest]
testpaths = tests
markers =
    unit: a unit test
    smoke: a smoke test
addopts = --strict-markers -p no:cacheprovider --import-mode=importlib
unit_budget_seconds = 5.0
"""


def _run(root: pathlib.Path, files: dict[str, str], *options: str) -> types.SimpleNamespace:
    """Write `files` under `root` beside copies of this suite's conftest.py and pytest.ini, run pytest there
    in a process of its own, and return its exit code, its output and each test's outcome by name."""
    (root / "tests").mkdir(parents=True)
    (root / "pytest.ini").write_text(PYTEST_INI, encoding="utf-8")
    shutil.copy(ROOT / "tests" / "conftest.py", root / "tests" / "conftest.py")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    report = root / "report.xml"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--tb=short", f"--junitxml={report}", *options],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    outcomes: dict[str, list[tuple[str, str]]] = {}
    if report.exists():
        for case in ET.parse(report).getroot().iter("testcase"):
            found = outcomes.setdefault(case.get("name"), [])
            for child in case:
                if child.tag in ("failure", "error"):
                    found.append(
                        (child.tag, (child.get("message") or "") + "\n" + (child.text or ""))
                    )
    return types.SimpleNamespace(
        code=done.returncode, out=done.stdout + done.stderr, outcomes=outcomes
    )


@pytest.fixture(scope="module")
def smoke_then_unit(tmp_path_factory):
    """The order of the fault: a smoke test starts a server, and a unit test is the last test of the run."""
    return _run(
        tmp_path_factory.mktemp("smoke_then_unit"),
        {"tests/smoke/test_server.py": SMOKE_TEST, "tests/unit/pure/test_pure.py": PURE_UNIT_TEST},
        "-o",
        f"unit_budget_seconds={BUDGET}",
    )


@pytest.fixture(scope="module")
def impure_unit_tests(tmp_path_factory):
    return _run(
        tmp_path_factory.mktemp("impure_unit_tests"),
        {"tests/unit/impure/test_impure.py": IMPURE_UNIT_TESTS},
    )


def test_a_server_a_smoke_test_started_is_stopped_outside_the_guard_of_the_unit_test_that_ran_last(
    smoke_then_unit,
):
    # "Its wait reads as that test sleeping". Both tests ran, and neither failed or erred
    assert set(smoke_then_unit.outcomes) == {
        "test_a_smoke_test_starts_a_server",
        "test_a_pure_unit_test_runs_last",
    }, smoke_then_unit.out
    assert smoke_then_unit.outcomes["test_a_pure_unit_test_runs_last"] == [], smoke_then_unit.out
    assert "slept" not in smoke_then_unit.out
    assert smoke_then_unit.code == 0, smoke_then_unit.out


def test_the_time_a_smoke_tests_server_takes_to_stop_is_not_in_the_unit_budget(smoke_then_unit):
    # The budget is the unit tests' own setup, call and teardown: stopping the server took longer
    # than the whole budget of this run, and the run is inside it
    found = re.search(r"unit tests: (\d+), ([\d.]+) s of ([\d.]+) s", smoke_then_unit.out)
    assert found, smoke_then_unit.out
    assert (int(found[1]), float(found[3])) == (1, BUDGET)
    assert float(found[2]) < BUDGET < STOPPING_TAKES
    assert "OVER BUDGET" not in smoke_then_unit.out


def test_unit_tests_over_the_budget_pass_with_a_warning(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    files = {"tests/unit/pure/test_pure.py": PURE_UNIT_TEST}
    run = _run(tmp_path / "over", files, "-o", "unit_budget_seconds=0")
    assert run.code == 0, run.out
    assert "s of 0.00 s  -- OVER BUDGET" in run.out
    assert "\n::warning title=The unit tests are over their budget::unit tests: 1, " in run.out


def test_a_unit_test_that_sleeps_in_its_own_call_still_fails_though_it_catches_the_guards_exception(
    impure_unit_tests,
):
    outcome = impure_unit_tests.outcomes[
        "test_it_sleeps_in_its_own_call_and_catches_what_the_guard_raises"
    ]
    assert [kind for kind, _ in outcome] == ["failure"], impure_unit_tests.out
    assert "slept" in outcome[0][1]


def test_a_unit_test_whose_own_fixture_opens_a_file_for_writing_still_fails(impure_unit_tests):
    outcome = impure_unit_tests.outcomes["test_its_own_fixture_writes_a_file"]
    assert outcome, impure_unit_tests.out
    assert any("opened a file for writing" in text for _, text in outcome)


def test_a_pure_unit_test_beside_them_passes(impure_unit_tests):
    assert impure_unit_tests.outcomes["test_a_pure_unit_test_in_the_same_run"] == [], (
        impure_unit_tests.out
    )
    assert impure_unit_tests.code == 1  # tests failed; nothing else went wrong with the run


@pytest.mark.parametrize("taken_out", [[], ["duckdb"]], ids=["whole", "its parts alone"])
def test_a_unit_test_may_not_import_duckdb_that_another_test_has_loaded(tmp_path, taken_out):
    before = f"def test_before():\n    for name in {taken_out}:\n        del sys.modules[name]\n"
    after = (
        "def test_after():\n"
        f"    left = {{k: v for k, v in LOADED.items() if k not in {taken_out}}}\n"
        '    assert "duckdb.sqltypes" in left and _loaded() == left\n'
    )
    ran = _run(
        tmp_path / "loaded",
        {
            "tests/smoke/test_a.py": LOADS_DUCKDB + before,
            "tests/unit/test_b.py": IMPORTS_DUCKDB,
            "tests/zone/test_c.py": LOADS_DUCKDB + after,
        },
    )
    assert list(ran.outcomes) == [
        "test_before",
        "test_it_imports_duckdb",
        "test_it_imports_a_part_of_duckdb",
        "test_it_imports_nothing",
        "test_after",
    ], ran.out
    for name, outcome in ran.outcomes.items():
        fails = name in ("test_it_imports_duckdb", "test_it_imports_a_part_of_duckdb")
        assert [kind for kind, _ in outcome] == ["failure"] * fails, (name, ran.out)
        assert all("unit guard: imported duckdb" in text for _, text in outcome), outcome
