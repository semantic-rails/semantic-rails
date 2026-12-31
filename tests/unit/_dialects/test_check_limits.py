"""The checks' time on each adapter, and a connection a failed check closed, on stub drivers.

A call with no `timeout_s` gives its page no limit. Each check is given what the checks' time has
left, through the timeout the adapter already sets for `timeout_s`. An adapter with no statement
timeout is given the same limit and ignores it: the engine stops waiting for its statement."""

from __future__ import annotations

import sys
import threading
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import Mock

import pytest

from semantic_rails import _answer, _connection, query
from semantic_rails import _connection_adapters as adapters
from semantic_rails.db_parts.adbc import AdbcAdapter
from semantic_rails.db_parts.clickhouse import ClickHouseAdapter
from semantic_rails.db_parts.databricks import DatabricksNativeAdapter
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
    assert statements[1] == "alter session set statement_timeout_in_seconds = 10"
    assert len(statements) == 4 and "session" not in "".join(statements[2:])  # set once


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
    assert len(statements) == 4 and "TIMEOUT" not in "".join(statements[2:])  # set once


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


@pytest.mark.parametrize(
    ("asks", "why"),
    [
        (True, "statement did not stop when asked"),
        (False, "adapter cannot cancel a running statement"),  # as on MotherDuck
    ],
)
def test_a_reply_that_stops_waiting_says_whether_the_statement_was_asked_to_stop(
    package_on, monkeypatch, asks, why
):
    monkeypatch.setattr(DatabricksNativeAdapter, "supports_statement_timeout", asks)
    monkeypatch.setattr(_connection, "_GRACE_S", 0.01)
    ended = threading.Event()
    cursor = Mock(execute=Mock(side_effect=lambda *_: ended.wait(5)))

    def connect(adapter):
        adapter._conn = Mock(cursor=Mock(return_value=cursor))

    monkeypatch.setattr(adapters, "_connect_now", connect)
    out = query(package_on("databricks"), CALL, connection={}, timeout_s=0.01)
    ended.set()
    assert out.verdict == "failed" and out.warehouse_error.kind == "timeout"
    assert out.warehouse_error.message.endswith(
        f"(0.01 s) and the databricks {why}; the call stopped waiting for it, and the warehouse "
        "may still finish it."
    )


class Refused(Exception):
    """The driver's error for a statement the server refused."""

    def __init__(self, code):
        super().__init__("division by zero of a secret")
        self.sqlstate = code


class Postgres:
    """A PostgreSQL session behind the ADBC driver. It fails the statement `fails` matches, after
    `meanwhile`, and refuses everything from then on, as an aborted transaction does, until it is
    rolled back to the savepoint; `rolls_back` false refuses that too."""

    def __init__(self, fails, code="22012", rolls_back=True, meanwhile=lambda: None):
        self.fails, self.code, self.rolls_back = fails, code, rolls_back
        self.meanwhile, self.aborted, self.closed = meanwhile, False, 0
        self.sent: list[tuple[str, object]] = []
        self.adbc_statement = Mock()
        self.stopped = threading.Event()

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def adbc_cancel(self):
        self.stopped.set()

    def execute(self, sql, parameters=None):
        if sql.startswith("ROLLBACK") and self.rolls_back:
            self.aborted = False
        elif self.aborted:
            raise RuntimeError("current transaction is aborted, commands ignored")
        self.sent.append((sql, parameters))
        if self.fails in sql:
            self.meanwhile()
            self.aborted = True
            raise Refused(self.code)

    executescript = execute

    def fetchone(self):
        return (None,)  # no table holds a type the driver returns as an integer

    def close(self):
        self.closed += 1


def zeros(self, cursor, *_, **__):
    """One row of zeros, read with no pyarrow, which only one Python of CI has."""
    select = cursor.sent[-1][0].rpartition("\nFROM")[0].rpartition("SELECT\n")[2]
    names = [line.split('"')[1] for line in select.split("\n") if ' AS "' in line]
    return [dict.fromkeys(names, 0)]


@pytest.fixture
def asked(package_on, monkeypatch):
    """The reply of a call of a page and its checks on a session, and how often it was dialed."""

    def ask(session):
        driver = SimpleNamespace(connect=Mock(return_value=session))
        monkeypatch.setattr("semantic_rails.db_parts.adbc.import_driver", lambda *a, **k: driver)
        monkeypatch.setattr(AdbcAdapter, "_rows", zeros)
        call = {**CALL, "by": ["account.plan"], "limit": 1}
        out = query(package_on("postgres"), call, connection={"host": "h", "user": "u"})
        assert out.rows == [[0, 0]] and out.verdict == "defined" and out.warehouse_error is None
        assert "secret" not in out.model_dump_json()
        assert driver.connect.call_count == session.closed == 1
        return {entry.check: entry.reason for entry in out.not_measured}

    return ask


ROW_COUNT = "semantic-rails: rows_total"  # the first check of the call, by its mark


def test_the_checks_after_one_postgres_refuses_run_with_their_settings_sent_again(asked):
    session = Postgres(fails=ROW_COUNT)
    assert asked(session) == {"rows_total": "warehouse_error"}
    texts = [sql for sql, _ in session.sent]
    undone = texts.index("ROLLBACK TO SAVEPOINT call_start")
    assert ROW_COUNT in texts[undone - 1] and texts.count(texts[undone]) == 1
    # what the rollback took back: the search path, the zone and the checks' time
    settings, (path, zone, milliseconds) = session.sent[undone + 1]
    assert settings.count("set_config(") == 3 and (path, zone) == ('"pigeon"', "UTC")
    assert 0 < int(milliseconds) <= 10_000  # what is left of it
    assert not any("search_path" in text for text in texts[undone + 2 :])


@pytest.mark.parametrize(
    "session",
    [
        Postgres(fails=ROW_COUNT, code=None),
        Postgres(fails=ROW_COUNT, code="57014"),  # cancelled
        Postgres(fails=ROW_COUNT, code="57P01"),  # the server is going away
        Postgres(fails=ROW_COUNT, code="XX000"),
        Postgres(fails=ROW_COUNT, rolls_back=False),
    ],
    ids=["no code", "cancelled", "shutdown", "internal", "not undone"],
)
def test_a_postgres_session_in_any_doubt_is_closed_and_never_dialed_again(asked, session):
    reasons = asked(session)
    assert reasons.pop("rows_total") == "warehouse_error"
    assert reasons and set(reasons.values()) == {"connection_failed"}


def test_a_postgres_session_a_cancel_may_still_reach_is_closed(asked, monkeypatch):
    """The server refused the statement just as its time ran out and the cancel went out."""
    monkeypatch.setattr(_answer, "_CHECKS_S", 0.05)
    session = Postgres(fails=ROW_COUNT, meanwhile=lambda: session.stopped.wait(5))
    assert set(asked(session).values()) == {"out_of_time"}
    assert "ROLLBACK TO SAVEPOINT call_start" not in [sql for sql, _ in session.sent]
