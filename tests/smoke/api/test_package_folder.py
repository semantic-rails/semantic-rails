"""The public API: the package folder on disk (the smoke tests: it writes files and changes folder).

Rules held:
- "`Package.root` is the resolved absolute path of the package folder, whatever path `load_package`
  or `check_package` was given." A folder named by a relative path, by a path with `..` in it or by
  a `Path` gives the same root as its absolute path, and the same package.
- "A package file whose bytes are not UTF-8 is the load error `yaml_unreadable`, with the fix "save
  the file as UTF-8 text"; nothing of it is read with replacement characters." One finding on that
  file, an error with `line` null whose fix names UTF-8; no other finding on that file; and no
  replacement character anywhere in the report."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import shutil

import pytest

from semantic_rails import PackageInvalid, check_package, export_contract, load_package, query

pytestmark = pytest.mark.smoke

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON_DB = DATA / "pigeon.duckdb"
CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"},
}
ROWS_61 = [["pro", 4]]


@pytest.fixture
def work(pigeon_dir, tmp_path) -> pathlib.Path:
    """A folder `work` that holds a copy of Pigeon as `work/pigeon`, and a second folder to move to."""
    root = tmp_path / "work"
    shutil.copytree(pigeon_dir, root / "pigeon")
    (root / "sub").mkdir()
    (tmp_path / "elsewhere").mkdir()
    return root


# ---------------------------------------------------------------- The root
@pytest.mark.parametrize(
    "given",
    ["pigeon", "./pigeon", "sub/../pigeon", pathlib.Path("pigeon")],
    ids=["relative", "dot", "dot dot", "a Path"],
)
def test_the_root_of_a_package_loaded_by_a_relative_path_is_the_resolved_absolute_folder(
    work, monkeypatch, given
):
    monkeypatch.chdir(work)
    pkg = load_package(given)
    assert os.path.isabs(pkg.root)
    assert pathlib.Path(pkg.root) == (work / "pigeon").resolve()
    assert ".." not in pathlib.Path(pkg.root).parts


def test_a_relative_path_and_the_absolute_one_give_the_same_package(work, monkeypatch):
    monkeypatch.chdir(work)
    assert load_package("pigeon").model_dump(mode="json") == load_package(
        (work / "pigeon").resolve()
    ).model_dump(mode="json")


def test_the_root_does_not_change_when_the_process_changes_folder(work, tmp_path, monkeypatch):
    monkeypatch.chdir(work)
    pkg = load_package("pigeon")
    before = pkg.model_dump(mode="json")
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert pkg.model_dump(mode="json") == before
    assert pathlib.Path(pkg.root).is_dir()


# ---------------------------------------------------------------- The same files, the same database
@pytest.fixture
def connected(work) -> pathlib.Path:
    """`work/pigeon` with a `connection:` map whose DuckDB path is relative to the package folder."""
    yml = work / "pigeon" / "package.yml"
    relative = os.path.relpath(PIGEON_DB, work / "pigeon")
    assert not os.path.isabs(relative)
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n") + f"\nconnection:\n  path: {relative}\n",
        encoding="utf-8",
    )
    return work


def test_a_package_loaded_by_a_relative_path_reads_the_same_duckdb_file_after_the_process_changes_folder(
    connected, tmp_path, monkeypatch
):
    monkeypatch.chdir(connected)
    pkg = load_package("pigeon")
    if importlib.util.find_spec("duckdb") is None:
        pytest.fail("the smoke tests need duckdb")
    here = query(pkg, CALL_61).model_dump(mode="json")
    assert (here["verdict"], here["rows"]) == ("defined", ROWS_61)
    monkeypatch.chdir(tmp_path / "elsewhere")
    there = query(pkg, CALL_61).model_dump(mode="json")
    assert (there["verdict"], there["warehouse_error"], there["rows"]) == ("defined", None, ROWS_61)
    assert there == here


def test_a_package_loaded_by_a_relative_path_gives_the_same_reports_after_the_process_changes_folder(
    work, tmp_path, monkeypatch
):
    # "reads the same files": what is made of the package's files is what it was before the move
    monkeypatch.chdir(work)
    pkg = load_package("pigeon")
    contract = export_contract(pkg, physical_types=False).model_dump(mode="json")
    static = check_package(pkg, live=False).model_dump(mode="json")["static"]
    monkeypatch.chdir(tmp_path / "elsewhere")
    assert export_contract(pkg, physical_types=False).model_dump(mode="json") == contract
    assert check_package(pkg, live=False).model_dump(mode="json")["static"] == static
    assert [f for f in static["findings"] if f["severity"] == "error"] == []


def test_check_package_given_a_relative_path_checks_that_folder(work, monkeypatch):
    # "whatever path `load_package` or `check_package` was given"
    monkeypatch.chdir(work)
    relative = check_package("pigeon", live=False).model_dump(mode="json")
    absolute = check_package((work / "pigeon").resolve(), live=False).model_dump(mode="json")
    assert (relative["package"], relative["revision"], relative["static"]) == (
        absolute["package"],
        absolute["revision"],
        absolute["static"],
    )
    assert relative["revision"] is not None


# ---------------------------------------------------------------- Bytes that are not UTF-8
def _latin_1_in_a_comment(text: str) -> bytes:
    return text.encode("utf-8") + "# café\n".encode("latin-1")


def _latin_1_in_a_value(text: str) -> bytes:
    return text.encode("utf-8") + "note: café\n".encode("latin-1")


def _utf_16(text: str) -> bytes:
    return text.encode("utf-16")


NOT_UTF_8 = {
    "latin-1 in a comment": _latin_1_in_a_comment,
    "latin-1 in a value": _latin_1_in_a_value,
    "utf-16": _utf_16,
}


@pytest.mark.parametrize(
    "file", ["models/users.yml", "metrics/emails.yml", "graph.yml", "package.yml"]
)
@pytest.mark.parametrize("how", list(NOT_UTF_8))
def test_a_package_file_whose_bytes_are_not_utf_8_is_yaml_unreadable(work, file, how):
    path = work / "pigeon" / file
    path.write_bytes(NOT_UTF_8[how](path.read_text(encoding="utf-8")))
    with pytest.raises(UnicodeDecodeError):
        path.read_bytes().decode("utf-8")  # the file as written is not UTF-8
    with pytest.raises(PackageInvalid) as caught:
        load_package(work / "pigeon")
    report = caught.value.report.model_dump(mode="json")
    on_file = [f for f in report["static"]["findings"] if f["file"] == file]
    assert [(f["code"], f["severity"], f["line"]) for f in on_file] == [
        ("yaml_unreadable", "error", None)
    ]
    assert "UTF-8" in on_file[0]["fix"]
    assert "�" not in json.dumps(report, ensure_ascii=False)
    assert "�" not in str(caught.value)
