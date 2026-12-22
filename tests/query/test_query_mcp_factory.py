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


@pytest.mark.alone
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
        assert resume.wait(30)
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
            assert closed.wait(30)
        # It answers again. What this call shows is not its speed, so it gets a time of its own.
        monkeypatch.setattr(
            query_mcp._tools, "query", lambda *args, **kw: query(*args, **{**kw, "timeout_s": 30})
        )
        assert run_query.run({"metrics": ["orders"]}, None).structured["verdict"] == "defined"

    monkeypatch.setattr(query_mcp, "serve", invoke)
    query_mcp.main(
        ["--path", str(shop.folder), "--typed", "--timeout-s", "0.8"],
        connection_factory=lambda: shop.connection,
    )


def test_preparation_cannot_dispatch_after_deadline(shop, monkeypatch):
    from semantic_rails import _connection
    from semantic_rails._connection_deadline import ConnectionDeadline

    expired = False
    sent = []
    prepare = _connection.WarehouseConnection._prepared
    clock = ConnectionDeadline.remaining.fget

    def slow_prepare(*args):
        nonlocal expired
        result = prepare(*args)
        expired = True
        return result

    def invoke(server, version, instructions, tools, *, typed):
        result = tools[2].run({"metrics": ["orders"]}, None).structured
        assert result["warehouse_error"]["kind"] == "timeout"
        assert expired and not sent

    monkeypatch.setattr(
        ConnectionDeadline, "remaining", property(lambda d: 0 if expired else clock(d))
    )
    monkeypatch.setattr(_connection.WarehouseConnection, "_prepared", slow_prepare)
    monkeypatch.setattr(_connection.WarehouseConnection, "_send", lambda *args: sent.append(1))
    monkeypatch.setattr(query_mcp, "serve", invoke)
    query_mcp.main(
        ["--path", str(shop.folder), "--typed"], connection_factory=lambda: shop.connection
    )


def test_managed_driver_uses_one_thread_and_recovers_from_start_failure(
    shop, monkeypatch, tmp_path
):
    import threading

    from semantic_rails import _connection
    from semantic_rails.query_mcp._serve import answer

    trace = []
    start = threading.Thread.start
    fail_once = True

    def start_thread(thread):
        nonlocal fail_once
        if fail_once and thread.name == "semantic-rails-connect":
            fail_once = False
            raise RuntimeError("thread unavailable")
        return start(thread)

    def record(function):
        def run(*args, **kwargs):
            trace.append((function.__name__, threading.get_ident()))
            return function(*args, **kwargs)

        return run

    def invoke(server, version, instructions, tools, *, typed):
        catalog, values, run_query, export = tools
        args = {"metrics": ["orders"]}
        answer(run_query, args, None, typed=True)
        assert not fail_once and not trace
        for tool, call in (
            (run_query, args),
            (values, {"name": "customer.tier"}),
            (export, {"call": args, "path": "orders.csv", "format": "csv"}),
        ):
            trace.clear()
            result = tool.run(call, None)
            assert not result.is_error and result.structured.get("warehouse_error") is None
            names, threads = zip(*trace, strict=True)
            assert names[0] == "open_adapter" and "_send" in names and names[-1] == "close"
            assert len(set(threads)) == 1

    monkeypatch.setattr(threading.Thread, "start", start_thread)
    monkeypatch.setattr(_connection, "open_adapter", record(_connection.open_adapter))
    for name in ("_send", "close"):
        monkeypatch.setattr(
            _connection.WarehouseConnection,
            name,
            record(getattr(_connection.WarehouseConnection, name)),
        )
    monkeypatch.setattr(query_mcp, "serve", invoke)
    query_mcp.main(
        ["--path", str(shop.folder), "--typed", "--export-dir", str(tmp_path)],
        connection_factory=lambda: shop.connection,
    )


def test_late_export_never_replaces_destination(shop, monkeypatch, tmp_path):
    from semantic_rails._connection_deadline import ConnectionDeadline
    from semantic_rails.query_mcp import _dataset

    output = tmp_path / "orders.csv"
    output.write_bytes(b"prior")
    export = _dataset.export
    clock = ConnectionDeadline.remaining.fget
    expired = False

    def finish(*args, **kwargs):
        nonlocal expired
        report = export(*args, **kwargs)
        assert report.path
        expired = True
        return report

    def invoke(server, version, instructions, tools, *, typed):
        result = tools[-1].run(
            {"call": {"metrics": ["orders"]}, "format": "csv", "path": output.name}, None
        )
        assert (
            result.structured["verdict"] == "failed" and "timed out" in result.structured["message"]
        )
        assert output.read_bytes() == b"prior"

    monkeypatch.setattr(_dataset, "export", finish)
    monkeypatch.setattr(
        ConnectionDeadline, "remaining", property(lambda d: 0 if expired else clock(d))
    )
    monkeypatch.setattr(query_mcp, "serve", invoke)
    query_mcp.main(
        ["--path", str(shop.folder), "--typed", "--export-dir", str(tmp_path)],
        connection_factory=lambda: shop.connection,
    )


def test_borrowed_executor_and_factory_keep_nested_call_deadlines(shop, monkeypatch):
    import time

    from semantic_rails import _connection
    from semantic_rails._connection_deadline import active_deadline

    nested = []
    send = _connection.WarehouseConnection._send

    def slow_managed_query(conn, prepared, bound, limits):
        if limits.get("statement_timeout_ms") is not None:
            time.sleep(0.04)
        return send(conn, prepared, bound, limits)

    class Executor:
        def execute(self, sql, params=()):
            if not nested:
                assert active_deadline.get() is None
                result = query(
                    shop.package,
                    {"metrics": ["orders"]},
                    connection=shop.connection,
                    timeout_s=0.005,
                )
                nested.append(result.warehouse_error.kind)
            cursor = db.execute(sql, params)
            return [
                dict(zip([c[0] for c in cursor.description], row, strict=True))
                for row in cursor.fetchall()
            ]

    def factory():
        assert active_deadline.get() is None
        return Executor()

    def invoke(server, version, instructions, tools, *, typed):
        result = tools[2].run({"metrics": ["orders"]}, None).structured
        assert result["verdict"] == "defined"
        assert nested == ["timeout"]

    monkeypatch.setattr(_connection.WarehouseConnection, "_send", slow_managed_query)
    monkeypatch.setattr(query_mcp, "serve", invoke)
    with duckdb.connect(shop.connection["path"], read_only=True) as db:
        query_mcp.main(["--path", str(shop.folder), "--typed"], connection_factory=factory)
