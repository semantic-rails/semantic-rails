"""DuckDB's `connection.path_env`: the database file named by an environment variable that is
read when a call opens the connection, never when the package loads."""

import os
import shutil

import pytest

from semantic_rails import CallerView, load_package, query

CALL = {"metrics": ["orders"]}


@pytest.fixture
def by_env(shop, tmp_path, monkeypatch):
    """The shop package with `connection: {path_env: SHOP_DB}`, loaded with the variable unset,
    and a copy of its database file outside the package folder."""
    folder = tmp_path / "package" / "shop"
    shutil.copytree(shop.folder, folder)
    data = tmp_path / "data" / "shop.duckdb"
    data.parent.mkdir()
    shutil.copy(shop.connection["path"], data)
    monkeypatch.delenv("SHOP_DB", raising=False)

    def load(connection="{path_env: SHOP_DB}"):
        text = (shop.folder / "package.yml").read_text()
        (folder / "package.yml").write_text(f"{text}connection: {connection}\n")
        return load_package(folder)

    return load, data, folder


def test_path_env_is_read_when_the_call_connects(by_env, shop, monkeypatch):
    load, data, folder = by_env
    package = load()
    expected = query(shop.package, CALL, connection=shop.connection).rows
    for value in (str(data), os.path.relpath(data, folder)):  # absolute, or from the folder
        monkeypatch.setenv("SHOP_DB", value)
        assert query(package, CALL).rows == expected
    # In the argument too, where a relative path is from the working folder.
    monkeypatch.setenv("OTHER_DB", str(data))
    assert query(shop.package, CALL, connection={"path_env": "OTHER_DB"}).rows == expected


@pytest.mark.parametrize("value", [None, "", " \t"])
def test_an_unset_or_blank_variable_fails_and_names_it(by_env, monkeypatch, value):
    load, _, _ = by_env
    package = load()
    if value is not None:
        monkeypatch.setenv("SHOP_DB", value)
    result = query(package, CALL)
    assert (result.verdict, result.warehouse_error.kind) == ("failed", "connection_failed")
    assert "connection.path_env names SHOP_DB" in result.warehouse_error.message
    assert "unset or blank" in result.warehouse_error.message
    hidden = query(package, CALL, caller_view=CallerView(sees_sql=False))
    assert hidden.verdict == "failed" and hidden.warehouse_error.message is None


def test_a_path_that_names_no_file_and_path_beside_path_env(by_env, monkeypatch):
    load, data, _ = by_env
    monkeypatch.setenv("SHOP_DB", str(data.with_name("missing.duckdb")))
    missing = query(load(), CALL)
    assert missing.verdict == "failed"
    assert "connection.path_env names no database file" in missing.warehouse_error.message
    both = load(f"{{path: '{data}', path_env: SHOP_DB}}")
    assert query(both, CALL).verdict == "failed"
    for value in ("", " \t", str(data)):
        monkeypatch.setenv("SHOP_DB", value)
        assert query(both, CALL).verdict == "defined"
    monkeypatch.delenv("SHOP_DB")
    assert query(both, CALL).verdict == "defined"
