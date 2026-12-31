"""The time zone and the statement timeout of PostgreSQL's session, asked of a live server.

A call's statements run in its zone and are stopped at their own time, though the settings are sent
only when they differ; a cancel that never arrives is made good by the server's timeout. A session
that an executor holds may read a backslash in a text as an escape: a call's texts mean the same
there. Each test's name holds "postgres", since CI allows a skip only by that name."""

import time

import pytest

from semantic_rails import query
from semantic_rails._connection import StatementFailed, StatementLimited, opened
from semantic_rails.db_parts.adbc import AdbcAdapter
from semantic_rails.sql_ast import RenderedStatement
from semantic_rails.sql_preparation import PreparedQuery

# The other warehouses' cases are not collected, never skipped.
only_postgres = pytest.mark.parametrize("live_warehouse", ["postgres"], indirect=True)
SETTINGS = (
    "SELECT current_setting('TimeZone') AS zone, current_setting('statement_timeout') AS own_time"
)
SLOW = "SELECT 1 AS a FROM (SELECT pg_sleep(20)) AS s"


@pytest.fixture
def call(live_warehouse, shop_for, tmp_path):
    package = shop_for(tmp_path / "shop", "postgres", live_warehouse.schema)
    return lambda **given: opened(package, live_warehouse.connection, **given)


def rows(conn, sql, **limit):
    return conn.run(RenderedStatement(sql, ()), purpose="answer", **limit).rows


@only_postgres
def test_postgres_statements_of_a_call_run_in_its_zone_and_time(call, live_warehouse):
    def ran(**given):
        ((zone, own_time),) = rows(conn, SETTINGS, **given)
        amount, unit = own_time[:-2], own_time[-2:]
        return zone, float(amount) / 1000 if unit == "ms" else float(own_time[:-1])

    with call(timeout_s=30, time_zone="America/Denver") as conn:
        for _ in range(3):
            left = conn.time_left
            zone, own_time = ran()
            assert zone == "America/Denver" and left - 0.001 <= own_time <= left + 0.501
        assert ran(limit_s=2) == ran(limit_s=1.8) == ("America/Denver", 2.0)
        assert ran(limit_s=1) == ("America/Denver", 1.0)
        assert ran()[1] > 20  # a longer time again: never stopped early
        path = rows(conn, "SELECT current_setting('search_path') AS a")
        assert path == ((f'"{live_warehouse.schema}"',),)
        # a statement that names neither runs in the session's own
        (own,) = conn.adapter.query_prepared(PreparedQuery(SETTINGS))
    with call() as conn:
        assert conn.adapter.query_prepared(PreparedQuery(SETTINGS)) == [own]


@only_postgres
@pytest.mark.parametrize("cancel", ["arrives", "never arrives"])
def test_postgres_stops_a_statement_at_its_own_time(call, monkeypatch, cancel):
    if cancel == "never arrives":
        dbapi = pytest.importorskip("adbc_driver_manager.dbapi")
        monkeypatch.setattr(dbapi.Cursor, "adbc_cancel", lambda self: None)
    with call(timeout_s=30) as conn:
        assert rows(conn, "SELECT 1 AS a") == ((1,),)
        started = time.monotonic()
        with pytest.raises(StatementLimited):
            rows(conn, SLOW, limit_s=1)
        assert 0.9 < time.monotonic() - started < 2 and not conn.usable
    with call(timeout_s=1.5) as conn:
        assert rows(conn, "SELECT 1 AS a") == ((1,),)
        started = time.monotonic()
        with pytest.raises(StatementFailed) as stopped:
            rows(conn, SLOW)
        assert 1 < time.monotonic() - started < 2.6 and stopped.value.error.kind == "timeout"


@only_postgres
@pytest.mark.parametrize("setting", ["on", "off"])
def test_postgres_reads_a_text_as_written_in_the_session_of_an_executor(live_warehouse, setting):
    table, texts = f"notes_{setting}", ["it's", "C:\\temp\\new", "\\", "it\\'s", "\\' -- a note"]
    package = live_warehouse.build(
        graph="entities: []\n",
        models={"notes": f"table: {table}\ndimensions: [note]\nmeasures: {{notes: count()}}\n"},
        tables={table: ([("note", "text")], [(text,) for text in texts])},
    )
    adapter = AdbcAdapter({key: str(value) for key, value in live_warehouse.connection.items()})
    held = adapter._connection()

    class Embedder:
        def execute(self, sql, params=()):
            with held.cursor() as cursor:
                cursor.execute(sql)
                names = [column[0] for column in cursor.description]
                return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    try:
        with held.cursor() as cursor:
            cursor.executescript(f"SET standard_conforming_strings = {setting}")
        for text in texts:
            written = text.replace("'", "''")
            call = {"metrics": ["notes"], "where": [f"note = '{written}'"]}
            reply = query(package, call, connection=Embedder())
            assert reply.rows == [[1]], (text, reply.warehouse_error)
    finally:
        adapter.close()
