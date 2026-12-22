"""CI's second tier runs as parts at once (scripts/test_tiers.py), and no test is lost by it.

Rules held:
- Every part runs to its end though another fails. A failed part's log is printed after the others',
  and ends as pytest ends it, with the names of the tests that failed.
- `verify` passes only when every part left its results, each folder ran as many tests as CI expects,
  every test file is in the results, and no test was skipped but those of a warehouse's server. A
  skip for want of a driver passes only where CI does not install every driver.
- A test that is expected to fail counts when it ran and raised the error that its mark names, and
  not when it was never run or a fixture stopped it.
- `verify-servers` passes only when the tests of PostgreSQL and ClickHouse left their results, as many
  ran in all and on each server as CI expects, and none was skipped.
"""

from __future__ import annotations

import importlib.util
import pathlib
import shutil

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
SERVER = '<properties><property name="needs" value="server" /></properties>'
NO_HOST = f'{SERVER}<skipped message="SR_POSTGRES_HOST is not set" />'
NO_DRIVER = """<skipped message="could not import 'pyarrow': No module named 'pyarrow'" />"""


@pytest.fixture
def tiers(monkeypatch, tmp_path):
    """The script in an empty folder, with two parts of its own."""
    found = importlib.util.spec_from_file_location("test_tiers", ROOT / "scripts" / "test_tiers.py")
    script = importlib.util.module_from_spec(found)
    found.loader.exec_module(script)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(script, "PARTS", ("one", "two"))
    monkeypatch.setattr(script, "LEAST", {"smoke": 2, "query": 1})
    monkeypatch.setattr(script, "WITH_DRIVERS", {"query": 1})
    return script


# ---------------------------------------------------------------- run
def test_every_part_ends_and_a_failed_one_is_printed_last(tiers, tmp_path, monkeypatch, capfd):
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    tests = {
        "one": "def test_breaks():\n    assert 1 == 2\n",
        "two": "def test_holds():\n    pass\n",
        "three": "import os\ndef test_is_killed():\n    os.kill(os.getpid(), 9)\n",
        "four": "def test_comes_last():\n    pass\n",
    }
    for name, text in tests.items():
        (tmp_path / f"test_{name}.py").write_text(text)
    parts = {name: (f"test_{name}.py",) for name in tests}
    last = {"four": parts.pop("four")}
    assert tiers.run(parts, last) == 1
    said = capfd.readouterr().out
    order = ["::group::two: 1 passed", "::group::four: 1 passed", "==== one (exit 1)"]
    places = [said.index(text) for text in order]
    assert places == sorted(places)
    assert "FAILED test_one.py::test_breaks - assert 1 == 2" in said[places[-1] :]
    assert said.endswith("failed: one (exit 1), three (killed by signal 9)\n")
    assert [name for name in tests if not (tiers.RESULTS / f"{name}.xml").exists()] == ["three"]


# ---------------------------------------------------------------- verify
def _results(folder: pathlib.Path) -> dict[str, dict[str, str]]:
    """Results that pass: {part: {test: what its result holds}}, and the files of the tests."""
    parts = {
        "one": {"tests.smoke.api.test_a::test_1": "", "tests.smoke.api.test_a::test_2": ""},
        "two": {
            "tests.query.test_b::test_1": "",
            "tests.query.test_b::test_2": "",
            "tests.query.test_c::test_1": NO_HOST,
        },
    }
    for name in ("smoke/api/test_a", "query/test_b", "query/test_c"):
        file = folder / "tests" / f"{name}.py"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    return parts


def _write(script, parts: dict[str, dict[str, str]]) -> None:
    script.RESULTS.mkdir()
    for part, tests in parts.items():
        cases = "".join(
            '<testcase classname="{}" name="{}">{}</testcase>'.format(*test.split("::"), holds)
            for test, holds in tests.items()
        )
        text = f"<testsuites><testsuite>{cases}</testsuite></testsuites>"
        (script.RESULTS / f"{part}.xml").write_text(text)


def test_results_with_nothing_missing_pass(tiers, tmp_path):
    _write(tiers, _results(tmp_path))
    assert tiers.problems(every_driver=True) == []


EXPECTED_TO_FAIL = """
import pytest

named = pytest.mark.xfail(strict=True, raises=AssertionError, reason="a known gap")

@pytest.fixture
def asserts():
    assert False

@pytest.fixture
def gives_up():
    pytest.xfail("given up")

@named
def test_ran():
    assert False

@pytest.mark.xfail(strict=True, reason="a known gap")
def test_names_no_error():
    assert False

@pytest.mark.xfail(run=False, raises=AssertionError, reason="a known gap")
def test_is_not_run():
    assert False

@named
def test_its_fixture_asserts(asserts):
    assert False

@named
def test_its_fixture_gives_up(gives_up):
    assert False

@named
def test_gives_up():
    pytest.xfail("given up")

def test_unmarked(gives_up):
    assert False
"""


def test_an_expected_failure_counts_only_when_the_test_itself_failed(tiers, tmp_path, monkeypatch):
    """On what pytest writes under this suite's own conftest.py."""
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\naddopts = --import-mode=importlib\nmarkers =\n  smoke\n"
    )
    (tmp_path / "tests/smoke/api").mkdir(parents=True)
    shutil.copy(ROOT / "tests/conftest.py", tmp_path / "tests")
    (tmp_path / "tests/smoke/api/test_a.py").write_text(EXPECTED_TO_FAIL)
    assert tiers.run({"one": ("tests/smoke",)}) == 0  # for pytest, each failed as expected
    monkeypatch.setattr(tiers, "PARTS", ("one",))
    monkeypatch.setattr(tiers, "LEAST", {"smoke": 1})
    found = [problem.split(" is expected to fail")[0] for problem in tiers.problems(True)]
    never = ("names_no_error", "is_not_run", "its_fixture_asserts", "its_fixture_gives_up")
    assert found == [
        f"tests.smoke.api.test_a::test_{name}" for name in (*never, "gives_up", "unmarked")
    ]


LOST = {
    "a_part": (lambda parts: parts.pop("one"), "one left no results"),
    "a_test": (
        lambda parts: parts["one"].popitem(),
        "tests/smoke: 1 tests ran, and 2 are expected",
    ),
    "a_failed_test": (
        lambda parts: parts["one"].update({"tests.smoke.api.test_a::test_2": "<failure />"}),
        "tests/smoke: 1 tests ran, and 2 are expected",
    ),
    "a_file": (
        lambda parts: parts["two"].pop("tests.query.test_c::test_1"),
        "tests/query/test_c.py is in no part's results",
    ),
    "a_skipped_test_of_no_server": (
        lambda parts: parts["two"].update(
            {
                "tests.query.test_b::test_postgres": '<skipped message="SR_POSTGRES_HOST is not set" />'
            }
        ),
        "tests.query.test_b::test_postgres was skipped: SR_POSTGRES_HOST is not set",
    ),
    "a_missing_driver": (
        lambda parts: parts["two"].update({"tests.query.test_b::test_3": NO_DRIVER}),
        "tests.query.test_b::test_3 was skipped: could not import 'pyarrow'",
    ),
}


@pytest.mark.parametrize("lost", LOST)
def test_each_way_to_lose_a_test_is_an_error(tiers, tmp_path, lost):
    lose, said = LOST[lost]
    parts = _results(tmp_path)
    lose(parts)
    _write(tiers, parts)
    assert any(problem.startswith(said) for problem in tiers.problems(every_driver=True))


def test_results_cut_short_are_none(tiers, tmp_path):
    _write(tiers, _results(tmp_path))
    file = tiers.RESULTS / "one.xml"
    file.write_text(file.read_text()[:60])
    assert "one left no results" in tiers.problems(every_driver=False)[0]


def test_a_python_without_every_driver_may_miss_their_tests(tiers, tmp_path):
    parts = _results(tmp_path)
    parts["two"]["tests.query.test_b::test_2"] = NO_DRIVER
    _write(tiers, parts)
    assert tiers.problems(every_driver=False) == []


# ---------------------------------------------------------------- verify-servers
ON_SERVERS = {
    "tests.query.test_b::test_1[postgres]": "",
    "tests.query.test_b::test_1[clickhouse-nulls]": "",
    "tests.query.test_b::test_both": "",
}


@pytest.fixture
def servers(tiers, monkeypatch):
    monkeypatch.setattr(tiers, "LEAST_WITH_SERVERS", 3)
    monkeypatch.setattr(tiers, "LEAST_ON_SERVER", {"postgres": 1, "clickhouse": 1})
    return tiers


def test_the_tests_of_both_servers_pass(servers):
    _write(servers, {"servers": ON_SERVERS})
    assert servers.server_problems() == []


def test_the_tests_of_the_servers_that_never_ran_are_an_error(servers):
    assert servers.server_problems() == [
        "the tests of the servers left no results: they were stopped, or never ran"
    ]


LOST_ON_A_SERVER = {
    "skipped": (
        "<skipped message='no server' />",
        "tests.query.test_b::test_1[postgres] was skipped",
    ),
    "failed": ("<failure />", "0 tests ran on postgres, and 1 are expected"),
    "broken": ("<error />", "2 tests ran with the servers, and 3 are expected"),
}


@pytest.mark.parametrize("lost", LOST_ON_A_SERVER)
def test_each_way_to_lose_a_test_of_a_server_is_an_error(servers, lost):
    holds, said = LOST_ON_A_SERVER[lost]
    _write(servers, {"servers": ON_SERVERS | {"tests.query.test_b::test_1[postgres]": holds}})
    assert any(problem.startswith(said) for problem in servers.server_problems())


def test_a_server_none_of_whose_tests_is_left_is_an_error(servers):
    other = {name.replace("postgres", "clickhouse-2"): holds for name, holds in ON_SERVERS.items()}
    _write(servers, {"servers": other})
    assert servers.server_problems() == ["0 tests ran on postgres, and 1 are expected"]
