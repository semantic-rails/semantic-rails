"""The checks' time on each adapter, and a connection a failed check closed, on stub drivers.

A call with no `timeout_s` gives its page no limit. Each check is given what the checks' time has
left, through the timeout the adapter already sets for `timeout_s`. An adapter with no statement
timeout is given the same limit and ignores it: the engine stops waiting for its statement."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import Mock

import pytest

from semantic_rails import query
from semantic_rails.db_parts.adbc import AdbcAdapter
from semantic_rails.db_parts.clickhouse import ClickHouseAdapter
from semantic_rails.loader import load_package_texts

CALL = {"metrics": ["accounts"]}  # the page, its total and its column summaries


@pytest.fixture
def package_on(pigeon_texts):
    def load(warehouse):
        pigeon_texts["package.yml"] = f"package: pigeon\nwarehouse: {warehouse}\nschema: pigeon\n"
        return load_package_texts(pigeon_texts).package

    return load


def rowless_cursor(**kwargs) -> Mock:
    return Mock(
        description=[], fetchall=Mock(return_value=[]), fetchmany=Mock(return_value=[]), **kwargs
    )


def sent(cursor) -> list[str]:
    return [" ".join(call.args[0].split())[:60] for call in cursor.execute.call_args_list]


def test_snowflake_checks_run_under_the_session_statement_timeout(package_on, monkeypatch):
    cursor = rowless_cursor()
    cursor.fetchone.return_value = ("STATEMENT_TIMEOUT_IN_SECONDS", "172800")
    connection = Mock(_network_timeout=60, _socket_timeout=60)
    connection.cursor.return_value = cursor
    connector = SimpleNamespace(connect=Mock(return_value=connection))
    monkeypatch.setitem(sys.modules, "snowflake", SimpleNamespace(connector=connector))
    monkeypatch.setitem(sys.modules, "snowflake.connector", connector)
    out = query(
        package_on("snowflake"), CALL, connection={"account": "a", "user": "u", "token": "t"}
    )
    assert out.verdict == "defined" and out.not_measured == [], out.warehouse_error
    statements = sent(cursor)
    assert "COUNT(1)" in statements[0]  # the page, with nothing set before it
    assert statements[2] == "alter session set statement_timeout_in_seconds = 10"
    assert statements[4] == "alter session set statement_timeout_in_seconds = 172800"


def test_bigquery_checks_run_under_the_job_timeout(package_on, monkeypatch):
    client = Mock()
    client.query.return_value.result.return_value = []
    driver = SimpleNamespace(
        Client=Mock(return_value=client), QueryJobConfig=SimpleNamespace, ConnectionProperty=Mock()
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.bigquery.import_driver", lambda *args, **kw: driver
    )
    query(package_on("bigquery"), CALL, connection={"project": "example"})
    page, *checks = [
        call.kwargs["job_config"].job_timeout_ms for call in client.query.call_args_list
    ]
    assert page > 10_000 and checks and set(checks) == {10_000}


def test_databricks_checks_run_under_the_session_statement_timeout(package_on, monkeypatch):
    cursor = rowless_cursor()
    driver = Mock()
    driver.connect.return_value.cursor.return_value = cursor
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.import_driver", lambda *args, **kw: driver
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.DatabricksNativeAdapter._connect_kwargs",
        lambda self: {},
    )
    query(package_on("databricks"), CALL, connection={})
    statements = sent(cursor)
    assert "COUNT(1)" in statements[0]
    assert statements[1] == "SET STATEMENT_TIMEOUT = 10"
    assert statements[3] == "RESET STATEMENT_TIMEOUT"


class Waits(NamedTuple):
    connect: int
    read: int
    connect_timeout: int = 10
    read_timeout: int = 300


def test_clickhouse_checks_run_under_max_execution_time(package_on, monkeypatch):
    client = Mock(timeout=Waits(10, 300))
    client.query.return_value = SimpleNamespace(column_names=[], result_rows=[])

    def dialed(adapter):
        adapter._client = client
        return client

    monkeypatch.setattr(ClickHouseAdapter, "_client_handle", dialed)
    monkeypatch.setattr(ClickHouseAdapter, "close", lambda adapter: None)
    query(package_on("clickhouse"), CALL, connection={"host": "h", "user": "u"})
    page, *checks = [call.kwargs["settings"] for call in client.query.call_args_list]
    assert page is None and checks
    assert all(settings == {"max_execution_time": 10} for settings in checks)


class Postgres:
    """A PostgreSQL session behind the ADBC driver: it fails the statement `fails` matches, and from
    then on refuses everything, as an aborted transaction does."""

    def __init__(self, fails: str) -> None:
        self.fails, self.aborted, self.closed = fails, False, 0
        self.sent: list[tuple[str, object]] = []
        self.adbc_statement = Mock()

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, sql, parameters=None):
        if self.aborted:
            raise RuntimeError("current transaction is aborted, commands ignored")
        self.sent.append((sql, parameters))
        if self.fails in sql:
            self.aborted = True
            raise RuntimeError("division by zero of a secret")

    def fetchone(self):
        return ("UTC", "0")

    def close(self):
        self.closed += 1


def zeros(self, cursor, *_, **__):
    """One row of zeros, read with no pyarrow, which only one Python of CI has."""
    select = cursor.sent[-1][0].rpartition("\nFROM")[0].rpartition("SELECT\n")[2]
    names = [line.split('"')[1] for line in select.split("\n") if ' AS "' in line]
    return [dict.fromkeys(names, 0)]


def test_a_failed_check_on_postgres_ends_the_transaction_and_no_second_one_is_opened(
    package_on, monkeypatch
):
    session = Postgres(fails="_min")  # the column summaries: a check with checks before it
    driver = SimpleNamespace(connect=Mock(return_value=session))
    monkeypatch.setattr("semantic_rails.db_parts.adbc.import_driver", lambda *a, **k: driver)
    monkeypatch.setattr(AdbcAdapter, "_rows", zeros)
    package = package_on("postgres")
    out = query(package, CALL, connection={"host": "h", "user": "u"})
    assert out.rows == [[0]] and out.warehouse_error is None
    assert [(e.check, e.reason) for e in out.not_measured] == [
        ("column_summaries", "warehouse_error")
    ]
    timeouts = [p for sql, p in session.sent if "'statement_timeout', $1" in sql]
    assert timeouts[0] == ("10000",)  # set for the first check, never for the page

    session = Postgres(fails="WITH answer AS")  # the row count: the first check of this call
    driver.connect = Mock(return_value=session)
    call = {**CALL, "by": ["account.plan"], "limit": 1}
    out = query(package, call, connection={"host": "h", "user": "u"})
    assert out.rows == [[0, 0]] and out.verdict == "defined"
    reasons = {e.check: e.reason for e in out.not_measured}
    assert reasons.pop("rows_total") == "warehouse_error"
    assert reasons and set(reasons.values()) == {"connection_failed"}
    assert driver.connect.call_count == 1 and session.closed == 1
    assert "secret" not in out.model_dump_json()
