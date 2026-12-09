import duckdb
import pytest

from semantic_rails import query, query_mcp


@pytest.mark.parametrize(
    ("use_executor", "flag", "expected_timeout"),
    [(False, None, 30), (False, "45", 45), (False, "0", None), (True, None, None)],
)
def test_operator_connection_factory(shop, monkeypatch, use_executor, flag, expected_timeout):
    supplied = []
    seen_timeout = []

    def record_query(*args, **kwargs):
        seen_timeout.append(kwargs["timeout_s"])
        return query(*args, **kwargs)

    def run_tools(name, version, instructions, tools, *, typed):
        catalog, values, run_query = tools
        assert catalog.run({}, None).structured
        preview = run_query.run({"metrics": ["orders"], "dry_run": True}, None).structured
        assert preview["verdict"] == "defined" and preview["rows"] is None
        assert not supplied
        page = values.run({"name": "customer.tier"}, None).structured
        assert page["values"] and page["warehouse_error"] is None
        result = run_query.run({"metrics": ["orders"]}, None).structured
        assert result["verdict"] == "defined" and result["rows"][0][0] > 0

    monkeypatch.setattr(query_mcp, "serve", run_tools)
    monkeypatch.setattr(query_mcp._tools, "query", record_query)
    with duckdb.connect(shop.connection["path"], read_only=True) as db:

        class Executor:
            def execute(self, sql, params=()):
                cursor = db.execute(sql, params)
                names = [column[0] for column in cursor.description]
                return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

        def factory():
            connection = Executor() if use_executor else shop.connection
            supplied.append(connection)
            return connection

        argv = ["--typed", "--path", str(shop.folder)]
        if flag is not None:
            argv += ["--timeout-s", flag]
        query_mcp.main(argv, connection_factory=factory)

    assert len(supplied) == 2
    assert seen_timeout[-1] == expected_timeout


@pytest.mark.parametrize(
    ("name", "phase"), [("query", "open"), ("values", "open"), ("query", "statement")]
)
def test_stdio_deadline_bounds_stalled_warehouse(shop, monkeypatch, name, phase):
    import threading
    from types import SimpleNamespace

    from semantic_rails import _connection

    started = threading.Event()
    resume = threading.Event()
    closed = threading.Event()
    attempts = []

    def blocked(*args, **kwargs):
        attempts.append(1)
        started.set()
        assert resume.wait(5)
        return SimpleNamespace(close=closed.set)

    def invoke(server, version, instructions, tools, *, typed):
        catalog, values, run_query = tools
        tool, args = (
            (run_query, {"metrics": ["orders"]})
            if name == "query"
            else (values, {"name": "customer.tier"})
        )
        with monkeypatch.context() as patch:
            if phase == "open":
                patch.setattr(_connection, "open_adapter", blocked)
            else:

                def stalled_statement(*args):
                    blocked()
                    return []

                close = _connection.WarehouseConnection.close

                def finish(conn):
                    close(conn)
                    closed.set()

                patch.setattr(_connection.WarehouseConnection, "_send", stalled_statement)
                patch.setattr(_connection.WarehouseConnection, "close", finish)
            try:
                result = tool.run(args, None).structured
                assert started.is_set() and not closed.is_set()
                assert result["warehouse_error"]["kind"] == "timeout"
                assert (
                    run_query.run({"metrics": ["orders"]}, None).structured["warehouse_error"][
                        "kind"
                    ]
                    == "timeout"
                )
                assert len(attempts) == 1
                assert catalog.run({}, None).structured["total"] > 0
            finally:
                resume.set()
            assert closed.wait(3)
        assert run_query.run({"metrics": ["orders"]}, None).structured["verdict"] == "defined"

    monkeypatch.setattr(query_mcp, "serve", invoke)
    query_mcp.main(
        ["--path", str(shop.folder), "--typed", "--timeout-s", "0.4"],
        connection_factory=lambda: shop.connection,
    )
