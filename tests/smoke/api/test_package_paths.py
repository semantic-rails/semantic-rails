"""The public API: a package path the operating system refuses or cannot read, and a package file of
nested YAML aliases (the smoke tests: it writes package folders, changes their modes and folder, and
starts an interpreter of its own).

Rules held:
- "No public function lets an operating-system error out for a package path. A file or folder the
  process may not read is `PackageInvalid` with the finding a missing or unreadable file already
  gives; an empty string is read as a path that does not exist, never as the working folder; a path
  the system refuses (too long, a null byte) is the same reply, and no text prints more than 200
  characters of a path." Held on every public function that takes a path (`load_package`,
  `check_package`, `export_contract`, `profile`), on the two exports of the contract door, which
  load a path as `load_package` does, and on `diff_semantic_contract`, which takes a package folder
  as they do: each raises `PackageInvalid`, never an `OSError` or a `ValueError` of its own, for a
  folder that does not exist, an empty string (with the working folder a package), a path of 5,000
  characters, a path holding a null byte, and a folder the process may not read; the text of the
  error and of every finding holds no 201 characters of the path in a row.
- A package file the process may not read is `PackageInvalid` from `load_package`, with an error
  finding on that file; `check_package` given the folder reports it ("`check_package` reports, it
  does not raise, whenever there is a folder to report on"). When the file is `package.yml`, the
  report has `live.ran` false and `live.reason` `"package_error"`, and `profile` raises
  `PackageInvalid` ("`profile` cannot know the connection without the file").
- A file of a few hundred bytes cannot make the loader build a large value: a 479-byte `graph.yml`
  with ten levels of aliases once gave no reply in 60 seconds. A `graph.yml` of ten nested aliases is `yaml_unreadable` at the first anchor's line,
  and `load_package` answers it within one second. The load is timed inside an interpreter of its
  own, which the test stops after 60 seconds, so an engine that expands the value fails the test
  rather than hanging the session.

Readings taken: the finding "a missing or unreadable file already gives" is not named for a folder or a path
the system refuses, so the report is held to have an error finding and no more. A file mode of 000 is "a file
the process may not read"; when the process can read it anyway (it runs as root), the test is skipped, since
nothing it holds can be seen."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest

import semantic_rails
from semantic_rails import (
    CheckReport,
    PackageInvalid,
    check_package,
    export_contract,
    load_package,
    profile,
    render_text,
)

pytestmark = pytest.mark.smoke


def _door(name: str):
    def call(path):
        import semantic_rails.contracts as contracts

        return getattr(contracts, name)(path)

    return call


PIGEON = pathlib.Path(__file__).resolve().parents[1] / "_data" / "pigeon"


FUNCTIONS = {
    "load_package": load_package,
    "check_package": lambda p: check_package(p, live=False),
    "export_contract": lambda p: export_contract(p, physical_types=False),
    "profile": lambda p: profile(p),
    "export_semantic_contract": _door("export_semantic_contract"),
    "export_metric_portability": _door("export_metric_portability"),
}


def _long_path(base: pathlib.Path, length: int = 5000) -> str:
    """A path of `length` characters under `base`, of parts that differ, so no part of it repeats another."""
    parts, text = [], str(base)
    i = 0
    while len(text) < length:
        part = f"p{i:04d}" + "q" * 95
        parts.append(part)
        text = text + os.sep + part
        i += 1
    return text[:length]


def _texts(error: PackageInvalid) -> list[str]:
    """The texts a caller reads: the error's message and every finding's problem and fix."""
    report = error.report.model_dump(mode="json")
    texts = [str(error)]
    for finding in report["static"]["findings"]:
        texts += [finding.get("problem") or "", finding.get("fix") or ""]
    return texts


def _prints_no_more_than_200_characters_of(path: str, texts: list[str]) -> bool:
    return not any(
        path[i : i + 201] in text for text in texts for i in range(0, max(len(path) - 200, 0))
    )


def _errors(error: PackageInvalid) -> list[dict]:
    return [
        f
        for f in error.report.model_dump(mode="json")["static"]["findings"]
        if f["severity"] == "error"
    ]


# ---------------------------------------------------------------- Paths with no package behind them
@pytest.mark.parametrize("function", list(FUNCTIONS))
def test_a_folder_that_does_not_exist_is_package_invalid(function, tmp_path):
    with pytest.raises(PackageInvalid) as caught:
        FUNCTIONS[function](tmp_path / "no_such_folder_9b3e")
    assert isinstance(caught.value.report, CheckReport) and _errors(caught.value)


@pytest.mark.parametrize("function", list(FUNCTIONS))
def test_an_empty_string_is_a_path_that_does_not_exist_never_the_working_folder(
    function, pigeon_dir, tmp_path, monkeypatch
):
    # "an empty string is read as a path that does not exist, never as the working folder": the working
    # folder here is a package that loads
    work = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, work)
    monkeypatch.chdir(work)
    with pytest.raises(PackageInvalid) as caught:
        FUNCTIONS[function]("")
    assert _errors(caught.value)


@pytest.mark.parametrize("function", list(FUNCTIONS))
def test_a_path_of_5000_characters_is_package_invalid_and_no_text_prints_more_than_200_of_them(
    function, tmp_path
):
    path = _long_path(tmp_path)
    assert len(path) == 5000
    with pytest.raises(PackageInvalid) as caught:
        FUNCTIONS[function](path)
    assert _errors(caught.value)
    assert _prints_no_more_than_200_characters_of(path, _texts(caught.value))


@pytest.mark.parametrize("function", list(FUNCTIONS))
def test_a_path_holding_a_null_byte_is_package_invalid(function, tmp_path):
    with pytest.raises(PackageInvalid) as caught:
        FUNCTIONS[function](str(tmp_path / "pig\x00eon"))
    assert _errors(caught.value)


# ---------------------------------------------------------------- What the process may not read
@pytest.fixture
def locked(pigeon_dir, tmp_path):
    """lock(relative path) sets the mode of that file or folder of a copy of Pigeon to 000, or to
    the mode given, and returns the package folder; every mode is put back after the test."""
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    done = []

    def lock(relative: str, mode: int = 0) -> pathlib.Path:
        target = root / relative if relative else root
        done.append((target, stat.S_IMODE(target.stat().st_mode)))
        target.chmod(mode)
        if os.access(target, os.X_OK if mode else os.R_OK):
            pytest.skip("the process reads what its mode forbids (it runs as root)")
        return root

    yield lock
    for target, mode in reversed(done):
        target.chmod(mode)


@pytest.mark.parametrize("function", list(FUNCTIONS))
def test_a_package_folder_the_process_may_not_read_is_package_invalid(function, locked):
    # `check_package` raises "only when the path names no folder it can read", as here
    root = locked("")
    with pytest.raises(PackageInvalid) as caught:
        FUNCTIONS[function](root)
    assert _errors(caught.value)


def test_a_model_file_the_process_may_not_read_is_package_invalid_with_an_error_on_that_file(
    locked,
):
    root = locked("models/users.yml")
    with pytest.raises(PackageInvalid) as caught:
        load_package(root)
    assert "models/users.yml" in [f["file"] for f in _errors(caught.value)]


def test_a_folder_that_may_be_listed_and_not_entered_has_an_error_on_each_of_its_files(locked):
    root = locked("models", 0o444)
    with pytest.raises(PackageInvalid) as caught:
        load_package(root)
    unread = [f["file"] for f in _errors(caught.value) if f["code"] == "yaml_unreadable"]
    assert unread == sorted(f"models/{name}" for name in os.listdir(root / "models"))


def test_a_model_file_linked_from_a_folder_the_process_may_not_enter_has_an_error(locked):
    root = locked("")  # a copy whose folder is closed: nothing in it can be read
    linked = root.parent / "linked"
    (linked / "models").mkdir(parents=True)
    (linked / "package.yml").write_text("warehouse: duckdb\nschema: main\n")
    (linked / "models" / "users.yml").symlink_to(root / "models" / "users.yml")
    with pytest.raises(PackageInvalid) as caught:
        load_package(linked)
    assert [(f["code"], f["file"]) for f in _errors(caught.value)] == [
        ("yaml_unreadable", "models/users.yml")
    ]


def test_a_link_that_leads_nowhere_is_no_file(pigeon_dir, tmp_path):
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    revision = load_package(root).revision
    (root / "models" / "gone.yml").symlink_to(tmp_path / "gone.yml")
    (root / "models" / "loop.yml").symlink_to(root / "models" / "loop.yml")
    assert load_package(root).revision == revision


def test_a_relative_path_is_package_invalid_when_the_working_folder_is_gone(tmp_path):
    code = (
        "import os, sys; from semantic_rails import PackageInvalid, load_package\n"
        "os.chdir(sys.argv[1]); os.rmdir(sys.argv[1])\n"
        "try: load_package('pigeon')\n"
        "except PackageInvalid as refused: print(refused.report.static.findings[0].code)\n"
    )
    gone = tmp_path / "gone"
    gone.mkdir()
    here = str(pathlib.Path(semantic_rails.__file__).parents[1])
    done = subprocess.run(
        [sys.executable, "-c", code, str(gone)],
        env={**os.environ, "PYTHONPATH": here},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.stdout == "missing_key\n", done.stderr


def test_check_package_reports_a_model_file_the_process_may_not_read(locked):
    # "reports, it does not raise, whenever there is a folder to report on"
    root = locked("models/users.yml")
    report = check_package(root, live=False)
    errors = [
        f for f in report.model_dump(mode="json")["static"]["findings"] if f["severity"] == "error"
    ]
    assert "models/users.yml" in [f["file"] for f in errors]


def test_check_package_reports_a_package_yml_the_process_may_not_read_with_no_live_check(locked):
    # "On a folder whose `package.yml` cannot be read it returns its report with that load error,
    # `live.ran` false and `live.reason` `"package_error"`"
    root = locked("package.yml")
    report = check_package(root)
    errors = [
        f for f in report.model_dump(mode="json")["static"]["findings"] if f["severity"] == "error"
    ]
    assert "package.yml" in [f["file"] for f in errors]
    assert (report.live.ran, report.live.reason) == (False, "package_error")
    assert report.live.items == []


def test_profile_of_a_folder_whose_package_yml_the_process_may_not_read_raises_package_invalid(
    locked,
):
    # "`profile` cannot know the connection without the file and raises `PackageInvalid`"
    root = locked("package.yml")
    with pytest.raises(PackageInvalid) as caught:
        profile(root)
    assert "package.yml" in [f["file"] for f in _errors(caught.value)]


def test_the_text_of_package_invalid_is_render_text_of_its_report(locked):
    # Held here on a file the process may not read
    root = locked("models/users.yml")
    with pytest.raises(PackageInvalid) as caught:
        load_package(root)
    assert str(caught.value) == render_text(caught.value.report)


# ---------------------------------------------------------------- Ten nested aliases
NESTED = "".join(
    [f"a0: &a0 [{', '.join(['x'] * 10)}]\n"]
    + [f"a{i}: &a{i} [{', '.join([f'*a{i - 1}'] * 10)}]\n" for i in range(1, 10)]
)

PROGRAM = r"""
import json, sys, time
from semantic_rails import PackageInvalid, load_package

start = time.perf_counter()
try:
    load_package(sys.argv[1])
    out = {"loaded": True}
except PackageInvalid as error:
    out = {"findings": [[f.code, f.file, f.line] for f in error.report.static.findings]}
except BaseException as error:
    out = {"raised": type(error).__name__}
out["seconds"] = time.perf_counter() - start
print(json.dumps(out))
"""


@pytest.mark.alone
def test_a_graph_of_ten_nested_aliases_is_yaml_unreadable_at_its_first_anchor_within_one_second(
    pigeon_dir, tmp_path
):
    root = tmp_path / "pigeon"
    shutil.copytree(pigeon_dir, root)
    (root / "graph.yml").write_text(NESTED, encoding="utf-8")
    assert len(NESTED.encode("utf-8")) < 1000  # "a file of a few hundred bytes"
    program = tmp_path / "nested_aliases.py"
    program.write_text(PROGRAM, encoding="utf-8")
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
        PYTHONDONTWRITEBYTECODE="1",
    )
    try:
        done = subprocess.run(
            [sys.executable, str(program), str(root)],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=tmp_path,
            env=env,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("load_package gave no reply in 60 seconds on ten nested aliases")
    assert done.returncode == 0, done.stderr[-2000:]
    said = json.loads(done.stdout.strip().splitlines()[-1])
    assert "findings" in said, said
    on_graph = [(code, line) for code, file, line in said["findings"] if file == "graph.yml"]
    assert ("yaml_unreadable", 1) in on_graph, on_graph
    assert said["seconds"] < 1.0, said["seconds"]
