"""What each adapter sends beside a call's own statements, on stub drivers.

The connection a call opened is its own: the session's time zone and statement timeout are sent
when the statement before left others, and never put back.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from semantic_rails._connection import opened
from semantic_rails.db_parts.adbc import (
    _INTEGER_TABLES,
    AdbcAdapter,
)
from semantic_rails.sql_ast import RenderedStatement
from semantic_rails.sql_preparation import PreparedQuery

OPENS = {
    "postgres": ("postgres", {"host": "h", "user": "u"}),
    "snowflake_adbc": (
        "snowflake",
        {"account": "a", "user": "u", "password": "p", "use_high_precision": True},
    ),
    "snowflake_native": ("snowflake", {"account": "a", "user": "u", "token": "t"}),
    "databricks": ("databricks", {"host": "h", "http_path": "p", "token": "t"}),
}
# What a session is sent to give a statement a zone and 30 s, then 2 s, then its own again.
SET = {
    "postgres": [
        (
            "SELECT set_config('search_path', $1, false), set_config('TIMEZONE', $2, false), "
            f"set_config('statement_timeout', $3, false), {_INTEGER_TABLES}",  # asked once
            ('"shop"', "America/Denver", "30000"),
        ),
        ("SELECT set_config('statement_timeout', $1, false)", ("2000",)),
        (
            "SELECT set_config('TIMEZONE', NULL, false), "
            "set_config('statement_timeout', NULL, false)",
            None,
        ),
    ],
    "snowflake_adbc": [
        "ALTER SESSION SET TIMEZONE = 'America/Denver' STATEMENT_TIMEOUT_IN_SECONDS = 30",
        "ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = 2",
        "ALTER SESSION UNSET TIMEZONE, STATEMENT_TIMEOUT_IN_SECONDS",
    ],
    "snowflake_native": [
        "alter session set statement_timeout_in_seconds = 30",
        "alter session set statement_timeout_in_seconds = 2",
        "alter session unset statement_timeout_in_seconds",
    ],
    "databricks": [
        "SET STATEMENT_TIMEOUT = 30",
        "SET STATEMENT_TIMEOUT = 2",
        "RESET STATEMENT_TIMEOUT",
    ],
}


class Session:
    """A driver's connection. Its own zone is Asia/Tokyo and its own timeout 29; a statement that
    holds `bad` fails."""

    _network_timeout = _socket_timeout = 60

    def __init__(self):
        self.sent, self.closed = [], 0

    def cursor(self):
        return Cursor(self.sent)

    def close(self):
        self.closed += 1


class Cursor:
    description = [("a",)]
    adbc_statement = SimpleNamespace(set_options=lambda **_: None)

    def __init__(self, sent):
        self.sent = sent

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, sql, parameters=None):
        sql = sql.partition("\n/*")[0]  # less any comment after the statement
        self.sent.append(
            sql if parameters is None and "set_config" not in sql else (sql, parameters)
        )
        if "bad" in sql:
            raise RuntimeError("no")

    def executescript(self, sql):
        self.sent.append(sql)

    def fetchone(self):
        if _INTEGER_TABLES in str(self.sent[-1]) or _INTEGER_TABLES in self.sent[-1][0]:
            return (None,)
        if "current_setting" in str(self.sent[-1]):
            return ("Asia/Tokyo", "29")
        return ("TIMEZONE", "Asia/Tokyo") if "TIMEZONE" in self.sent[-1] else ("TIMEOUT", "29")

    def fetchall(self):
        return [(1,)]

    def close(self):
        return None


@pytest.fixture
def session(monkeypatch):
    made = Session()
    driver = SimpleNamespace(connect=lambda *args, **kwargs: made)
    for module in ("adbc", "databricks"):
        monkeypatch.setattr(
            f"semantic_rails.db_parts.{module}.import_driver", lambda *a, **k: driver
        )
    monkeypatch.setitem(sys.modules, "snowflake", SimpleNamespace(connector=driver))
    monkeypatch.setitem(sys.modules, "snowflake.connector", driver)
    zones = made.zones = []  # the zone each statement's rows are read in
    monkeypatch.setattr(
        AdbcAdapter,
        "_rows",
        lambda self, cursor, limits, zone, **_: zones.append(zone) or [{"a": 1}],
    )
    return made


@pytest.mark.parametrize("kind", OPENS)
def test_a_call_sends_only_the_settings_that_differ(session, kind):
    warehouse, connection = OPENS[kind]
    package = SimpleNamespace(warehouse=warehouse, schema="shop", root="", connection=None)
    one = "SELECT 1 AS a"
    with opened(package, connection, timeout_s=30, time_zone="America/Denver") as conn:
        session.sent.clear()  # the login's own
        for limit in (None, None, None, 2, 2):
            ran = conn.run(RenderedStatement(one, ()), purpose="answer", limit_s=limit)
            assert ran.rows == ((1,),)
        first, second, own = SET[kind]
        assert session.sent == [first, *[one] * 3, second, *[one] * 2]
        session.sent.clear()
        # a statement with neither, as the bare adapter may be sent, runs in the session's own
        conn.adapter.query_prepared(PreparedQuery(one))
        assert session.sent[0] == own and session.sent[-1] == one
        session.sent.clear()
    assert session.sent == [] and session.closed == 1
    if session.zones:  # the ADBC paths read their rows in the statement's zone
        assert session.zones == ["America/Denver"] * 5 + ["Asia/Tokyo"]
