"""pytest's side of the cases: one test per case, and one per fact and twin of it.

A case asks the engine a question through its public functions and holds the answer, worked out
from the data in plain SQL. `bank/` holds the cases, `packages/` the package folders they load, and
`datasets/` the data: each data set is a SQL seed (`datasets/<name>/seed.sql`) that is run into a
DuckDB file beside it before the first case, and whose tables are then checked, row for row,
against the digests its `dataset.yml` holds.

The cases are asked on DuckDB. `SR_CASES_WAREHOUSE=postgres` (or `clickhouse`) asks them there, with
`SR_CASES_WAREHOUSE_CONFIG` naming the file that says where each data set is loaded.
"""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import sys

import pytest

HOME = pathlib.Path(__file__).resolve().parent
if str(HOME) not in sys.path:
    sys.path.insert(0, str(HOME))

from caselib import bank, report  # noqa: E402
from caselib import datasets as dataset_tool  # noqa: E402
from caselib.session import Options, Suite  # noqa: E402

SUITE_KEY = pytest.StashKey[Suite]()


def _build_datasets() -> None:
    """Run each seed that has no DuckDB file yet, or one older than the seed."""
    for name, entry in bank.load_datasets().items():
        path = pathlib.Path(entry["path"])
        seed = pathlib.Path(entry["home"]).parent / entry["build"]
        if path.exists() and path.stat().st_mtime >= seed.stat().st_mtime:
            continue
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            failed = dataset_tool.build(name, entry)
        if failed:
            raise pytest.UsageError(f"the data set {name} was not built: {said.getvalue().strip()}")


def _suite(config: pytest.Config) -> Suite:
    suite = config.stash.get(SUITE_KEY, None)
    if suite is None:
        _build_datasets()
        suite = Suite(
            Options(
                warehouse=os.environ.get("SR_CASES_WAREHOUSE", "duckdb"),
                warehouse_config=os.environ.get("SR_CASES_WAREHOUSE_CONFIG"),
            )
        )
        if suite.problem:
            raise pytest.UsageError(suite.problem)
        config.stash[SUITE_KEY] = suite
    return suite


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    suite = _suite(metafunc.config)
    for name, ids in (
        ("case_id", suite.selected),
        ("fact_id", suite.fact_ids),
        ("twin_id", suite.twin_ids),
    ):
        if name in metafunc.fixturenames:
            metafunc.parametrize(name, ids())


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # With nothing to ask (no twin among the cases, say) pytest leaves a stand-in test. Drop it.
    items[:] = [item for item in items if not (HOME in item.path.parents and "NOTSET" in item.name)]


@pytest.fixture(scope="session")
def suite(request: pytest.FixtureRequest):
    """The cases, the warehouse and the engine's caller, once the data is known to be the data the
    answers were worked out on."""
    found = _suite(request.config)
    problems: list[str] = []
    for name in found.datasets_used():
        entry = found.datasets.get(name)
        if entry is not None:
            problems += bank.fingerprint_problems(name, entry)[0]
    if found.warehouse.name != "duckdb":
        fault = found.warehouse.check_command()
        if fault:
            problems.append(fault)
    if problems:
        pytest.fail(
            "a data set is not the one the answers were worked out on; no case was run.\n  "
            + "\n  ".join(problems),
            pytrace=False,
        )
    yield found
    found.close()


def _case_of(item: pytest.Item) -> tuple[str, str] | None:
    params = getattr(getattr(item, "callspec", None), "params", {})
    if "case_id" in params:
        return params["case_id"], "case"
    for name in ("fact_id", "twin_id"):
        if name in params and "::" in str(params[name]):
            case_id, test = str(params[name]).rsplit("::", 1)
            return case_id, test
    return None


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    outcome = yield
    rep = outcome.get_result()
    named = _case_of(item)
    if named is not None and (
        rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed")
    ):
        _suite(item.config).record(named[0], named[1], rep.outcome)


def pytest_terminal_summary(terminalreporter, exitstatus: int, config: pytest.Config) -> None:
    found = config.stash.get(SUITE_KEY, None)
    if found is None or (not found.results and not found.skips):
        return
    counts: dict[str, int] = {}
    lines = []
    for case_id in found.cases:
        if case_id not in found.results and case_id not in found.skips:
            continue
        status, note = found.status(case_id)
        counts[status] = counts.get(status, 0) + 1
        if status != "ok":
            lines.append(
                report.one_line(status, found.cases[case_id], found.warehouse.name, note[:150])
            )
    terminalreporter.section("the cases")
    for line in lines + report.tally_lines(counts):
        terminalreporter.write_line(line)
