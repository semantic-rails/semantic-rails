"""The PostgreSQL session of a call after a statement of it fails, asked of a live server.

- A statement the server refuses is undone, and the next one runs in the same transaction: the
  same snapshot, time zone, time limit, search path and read-only session.
- After a statement that was stopped, a session that was ended, or an error the server gives no
  code for, the connection is closed and never dialed again.
- An executor's connection is the embedder's: the engine sends it the call's statements alone.
Each test's name holds "postgres", since CI allows a skip only by that name."""

from __future__ import annotations

import threading
import time

import pytest

from semantic_rails import check_package, query
from semantic_rails._connection import StatementFailed, StatementLimited, opened
from semantic_rails.db_parts.adbc import AdbcAdapter
from semantic_rails.sql_ast import RenderedStatement

# The other warehouses' cases are not collected, never skipped.
only_postgres = pytest.mark.parametrize("live_warehouse", ["postgres"], indirect=True)
SESSION = """SELECT (SELECT count(*) FROM seen) AS "rows",
  current_setting('TimeZone') AS "zone",
  current_setting('statement_timeout') AS "own_time",
  current_setting('transaction_isolation') AS "isolation",
  current_setting('transaction_read_only') AS "read_only",
  current_setting('standard_conforming_strings') AS "plain_strings",
  pg_backend_pid() AS "session"
"""
MODEL = """table: seen
keys: {id: primary visit}
dimensions: [note]
measures: {visits: count()}
"""


@pytest.fixture(scope="module")
def visits(live_warehouse):
    package = live_warehouse.build(
        graph="entities: [visit]",
        models={"seen": MODEL},
        tables={"seen": ([("id", "int"), ("note", "text")], [(1, "1"), (2, "soon")])},
    )
    return package


@pytest.fixture
def call(live_warehouse, visits):
    return lambda **given: opened(visits, live_warehouse.connection, **given)


def sent(conn, sql, **given):
    return conn.run(RenderedStatement(sql, ()), purpose="answer", **given).rows


@only_postgres
@pytest.mark.parametrize(
    ("refused", "code"),
    [
        ("SELECT 1 / 0 AS a", "22012"),
        ("SELECT id < 'x' AS a FROM seen", "22P02"),
        ("SELECT note < 5 AS a FROM seen", "42883"),
        ("SELECT nothing AS a FROM seen", "42703"),
        ("SELECT a FROM nowhere", "42P01"),
        ("SELECT (SELECT id FROM seen) AS a", "21000"),
        ("SELECT a FROM (SELECT 1) AS a FOR SHARE OF b", "42P01"),
        # the rows before the bad one are already on their way
        ("SELECT 1 / (400000 - g) AS a FROM generate_series(1, 900000) AS g", "22012"),
    ],
)
def test_postgres_goes_on_in_the_same_transaction_after_a_refused_statement(
    live_warehouse, call, refused, code
):
    with call(timeout_s=60, time_zone="America/Denver") as conn:
        ((*before, _, _, _, _, session),) = sent(conn, SESSION, limit_s=5)
        assert before == [2, "America/Denver"]
        live_warehouse.run(f"INSERT INTO {live_warehouse.schema}.seen VALUES (3, '3')")
        try:
            for _ in range(2):
                with pytest.raises(StatementFailed) as failed:
                    sent(conn, refused, limit_s=5)
                assert failed.value.error.code == code and conn.usable
                assert sent(conn, SESSION, limit_s=5) == (
                    (2, "America/Denver", "5s", "repeatable read", "on", "on", session),
                )
            with pytest.raises(StatementFailed, match="read-only transaction"):
                sent(conn, "SELECT 1 AS a INTO seen_again FROM seen")
        finally:
            live_warehouse.run(f"DELETE FROM {live_warehouse.schema}.seen WHERE id = 3")


def ended_by(live_warehouse, act):
    """Ask the server to end what the engine's session runs, from another session."""

    def work():
        for _ in range(100):
            time.sleep(0.05)
            found = live_warehouse.run(
                f"SELECT {act}(pid) FROM pg_stat_activity WHERE state = 'active' "
                "AND query LIKE '%pg_sleep(17)%' AND pid <> pg_backend_pid()"
            )
            if found:
                return

    threading.Thread(target=work, daemon=True).start()


@only_postgres
@pytest.mark.parametrize("act", ["pg_cancel_backend", "pg_terminate_backend"])
def test_postgres_drops_a_session_somebody_else_stopped(live_warehouse, call, act):
    with call() as conn:
        assert sent(conn, "SELECT 1 AS a") == ((1,),)
        ended_by(live_warehouse, act)
        with pytest.raises(StatementFailed):
            sent(conn, "SELECT 1 AS a FROM (SELECT pg_sleep(17)) AS s")
        assert not conn.usable
        with pytest.raises(StatementFailed, match="never a second"):
            sent(conn, "SELECT 1 AS a")


@only_postgres
def test_postgres_drops_a_session_after_its_own_time_or_a_refusal_of_its_rows(call):
    with call() as conn:
        with pytest.raises(StatementLimited):
            sent(conn, "SELECT 1 AS a FROM (SELECT pg_sleep(17)) AS s", limit_s=0.5)
        assert not conn.usable
    with call() as conn:  # refused by the engine with the rows still to come
        with pytest.raises(StatementFailed, match="array type"):
            sent(conn, "SELECT ARRAY[g] AS a FROM generate_series(1, 900000) AS g")
        assert not conn.usable


@only_postgres
def test_postgres_package_checks_after_a_refused_one_run_in_one_session(
    live_warehouse, monkeypatch
):
    """`guest_no` holds a text that is no number, so the server refuses the check of its link; the
    check of the next link is still measured."""
    package = live_warehouse.build(
        graph="entities: [guest, room, stay]\nlinks:\n  stay -> guest: stays\n  stay -> room: stays\n",
        models={
            "guests": "table: guests\nkeys: {id: primary guest}\nmeasures: {guests: count()}\n",
            "rooms": "table: rooms\nkeys: {id: primary room}\nmeasures: {rooms: count()}\n",
            "stays": "table: stays\n"
            "keys: {id: primary stay, guest_id: foreign guest, room_id: foreign room}\n"
            "derived: {guest_id: \"cast(guest_no, 'integer')\"}\nmeasures: {stays: count()}\n",
        },
        tables={
            "guests": ([("id", "int")], [(1,)]),
            "rooms": ([("id", "int")], [(7,)]),
            "stays": (
                [("id", "int"), ("guest_no", "text"), ("room_id", "int")],
                [(1, "1", 7), (2, "soon", 7)],
            ),
        },
    )
    connect, sessions = AdbcAdapter._connection, set()

    def connected(self):
        sessions.add(id(self))
        return connect(self)

    monkeypatch.setattr(AdbcAdapter, "_connection", connected)
    report = check_package(package, live=True, connection=live_warehouse.connection)
    ended = [(item.check, item.status) for item in report.live.items]
    refused = [i for i, (_, status) in enumerate(ended) if status == "failed"]
    assert refused and "ok" in [status for _, status in ended[refused[0] :]], ended
    for place in refused:
        assert "invalid input syntax" in report.live.items[place].warehouse_error.message
    assert len(sessions) == 1


@only_postgres
def test_postgres_statements_of_an_executor_are_the_calls_alone(
    live_warehouse, visits, monkeypatch
):
    """The embedder's session keeps its settings and its open transaction, aborted by the error
    as PostgreSQL leaves it, until the embedder ends it."""
    options = {k: str(v) for k, v in live_warehouse.connection.items()}
    adapter = AdbcAdapter(options)
    held = adapter._connection()
    texts = []

    class Embedder:
        supports_parameters = True

        def execute(self, sql, params=()):
            texts.append(sql)
            with held.cursor() as cursor:
                cursor.execute(sql, tuple(params) or None)
                names = [column[0] for column in cursor.description]
                return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def asked(sql):
        with held.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchall()

    try:
        with held.cursor() as cursor:
            cursor.executescript("SET TIME ZONE 'Asia/Tokyo'; ")
            cursor.executescript("BEGIN")
        assert query(visits, {"metrics": ["visits"]}, connection=Embedder()).rows == [[2]]
        texts.clear()
        failed = query(
            visits, {"metrics": ["visits"], "where": ["note < 5"]}, connection=Embedder()
        )
        assert failed.verdict == "failed" and failed.warehouse_error.message
        assert texts and all(text.lstrip().startswith(("SELECT", "WITH")) for text in texts)
        with pytest.raises(Exception, match="current transaction is aborted"):
            asked("SELECT 1")
        with held.cursor() as cursor:
            cursor.executescript("ROLLBACK")
        assert asked("SELECT current_setting('TimeZone')") == [("Asia/Tokyo",)]
    finally:
        adapter.close()
