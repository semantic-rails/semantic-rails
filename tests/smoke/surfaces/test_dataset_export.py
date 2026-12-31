import csv
import hashlib
import json
import shutil
from contextlib import ExitStack
from pathlib import Path

import pytest

CALL = {"metrics": ["emails_sent"], "by": ["account.plan"]}


def test_export_cli_summary_and_refusal(run_cli, connected_pigeon, tmp_path):
    call_file = tmp_path / "call.json"
    call_file.write_text(json.dumps(CALL))
    target = tmp_path / "groups.csv"
    args = ["export", str(connected_pigeon), "--out", str(target), "--timeout", "15"]
    done = run_cli(*args, "--query-json", "@" + str(call_file), "--max-rows", "1", "--json")
    assert done.code == 0, (done.stdout, done.stderr)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    assert done.json["rows"] == 1 and done.json["sha256"] == digest
    assert len(list(csv.reader(target.read_text().splitlines()))) == 2
    plain = run_cli(*args, "--query-json", json.dumps(CALL), "--format", "csv", "--max-rows", "1")
    fields = (str(target), "csv", digest, done.json["package_revision"])
    assert plain.code == 0 and all(value in plain.stdout for value in fields)
    refused = run_cli(*args, "--query-json", '{"show":[]}', "--json")
    assert refused.code != 0 and refused.json["verdict"] == "invalid_request"
    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest


def test_opt_in_mcp_exports_only_within_directory(query_mcp_argv, connected_pigeon, mcp, tmp_path):
    root = tmp_path / "output"
    root.mkdir()
    nested = root / "features"
    nested.mkdir()
    client = mcp(
        [*query_mcp_argv, "--path", str(connected_pigeon), "--export-dir", str(root), "--typed"]
    )
    client.start()
    expected = ["catalog", "values", "query", "export_dataset"]
    assert [tool["name"] for tool in client.tools()] == expected
    options = {"call": CALL, "format": "csv"}
    for name in (None, str(nested / "dataset.csv")):
        args = options if name is None else {**options, "path": name}
        response = client.call("export_dataset", args)
        assert not response["isError"], response
        summary = response["structuredContent"]
        keys = {"path", "format", "rows", "bytes", "sha256", "columns", "preview", "revision"}
        assert set(summary) == keys
        dest = Path(summary["path"])
        assert dest.is_relative_to(root) and dest.suffix == ".csv"
        assert summary["sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
        assert summary["rows"] >= 1 and len(summary["preview"]) == min(summary["rows"], 5)

    outside = tmp_path / "outside.csv"
    outside.write_text("original")
    (root / "file_link.csv").symlink_to(outside)
    (root / "folder_link").symlink_to(tmp_path, target_is_directory=True)
    names = ("../outside.csv", "features/../x.csv", str(outside), "file_link.csv")
    for name in (*names, "folder_link/outside.csv"):
        denied = client.call("export_dataset", {**options, "path": name})
        assert denied["isError"] and denied["structuredContent"]["failure"] == "invalid_path"
    assert outside.read_text() == "original"
    assert not (root / "x.csv").exists()
    assert not list(root.glob(".export-*"))


def test_mcp_export_replaces_no_file_but_an_export(query_mcp_argv, connected_pigeon, mcp, tmp_path):
    """The export directory holds the package's folder and other files, as a project's folder does."""
    root = tmp_path / "project"
    package = root / "pigeon"
    shutil.copytree(connected_pigeon, package)
    (package / ".exports").mkdir()
    (root / "shop.duckdb").write_text("the warehouse")
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    client = mcp([*query_mcp_argv, "--path", str(package), "--export-dir", str(root), "--typed"])
    client.start()
    options = {"call": CALL, "format": "csv"}
    for name in (
        "pigeon/package.yml",
        "pigeon/models/users.yml",
        "pigeon/groups.csv",
        "shop.duckdb",
        "shop.duckdb.wal",
        ".envrc",
    ):
        denied = client.call("export_dataset", {**options, "path": name})
        assert denied["isError"] and denied["structuredContent"]["failure"] == "invalid_path", name
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == before
    # an export is replaced by the next one, and the package does not read a hidden folder's files
    for name in ("groups.csv", "groups.csv", "pigeon/.exports/groups.csv", "groups"):
        written = client.call("export_dataset", {**options, "path": name})
        assert not written["isError"], written
    assert client.call("query", CALL)["structuredContent"]["verdict"] == "defined"


def test_export_publication_refuses_replaced_parent(tmp_path):
    from semantic_rails.query_mcp._dataset import _pin, _publish, _target

    root = tmp_path / "root"
    nested = root / "features"
    nested.mkdir(parents=True)
    target = _target(root, "features/output.csv")
    staged = root / "staged.csv"
    staged.write_text("dataset")
    nested.rmdir()
    nested.symlink_to(tmp_path, target_is_directory=True)
    with ExitStack() as stack:
        fd, _ = _pin(root, stack)
        with pytest.raises(OSError):
            _publish(fd, target.relative_to(root), staged)
    assert not (tmp_path / "output.csv").exists()


def test_mcp_export_stays_in_pinned_root_when_replaced(connected_pigeon, tmp_path, monkeypatch):
    from semantic_rails.query_mcp import _dataset
    from semantic_rails.query_mcp._serve import Refused
    from semantic_rails.query_mcp._tools import Loaded, Operator

    root, moved, outside = (tmp_path / name for name in ("export", "moved", "outside"))
    root.mkdir()
    outside.mkdir()
    export = _dataset.export

    def while_exporting(package, call, staged, **options):
        root.rename(moved)
        root.symlink_to(outside, target_is_directory=True)
        report = export(package, call, staged, **options)
        assert report.path is not None
        assert next(moved.glob(".export-*/dataset.parquet")).samefile(staged)
        return report

    monkeypatch.setattr(_dataset, "export", while_exporting)
    with ExitStack() as stack:
        tool = _dataset.dataset_tool(
            Loaded(connected_pigeon), Operator(True, None, None), root, stack
        )
        with pytest.raises(Refused, match="Cannot publish"):
            tool.run({"call": CALL}, None)
    assert list(outside.iterdir()) == list(moved.iterdir()) == []
