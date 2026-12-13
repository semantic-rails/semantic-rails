"""Only managed DuckDB calls inherit the operator's ceiling."""

import pytest

from semantic_rails import CallerView, load_package, query, query_mcp


@pytest.mark.parametrize("value", [True, 12, "-1", "0GB", "2", "unlimited", "2GB;"])
def test_memory_limit_refuses_invalid_values(shop, value):
    result = query(
        shop.package, {"metrics": ["orders"]}, connection={**shop.connection, "memory_limit": value}
    )
    assert result.verdict == "invalid_request"


def test_a_real_allocation_failure_has_no_partial_answer(shop):
    result = query(
        shop.package,
        {"metrics": ["orders"], "by": ["customer.tier"]},
        connection={**shop.connection, "memory_limit": "1MB"},
        caller_view=CallerView(sees_sql=False),
    )
    assert result.verdict == "failed", result.message
    assert result.warehouse_error.kind == "memory_limit_exceeded"
    assert result.warehouse_error.message is None and result.sql is None
    assert result.rows is None and result.rows_total is None and result.unmatched is None
    assert result.null_reasons["rows"] == "failed"


def test_a_missing_driver_still_reports_the_original_connection_failure(shop, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "duckdb", None)
    result = query(shop.package, {"metrics": ["orders"]}, connection=shop.connection)
    assert result.verdict == "failed"
    assert result.warehouse_error.kind == "connection_failed"
    assert "DuckDB isn't installed" in result.warehouse_error.message


def test_mcp_limits_the_managed_connection_and_honors_a_smaller_package_limit(
    shop, tmp_path, monkeypatch
):
    import shutil

    from semantic_rails.db_parts import duckdb_setup

    folder = shutil.copytree(shop.folder, tmp_path / "package")
    package = folder / "package.yml"
    source = package.read_text()
    seen = []
    connect = duckdb_setup.connect_duckdb

    def inspect(*args, **kwargs):
        seen.append(kwargs["config"]["memory_limit"])
        return connect(*args, **kwargs)

    def invoke(name, version, instructions, tools, *, typed):
        assert tools[2].run({"metrics": ["orders"]}, None).structured["verdict"] == "defined"

    monkeypatch.setattr(duckdb_setup, "connect_duckdb", inspect)
    monkeypatch.setattr(query_mcp, "serve", invoke)
    for size, extra in [
        ("2GB", []),
        ("256MiB", []),
        ("2GB", ["--timeout-s", "0", "--duckdb-memory-limit", "512MB"]),
    ]:
        package.write_text(
            source + f"connection: {{path: '{shop.connection['path']}', memory_limit: {size}}}\n"
        )
        query_mcp.main(["--path", str(folder), "--typed", *extra])
    assert query(load_package(folder), {"metrics": ["orders"]}).verdict == "defined"
    assert seen == ["1000000000B", "268435456B", "512000000B", "2GB"]


def test_a_limited_connection_spills_to_a_folder_of_its_own(shop, tmp_path, monkeypatch):
    import os
    import tempfile

    from semantic_rails._connection_adapters import _attached_duckdb

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    (tmp_path / "temp").mkdir()
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    setting = "SELECT current_setting('temp_directory') AS folder"

    adapter = _attached_duckdb(shop.connection["path"], None, "64MB")
    (folder,) = [row["folder"] for row in adapter.query(setting)]
    assert os.path.dirname(folder) == str(tmp_path / "temp")
    assert os.path.isdir(folder) and os.stat(folder).st_mode & 0o777 == 0o700
    adapter.close()
    assert os.listdir(tmp_path / "temp") == []

    unlimited = _attached_duckdb(shop.connection["path"], None)
    unlimited.close()
    dropped = _attached_duckdb(shop.connection["path"], None, "64MB")
    assert len(os.listdir(tmp_path / "temp")) == 1
    del dropped
    with pytest.raises(Exception, match="missing"):
        _attached_duckdb(str(tmp_path / "missing.duckdb"), None, "64MB")
    result = query(
        shop.package,
        {"metrics": ["orders"], "by": ["customer.tier"]},
        connection={**shop.connection, "memory_limit": "64MB"},
    )
    assert result.verdict == "defined", result.message
    assert os.listdir(tmp_path / "temp") == [] and os.listdir(tmp_path / "work") == []
