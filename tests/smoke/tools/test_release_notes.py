"""Tests for extracting GitHub Release notes from CHANGELOG.md."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load_release_checks():
    spec = importlib.util.spec_from_file_location(
        "release_checks", ROOT / "scripts" / "release_checks.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SAMPLE_CHANGELOG = """# Changelog

## Unreleased

Pending changes live in `changelog.d/`.

## 0.5.0 — 2026-12-20 — Faster checks and release notes

### Added

- See [the authoring guide](docs/PACKAGE_AUTHORING.md#models) and [GitHub](https://example.com).

## 0.5.0rc1 - 2026-12-18 - Release candidate

### Added

- Early preview.

## 0.4.2 - 2026-12-12 - Prior final release

### Fixed

- Prior fix.
"""


def test_render_release_notes_extracts_entry_rewrites_links_and_skips_rc() -> None:
    rc = _load_release_checks()
    notes = rc.render_release_notes("v0.5.0", SAMPLE_CHANGELOG, repo="acme/demo")

    assert notes.startswith("**Faster checks and release notes**\n\n")
    assert "```bash\npip install semantic-rails==0.5.0\n```" in notes
    assert "https://github.com/acme/demo/blob/v0.5.0/docs/PACKAGE_AUTHORING.md#models" in notes
    assert "[GitHub](https://example.com)" in notes
    assert "**Full Changelog**: https://github.com/acme/demo/compare/v0.4.2...v0.5.0" in notes
    assert "Early preview" not in notes
    assert "\u2014" not in notes


def test_render_release_notes_first_entry_uses_commits_link() -> None:
    rc = _load_release_checks()
    notes = rc.render_release_notes("v0.4.2", SAMPLE_CHANGELOG, repo="acme/demo")

    assert "**Full Changelog**: https://github.com/acme/demo/commits/v0.4.2" in notes


def test_render_release_notes_rejects_missing_version() -> None:
    rc = _load_release_checks()
    with pytest.raises(rc.Fault, match="no `## 9.9.9` entry"):
        rc.render_release_notes("v9.9.9", SAMPLE_CHANGELOG)


def test_write_release_notes_cli_works_on_real_changelog(tmp_path: Path) -> None:
    rc = _load_release_checks()
    out = tmp_path / "RELEASE_NOTES.md"
    exit_code = rc.main(["notes", "--tag", "v0.4.2", "--out", str(out)])

    assert exit_code == 0
    text = out.read_text("utf-8")
    assert "pip install semantic-rails==0.4.2" in text
    assert "compare/v0.4.1...v0.4.2" in text
    assert "\u2014" not in text
