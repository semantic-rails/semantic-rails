"""The rows of the `unmatched` statements kept while a DuckDB file is unchanged
(`SEMANTIC_RAILS_READ_ONCE=checks`): every reply is the one the call gives without the switch, but
that a statement the call did not send is in `sql_remembered` and not in `sql_also`, and the
statement is sent whenever its rows could be others by now.

Each test counts the statements sent, so a switch that did nothing, or one that kept what it must
not, fails here.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import threading
from contextlib import closing
from dataclasses import fields, is_dataclass, replace
from decimal import Decimal
from itertools import product
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest

from semantic_rails import (
    CallerView,
    RowCondition,
    _connection_adapters,
    _kept_checks,
    load_package,
    query,
    render_text,
    sql_ast,
)
from semantic_rails._answer import Unreadable
from semantic_rails._connection import ConnectionPlan, WarehouseConnection, opened
from semantic_rails._kept_checks import SWITCH, file_state, is_open
from semantic_rails._warehouse_errors import StatementFailed, StatementLimited, warehouse_error
from semantic_rails.query_mcp._tools import Operator
from semantic_rails.sql_ast import (
    SqlCall,
    SqlField,
    SqlIdentifier,
    SqlJoin,
    SqlSelect,
    SqlTableRef,
)

GRAPH = "entities: [sale, client]\nlinks:\n  sale -> client: sales\n"
MODELS = {
    "sales": """\
table: sales
keys:
  sale_id: primary sale
  client_id: foreign client
clocks: [sold_at]
dimensions: [channel]
derived: {age: "date_diff('day', sold_at, now())"}
measures:
  sales: count()
  lately: count() where age > 0
""",
    "clients": "table: clients\nkeys:\n  client_id: primary client\ndimensions: [city]\n",
}
# client 9 has no row: one sale of channel 1 and two of channel 2 match nothing
SALES = [(1, 1, 1), (2, 9, 1), (3, 9, 2), (4, 9, 2), (5, 2, 2)]
TABLES = {
    "sales": (
        [("sale_id", "int"), ("client_id", "int"), ("channel", "int"), ("sold_at", "timestamp")],
        [(*sale, "2026-01-05 10:00:00") for sale in SALES],
    ),
    "clients": ([("client_id", "int"), ("city", "text")], [(1, "Oslo"), (2, "Lima")]),
}
NOW = "2026-02-03T12:00:00Z"
CALL = {"metrics": ["sales"], "by": ["client.city"], "time": {"now": NOW}}
ANOTHER_SALE = "INSERT INTO shop.sales VALUES (6, 9, 1, '2026-01-05 10:00:00')"
WRITER = """
import duckdb, os, sys
db = duckdb.connect(sys.argv[1])
db.execute(sys.argv[2])
if sys.argv[3] == "stop":
    os._exit(0)  # as a process that is stopped: what it wrote stays in the log beside the file
db.close()
"""


def write(path, sql=ANOTHER_SALE, ends="close"):
    subprocess.run([sys.executable, "-c", WRITER, str(path), sql, ends], check=True, timeout=60)


@pytest.fixture
def shop(duckdb_built, tmp_path):
    return duckdb_built(tmp_path / "built", graph=GRAPH, models=MODELS, tables=TABLES)


@pytest.fixture
def path(shop):
    return Path(shop.connection["path"])


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """Nothing held, and a file kept at once: the tests of the two seconds ask for them."""
    _kept_checks._held.clear()
    _kept_checks._tables.clear()
    monkeypatch.setattr(_kept_checks, "_SETTLED_NS", 0)


class Sent(list):
    """The purpose of each statement sent, and in `texts` what each one said."""

    def __init__(self):
        super().__init__()
        self.texts: list[str] = []

    def clear(self):
        super().clear()
        self.texts.clear()


@pytest.fixture
def sent(monkeypatch):
    out = Sent()
    run = WarehouseConnection.run

    def counted(self, statement, *args, **kwargs):
        out.append(kwargs["purpose"])
        out.texts.append(statement.sql)
        return run(self, statement, *args, **kwargs)

    monkeypatch.setattr(WarehouseConnection, "run", counted)
    return out


@pytest.fixture
def ask(shop, sent, monkeypatch):
    """Asks with the switch and without, holds the two replies equal but for where a statement that
    was not sent is listed, and gives the reply and how many `unmatched` statements the switch
    sent."""

    def asked(call=CALL, package=None, at=None, **more):
        found = []
        for switch in ("", "checks"):
            monkeypatch.setenv(SWITCH, switch)
            sent.clear()
            connection = shop.connection if at is None else {"path": str(at)}
            found.append(query(package or shop.package, call, connection=connection, **more))
        plain, kept = (json.loads(reply.model_dump_json()) for reply in found)
        ran, remembered = kept["sql_also"] or [], kept.pop("sql_remembered", [])
        if kept["verdict"] != "failed":  # a failed reply lists what the call would have sent
            assert all(entry["sql"] in sent.texts for entry in ran)
        assert not any(entry["sql"] in sent.texts for entry in remembered)
        assert "sql_remembered" not in plain
        if remembered:  # the same statements in the same order, told apart by whether they ran
            assert {entry["for"] for entry in remembered} == {"unmatched"}
            assert ran == [entry for entry in plain["sql_also"] if entry not in remembered]
            assert remembered == [entry for entry in plain["sql_also"] if entry not in ran]
            kept["sql_also"] = plain["sql_also"]
        assert kept == plain
        return found[1], sent.count("unmatched")

    return asked


def unmatched(reply) -> int:
    return sum(entry.rows or 0 for entry in reply.unmatched)


def view(value, where="channel = :t"):
    return CallerView(row_conditions={"sale": RowCondition(where=where, params={"t": value})})


# ---------------------------------------------------------------- what is spared
@pytest.mark.parametrize(
    "call",
    [
        CALL,
        {**CALL, "where": ["client.city != 'Lima'"]},
        {**CALL, "for": ["client with sales > 0"]},
        {**CALL, "time": {"from": "2026-01", "to": "2026-02", "grain": "month", "now": NOW}},
        {**CALL, "include_empty": True},
        {**CALL, "for": ["client with any(sale).channel = 2"]},
        {**CALL, "metrics": ["sales", {"top": "max(client.city)"}]},
    ],
)
def test_the_statement_is_sent_once_and_the_reply_stays_the_same(ask, call):
    reply, first = ask(call)
    again, second = ask(call)
    assert first > 0 and second == 0
    assert again.model_dump(exclude={"sql_also", "sql_remembered"}) == reply.model_dump(
        exclude={"sql_also", "sql_remembered"}
    )
    assert len(again.sql_remembered) == first and not reply.sql_remembered


# ---------------------------------------------------------------- what the reply says ran
def test_a_remembered_statement_is_never_among_those_that_ran(shop, sent, monkeypatch):
    """`sql_also` is the record of what a call sent, so each call is held to what was sent."""
    monkeypatch.setenv(SWITCH, "checks")
    replies = []
    for _ in range(3):
        sent.clear()
        reply = query(shop.package, CALL, connection=shop.connection)
        assert sorted([reply.sql, *(other.sql for other in reply.sql_also)]) == sorted(
            [reply.sql, *(t for p, t in zip(sent, sent.texts, strict=True) if p != "answer")]
        )
        replies.append(reply)
    first, *later = replies
    (counted,) = [other for other in first.sql_also if other.for_ == "unmatched"]
    assert "sql_remembered" not in first.model_dump()
    for reply in later:
        assert "unmatched" not in [other.for_ for other in reply.sql_also]
        assert reply.sql_remembered == [counted] and unmatched(reply) == 3
        assert reply.model_dump(mode="json")["sql_remembered"] == [
            {"for": "unmatched", "sql": counted.sql}
        ]
    said = render_text(later[0], include=["sql"])
    assert "SQL (unmatched), not run by this call, which used the rows held:\n" in said
    assert "SQL (unmatched):" not in said
    assert "SQL (unmatched):" in render_text(first, include=["sql"])


def test_a_call_that_fails_after_it_used_held_rows_says_so(shop, sent, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    query(shop.package, CALL, connection=shop.connection)
    sent.clear()

    def unreadable(self, columns):
        if self.ran is not None:
            raise Unreadable

    monkeypatch.setattr("semantic_rails._answer._Read.page_rows", unreadable)
    reply = query(shop.package, CALL, connection=shop.connection)
    assert reply.verdict == "failed" and "unmatched" not in sent
    assert "unmatched" not in [other.for_ for other in reply.sql_also]
    assert [other.for_ for other in reply.sql_remembered] == ["unmatched"]


def test_a_dry_run_lists_the_statement_as_one_a_run_would_send(shop, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    query(shop.package, CALL, connection=shop.connection)
    dry = query(shop.package, CALL, connection=shop.connection, dry_run=True)
    assert "unmatched" in [other.for_ for other in dry.sql_also] and not dry.sql_remembered


@pytest.mark.parametrize("value", [None, "", "on", "groups", "Checks", "1"])
def test_any_other_value_is_off(shop, sent, monkeypatch, value):
    if value is None:
        monkeypatch.delenv(SWITCH, raising=False)
    else:
        monkeypatch.setenv(SWITCH, value)
    for _ in range(2):
        query(shop.package, CALL, connection=shop.connection)
    assert sent.count("unmatched") == 2 and not _kept_checks._held._rows


def test_the_switch_is_read_on_every_call(shop, sent, monkeypatch):
    for value in ("checks", "checks", "", "checks"):
        monkeypatch.setenv(SWITCH, value)
        query(shop.package, CALL, connection=shop.connection)
    assert sent.count("unmatched") == 2


# ---------------------------------------------------------------- two callers
def test_callers_with_different_row_conditions_share_no_count(ask):
    assert [unmatched(ask()[0]), ask()[1]] == [3, 0]
    for value, hidden in ((1, 1), (2, 2), (3, 0)):
        reply, times = ask(caller_view=view(value))
        assert (unmatched(reply), times) == (hidden, 1)
        assert ask(caller_view=view(value))[1] == 0
    assert ask(caller_view=view(1, "channel != :t"))[1] == 1


@pytest.mark.parametrize("sees_sql", [False, True], ids=["no sql", "sql"])
def test_a_caller_who_sees_no_sql_is_told_the_same(ask, sees_sql):
    of = CallerView(row_conditions=view(1).row_conditions, sees_sql=sees_sql)
    assert [ask(caller_view=of)[1], ask(caller_view=of)[1]] == [1, 0]
    reply = ask(caller_view=of)[0]  # without SQL it isn't even said that something was held
    assert ("sql_remembered" in reply.model_dump()) is sees_sql
    assert "sql_remembered" not in reply.null_reasons


def test_values_equal_in_python_are_told_apart_by_their_type():
    same = [1, 1.0, True, "1", Decimal(1), Decimal("1.0"), "True"]
    days = [dt.date(2026, 1, 1), dt.datetime(2026, 1, 1), "2026-01-01"]
    keys = {_kept_checks._key(("f",), "SELECT ?", [value], "UTC") for value in same + days}
    assert len(keys) == len(same + days)
    pairs = [["a", "b"], ["b", "a"], ["a, b"], ["a', 'b"]]
    assert len({_kept_checks._key(("f",), "SELECT ?", p, "UTC") for p in pairs}) == len(pairs)


def test_a_value_of_another_type_is_not_answered_from_what_is_held(ask):
    assert unmatched(ask(caller_view=view(1))[0]) == 1
    for value, verdict, sends in (
        ("1", "defined", 1),
        (True, "not_available", 0),
        (1.0, "invalid_request", 0),
        (Decimal(1), "invalid_request", 0),
    ):
        reply, times = ask(caller_view=view(value))  # held equal to the reply without the switch
        assert (reply.verdict, times) == (verdict, sends)


def test_the_state_the_text_and_the_time_zone_are_in_the_key():
    def key(state="f", sql="SELECT 1", zone="UTC"):
        return _kept_checks._key((state,), sql, [], zone)

    assert len({key(), key("g"), key(sql="SELECT 2"), key(zone="Asia/Tokyo")}) == 4


@pytest.mark.parametrize(
    "more",
    [
        {"include_empty": True},
        {"for": ["client with sales > 0"]},
        {"for": ["client with any(sale).channel > 0"]},
    ],
)
def test_the_members_a_caller_may_see_are_counted_for_each_caller(ask, more):
    call = {**CALL, **more}
    reply, plain = ask(call)
    assert plain > 0 and ask(call)[1] == 0
    for city in ("Oslo", "Lima"):
        condition = RowCondition(where="city = :c", params={"c": city})
        of = CallerView(row_conditions={"client": condition})
        seen, times = ask(call, caller_view=of)
        assert (seen.verdict, times) == ("defined", plain) and seen.rows != reply.rows
        assert ask(call, caller_view=of)[1] == 0


def test_the_covered_days_of_a_loads_table(ask, shop, path):
    """The loads table is read on every call, and the days it gives are in the statement."""

    def through(day):
        rows = f"SELECT 'sales' AS name, DATE '2026-01-01' AS a, DATE '{day}' AS b"
        write(path, f"CREATE OR REPLACE TABLE shop.loads AS {rows}")

    declared = "loads: {table: loads, name: name, from: a, through: b}\n"
    config, model = shop.folder / "package.yml", shop.folder / "models" / "sales.yml"
    config.write_text(config.read_text() + declared)
    model.write_text(model.read_text().replace("table: sales\n", "table: sales\nas_of: loads\n"))
    package = load_package(shop.folder)
    call = {**CALL, "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "month"}}
    call["time"]["now"] = NOW
    for day in ("2026-01-31", "2026-01-10"):
        through(day)
        reply, first = ask(call, package)
        assert reply.verdict == "defined" and first > 0
        assert str(reply.time.coverage_through) == day
        again, second = ask(call, package)
        assert second == 0 and "coverage" in [other.for_ for other in again.sql_also]


def test_packages_in_two_time_zones_share_no_count(ask, shop):
    assert [ask()[1], ask()[1]] == [1, 0]
    config = shop.folder / "package.yml"
    config.write_text(config.read_text().replace("UTC", "Asia/Tokyo"))
    package = load_package(shop.folder)
    assert [ask(package=package)[1], ask(package=package)[1]] == [1, 0]


# ---------------------------------------------------------------- the file changes
@pytest.mark.parametrize("ends", ["close", "stop"])
def test_another_process_writes_the_file(ask, path, ends):
    assert unmatched(ask()[0]) == 3 and ask()[1] == 0
    write(path, ends=ends)
    assert Path(f"{path}.wal").exists() is (ends == "stop")
    reply, times = ask()
    assert (unmatched(reply), times) == (4, 1)


@pytest.fixture
def other(duckdb_built, path, tmp_path):
    """A file of the same size in which sale 1 matches nothing either."""
    columns, rows = TABLES["sales"]
    tables = {**TABLES, "sales": (columns, [(1, 9, *rows[0][2:]), *rows[1:]])}
    built = duckdb_built(tmp_path / "other", graph=GRAPH, models=MODELS, tables=tables)
    found = Path(built.connection["path"])
    assert found.stat().st_size == path.stat().st_size
    return found


@pytest.mark.parametrize("way", ["renamed over", "copied over"])
def test_another_file_of_the_same_size_and_times(ask, path, other, way):
    assert unmatched(ask()[0]) == 3 and ask()[1] == 0
    was = path.stat()
    if way == "renamed over":
        other.replace(path)
    else:
        shutil.copyfile(other, path)
    os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
    now = path.stat()
    assert (now.st_size, now.st_mtime_ns) == (was.st_size, was.st_mtime_ns)
    reply, times = ask()
    assert (unmatched(reply), times) == (4, 1)


@pytest.mark.parametrize(
    ("age", "settled"), [(-1, False), (1_999_999_999, False), (2_000_000_000, True)]
)
def test_a_file_changed_less_than_two_seconds_ago_or_in_the_future(monkeypatch, age, settled):
    monkeypatch.undo()  # the real two seconds
    state = ("f", "f", (1, 1, 1, 100, 700), None, (1, 2, 1, 900, 300))
    monkeypatch.setattr(_kept_checks.time, "time_ns", lambda: 900 + age)
    assert _kept_checks._settled(state) is settled


def test_two_changes_within_a_second(ask, path, monkeypatch):
    monkeypatch.setattr(_kept_checks, "_SETTLED_NS", 2_000_000_000)
    for expected in (4, 5):
        write(path)
        assert [ask()[1], ask()[1]] == [1, 1] and not _kept_checks._held._rows
        assert unmatched(ask()[0]) == expected


@pytest.mark.parametrize("moment", ["before", "after"])
def test_the_file_changes_as_it_is_opened(shop, sent, path, other, monkeypatch, moment):
    """Between the reading of its state and its opening, or straight after the opening."""
    monkeypatch.setenv(SWITCH, "checks")
    attach = _connection_adapters._attach_file

    def changing(*args):
        if moment == "before":
            other.replace(path)
        name = attach(*args)
        if moment == "after":
            other.replace(path)
        return name

    assert unmatched(query(shop.package, CALL, connection=shop.connection)) == 3
    monkeypatch.setattr(_connection_adapters, "_attach_file", changing)
    reads = 4 if moment == "before" else 3
    assert unmatched(query(shop.package, CALL, connection=shop.connection)) == reads
    monkeypatch.setattr(_connection_adapters, "_attach_file", attach)
    assert unmatched(query(shop.package, CALL, connection=shop.connection)) == 4
    assert sent.count("unmatched") == 3


def test_a_file_that_changes_during_the_call_is_not_kept(shop, path, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    run = WarehouseConnection.run

    def changing(self, *args, **kwargs):
        got = run(self, *args, **kwargs)
        if kwargs["purpose"] == "unmatched":
            os.utime(path)
        return got

    monkeypatch.setattr(WarehouseConnection, "run", changing)
    query(shop.package, CALL, connection=shop.connection)
    assert not _kept_checks._held._rows


def test_calls_that_share_an_opening_use_the_state_it_was_opened_in(shop, path, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    operator = Operator(True, None, None)
    opening = file_state(str(path))
    with (
        operator.connected(shop.package),
        opened(shop.package, shop.connection) as one,
        opened(shop.package, shop.connection) as two,
    ):
        assert one.file_state == two.file_state == opening
        Path(f"{path}.wal").touch()  # the file's own size and times stay, so the opening is shared
        with opened(shop.package, shop.connection) as three:
            assert three.adapter._db is one.adapter._db
            assert three.file_state == opening != file_state(str(path))


@pytest.mark.parametrize("switches", list(product(("", "checks"), repeat=3)))
def test_the_switch_turned_between_calls_that_share_an_opening(shop, sent, monkeypatch, switches):
    """Only a call with the switch on, over a file opened with it on, keeps or uses a result."""
    operator = Operator(True, None, None)
    first, *later = switches
    monkeypatch.setenv(SWITCH, first)
    with operator.connected(shop.package), opened(shop.package, shop.connection) as held:
        assert (held.file_state is None) is (first == "")
        known = False
        for switch in (*later, *later):
            monkeypatch.setenv(SWITCH, switch)
            sent.clear()
            assert unmatched(query(shop.package, CALL, connection=shop.connection)) == 3
            keeps = first == switch == "checks"
            assert sent.count("unmatched") == (0 if keeps and known else 1)
            known = known or keeps
            assert len(_kept_checks._held._rows) == known


# ---------------------------------------------------------------- names of the file
def test_a_link_and_a_relative_path(ask, path, tmp_path, monkeypatch):
    link = tmp_path / "link.duckdb"
    link.symlink_to(path)
    monkeypatch.chdir(path.parent)
    assert [ask(at=link)[1], ask(at=link)[1]] == [1, 0]
    assert [ask(at=path.name)[1], ask(at=path.name)[1], ask(at=path)[1]] == [1, 0, 0]
    write(path, ends="stop")  # its log lies beside the file, not beside the link
    for at in (link, path.name):
        reply, times = ask(at=at)
        assert (unmatched(reply), times) == (4, 1)


def test_a_link_that_is_pointed_elsewhere(ask, path, other, tmp_path):
    link = tmp_path / "link.duckdb"
    link.symlink_to(path)
    assert unmatched(ask(at=link)[0]) == 3
    link.unlink()
    link.symlink_to(other)
    assert unmatched(ask(at=link)[0]) == 4


@pytest.mark.parametrize("moved", ["links", "folders"])
def test_another_file_is_opened_than_the_one_whose_state_was_read(
    ask, shop, path, other, tmp_path, monkeypatch, moved
):
    """Two links, or two folders, change places while a call opens its file, and change back."""
    at, here, there = path, path.parent, other.parent
    if moved == "links":
        at = here = tmp_path / "link.duckdb"
        there = tmp_path / "second.duckdb"
        here.symlink_to(path)
        there.symlink_to(other)
    assert path.name == other.name
    attach = _connection_adapters._attach_file

    def change_places():
        here.rename(tmp_path / "between")
        there.rename(here)
        (tmp_path / "between").rename(there)

    def attached(*args):
        change_places()
        catalog = attach(*args)
        change_places()
        return catalog

    def meanwhile():
        with monkeypatch.context() as patched:
            patched.setenv(SWITCH, "checks")
            patched.setattr(_connection_adapters, "_attach_file", attached)
            return query(shop.package, CALL, connection={"path": str(at)})

    assert unmatched(meanwhile()) == 4  # of the file that it opened
    for times in (1, 0):  # nothing was kept of it for the file whose state it had read
        reply, sends = ask(at=at)
        assert (unmatched(reply), sends) == (3, times)
    assert unmatched(meanwhile()) == 4  # nor is it told what is held of that file


def test_a_file_that_duckdb_does_not_name_is_not_the_one_that_is_open(path, other, monkeypatch):
    state = file_state(str(path))
    with closing(duckdb.connect()) as db, path.open("rb"):  # so this process has it open anyway
        db.execute(f"ATTACH '{other}' AS another (READ_ONLY)")
        db.execute("ATTACH ':memory:' AS nowhere")  # DuckDB names no path for it
        assert not any(is_open(db, name, state) for name in ("another", "nowhere", "missing"))
        db.execute(f"ATTACH '{path}' AS shop (READ_ONLY)")
        assert is_open(db, "shop", state)
        monkeypatch.setattr(_kept_checks.os, "listdir", Mock(side_effect=FileNotFoundError))
        assert not is_open(db, "shop", state)


def test_a_file_with_no_state_is_never_kept(ask, path, tmp_path, monkeypatch):
    os.link(path, tmp_path / "second.duckdb")
    assert [ask()[1], ask()[1]] == [1, 1]
    (tmp_path / "second.duckdb").unlink()
    monkeypatch.setattr(_kept_checks, "_POSIX", False)
    assert [ask()[1], ask()[1]] == [1, 1]


# ---------------------------------------------------------------- the data changes, the file doesn't
def as_view(path, body):
    write(path, f"ALTER TABLE shop.sales RENAME TO sold; CREATE VIEW shop.sales AS {body}")


@pytest.mark.parametrize("kind", ["parquet", "csv"])
def test_a_view_over_other_files(ask, path, tmp_path, kind):
    import duckdb

    file = tmp_path / f"sales.{kind}"

    def fill(rows):
        values = ", ".join(f"({i}, 9, 1, TIMESTAMP '2026-01-05')" for i in range(rows))
        columns = "sale_id, client_id, channel, sold_at"
        duckdb.sql(f"COPY (SELECT * FROM (VALUES {values}) v({columns})) TO '{file}'")

    fill(2)
    as_view(path, f"SELECT * FROM '{file}'")
    for rows in (2, 5):
        fill(rows)
        reply, times = ask()
        assert (unmatched(reply), times) == (rows, 1)


def test_a_view_over_a_second_database(ask, path, other):
    write(
        path,
        f"ATTACH '{other}' AS second (READ_ONLY); ALTER TABLE shop.sales RENAME TO sold; "
        "CREATE VIEW shop.sales AS FROM second.shop.sales",
    )
    for _ in range(2):  # the engine opens this file alone, so the view reads nothing
        assert ask()[0].verdict == "failed" and not _kept_checks._held._rows


def test_a_view_that_reads_the_clock_or_a_plain_table(ask, path):
    as_view(path, "SELECT * FROM shop.sold WHERE sold_at < now()")
    assert [ask()[1], ask()[1]] == [1, 1]  # a view is never looked into


@pytest.fixture
def probes(monkeypatch):
    """The tables each reading of the file's catalog asked for."""
    from semantic_rails.db import DuckDBAdapter

    out: list[list[str]] = []
    send = DuckDBAdapter.query

    def counted(self, sql, *args, **kwargs):
        if sql == _kept_checks._COLUMNS:
            out.append(sorted(kwargs["parameters"][0]))
        return send(self, sql, *args, **kwargs)

    monkeypatch.setattr(DuckDBAdapter, "query", counted)
    return out


def test_views_are_found_out_once_for_each_state_of_the_file(ask, path, probes, monkeypatch):
    as_view(path, "SELECT * FROM shop.sold")
    looked = []
    monkeypatch.setattr(
        _kept_checks, "file_state", lambda path: looked.append(path) or file_state(path)
    )
    for turn in range(4):
        looked.clear()
        reply, times = ask()
        assert (unmatched(reply), times, len(probes)) == (3, 1, 1), turn
        assert looked  # the file's state is read on each call all the same
    write(path, "INSERT INTO shop.sold VALUES (6, 9, 1, '2026-01-05 10:00:00')")
    for _ in range(2):
        reply, times = ask()
        assert (unmatched(reply), times, len(probes)) == (4, 1, 2)
    assert probes == [["clients", "sales"]] * 2


def test_a_view_that_becomes_a_table_and_a_view_again(ask, path, probes):
    as_view(path, "SELECT * FROM shop.sold")
    assert [ask()[1], ask()[1], len(probes)] == [1, 1, 1]
    write(path, "DROP VIEW shop.sales; ALTER TABLE shop.sold RENAME TO sales")
    assert [ask()[1], ask()[1], len(probes)] == [1, 0, 2]
    as_view(path, "SELECT * FROM shop.sold WHERE sold_at < now()")
    assert [ask()[1], ask()[1], len(probes)] == [1, 1, 3]


def test_a_table_is_looked_up_once_for_all_statements(ask, probes):
    for value in (1, 2, 3):
        assert ask(caller_view=view(value))[1] == 1
    assert ask({**CALL, "for": ["client with sales > 0"]})[1] > 0
    assert probes == [["clients", "sales"]]


def test_what_a_table_stores_is_held_by_state_and_catalog(shop, path, probes, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    tree = SqlSelect([SqlField(SqlIdentifier(["sale_id"]), "a")], SqlTableRef("shop.sales"))
    with opened(shop.package, shop.connection) as conn:
        check = _kept_checks.Check(conn.file_state, b"", None)

        def steady():
            return _kept_checks.steady(conn, check, tree)

        assert steady() and steady() and len(probes) == 1
        monkeypatch.setattr(conn.adapter, "catalog", "another")
        assert steady() and len(probes) == 2
        _kept_checks._tables.clear()
        os.utime(path)  # the file is no longer in the state that the call opened
        assert steady() and not _kept_checks._tables._rows
        monkeypatch.setattr(_kept_checks, "_MOST_TABLES", 1)
        now = _kept_checks.Check(file_state(str(path)), b"", None)
        both = replace(tree, joins=[SqlJoin("CROSS", SqlTableRef("shop.clients"))])
        both = replace(both, select=[SqlField(SqlIdentifier(["sales", "sale_id"]), "a")])
        assert _kept_checks.steady(conn, now, both) and len(_kept_checks._tables._rows) == 1


def test_a_generated_column(ask, path):
    write(
        path,
        "ALTER TABLE shop.sales RENAME TO sold; CREATE TABLE shop.sales (sale_id INT, "
        "client_id INT, channel INT, sold_at TIMESTAMP, late BOOLEAN GENERATED ALWAYS AS "
        "(sold_at < now())); INSERT INTO shop.sales SELECT * FROM shop.sold",
    )
    assert [ask()[1], ask()[1]] == [1, 1]


def test_every_way_to_write_a_computed_column_is_found(path):
    import duckdb

    write(
        path,
        "CREATE TABLE shop.long (x INT, y INT GENERATED ALWAYS AS (x + 1)); "
        "CREATE TABLE shop.short (x INT, y AS (now())); "
        "CREATE TABLE shop.none (x INT DEFAULT 3, generated_at TIMESTAMP)",
    )
    with duckdb.connect(str(path), read_only=True) as db:
        rows = db.execute(_kept_checks._COLUMNS, [["long", "short", "none"]]).fetchall()
    assert sorted(row[1:3] for row in rows) == [("none", "generated_at"), ("none", "x")]


def test_a_measure_that_reads_the_clock(ask):
    """The engine writes its own clock into the text, so another moment is another statement."""
    early = {"metrics": ["lately"], "by": ["client.city"], "time": {"now": "2026-01-01T00:00:00Z"}}
    late = {**early, "time": {"now": NOW}}
    assert [unmatched(ask(call)[0]) for call in (early, late, early)] == [0, 3, 0]


def test_only_functions_known_to_be_steady_are_kept(ask, monkeypatch):
    monkeypatch.setattr(_kept_checks, "_STEADY_CALLS", _kept_checks._STEADY_CALLS - {"COUNT"})
    assert [ask()[1], ask()[1]] == [1, 1]


def test_the_functions_on_the_list_are_built_in_and_not_volatile():
    import duckdb

    rows = duckdb.sql(
        "SELECT upper(function_name), stability FROM duckdb_functions() WHERE database_name = "
        "'system'"
    ).fetchall()
    kinds = {name: {kind for other, kind in rows if other == name} for name, _ in rows}
    keywords = {"COALESCE", "TRIM"}  # DuckDB reads these two as syntax
    listed = _kept_checks._STEADY_CALLS - keywords
    assert not [name for name in listed if "VOLATILE" in kinds[name]]
    assert not {"NOW", "RANDOM", "CURRENT_DATE", "TODAY", "UUID", "NEXTVAL"} & listed


def test_the_macros_of_the_file(ask, path):
    write(path, "CREATE MACRO shop.one(x) AS now()")
    assert [ask()[1], ask()[1]] == [1, 0]  # no statement of the engine calls it
    write(path, "CREATE MACRO main.count(x) AS 7")  # refused as the file is opened
    assert [ask()[0].verdict, ask()[1]] == ["failed", 0]


def test_a_table_of_another_name_or_database_is_not_a_table_of_the_file(path):
    """A view and a temporary table are not on the list of columns, nor is another database."""
    import duckdb

    write(path, "CREATE VIEW shop.seen AS FROM shop.sales")
    db = duckdb.connect()
    db.execute(f"ATTACH '{path}' AS one (READ_ONLY); USE one; CREATE TEMP TABLE clients (x INT)")
    db.execute("CREATE TABLE memory.main.sales (x INT)")
    rows = db.execute(_kept_checks._COLUMNS, [["sales", "clients", "seen"]]).fetchall()
    assert sorted(row[1:3] for row in rows) == [
        ("clients", "city"),
        ("clients", "client_id"),
        ("sales", "channel"),
        ("sales", "client_id"),
        ("sales", "sale_id"),
        ("sales", "sold_at"),
    ]


@pytest.mark.parametrize(("column", "kept"), [("sold_at", True), ("localtimestamp", False)])
def test_a_column_the_table_does_not_store_may_be_the_clock(shop, monkeypatch, column, kept):
    """DuckDB reads "localtimestamp", quotes and all, as the clock when no column has the name."""
    monkeypatch.setenv(SWITCH, "checks")
    tree = SqlSelect([SqlField(SqlIdentifier([column]), "a")], SqlTableRef("shop.sales"))
    with opened(shop.package, shop.connection) as conn:
        assert conn.adapter.query(f'SELECT "{column}" FROM shop.sales')
        check = _kept_checks.Check(conn.file_state, b"", None)
        assert _kept_checks.steady(conn, check, tree) is kept


def _nodes():
    return [c for name, c in vars(sql_ast).items() if name.startswith("Sql") and is_dataclass(c)]


@pytest.mark.parametrize("node", _nodes(), ids=lambda node: node.__name__)
def test_a_part_of_a_statement_is_on_the_list_or_nothing_is_kept(shop, monkeypatch, node):
    """Every part that names a function, but the call whose name is looked up, is off the list."""
    off = {"SqlCallWithOrder", "SqlCollate", "SqlIndexAccess", "SqlNamedArg"}
    off |= {"SqlParameterizedCall", "SqlWithinGroup"}
    assert (node.__name__ in off) is (node not in _kept_checks._STEADY_PARTS)
    monkeypatch.setenv(SWITCH, "checks")
    part = object.__new__(node)  # with no part of its own
    for field in fields(node):
        object.__setattr__(part, field.name, None)
    if node is SqlCall:
        object.__setattr__(part, "name", "now")
    client = SqlField(SqlIdentifier(["client_id"]), "a")
    with opened(shop.package, shop.connection) as conn:
        check = _kept_checks.Check(conn.file_state, b"", None)
        tree = SqlSelect([client], SqlTableRef("shop.sales"))
        assert _kept_checks.steady(conn, check, tree)
        assert not _kept_checks.steady(conn, check, replace(tree, limit=1))
        if node.__name__ in off or node is SqlCall:
            assert not _kept_checks.steady(conn, check, replace(tree, where=[part]))


# ---------------------------------------------------------------- a check with no answer
@pytest.mark.parametrize("fault", [StatementFailed, StatementLimited])
def test_a_check_that_failed_or_ran_out_of_time_is_not_kept(shop, monkeypatch, fault):
    monkeypatch.setenv(SWITCH, "checks")
    run = WarehouseConnection.run

    def failing(self, *args, **kwargs):
        got = run(self, *args, **kwargs)
        if kwargs["purpose"] == "unmatched":
            raise fault(warehouse_error("warehouse_error", "no"))
        return got

    with monkeypatch.context() as patched:
        patched.setattr(WarehouseConnection, "run", failing)
        reply = query(shop.package, CALL, connection=shop.connection)
        assert reply.unmatched is None and [n.check for n in reply.not_measured] == ["unmatched"]
    assert not _kept_checks._held._rows
    assert unmatched(query(shop.package, CALL, connection=shop.connection)) == 3


def test_a_value_that_cannot_be_read_is_not_kept(shop, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    run = WarehouseConnection.run

    def unreadable(self, *args, **kwargs):
        got = run(self, *args, **kwargs)
        if kwargs["purpose"] == "unmatched":
            object.__setattr__(got, "rows", tuple(("?",) * len(row) for row in got.rows))
        return got

    with monkeypatch.context() as patched:
        patched.setattr(WarehouseConnection, "run", unreadable)
        reply = query(shop.package, CALL, connection=shop.connection)
        assert reply.unmatched is None and reply.not_measured
    assert not _kept_checks._held._rows
    assert unmatched(query(shop.package, CALL, connection=shop.connection)) == 3


def test_a_call_that_fails_keeps_nothing(shop, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    with monkeypatch.context() as patched:
        patched.setattr("semantic_rails._answer._cell", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            query(shop.package, CALL, connection=shop.connection)
    assert not _kept_checks._held._rows


def test_a_check_that_is_out_of_time_stays_unmeasured(shop, sent, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    query(shop.package, CALL, connection=shop.connection)
    monkeypatch.setattr("semantic_rails._answer._not_sent", lambda conn, until: "out_of_time")
    assert query(shop.package, CALL, connection=shop.connection).unmatched is None


# ---------------------------------------------------------------- whose connection
def test_an_executor_is_always_asked(shop, sent, monkeypatch):
    import duckdb

    class Executor:
        file_state = ("a", "b", (0, 0, 0, 0, 0))

        def __init__(self):
            self.db = duckdb.connect(shop.connection["path"], read_only=True)

        def execute(self, sql, params=()):
            cursor = self.db.execute(sql, list(params))
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    monkeypatch.setenv(SWITCH, "checks")
    for _ in range(2):
        reply = query(shop.package, CALL, connection=Executor())
        assert unmatched(reply) == 3
    assert sent.count("unmatched") == 2 and not _kept_checks._held._rows


@pytest.mark.parametrize("warehouse", ["motherduck", "ducklake", "postgres", "duckdb"])
def test_only_a_duckdb_file_that_the_engine_opened_has_a_state(warehouse):
    plan = ConnectionPlan(warehouse, "", {}, {}, None)

    def state(adapter):
        with closing(
            WarehouseConnection(
                plan, adapter, timeout_s=None, query_tag=None, time_zone=None, hidden=()
            )
        ) as conn:
            return conn.file_state

    real = ("a", "a", (1, 1, 1, 1, 1))
    assert state(Mock(file_state=real)) == (real if warehouse == "duckdb" else None)
    assert state(Mock()) is None  # any attribute of a mock is there, and is no state


# ---------------------------------------------------------------- one process
def test_a_package_loaded_again(ask, shop):
    assert ask()[1] == 1
    assert ask(package=load_package(shop.folder))[1] == 0
    model = shop.folder / "models" / "sales.yml"
    model.write_text(
        model.read_text().replace("  sales: count()", "  sales: count() where channel = 2")
    )
    reply, times = ask(package=load_package(shop.folder))
    assert (unmatched(reply), times) == (2, 1)


def test_threads_that_ask_at_once(shop, monkeypatch):
    monkeypatch.setenv(SWITCH, "checks")
    monkeypatch.setattr(_kept_checks, "_MOST", 2)
    hidden = {1: 1, 2: 2, 3: 0}
    wrong = []

    def asks(number):
        for turn in range(6):
            value = (number + turn) % 3 + 1
            reply = query(shop.package, CALL, connection=shop.connection, caller_view=view(value))
            if unmatched(reply) != hidden[value]:
                wrong.append((value, reply.unmatched))

    threads = [threading.Thread(target=asks, args=(number,)) for number in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not wrong and len(_kept_checks._held._rows) <= 2


def test_what_is_held_is_bounded(path, monkeypatch):
    state = file_state(str(path))

    def held(number, rows=((1,),)):
        _kept_checks.keep(_kept_checks.Check(state, bytes([number]), None), rows)
        return _kept_checks._held.get(bytes([number]))

    monkeypatch.setattr(_kept_checks, "_MOST", 3)
    for number in (1, 2, 3):
        assert held(number) == ((1,),)
    _kept_checks._held.get(b"\1")  # used last, so the next to go is 2
    held(4)
    assert list(_kept_checks._held._rows) == [b"\3", b"\1", b"\4"]
    assert held(5, ((1,),) * 401) is None
    assert held(6, (("x" * 64_000,),)) is None
    assert held(7, (([1],),)) is None  # a value that could change after it is kept


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork here")
@pytest.mark.filterwarnings("ignore:.*multi-threaded.*:DeprecationWarning")
def test_a_fork_while_the_lock_is_held_starts_with_nothing(path):
    _kept_checks._held.put(b"1", ((1,),), 1)
    _kept_checks._tables.put((((), ""), "t"), frozenset(), 1)
    with _kept_checks._held._lock, _kept_checks._tables._lock:
        child = os.fork()
        if child == 0:
            fresh = 1
            try:
                both = (_kept_checks._held, _kept_checks._tables)
                free = all(held._lock.acquire(timeout=1) for held in both)
                fresh = 0 if free and not any(held._rows for held in both) else 1
            finally:
                os._exit(fresh)  # never on into the tests after this one
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
