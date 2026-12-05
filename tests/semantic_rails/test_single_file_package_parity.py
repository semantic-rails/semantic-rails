"""Artifact/manifest parity for single-file packages.

A package authored as a lone ``package.yml`` (``--path pkg/package.yml``)
must behave like a directory package at the packaging boundary:

- ``build-package`` / ``check --artifact`` must include the seed SQL the
  config references via ``package.seed`` plus the sibling ``examples/``
  and ``tests/`` directories, so a check-passing artifact can hydrate
  its own warehouse. Previously the tarball contained only the manifest
  and the package YAML.
- ``validate-config`` must write ``.compiled/manifest.json`` next to the
  package file (it used to fail silently for single-file packages).
"""

from __future__ import annotations

import json
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from semantic_rails import cli as cli_module
from semantic_rails import package_tools
from semantic_rails.config import load_package_config
from semantic_rails.config_validation import resolve_package_reference
from semantic_rails.errors import SemanticLayerError
from semantic_rails.package_tools import (
    ARTIFACT_MANIFEST_NAME,
    build_package_artifact_report,
)
from tests.semantic_rails.conftest import copy_package_config, write_single_file_package


def _scaffold_single_file_package(tmp_path: Path, package_id: str = "starter_demo") -> Path:
    return write_single_file_package(tmp_path / package_id)


def _write_examples_and_tests(package_yml: Path) -> None:
    config = load_package_config(str(package_yml))
    order_count = next(row.id for row in config.measures if row.id.endswith("order_count"))
    query = {
        "select": [{"expression": order_count, "as": "orders"}],
    }
    examples_path = package_yml.parent / "examples" / "core.yml"
    examples_path.parent.mkdir(parents=True, exist_ok=True)
    examples_path.write_text(
        yaml.safe_dump(
            {"examples": {"total_orders": {"query": query, "expected_shape": {"min_rows": 1}}}},
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    tests_path = package_yml.parent / "tests" / "basic.yml"
    tests_path.parent.mkdir(parents=True, exist_ok=True)
    tests_path.write_text(
        yaml.safe_dump(
            {
                "tests": {
                    "orders_bounds": {
                        "kind": "query_row_count_bounds",
                        "query": query,
                        "min_rows": 1,
                        "max_rows": 1,
                    }
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_single_file_artifact_includes_seed_examples_and_tests(tmp_path: Path):
    package_yml = _scaffold_single_file_package(tmp_path)
    _write_examples_and_tests(package_yml)
    ref = resolve_package_reference(path=str(package_yml))

    report = build_package_artifact_report(ref, output_path=str(tmp_path / "artifact.tar.gz"))

    assert report["ok"] is True, report.get("errors")
    assert report["checks"]["examples"]["examples_total"] == 1
    assert report["checks"]["tests"]["tests_total"] == 1

    manifest = report["manifest"]
    assert manifest["source"]["layout"] == "file"
    files = manifest["source"]["files"]
    assert "package.yml" in files
    assert "data/seed_example.sql" in files, (
        "the manifest must inventory the seed SQL the package references via "
        "package.seed.source — without it the artifact cannot hydrate its warehouse"
    )
    assert "examples/core.yml" in files
    assert "tests/basic.yml" in files
    assert report["artifact"]["file_count"] == len(files)

    with tarfile.open(report["artifact"]["path"], "r:gz") as archive:
        names = set(archive.getnames())
    assert ARTIFACT_MANIFEST_NAME in names
    assert "package/package.yml" in names
    assert "package/data/seed_example.sql" in names
    assert "package/examples/core.yml" in names
    assert "package/tests/basic.yml" in names
    # Build cruft stays out: the freshly seeded DuckDB file must not ship.
    assert not any(name.endswith(".duckdb") for name in names)


def test_single_file_artifact_fails_with_structured_error_when_seed_missing(tmp_path: Path):
    package_yml = _scaffold_single_file_package(tmp_path)
    ref = resolve_package_reference(path=str(package_yml))

    # First build hydrates data/<id>.duckdb from the seed and succeeds.
    first = build_package_artifact_report(ref, output_path=str(tmp_path / "first.tar.gz"))
    assert first["ok"] is True, first.get("errors")

    # Delete the seed: checks still pass against the cached warehouse,
    # but the artifact would no longer be able to hydrate itself — the
    # build must fail with a structured error naming the missing asset.
    seed_path = package_yml.parent / "data" / "seed_example.sql"
    seed_path.unlink()
    with pytest.raises(SemanticLayerError) as excinfo:
        build_package_artifact_report(ref, output_path=str(tmp_path / "second.tar.gz"))

    error = excinfo.value
    assert error.code == "INVALID_CONFIG"
    assert "data/seed_example.sql" in str(error)
    missing = error.details["missing_assets"]
    assert missing and missing[0]["field"] == "package.seed.source"
    assert missing[0]["declared"] == "data/seed_example.sql"
    assert error.details["recovery_hints"]
    assert not (tmp_path / "second.tar.gz").exists()


@pytest.mark.parametrize("no_manifest", [False, True])
def test_validate_config_manifest_for_single_file_package(
    tmp_path: Path, monkeypatch, capsys, no_manifest: bool
):
    package_yml = _scaffold_single_file_package(tmp_path)
    capsys.readouterr()  # drain the init scaffold's own JSON output
    monkeypatch.delenv("SR_DEV_NO_MANIFEST", raising=False)
    argv = ["semantic-rails", "validate-config", "--path", str(package_yml), "--quiet"]
    monkeypatch.setattr(sys, "argv", [*argv, *(["--no-manifest"] if no_manifest else [])])
    cli_module.main()
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True

    manifest_path = package_yml.parent / ".compiled" / "manifest.json"
    if no_manifest:
        assert not manifest_path.exists()
        return
    assert manifest_path.is_file(), (
        "validate-config must write .compiled/manifest.json next to a single-file "
        "package, exactly as it does inside a directory package"
    )

    # The manifest round-trips through the runtime read path: same source
    # path, matching fingerprint, precomputed catalog variants present.
    from semantic_rails.manifest import load_manifest

    loaded = load_manifest(str(package_yml))
    assert loaded is not None, "written manifest must load back (fingerprint must match)"
    assert loaded["catalogs"], "manifest must carry precomputed catalog variants"


@pytest.mark.parametrize(
    ("filename", "content", "line", "directory_layout", "full"),
    [
        ("examples/dist/core.yaml", "base: &base {}\ncopy: *base\nalso: *base\n", 2, False, False),
        (
            "tests/hosted-merge.YML",
            "first: document\n---\nbase: &base {}\nmerged:\n  <<: *base\n",
            5,
            True,
            True,
        ),
    ],
    ids=["alias", "merge-key-alias"],
)
def test_strict_check_reports_upload_alias_before_parsing(
    tmp_path, monkeypatch, capsys, filename, content, line, directory_layout, full
):
    source = (
        copy_package_config(tmp_path, "jaffle_shop", preseed_db=True)
        if directory_layout
        else _scaffold_single_file_package(tmp_path)
    )
    root = source if directory_layout else source.parent
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    artifact = tmp_path / "artifact.tar.gz"
    argv = ["semantic-rails", "check", "--path", str(source)]

    monkeypatch.setattr(sys, "argv", argv)
    cli_module.main()
    assert json.loads(capsys.readouterr().out)["ok"] is True

    def unexpected_parse(*args, **kwargs):
        pytest.fail("strict check parsed the package before refusing an alias")

    monkeypatch.setattr("semantic_rails.package_tools.parse_snapshot_report", unexpected_parse)
    argv = [*argv, "--strict", "--artifact", str(artifact)]
    monkeypatch.setattr(sys, "argv", [*argv, *(["--full"] if full else [])])
    with pytest.raises(SystemExit) as error:
        cli_module.main()

    assert error.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    diagnostic = {
        "code": "INVALID_CONFIG",
        "message": f"{filename} uses YAML aliases. Write the repeated values out.",
        "details": {"path": filename, "line": line},
    }
    assert payload["ok"] is False
    assert payload["package"]["id"] == (source.name if directory_layout else source.stem)
    assert payload["blockers"] == [{"check": "upload", **diagnostic}]
    if full:
        assert payload["checks"]["upload"]["errors"] == [diagnostic]
    else:
        assert payload["errors"] == payload["blockers"]
    assert not artifact.exists()


def test_strict_check_accepts_unused_anchor_literal_and_direct_merge(tmp_path, monkeypatch, capsys):
    package_yml = _scaffold_single_file_package(tmp_path)
    examples = package_yml.parent / "examples"
    examples.mkdir()
    (examples / "core.yml").write_text(
        "base: &unused {}\nmerged:\n  <<: {value: '*literal'}\n# *comment\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        sys, "argv", ["semantic-rails", "check", "--strict", "--path", str(package_yml)]
    )

    cli_module.main()

    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_strict_check_leaves_malformed_yaml_to_package_parsing(tmp_path):
    package_yml = _scaffold_single_file_package(tmp_path)
    package_yml.write_text("package: [\n", encoding="utf-8")
    ref = resolve_package_reference(path=str(package_yml))

    report = package_tools.check_package_report(ref, strict=True)

    assert report == package_tools.check_package_report(ref)
    assert report["blockers"][0]["code"] == "INVALID_CONFIG"
    assert "invalid YAML" in report["blockers"][0]["message"]


def test_strict_check_refuses_an_alias_added_before_parse(tmp_path, monkeypatch):
    package_yml = _scaffold_single_file_package(tmp_path)
    original_text = package_yml.read_text(encoding="utf-8")
    parse = package_tools.parse_snapshot_report

    def edit_then_parse(ref):
        package_yml.write_text(original_text + "base: &base {}\ncopy: *base\n", encoding="utf-8")
        return parse(ref)

    monkeypatch.setattr(package_tools, "parse_snapshot_report", edit_then_parse)
    ref = resolve_package_reference(path=str(package_yml))
    report = package_tools.check_package_report(ref, strict=True)

    assert report["ok"] is False
    assert report["blockers"] == [
        {
            "check": "upload",
            "code": "INVALID_CONFIG",
            "message": "package.yml uses YAML aliases. Write the repeated values out.",
            "details": {"path": "package.yml", "line": len(original_text.splitlines()) + 2},
        }
    ]


@pytest.mark.parametrize("late_edit", [True, False], ids=["late-edit", "seed-companion"])
def test_strict_check_refuses_alias_in_artifact_bytes(tmp_path, monkeypatch, late_edit):
    package_yml = _scaffold_single_file_package(tmp_path)
    ref = resolve_package_reference(path=str(package_yml))
    content = "base: &base {}\ncopy: *base\n"
    if late_edit:
        path = package_yml.parent / "examples" / "generated.YAML"
        path.parent.mkdir()
        path.write_text("base: {}\ncopy: {}\n", encoding="utf-8")
        capture = package_tools._capture_artifact_files

        def edit_then_capture(ref, config):
            path.write_text(content, encoding="utf-8")
            return capture(ref, config)

        monkeypatch.setattr(package_tools, "_capture_artifact_files", edit_then_capture)
    else:
        raw = yaml.safe_load(package_yml.read_text(encoding="utf-8"))
        raw["package"]["seed"] = {
            "kind": "csv_dir_duckdb",
            "source": "data",
            "post_sql": "data/seed_example.sql",
        }
        package_yml.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        path = package_yml.parent / "data" / "fixture.yml"
        path.write_text(content, encoding="utf-8")

    artifact = tmp_path / "artifact.tar.gz"
    report = package_tools.check_package_report(ref, strict=True, artifact_path=str(artifact))

    name = path.relative_to(package_yml.parent).as_posix()
    assert report["ok"] is False
    assert report["blockers"] == [
        {
            "check": "upload",
            "code": "INVALID_CONFIG",
            "message": f"{name} uses YAML aliases. Write the repeated values out.",
            "details": {"path": name, "line": 2},
        }
    ]
    assert not artifact.exists()
