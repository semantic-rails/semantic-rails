"""Only managed DuckDB calls inherit the operator's ceiling."""

import pytest

from semantic_rails import (
    CallerView,
    architect_mcp,
    check_package,
    load_package,
    profile,
    query,
    query_mcp,
    render_text,
)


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


def test_every_tool_of_the_architect_reads_under_the_servers_ceiling(shop, tmp_path, monkeypatch):
    import shutil

    from semantic_rails.db_parts import duckdb_setup

    folder = shutil.copytree(shop.folder, tmp_path / "package")
    source = (folder / "package.yml").read_text()
    connect = duckdb_setup.connect_duckdb
    seen, errors = [], []

    def inspect(*args, **kwargs):
        seen.append(kwargs["config"])
        return connect(*args, **kwargs)

    def invoke(name, version, instructions, tools, **options):
        run = {tool.name: tool.run for tool in tools}
        for tool, arguments in [
            ("list_tables", {}),
            ("list_tables", {"keys_only": True}),
            ("solve_links", {"entities": {"store": ["customers.store_id", "stores.store_id"]}}),
            ("profile_table", {"table": "orders"}),
            ("check", {"full": True}),
            ("check", {"suggest_links": True}),
            ("query", {"metrics": ["orders"]}),
        ]:
            before = len(seen)
            reply = run[tool]({"project": "package", **arguments}, None)
            errors.append(reply.is_error)
            assert len(seen) > before, tool

    monkeypatch.setattr(duckdb_setup, "connect_duckdb", inspect)
    monkeypatch.setattr(architect_mcp, "serve", invoke)
    for size, flags, limit in [
        (None, [], "1000000000B"),
        ("2GB", [], "1000000000B"),
        ("256MiB", [], "268435456B"),
        ("2GB", ["--duckdb-memory-limit", "1500MB"], "1500000000B"),
    ]:
        own = f", memory_limit: {size}" if size else ""
        (folder / "package.yml").write_text(
            f"{source}connection: {{path: '{shop.connection['path']}'{own}}}\n"
        )
        seen.clear()
        architect_mcp.main(["--workspace-root", str(tmp_path), *flags])
        assert {config["memory_limit"] for config in seen} == {limit}
        assert all(config["temp_directory"] for config in seen)
    assert not any(errors)
    # the ceiling is the server's: a call of the public functions has only the package's own limit
    seen.clear()
    check_package(folder)
    profile(folder, "orders")
    assert [config["memory_limit"] for config in seen] == ["2GB", "2GB"]


def test_a_check_that_runs_out_of_memory_fails_alone_and_says_so(shop, monkeypatch):
    import duckdb

    from semantic_rails.db import DuckDBAdapter

    send = DuckDBAdapter.query_prepared

    def out_of_memory(self, prepared, **kwargs):
        if "check_versions" in prepared.sql:
            raise duckdb.OutOfMemoryException("could not allocate block\n\nSET memory_limit='...'")
        return send(self, prepared, **kwargs)

    whole = check_package(shop.package, connection=shop.connection)
    monkeypatch.setattr(DuckDBAdapter, "query_prepared", out_of_memory)
    report = check_package(shop.package, connection=shop.connection)
    failed = [item for item in report.live.items if item.status == "failed"]
    assert {item.check for item in failed} == {"valid_overlaps"}
    assert {item.warehouse_error.kind for item in failed} == {"memory_limit_exceeded"}
    others = [[i.subject for i in r.live.items if i.status == "ok"] for r in (whole, report)]
    assert len(others[0]) - len(others[1]) == len(failed)
    text = render_text(report)
    assert "could not allocate block. Fix: raise memory_limit in connection:" in text
    assert "SET memory_limit" not in text


MEMORY = "failed to pin block (953.7 MiB/953.7 MiB used)"
DISK = "failed to offload data block (9.0 GiB/9.0 GiB used)"
SET = "\n\nPossible solutions:\n* Increasing the memory limit (SET memory_limit='...GB')"
LIMIT = ".\nThis limit was set by the 'max_temp_directory_size' setting."


@pytest.mark.parametrize(
    ("first", "rest", "helps"),
    [
        (MEMORY, SET, "raise memory_limit in connection:"),
        (DISK, LIMIT + SET, "free disk space, or raise memory_limit in connection:"),
    ],
    ids=["memory", "disk"],
)
def test_every_architect_reply_names_what_helps_when_duckdb_runs_out(
    shop, tmp_path, monkeypatch, first, rest, helps
):
    import shutil

    import duckdb

    from semantic_rails.architect_mcp._tools import Operator, tools
    from semantic_rails.db import DuckDBAdapter

    folder = shutil.copytree(shop.folder, tmp_path / "package")
    with (folder / "package.yml").open("a") as package:
        package.write(f"connection: {{path: '{shop.connection['path']}'}}\n")
    send = DuckDBAdapter.query_prepared
    failing = ["shop."]

    def runs_out(self, prepared, **kwargs):
        if failing[0] in prepared.sql:
            raise duckdb.OutOfMemoryException(f"Out of Memory Error: {first}{rest}")
        return send(self, prepared, **kwargs)

    monkeypatch.setattr(DuckDBAdapter, "query_prepared", runs_out)
    # `counts_only` hides a warehouse's message, which can quote a value; this one never does
    run = {tool.name: tool.run for tool in tools(Operator(tmp_path, True, None, None))}
    said = f"The warehouse said: Out of Memory Error: {first}. Fix: {helps}"
    pair = {"from": "customers", "from_cols": ["store_id"], "to": "stores", "to_cols": ["store_id"]}
    links = {"candidates": [pair]}
    for tool, arguments in [
        ("check", {"only": ["key_unique"]}),
        ("profile_table", {"table": "orders"}),
        ("solve_links", links),
        ("query", {"metrics": ["orders"]}),
    ]:
        text = run[tool]({"project": "package", **arguments}, None).text
        assert said in text and "--duckdb-memory-limit" in text, tool
        assert "SET memory_limit" not in text, tool
    text = run["solve_links"]({"project": "package", **links}, None).text
    assert "customers.store_id -> stores.store_id INCOMPLETE (out of memory)" in text
    assert "check types and row limit" not in text and "read limit" not in text
    failing[0] = "member_keys"  # the keys are counted, their link is not
    text = run["solve_links"]({"project": "package", **links}, None).text
    assert "stores.store_id unique" in text and said in text
    assert "customers.store_id -> stores.store_id INCOMPLETE (out of memory)" in text


@pytest.fixture(scope="module")
def wide(tmp_path_factory):
    import duckdb

    root = tmp_path_factory.mktemp("wide")
    columns = ", ".join(
        f"CASE WHEN i % {n + 2} > 0 THEN hash(i, {n}) % {9 ** (n % 7 + 1)} END::{kind} AS c{n}"
        for n, kind in enumerate(["BIGINT", "VARCHAR"] * 40)
    )
    with duckdb.connect(str(root / "wide.duckdb")) as con:
        con.execute(f"CREATE TABLE wide AS SELECT i AS row_id, {columns} FROM range(20000) t(i)")
    (root / "package.yml").write_text("warehouse: duckdb\nschema: main\n")
    (root / "graph.yml").write_text("entities: []\n")
    return root


def test_a_wide_table_is_profiled_within_the_memory_limit(wide):
    path = str(wide / "wide.duckdb")
    ample = profile(wide, "wide", connection={"path": path})
    tight = profile(wide, "wide", connection={"path": path, "memory_limit": "64MB"})
    assert (ample.status, tight.status) == ("ok", "ok"), tight.warehouse_error
    counting = [[sql for sql in r.sql if "_distinct" in sql] for r in (ample, tight)]
    assert len(counting[0]) == 1 < len(counting[1])
    assert len(tight.columns) == 81 and tight.columns == ample.columns
    assert (tight.rows, tight.grain_checks, tight.snapshot, tight.message) == (
        ample.rows,
        ample.grain_checks,
        ample.snapshot,
        ample.message,
    )


def test_only_a_lack_of_memory_asks_for_the_columns_in_parts(wide, monkeypatch):
    import duckdb

    from semantic_rails.db import DuckDBAdapter

    sent = []
    send = DuckDBAdapter.query_prepared

    def refuses(self, prepared, **kwargs):
        if "_distinct" not in prepared.sql:
            return send(self, prepared, **kwargs)
        sent.append(prepared.sql)
        raise duckdb.BinderException("no")

    monkeypatch.setattr(DuckDBAdapter, "query_prepared", refuses)
    found = profile(wide, "wide", connection={"path": str(wide / "wide.duckdb")})
    assert found.status == "failed" and len(sent) == 1


def test_duckdb_names_the_setting_when_its_temporary_files_fill_the_disk(wide, tmp_path):
    import duckdb

    from semantic_rails._profiler import warehouse_error_of
    from semantic_rails._report_text import out_of_memory

    config = {"memory_limit": "32MB", "temp_directory": str(tmp_path / "spill")}
    big = "SELECT count(*) FROM (SELECT DISTINCT md5(i::VARCHAR) FROM range(1000000) t(i))"
    for what, sql in [("memory", "SELECT list(i) FROM range(50000000) t(i)"), ("disk space", big)]:
        with duckdb.connect(config=config) as con:
            if what == "disk space":
                # DuckDB 1.5 reports the limit passed to connect but only enforces it after SET.
                con.execute("SET max_temp_directory_size = '1MB'")
            with pytest.raises(duckdb.OutOfMemoryException) as ran_out:
                con.execute(sql).fetchall()
        assert out_of_memory(warehouse_error_of(ran_out.value, "duckdb"))[0].startswith(what)
