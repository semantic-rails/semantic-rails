"""What the smoke tests read, built once per session into `tests/smoke/_data/` (not committed).

- `_data/pigeon/`: the example package, `examples/pigeon`, without the `connection:` line of its
  package.yml, so a test can give the connection it is about.
- `_data/pigeon.duckdb`: the example's data, written by `examples/pigeon_data.py`.

The test files name the two by path (`DATA / "pigeon"`, `DATA / "pigeon.duckdb"`); the fixture
below fills the folder before the first smoke test runs.
"""

from __future__ import annotations

import importlib.util
import pathlib
import shutil

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "pigeon"
DATA = pathlib.Path(__file__).resolve().parent / "_data"


def _without_connection(package_yml: str) -> str:
    lines = package_yml.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("connection:"))
    first = at - 1 if at and lines[at - 1].startswith("#") else at
    return "\n".join(lines[:first] + lines[at + 1 :])


def _pigeon_data():
    found = importlib.util.spec_from_file_location(
        "pigeon_data", ROOT / "examples" / "pigeon_data.py"
    )
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


@pytest.fixture(scope="session", autouse=True)
def smoke_data() -> pathlib.Path:
    """The folder the smoke tests read, built afresh."""
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True)
    package = DATA / "pigeon"
    shutil.copytree(EXAMPLE, package, ignore=shutil.ignore_patterns("*.duckdb", "*.wal"))
    yml = package / "package.yml"
    yml.write_text(_without_connection(yml.read_text(encoding="utf-8")), encoding="utf-8")
    _pigeon_data().build(DATA / "pigeon.duckdb")
    return DATA


@pytest.fixture(scope="session")
def pigeon_dir(smoke_data) -> pathlib.Path:
    """Pigeon without a connection (read only): a test copies it and adds its own."""
    return smoke_data / "pigeon"
