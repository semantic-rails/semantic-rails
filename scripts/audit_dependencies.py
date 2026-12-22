"""Audit the locked core install and the install of each extra for published advisories.

With --base REV, fail only on findings absent at that revision (diff mode), so an advisory
published against an existing dependency fails main and the nightly audit, not every open
pull request. Findings the base already has are printed as PRE-EXISTING.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
# The audit's inputs: a base revision with identical files has identical findings.
INPUTS = ("pyproject.toml", "uv.lock")
FIX_PROCESS = "CONTRIBUTING.md#dependency-advisories"
INCOMPLETE = (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired)


def audit_surfaces(root: Path) -> tuple[str, ...]:
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    optional = project["optional-dependencies"]

    def requirements(values: list[str]) -> set[tuple]:
        return {
            (
                normalize(req.name),
                frozenset(normalize(extra) for extra in req.extras),
                req.specifier,
                req.url,
                str(req.marker) if req.marker else None,
            )
            for req in map(Requirement, values)
        }

    if "all" in optional and requirements(optional["all"]) != requirements(
        [value for extra, values in optional.items() if extra != "all" for value in values]
    ):
        raise ValueError("all must equal the union of the other extras")
    return ("core", *(extra for extra in optional if extra != "all"))


def normalize(package: str) -> str:
    return re.sub(r"[-_.]+", "-", package).lower()


def run(command: list[str], root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=root, text=True, capture_output=True, timeout=120)


def audit_surface(root: Path, surface: str, scratch: Path) -> list[dict]:
    requirements = scratch / f"{surface}.txt"
    command = [
        "uv",
        "export",
        "--locked",
        "--quiet",
        "--format",
        "requirements-txt",
        "--no-emit-project",
        "--no-dev",
    ]
    if surface != "core":
        command.extend(["--extra", surface])
    exported = run(command, root)
    if exported.returncode:
        raise ValueError(f"{surface}: export failed: {exported.stderr.strip()}")
    requirements.write_text(exported.stdout)
    audited = run(
        [
            sys.executable,
            "-m",
            "pip_audit",
            "-r",
            str(requirements),
            "--strict",
            "--disable-pip",
            "--no-deps",
            "--format",
            "json",
            "--progress-spinner",
            "off",
            "--cache-dir",
            str(scratch / "audit-cache"),
        ],
        root,
    )
    if audited.returncode not in (0, 1):
        raise ValueError(f"{surface}: audit failed: {audited.stderr.strip()}")
    dependencies = json.loads(audited.stdout)["dependencies"]
    if not isinstance(dependencies, list) or not dependencies:
        raise ValueError(f"{surface}: empty or invalid audit report")
    for dependency in dependencies:
        # pip-audit can emit a skipped package in JSON; never accept partial coverage.
        if "skip_reason" in dependency or not isinstance(dependency["vulns"], list):
            raise ValueError(f"{surface}: incomplete audit for {dependency['name']}")
    if audited.returncode == 1 and not any(dep["vulns"] for dep in dependencies):
        raise ValueError(f"{surface}: audit failed without findings: {audited.stderr.strip()}")
    return dependencies


def python_audit(root: Path, scratch: Path) -> tuple[list[str], list[str]]:
    """The report lines and the findings for the audit inputs under root."""
    lines, findings = [], []
    for surface in audit_surfaces(root):
        found = [
            f"[{surface}] {dependency['name']} {advisory['id']}"
            for dependency in audit_surface(root, surface, scratch)
            for advisory in dependency["vulns"]
        ]
        lines += [f"{finding}: FAIL" for finding in found] or [f"[{surface}] clean"]
        findings += [f"{finding}: published advisory" for finding in found]
    return lines, findings


def base_inputs(root: Path, base: str, scratch: Path) -> Path | None:
    """Write the base revision's audit inputs under scratch; None when they equal the head's."""
    tree = scratch / "base"
    same = True
    for path in INPUTS:
        shown = run(["git", "show", f"{base}:{path}"], root)
        if shown.returncode:
            raise ValueError(f"cannot read {path} at {base}: {shown.stderr.strip()}")
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(shown.stdout)
        same = same and (root / path).read_text() == shown.stdout
    return None if same else tree


def main(base: str | None = None) -> int:
    """Full mode fails on every finding; diff mode only on findings the base lacks."""
    existing: set[str] = set()
    try:
        with tempfile.TemporaryDirectory(prefix="sr-dependency-audit-") as directory:
            scratch = Path(directory)
            lines, errors = python_audit(ROOT, scratch)
            if base and errors:
                try:
                    tree = base_inputs(ROOT, base, scratch)
                    existing = set(errors if tree is None else python_audit(tree, scratch)[1])
                except INCOMPLETE as error:
                    print(
                        f"Base {base} audit unavailable ({error}); every finding counts as new.",
                        file=sys.stderr,
                    )
    except INCOMPLETE as error:
        print(f"FAIL: dependency audit incomplete: {error}", file=sys.stderr)
        return 1
    for line in lines:
        # Diff mode reports each failing advisory once below, as FAIL or PRE-EXISTING.
        if not (base and line.endswith(": FAIL")):
            print(line)
    for finding in dict.fromkeys(errors):
        if finding in existing:
            print(f"PRE-EXISTING (also on {base}, not introduced here): {finding}")
        else:
            print(f"FAIL: {finding}", file=sys.stderr)
    if existing:
        print(
            "Pre-existing findings fail the audit on main and nightly; fix them in their own "
            f"pull request: {FIX_PROCESS}"
        )
    return int(any(finding not in existing for finding in errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", help="Fail only on findings absent at this git revision (pull requests)"
    )
    raise SystemExit(main(base=parser.parse_args().base))
