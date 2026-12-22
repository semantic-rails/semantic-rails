"""What each adapter sends beside a call's own statements, on stub drivers.

- The connection a call opened is its own: the session's time zone and statement timeout are sent
  when the statement before left others, and never put back.
- An adapter somebody else made and may go on using: every statement gives the session its own
  settings back, also after an error, or closes it.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from semantic_rails._connection import opened
from semantic_rails.db_parts.adbc import (
    _INTEGER_TABLES,
    POSTGRES_PROFILE,
    SNOWFLAKE_PROFILE,
    AdbcAdapter,
)
from semantic_rails.db_parts.databricks import DatabricksNativeAdapter
from semantic_rails.db_parts.snowflake import SnowflakeNativeAdapter
from semantic_rails.sql_ast import RenderedStatement
from semantic_rails.sql_preparation import PreparedQuery

OPENS = {
    "postgres": ("postgres", {"host": "h", "user": "u"}),
    "snowflake_adbc": ("snowflake", {"account": "a", "user": "u", "password": "p"}),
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


@pytest.mark.parametrize("statement", ["SELECT 1 AS a", "SELECT bad"])
@pytest.mark.parametrize("kind", OPENS)
def test_an_adapter_of_somebody_else_gets_its_settings_back(session, monkeypatch, kind, statement):
    monkeypatch.setattr(DatabricksNativeAdapter, "_connect_kwargs", lambda self: {})
    monkeypatch.setattr(AdbcAdapter, "_snowflake_connect_options", lambda self: {})
    adapter = {
        "postgres": lambda: AdbcAdapter({"host": "h", "user": "u"}, profile=POSTGRES_PROFILE),
        "snowflake_adbc": lambda: AdbcAdapter({}, profile=SNOWFLAKE_PROFILE),
        "snowflake_native": lambda: SnowflakeNativeAdapter(
            credentials={"account": "a", "user": "u", "token": "t"}
        ),
        "databricks": DatabricksNativeAdapter,
    }[kind]()
    before, after = {
        "postgres": (
            [
                "SELECT current_setting('TimeZone'), current_setting('statement_timeout')",
                ("SELECT set_config('statement_timeout', $1, false)", ("2000",)),
                ("SELECT set_config('TimeZone', $1, false)", ("America/Denver",)),
            ],
            [
                ("SELECT set_config('statement_timeout', $1, false)", ("29",)),
                ("SELECT set_config('TimeZone', $1, false)", ("Asia/Tokyo",)),
            ],
        ),
        "snowflake_adbc": (
            [
                "SHOW PARAMETERS LIKE 'TIMEZONE' IN SESSION",
                "SHOW PARAMETERS LIKE 'STATEMENT_TIMEOUT_IN_SECONDS' IN SESSION",
                "ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = 2",
                "ALTER SESSION SET TIMEZONE = 'America/Denver'",
            ],
            [
                "ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = 29",
                "ALTER SESSION SET TIMEZONE = 'Asia/Tokyo'",
            ],
        ),
        "snowflake_native": (
            [
                "show parameters like 'STATEMENT_TIMEOUT_IN_SECONDS' in session",
                "alter session set statement_timeout_in_seconds = 2",
            ],
            ["alter session set statement_timeout_in_seconds = 29"],
        ),
        "databricks": (["SET STATEMENT_TIMEOUT = 2"], ["RESET STATEMENT_TIMEOUT"]),
    }[kind]
    # which tables hold integers of another type; one may have been made since the last statement
    asked = [f"SELECT {_INTEGER_TABLES}"] if kind == "postgres" else []
    limits = {"statement_timeout_ms": 2000}
    if isinstance(adapter, AdbcAdapter):  # the others are sent no zone
        limits["time_zone"] = "America/Denver"
    adapter._connection()
    session.sent.clear()  # the login's own
    if "bad" not in statement:
        for _ in range(2):
            adapter.query_prepared(PreparedQuery(statement), limits=limits)
        assert session.sent == [*before, *asked, statement, *after] * 2 and not session.closed
        return
    with pytest.raises(Exception, match="failed"):
        adapter.query_prepared(PreparedQuery(statement), limits=limits)
    if isinstance(adapter, AdbcAdapter):  # closed: nobody can use it in the statement's settings
        assert session.sent == [*before, *asked, statement] and session.closed == 1
    else:
        assert session.sent == [*before, statement, *after] and not session.closed
