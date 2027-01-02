"""A check that fails beside the answer costs its own field, never the rows.

A call runs the page, then its checks: the unmatched rows, the counts of the `for` entries, the row
count, the data's last day, the total and the column summaries. Rules held here:

- The page, or the type gate before it, fails: the call is `failed`, as it always was.
- Any other statement fails: the rows and the verdict come back, the check's own fields are null
  (never an empty list, never 0) with their reason in `null_reasons`, and `not_measured` lists the
  check and why. Every field another statement fills is the one the whole reply holds.
- The checks share a time of their own, never past the call's; those it does not reach are listed.
- The checks after a failed one still run, on every warehouse. A connection a failed check closed
  is not dialed again.
- The text says so straight after the rows. Neither form holds the warehouse's own words.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from semantic_rails import CallerView, RowCondition, _answer, query, query_mcp, render_text
from semantic_rails._connection import WarehouseConnection
from semantic_rails.sql_preparation import PreparedQuery

CHECKS = ["unmatched", "for", "rows_total", "data_through", "total", "column_summaries"]
CALL = {
    "metrics": ["orders", "revenue"],
    "by": ["customer.tier"],
    "where": ["customer.region.name != 'South'"],
    "for": ["customer with orders > 0"],
    "time": {"from": "2026-01", "to": "2026-03", "grain": "month", "now": "2026-02-03T12:00:00Z"},
    "limit": 2,
}
SECRET = "row value 4242"
OPENED = []  # the connections of this test


def purposes(package, call, view=None) -> dict[str, str]:
    """The text of each statement beside the page, to the check it is."""
    dry = query(package, call, dry_run=True, caller_view=view)
    return {s.sql: "for" if "for_entry" in s.sql else s.for_ for s in dry.sql_also}


def text_of(prepared: PreparedQuery) -> str:
    """The statement a connection is sent, less any comment after it."""
    return prepared.sql.partition("\n/*")[0]


class Executor:
    """The shop's rows, with what each check named in `faults` does in place of answering."""

    supports_parameters = True

    def __init__(self, shop, call=CALL, faults=None, view=None):
        import duckdb

        self.db = duckdb.connect(shop.connection["path"], read_only=True)
        OPENED.append(self.db)
        self.checks = purposes(shop.package, call, view)
        self.faults = faults or {}
        self.sent: list[str] = []

    def execute(self, sql, params=()):
        name = self.checks.get(sql, "page")
        self.sent.append(name)
        fault = self.faults.get(name)
        if isinstance(fault, BaseException):
            raise fault
        cursor = self.db.execute(sql, list(params))
        names = [column[0] for column in cursor.description]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        return fault(rows) if callable(fault) else rows


@pytest.fixture(autouse=True)
def closed():
    """Closes what a test opened: a later file may open the shop's database to write, and DuckDB refuses
    that while a read-only connection of this process is open."""
    yield
    while OPENED:
        OPENED.pop().close()


def typed(result) -> dict:
    return json.loads(result.model_dump_json())


def unmeasured(result) -> dict[str, str]:
    return {entry.check: entry.reason for entry in result.not_measured}


@pytest.fixture(scope="module")
def whole(shop):
    result = query(shop.package, CALL, connection=Executor(shop))
    assert result.verdict == "defined" and result.not_measured == []
    return typed(result)


# What each check fills, null when it is not measured: (path, its value in the reply).
def fields(reply: dict) -> dict[str, dict]:
    clock = reply["time"]
    measures = clock["measures"]
    entry = reply["for"][0]
    empty = clock["empty_periods"]
    return {
        "unmatched": {"unmatched": reply["unmatched"]},
        "rows_total": {"rows_total": reply["rows_total"]},
        "data_through": {
            "time.data_through": clock["data_through"],
            "time.partial_periods": clock["partial_periods"],
            "time.measures[].data_through": measures[0]["data_through"],
            "time.measures[].data_through_from": measures[0]["data_through_from"],
        },
        "for": {"for[].passing": entry["passing"], "for[].of": entry["of"]},
        "total": {"columns[].total": reply["columns"][-1]["total"]},
        "column_summaries": {
            "column_summaries": reply["column_summaries"],
            "time.empty_periods.omitted": empty["omitted"],
            "time.empty_periods.filled": empty["filled"],
        },
    }


@pytest.mark.parametrize("check", CHECKS)
def test_a_failed_check_costs_its_own_fields_and_nothing_else(shop, whole, check):
    executor = Executor(shop, faults={check: RuntimeError(SECRET)})
    result = query(shop.package, CALL, connection=executor)
    reply = typed(result)
    assert (reply["verdict"], reply["rows"]) == (whole["verdict"], whole["rows"])
    assert reply["not_measured"] == [{"check": check, "reason": "warehouse_error"}]
    for name, held in fields(reply).items():
        if name == check:
            assert set(held.values()) == {None}, held
            assert {path: "failed" for path in held} == reply["null_reasons"]
        else:
            assert held == fields(whole)[name]
    assert executor.sent == ["page", *CHECKS]  # each one after it was still sent
    assert reply["sql_also"] == whole["sql_also"]  # the statement to run by hand is there
    assert reply["warehouse_error"] is None and SECRET not in json.dumps(reply)


@pytest.mark.parametrize("check", CHECKS)
def test_the_text_says_what_was_not_measured_straight_after_the_rows(shop, check):
    said = {
        "unmatched": "unmatched rows (the warehouse returned an error)."
        " Rows may be missing from this answer.",
        "rows_total": "the row count (the warehouse returned an error).",
        "data_through": "the data's last day (the warehouse returned an error)."
        " The last period may be incomplete.",
        "for": "how many entities pass each for entry (the warehouse returned an error).",
        "total": "totals (the warehouse returned an error). Each total is unknown.",
        "column_summaries": "column summaries (the warehouse returned an error)."
        " Periods with no rows are not counted.",
    }
    executor = Executor(shop, faults={check: RuntimeError(SECRET)})
    text = render_text(query(shop.package, CALL, connection=executor), verbose=True)
    lines = text.splitlines()
    at = lines.index(f"Not measured: {said[check]}")
    assert lines[at - 2].startswith("2026-02") and lines[at - 1] == ""
    assert text.count("Not measured:") == 1 and SECRET not in text
    unknown = {
        "rows_total": "Rows: 1 to 2 of an unknown number, in order of month, customer.tier.",
        "total": "revenue may be added up across months: yes (total unknown).",
    }
    assert unknown.get(check, "DEFINED") in text


def test_a_full_page_that_was_not_counted_still_gives_the_next_page(shop):
    result = query(shop.package, CALL, connection=Executor(shop, faults={"rows_total": OSError()}))
    assert (result.rows_total, result.next_offset) == (None, 2)
    text = render_text(result)
    assert "Row limit 2 reached. More rows may follow this page." in text
    assert 'Next page: the same query with "offset": 2.' in text
    past = {**CALL, "offset": 40}
    executor = Executor(shop, past, {"rows_total": OSError()})
    result = query(shop.package, past, connection=executor)
    assert (result.rows, result.rows_total, result.next_offset) == ([], None, None)
    assert "Rows: none on this page, of an unknown number." in render_text(result)


def test_every_check_can_fail_at_once(shop, whole):
    faults = {check: RuntimeError(SECRET) for check in CHECKS}
    reply = typed(query(shop.package, CALL, connection=Executor(shop, faults=faults)))
    assert reply["rows"] == whole["rows"]
    assert {e["check"] for e in reply["not_measured"]} == set(CHECKS)
    assert all(value is None for held in fields(reply).values() for value in held.values())


def test_periods_counted_from_the_data_are_unknown_without_the_datas_last_day(shop):
    # With no window the last period is the data's, and `fill: zero` leaves out what is after it.
    call = {**CALL, "time": {"grain": "month", "fill": "zero", "now": "2026-03-05"}, "limit": 50}
    for check in ("data_through", "column_summaries"):
        result = query(shop.package, call, connection=Executor(shop, call, {check: OSError()}))
        assert result.rows and list(unmeasured(result)) == [check]
        assert result.time.partial_periods is None and result.for_[0].passing is None
        assert (result.time.empty_periods.omitted, result.time.empty_periods.filled) == (None, None)
        assert result.null_reasons["for[].passing"] == "failed"
    window = {**CALL, "time": {**CALL["time"], "grain": None}}
    executor = Executor(shop, window, {"data_through": OSError()})
    result = query(shop.package, window, connection=executor)
    assert result.time.partial_periods is None
    assert "last day (the warehouse returned an error). The window may be" in render_text(result)


def test_a_total_does_not_say_its_source_has_rows_when_that_was_not_read(shop):
    call = {"metrics": ["orders"]}
    executor = Executor(shop, call, {"column_summaries": OSError()})
    result = query(shop.package, call, connection=executor)
    assert result.rows == [[5]] and result.time.partial_periods is None
    assert result.null_reasons["time.partial_periods"] == "failed"
    assert "The source may have no rows." in render_text(result)


def test_a_snapshots_closing_day_is_unknown_with_its_own_count(tmp_path, duckdb_built):
    built = duckdb_built(
        tmp_path,
        graph="entities:\n  account: {}\n",
        models={
            "balances": "table: balances\nkeys:\n  account_id: foreign account\nclocks: [held_on]\n"
            "snapshot: {of: account, every: held_on}\nmeasures:\n  balance: last(amount)\n"
        },
        tables={
            "balances": (
                [("account_id", "int"), ("held_on", "date"), ("amount", "money")],
                [(1, "2026-01-30", "5.00"), (2, "2026-01-31", "7.00")],
            )
        },
    )
    call = {"metrics": ["balance"], "time": {"from": "2026-01", "to": "2026-01"}}
    result = query(built.package, call, connection=Executor(built, call))
    assert result.columns[0].read_on and result.unmatched
    result = query(built.package, call, connection=Executor(built, call, {"unmatched": OSError()}))
    assert result.rows and (result.columns[0].read_on, result.unmatched) == (None, None)
    assert result.null_reasons["columns[].read_on"] == "failed"


# ---------------------------------------------------------------- what an executor may do
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (TimeoutError("too slow"), "timeout"),
        (RecursionError(), "warehouse_error"),
        (lambda rows: "no rows", "warehouse_error"),
        (lambda rows: [{"another": 1}], "warehouse_error"),
    ],
    ids=["timeout", "recursion", "no rows", "another column"],
)
def test_whatever_an_executor_does_with_a_check_the_rows_come_back(shop, whole, fault, reason):
    result = query(shop.package, CALL, connection=Executor(shop, faults={"unmatched": fault}))
    assert typed(result)["rows"] == whole["rows"]
    assert unmeasured(result) == {"unmatched": reason}


@pytest.mark.parametrize("check", CHECKS)
def test_a_value_that_cannot_be_read_costs_the_check_that_returned_it(shop, whole, check):
    def garbled(rows):
        return [{name: "?" for name in row} for row in rows]

    result = query(shop.package, CALL, connection=Executor(shop, faults={check: garbled}))
    assert typed(result)["rows"] == whole["rows"]
    assert unmeasured(result) == {check: "warehouse_error"}


@pytest.mark.parametrize("fault", [KeyboardInterrupt, asyncio.CancelledError, SystemExit])
def test_a_cancelled_call_stops_at_the_check_it_was_cancelled_in(shop, fault):
    executor = Executor(shop, faults={"rows_total": fault()})
    with pytest.raises(fault):
        query(shop.package, CALL, connection=executor)
    assert executor.sent[-1] == "rows_total"


def test_the_page_or_the_type_gate_failing_still_fails_the_call(shop):
    executor = Executor(shop, faults={"page": RuntimeError("page fault")})
    result = query(shop.package, CALL, connection=executor)
    assert (result.verdict, result.rows, result.not_measured) == ("failed", None, [])
    assert result.warehouse_error.message == "page fault" and executor.sent == ["page"]

    compared = {"metrics": ["orders"], "where": ["status != channel"]}
    executor = Executor(shop, compared, {"comparison_types": RuntimeError("gate fault")})
    result = query(shop.package, compared, connection=executor)
    assert (result.verdict, result.rows, result.not_measured) == ("failed", None, [])
    assert executor.sent == ["comparison_types"]


def test_a_dry_run_and_a_refusal_list_no_check(shop):
    dry = query(shop.package, CALL, dry_run=True)
    assert dry.not_measured == [] and dry.unmatched is None
    assert query(shop.package, {"metrics": ["nothing"]}).not_measured == []


def test_a_row_clickhouse_cannot_date_still_refuses_the_call_from_a_check(shop, shop_for, tmp_path):
    from semantic_rails.dialects import CLICKHOUSE_OUT_OF_DAYS

    package = shop_for(tmp_path, "clickhouse", "shop")
    checks = purposes(package, CALL)

    class ClickHouse:
        def execute(self, sql, params=()):
            if checks.get(sql) == "data_through":
                raise RuntimeError(f"Code: 395. {CLICKHOUSE_OUT_OF_DAYS}")
            return []

    result = query(package, CALL, connection=ClickHouse())
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    assert result.message == CLICKHOUSE_OUT_OF_DAYS + "."


# ---------------------------------------------------------------- a caller's view
def test_a_caller_never_sees_the_warehouses_words_or_a_hidden_name(shop):
    view = CallerView(
        row_conditions={"customer": RowCondition(where="tier = :tier", params={"tier": "gold"})},
        hidden_names=frozenset({"region"}),
        sees_sql=False,
    )
    call = {**CALL, "where": []}
    faults = {check: RuntimeError(f"{SECRET} gold region_id") for check in CHECKS}
    executor = Executor(shop, call, faults, view=None)
    # the view's statements differ from a plain dry run's, so fail everything after the page
    executor.checks = {}
    execute = executor.execute

    def after_the_page(sql, params=()):
        if len(executor.sent) >= 3:  # the types, the values computed first, and the page
            executor.sent.append("check")
            raise RuntimeError(f"{SECRET} gold region_id")
        return execute(sql, params)

    executor.execute = after_the_page
    result = query(shop.package, call, connection=executor, caller_view=view)
    assert result.rows and set(unmeasured(result)) == set(CHECKS)
    assert result.sql is result.sql_also is None
    for said in (result.model_dump_json(), render_text(result, verbose=True)):
        for word in (SECRET, "gold region_id", "region"):
            assert word not in said.replace('"gold"', "")


# Under a row condition, whatever the page or a check computes is computed before either is sent.
VIEWED = CallerView(
    row_conditions={"customer": RowCondition(where="tier = :tier", params={"tier": "gold"})}
)


@pytest.mark.parametrize(
    ("raised", "kind"),
    [(RuntimeError(SECRET), "warehouse_error"), (TimeoutError(), "timeout")],
    ids=["refused", "timeout"],
)
@pytest.mark.parametrize("where", [[], CALL["where"]], ids=["page", "check"])
def test_a_call_whose_values_are_not_computed_is_failed(shop, where, raised, kind):
    call = {**CALL, "where": where}
    executor = Executor(shop, call, {"computed_values": raised}, view=VIEWED)
    result = query(shop.package, call, connection=executor, caller_view=VIEWED)
    assert (result.verdict, result.rows, result.warehouse_error.kind) == ("failed", None, kind)
    assert executor.sent[-1] == "computed_values"  # and nothing after it
    assert SECRET not in result.model_dump_json()


# ---------------------------------------------------------------- the checks' time
SLOW = {
    "duckdb": "SELECT sum(a.range * b.range) FROM range(10000000) a, range(10000000) b",
    "postgres": "SELECT pg_sleep(30)",
    "clickhouse": "SELECT count() FROM system.numbers",
}
ERROR = {
    "duckdb": "SELECT error('secret words')",
    "postgres": "SELECT 1 / 0",
    "clickhouse": "SELECT throwIf(1)",
}


@pytest.fixture
def replaced(monkeypatch):
    """Send another statement in place of the checks named: ({check: sql}, package, call)."""

    def replace(statements, package, call):
        checks, send = purposes(package, call), WarehouseConnection._send
        sent: list[str] = []

        def sending(self, prepared, values, limits):
            name = checks.get(text_of(prepared), "page")
            sent.append(name)
            if name in statements:
                prepared = PreparedQuery(statements[name])
            return send(self, prepared, values, limits)

        monkeypatch.setattr(WarehouseConnection, "_send", sending)
        return sent

    return replace


@pytest.mark.alone
def test_a_check_is_stopped_at_the_checks_time_and_the_rest_are_not_sent(
    shop, whole, monkeypatch, replaced
):
    monkeypatch.setattr(_answer, "_CHECKS_S", 0.3)
    sent = replaced({"for": SLOW["duckdb"]}, shop.package, CALL)
    started = time.monotonic()
    result = query(shop.package, CALL, connection=shop.connection)
    assert time.monotonic() - started < 5
    assert typed(result)["rows"] == whole["rows"]
    assert typed(result)["unmatched"] == whole["unmatched"]  # the first check had time
    assert set(unmeasured(result)) == {*CHECKS} - {"unmatched"}
    assert set(unmeasured(result).values()) == {"out_of_time"}
    assert sent == ["page", "unmatched", "for"]
    assert [s.for_ for s in result.sql_also] == ["unmatched", "unmatched"]
    assert "(the time for checks ran out)" in render_text(result)


def test_a_failed_check_leaves_the_engines_own_connection_to_the_next(shop, whole, replaced):
    replaced({"unmatched": ERROR["duckdb"], "total": ERROR["duckdb"]}, shop.package, CALL)
    result = query(shop.package, CALL, connection=shop.connection)
    assert unmeasured(result) == {"unmatched": "warehouse_error", "total": "warehouse_error"}
    assert typed(result)["column_summaries"] == whole["column_summaries"]


def test_running_out_of_memory_in_a_check_keeps_the_rows(shop, monkeypatch):
    import duckdb

    checks, send = purposes(shop.package, CALL), WarehouseConnection._send

    def sending(self, prepared, values, limits):
        if checks.get(text_of(prepared)) == "unmatched":
            raise duckdb.OutOfMemoryException("could not allocate block")
        return send(self, prepared, values, limits)

    monkeypatch.setattr(WarehouseConnection, "_send", sending)
    result = query(shop.package, CALL, connection=shop.connection)
    assert result.rows and unmeasured(result) == {"unmatched": "memory_limit_exceeded"}
    assert (
        "Not measured: unmatched rows (DuckDB ran out of memory). "
        "Rows may be missing from this answer." in render_text(result)
    )


@pytest.mark.alone
def test_the_checks_get_as_long_as_the_page_took(shop, monkeypatch):
    monkeypatch.setattr(_answer, "_CHECKS_S", 0.001)

    def slowly(rows):
        time.sleep(0.4)
        return rows

    executor = Executor(shop, faults={"page": slowly})
    assert query(shop.package, CALL, connection=executor).not_measured == []


@pytest.mark.alone
def test_an_executors_check_runs_to_its_end_and_the_next_are_not_sent(shop, monkeypatch):
    # nothing stops a statement inside an embedder's executor: what it returned is used
    monkeypatch.setattr(_answer, "_CHECKS_S", 0.2)

    def slowly(rows):
        time.sleep(0.4)
        return rows

    executor = Executor(shop, faults={"unmatched": slowly})
    result = query(shop.package, CALL, connection=executor)
    assert result.unmatched and executor.sent == ["page", "unmatched"]
    assert unmeasured(result) == dict.fromkeys(set(CHECKS) - {"unmatched"}, "out_of_time")


def test_an_executor_runs_every_statement_on_the_callers_thread(shop):
    threads = set()

    def seen(rows):
        threads.add(threading.get_ident())
        return rows

    query(shop.package, CALL, connection=Executor(shop, faults=dict.fromkeys(CHECKS, seen)))
    assert threads == {threading.get_ident()}


@pytest.mark.alone
def test_the_calls_own_timeout_comes_first(shop, whole, replaced):
    sent = replaced({"unmatched": SLOW["duckdb"]}, shop.package, CALL)
    result = query(shop.package, CALL, connection=shop.connection, timeout_s=0.5)
    assert typed(result)["rows"] == whole["rows"] and sent == ["page", "unmatched"]
    assert set(unmeasured(result).values()) == {"timeout"}
    assert "(the call ran past its time limit)" in render_text(result)


@pytest.mark.alone
@pytest.mark.parametrize("managed", [False, True], ids=["connection", "managed connection"])
@pytest.mark.parametrize("own_time", [0.2, 10.0], ids=["checks' time", "call's time"])
def test_a_check_that_does_not_stop_is_left_and_the_rows_come_back(
    shop, whole, monkeypatch, managed, own_time
):
    monkeypatch.setattr(_answer, "_CHECKS_S", own_time)
    checks, send = purposes(shop.package, CALL), WarehouseConnection._send
    resume, closed = threading.Event(), threading.Event()
    attempts = []
    # Where the checks' own time is to end first, the call's is far enough off on a slow machine too.
    timeout_s = 4 if own_time < 1 else 1.5

    def stalled(self, prepared, values, limits):
        name = checks.get(text_of(prepared), "page")
        attempts.append(name)
        if name == "unmatched":
            assert resume.wait(20)
        return send(self, prepared, values, limits)

    def asked() -> dict:
        if not managed:
            return typed(query(shop.package, CALL, connection=shop.connection, timeout_s=timeout_s))
        replies = []
        monkeypatch.setattr(
            query_mcp,
            "serve",
            lambda name, version, text, tools, typed: replies.append(tools[2].run(CALL, None)),
        )
        query_mcp.main(
            ["--path", str(shop.folder), "--typed", "--timeout-s", str(timeout_s)],
            connection_factory=lambda: shop.connection,
        )
        assert "not measured: unmatched" in replies[0].text
        return replies[0].structured

    from semantic_rails.db import DuckDBAdapter

    close = DuckDBAdapter.close
    monkeypatch.setattr(WarehouseConnection, "_send", stalled)
    monkeypatch.setattr(DuckDBAdapter, "close", lambda self: (close(self), closed.set()))
    try:
        reply = asked()
        assert reply["rows"] == whole["rows"] and reply["verdict"] == "defined"
        reasons = {e["check"]: e["reason"] for e in reply["not_measured"]}
        assert set(reasons) == set(CHECKS) and attempts == ["page", "unmatched"]
        assert reasons["unmatched"] == ("out_of_time" if own_time < 1 else "timeout")
        assert not closed.is_set()  # the statement still holds the connection
    finally:  # its thread ends inside this test, also when it fails, and not in the next one
        resume.set()
        ended = closed.wait(30)
    assert ended


# ---------------------------------------------------------------- the live warehouses
@pytest.fixture(scope="module")
def live_shop(live_warehouse, shop_tables, shop_for, tmp_path_factory):
    for statement in shop_tables(live_warehouse.name, live_warehouse.schema):
        live_warehouse.run(statement)
    folder = tmp_path_factory.mktemp("unmeasured") / "shop"
    package = shop_for(folder, live_warehouse.name, live_warehouse.schema)
    whole = query(package, CALL, connection=live_warehouse.connection)
    assert whole.rows and whole.not_measured == [], whole.message
    return package, live_warehouse, whole


@pytest.mark.parametrize("failed", [["unmatched"], ["for", "total"], CHECKS], ids=len)
def test_a_live_warehouse_keeps_the_rows_and_the_checks_after_one_that_fails(
    live_shop, replaced, failed
):
    """PostgreSQL aborts the call's transaction with the error: the engine undoes the statement,
    and the next check runs in the same transaction."""
    package, live, whole = live_shop
    sent = replaced(dict.fromkeys(failed, ERROR[live.name]), package, CALL)
    result = query(package, CALL, connection=live.connection)
    assert (result.verdict, result.rows) == ("defined", whole.rows)
    assert unmeasured(result) == dict.fromkeys(failed, "warehouse_error")
    assert sent == ["page", *CHECKS]
    for name, held in fields(typed(result)).items():
        if name in failed:
            assert set(held.values()) == {None}, held
        else:
            assert held == fields(typed(whole))[name]


def test_a_live_warehouse_stops_a_check_at_the_checks_time(live_shop, monkeypatch, replaced):
    package, live, whole = live_shop
    monkeypatch.setattr(_answer, "_CHECKS_S", 1.0)
    replaced({"unmatched": SLOW[live.name]}, package, CALL)
    started = time.monotonic()
    result = query(package, CALL, connection=live.connection)
    assert time.monotonic() - started < 15
    assert (result.verdict, result.rows) == ("defined", whole.rows)
    assert set(unmeasured(result)) == set(CHECKS)
    assert set(unmeasured(result).values()) == {"out_of_time"}


def test_the_checks_on_athena_get_twice_the_time():
    assert [_answer._checks_s(name) for name in ("duckdb", "snowflake", "athena")] == [10, 10, 20]
