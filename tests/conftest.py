"""What every test folder shares: the markers, the unit tests' guard and time budget, and Pigeon.

- Markers. A test under `tests/unit/` is marked `unit`, one under `tests/smoke/` `smoke`, and one
  under `tests/cases/` `cases`, without writing the marker. A test that a fixture gives a warehouse
  that is a server (`SERVER_FIXTURES`) is marked `server`, also in its JUnit result. CI runs those
  in a job that has the servers.
- Expected failures. A test with an `xfail` mark is marked `failed_as_expected` in its JUnit result
  when it ran and itself raised what the mark names in `raises=`. pytest writes the same result for
  a test that never ran, or that a fixture stopped; `scripts/test_tiers.py` tells them apart by this.
- The guard. A `unit` test is pure: no warehouse, no DuckDB, no file written, no network, no
  sleeping. While a `unit` test's setup and call run, opening a file for writing, importing
  `duckdb`, opening a socket or calling `time.sleep` fails that test, even if the test catches the
  exception the guard raises. Reading a file is allowed. A test's teardown is not guarded: the
  last test of a session finishes every session fixture, the smoke tests' included.
- The budget. The setup, call and teardown times of every `unit` test are summed, and the session
  fails when the sum is over `unit_budget_seconds` (pyproject.toml). The summary names the tests
  that cost the most. The time a `unit` test's teardown spends finishing a fixture no `unit` test
  set up is left out.

`tests/smoke/tools/test_unit_guard.py` holds the guard and the budget on a small tree of its own.

Fixtures: `pigeon_dir` (the example package, `examples/pigeon`), `pigeon_texts` (its ten files as
texts, package.yml without its `connection:` line) and `pigeon_load` (`load_package_texts` on them).
"""

from __future__ import annotations

import ast
import builtins
import importlib.abc
import importlib.metadata
import io
import os
import pathlib
import socket
import sys
import time
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
PIGEON = ROOT / "examples" / "pigeon"
FOLDER_MARKERS = ("unit", "smoke", "cases")
# The fixtures whose parameter names the warehouse a test runs on; every one but DuckDB is a server.
SERVER_FIXTURES = ("live_warehouse", "verifier_warehouse")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini(
        "unit_budget_seconds", "the most the unit tests may take together", default="30.0"
    )


def pytest_report_header() -> str:
    return f"duckdb: {importlib.metadata.version('duckdb')}"


# ---------------------------------------------------------------- markers by folder and fixture
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        path = pathlib.Path(str(item.path)).resolve()
        for name in FOLDER_MARKERS:
            if TESTS / name in path.parents and item.get_closest_marker(name) is None:
                item.add_marker(getattr(pytest.mark, name))
        given = item.callspec.params if hasattr(item, "callspec") else {}
        if any(given.get(name, "duckdb") != "duckdb" for name in SERVER_FIXTURES):
            item.add_marker(pytest.mark.server)
            item.user_properties.append(("needs", "server"))


def _is_unit(item: pytest.Item) -> bool:
    return item.get_closest_marker("unit") is not None


# ---------------------------------------------------------------- the guard
class GuardViolation(AssertionError):
    """A unit test did what a unit test may not do."""


_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_guard: dict = {"active": False, "violations": None, "saved_duckdb": {}}
_originals: dict = {}


def _flag(kind: str, detail: str) -> None:
    text = f"{kind}: {detail}"
    if _guard["violations"] is not None:
        _guard["violations"].append(text)
    raise GuardViolation(f"unit guard: {text}")


def _write_mode(mode: str) -> bool:
    return any(c in mode for c in "wax+")


def _guarded_open(file, mode="r", *args, **kwargs):
    if _guard["active"] and _write_mode(str(kwargs.get("mode", mode))):
        _flag("opened a file for writing", repr(file))
    return _originals["open"](file, mode, *args, **kwargs)


def _guarded_os_open(path, flags, *args, **kwargs):
    if _guard["active"] and flags & _WRITE_FLAGS:
        _flag("opened a file for writing", repr(path))
    return _originals["os.open"](path, flags, *args, **kwargs)


def _guarded_socket_init(self, *args, **kwargs):
    if _guard["active"]:
        _flag("opened a socket", repr(args))
    return _originals["socket.__init__"](self, *args, **kwargs)


def _guarded_sleep(seconds):
    if _guard["active"]:
        _flag("slept", repr(seconds))
    return _originals["sleep"](seconds)


class _NoDuckDB(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if _guard["active"] and (name == "duckdb" or name.startswith("duckdb.")):
            _flag("imported duckdb", name)
        return None


def _install_guard() -> None:
    if _originals:
        return
    _originals["open"] = builtins.open
    _originals["os.open"] = os.open
    _originals["socket.__init__"] = socket.socket.__init__
    _originals["sleep"] = time.sleep
    builtins.open = _guarded_open
    io.open = _guarded_open
    os.open = _guarded_os_open
    socket.socket.__init__ = _guarded_socket_init
    time.sleep = _guarded_sleep
    sys.meta_path.insert(0, _NoDuckDB())


def _uninstall_guard() -> None:
    if not _originals:
        return
    builtins.open = _originals["open"]
    io.open = _originals["open"]
    os.open = _originals["os.open"]
    socket.socket.__init__ = _originals["socket.__init__"]
    time.sleep = _originals["sleep"]
    sys.meta_path[:] = [f for f in sys.meta_path if not isinstance(f, _NoDuckDB)]
    _originals.clear()


def _activate(violations: list[str]) -> None:
    saved = {k: v for k, v in sys.modules.items() if k == "duckdb" or k.startswith("duckdb.")}
    for k in saved:
        del sys.modules[k]
    _guard.update(active=True, violations=violations, saved_duckdb=saved)


def _deactivate() -> None:
    _guard["active"] = False
    _guard["violations"] = None
    sys.modules.update(_guard["saved_duckdb"])
    _guard["saved_duckdb"] = {}


_module_imports_duckdb: dict[str, bool] = {}


def _test_module_imports_duckdb(item: pytest.Item) -> bool:
    path = str(item.path)
    if path not in _module_imports_duckdb:
        found = False
        try:
            tree = ast.parse(pathlib.Path(path).read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            tree = None
        # the module's own top level (an import inside a test function is caught when it runs)
        top = []
        todo = list(tree.body) if tree is not None else []
        while todo:
            node = todo.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            top.append(node)
            todo.extend(n for n in ast.iter_child_nodes(node) if isinstance(n, ast.stmt))
        for node in top:
            if isinstance(node, ast.Import):
                found = found or any(a.name.split(".")[0] == "duckdb" for a in node.names)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "duckdb":
                found = True
        _module_imports_duckdb[path] = found
    return _module_imports_duckdb[path]


_VIOLATIONS = pytest.StashKey[dict]()


def _phase(item: pytest.Item, when: str):
    store = item.stash.setdefault(_VIOLATIONS, {})
    return store.setdefault(when, [])


def pytest_configure(config: pytest.Config) -> None:
    _install_guard()
    if not config.pluginmanager.has_plugin("unit-fixture-times"):
        config.pluginmanager.register(_FixtureTimes(), "unit-fixture-times")


def pytest_unconfigure(config: pytest.Config) -> None:
    _uninstall_guard()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item: pytest.Item):
    if not _is_unit(item):
        yield
        return
    violations = _phase(item, "setup")
    if _test_module_imports_duckdb(item):
        violations.append(f"imported duckdb: the test module {item.path.name} imports it")
    _activate(violations)
    try:
        yield
    finally:
        _deactivate()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item):
    if not _is_unit(item):
        yield
        return
    _activate(_phase(item, "call"))
    try:
        yield
    finally:
        _deactivate()


# The guard covers a unit test's own work and nothing after its call. When a unit test is the last
# test of a session, its teardown is where pytest finishes every fixture still set up, the session
# fixtures of the smoke tests among them (the one that stops the MCP servers waits for each to
# exit), and that would read as the unit test sleeping. For the same reason the time such a fixture
# takes to finish is not the unit test's: it is measured below and left out of the budget.
_current: dict = {"item": None}  # the test whose setup, call or teardown is running
_set_up_by_a_unit_test: dict = {}  # fixture definition -> whether a unit test set it up
_teardown: dict = {"mark": None, "not_its_own": 0.0}
_NOT_ITS_OWN = pytest.StashKey[float]()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem):
    _current["item"] = item
    try:
        yield
    finally:
        _current["item"] = None


class _FixtureTimes:
    """Whose fixture is being finished, and how long it takes. pytest calls a conftest's fixture
    hooks only for fixtures of nodes under that conftest's folder, and a session fixture belongs to
    the session, above this one; so these two hooks are a plugin of their own."""

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        yield
        item = _current["item"]
        _set_up_by_a_unit_test[fixturedef] = item is not None and _is_unit(item)

    def pytest_fixture_post_finalizer(self, fixturedef, request) -> None:
        """Inside a unit test's teardown, the time since the last fixture was finished is this
        fixture's; it is the unit test's own only if a unit test set the fixture up."""
        if _teardown["mark"] is None:
            return
        now = time.perf_counter()
        if not _set_up_by_a_unit_test.pop(fixturedef, False):
            _teardown["not_its_own"] += now - _teardown["mark"]
        _teardown["mark"] = now


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem):
    if not _is_unit(item):
        yield
        return
    _teardown.update(mark=time.perf_counter(), not_its_own=0.0)
    try:
        yield
    finally:
        item.stash[_NOT_ITS_OWN] = _teardown["not_its_own"]
        _teardown.update(mark=None, not_its_own=0.0)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    outcome = yield
    report = outcome.get_result()
    expected = item.get_closest_marker("xfail")
    raises = expected.kwargs.get("raises") if expected else None
    if raises and call.when == "call" and call.excinfo and isinstance(call.excinfo.value, raises):
        item.user_properties.append(("failed_as_expected", "yes"))
    if not _is_unit(item):
        return
    extra = [("tier", "unit")]  # a copy below: report.user_properties is the item's own list
    if call.when == "teardown":
        extra.append(("not_its_own_seconds", item.stash.get(_NOT_ITS_OWN, 0.0)))
    violations = item.stash.get(_VIOLATIONS, {}).get(call.when, [])
    if violations:
        seen = list(dict.fromkeys(violations))
        more = f"; and {len(seen) - 3} more" if len(seen) > 3 else ""
        text = "unit guard: " + "; ".join(seen[:3]) + more
        if report.passed or report.skipped:
            report.outcome = "failed"
            report.longrepr = text
        else:
            report.sections.append(("unit guard", text))
    report.user_properties = list(report.user_properties) + extra


# ---------------------------------------------------------------- the budget, and the summary
_unit_times: dict[str, float] = {}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if ("tier", "unit") in report.user_properties:
        not_its_own = sum(v for k, v in report.user_properties if k == "not_its_own_seconds")
        own = max(0.0, report.duration - not_its_own)
        _unit_times[report.nodeid] = _unit_times.get(report.nodeid, 0.0) + own


def _budget(config: pytest.Config) -> float:
    return float(config.getini("unit_budget_seconds"))


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if hasattr(session.config, "workerinput"):  # an xdist worker: the controller decides
        return
    over = sum(_unit_times.values()) > _budget(session.config)
    counted = (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED, pytest.ExitCode.NO_TESTS_COLLECTED)
    if over and session.exitstatus in counted:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, exitstatus: int, config: pytest.Config) -> None:
    if hasattr(config, "workerinput") or not _unit_times:
        return
    total = sum(_unit_times.values())
    budget = _budget(config)
    over = total > budget
    terminalreporter.section("unit budget", red=over, green=not over)
    terminalreporter.write_line(
        f"unit tests: {len(_unit_times)}, {total:.2f} s of {budget:.2f} s"
        + ("  -- OVER BUDGET: the session fails" if over else "")
    )
    slowest = sorted(_unit_times.items(), key=lambda kv: kv[1], reverse=True)[:5]
    for nodeid, seconds in slowest:
        terminalreporter.write_line(f"  {seconds:7.3f} s  {nodeid}")


# ---------------------------------------------------------------- shared fixtures
def without_connection(package_yml: str) -> str:
    """Pigeon's package.yml without its `connection:` line and the comment above it. The example
    names a DuckDB file beside it; a test that needs a warehouse passes its own connection."""
    lines = package_yml.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("connection:"))
    first = at - 1 if at and lines[at - 1].startswith("#") else at
    return "\n".join(lines[:first] + lines[at + 1 :])


@pytest.fixture(scope="session")
def pigeon_dir() -> pathlib.Path:
    """The example package, Pigeon (read only)."""
    return PIGEON


@pytest.fixture(scope="session")
def _pigeon_texts_once() -> types.MappingProxyType:
    texts = {
        p.relative_to(PIGEON).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(PIGEON.rglob("*.yml"))
    }
    texts["package.yml"] = without_connection(texts["package.yml"])
    return types.MappingProxyType(texts)


@pytest.fixture
def pigeon_texts(_pigeon_texts_once) -> dict[str, str]:
    """Pigeon's ten files as {path inside the package: text}, the input `load_package_texts` takes.
    A fresh dict each time, so a test may edit or drop a file."""
    return dict(_pigeon_texts_once)


@pytest.fixture(scope="session")
def pigeon_load(_pigeon_texts_once):
    """`load_package_texts` on Pigeon's texts, once per session. Its `.loaded` is the package the
    router, the SQL tree and the seam take; its `.package` the public `Package`."""
    from semantic_rails.loader import load_package_texts

    return load_package_texts(dict(_pigeon_texts_once), root="pigeon")


@pytest.fixture(scope="session")
def package_lineage():
    """A function that gives every column of each table that a package can read: the union of
    `physical_lineage` over the statements that the contract walks, with no warehouse."""
    from semantic_rails.contracts._walk import walk_package
    from semantic_rails.lineage import physical_lineage

    def lineage(package) -> dict[str, frozenset[str]]:
        reads: dict[str, set[str]] = {}
        for walked in walk_package(package):
            for table, columns in physical_lineage(walked.tree).items():
                reads.setdefault(table, set()).update(columns)
        return {table: frozenset(reads[table]) for table in sorted(reads)}

    return lineage


@pytest.fixture(scope="module")
def files_kept_open():
    """Each DuckDB file the module's calls read is opened once and stays open to the module's end,
    through what lets a server's overlapping calls share a file. A call opens its file for itself
    otherwise, which takes most of a small call's time. For a module of many calls that is about
    the replies, and writes to no file it reads."""
    from semantic_rails._connection_adapters import SharedFiles
    from semantic_rails._connection_deadline import Managed, managed_connections

    held: dict = {}

    class KeptOpen(SharedFiles):
        def join(self, *file):
            if file not in held:
                held[file] = super().join(*file)
            return super().join(*file)

    token = managed_connections.set(Managed(duckdb_limit=2 * 10**9, files=KeptOpen()))
    yield
    managed_connections.reset(token)
    for adapter in held.values():
        adapter.close()
