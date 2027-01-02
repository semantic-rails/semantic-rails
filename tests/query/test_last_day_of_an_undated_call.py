"""The last day with data in a call that has no window and no grain.

No statement of such a call reads a last row. A balance of a `snapshot:` table is read on its
closing day all the same, so a call of balances alone gives that day as `data_through`, and a call
whose every measure comes from a table that declares its covered days gives `coverage_through`. In
any other such call both stay null. The expected days are written by hand from the rows below, and
`data_through` is held to plain SQL too: the latest row at or before now.
"""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query, render_text

GRAPH = "entities: [account]\n"
MODELS = {
    "accounts": """table: accounts
keys: {account_id: primary account}
dimensions: [plan]
measures: {accounts: count()}
""",
    "balances": """table: balances
keys: {account_id: foreign account}
clocks: [held_on]
dimensions: [kind]
snapshot: {of: account, every: held_on}
measures:
  mrr: last(amount)
  opening_mrr: first(amount)
""",
    "seats": """table: seats
keys: {account_id: foreign account}
clocks: [counted_at]
snapshot: {of: account, every: counted_at}
measures: {seats: last(seats)}
""",
    "orders": """table: orders
keys: {account_id: foreign account}
clocks: [ordered_on]
measures: {orders: count()}
""",
}
METRICS = """base_mrr: mrr where kind = 'base'
mrr_per_seat: mrr / seats
"""
TABLES = {
    "accounts": ([("account_id", "int"), ("plan", "text")], [(1, "pro"), (2, "free")]),
    "balances": (
        [("account_id", "int"), ("held_on", "date"), ("amount", "int"), ("kind", "text")],
        [
            (1, "2026-01-31", 10, "base"),
            (2, "2026-01-31", 5, "extra"),
            (1, "2026-02-10", 20, "extra"),
        ],
    ),
    "seats": (  # stamped during the day
        [("account_id", "int"), ("counted_at", "timestamp"), ("seats", "int")],
        [(1, "2026-02-07 09:00:00", 3), (2, "2026-02-08 18:30:00", 4)],
    ),
    "orders": ([("account_id", "int"), ("ordered_on", "date")], [(1, "2026-02-09")]),
}
NOW = "2026-02-20T12:00:00Z"


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, metrics=METRICS, tables=TABLES)


@pytest.fixture(scope="module")
def ask(shop, verifier_warehouse):
    def run(*metrics, now=NOW, caller_view=None, dry_run=False, connection=None, **call):
        call = {"metrics": list(metrics), **call, "time": {**call.get("time", {}), "now": now}}
        connection = connection or verifier_warehouse.connection
        return query(shop, call, connection=connection, caller_view=caller_view, dry_run=dry_run)

    return run


def _last_row(warehouse, table, clock, now, where="1 = 1"):
    """The day of the table's latest row at or before now, in plain SQL."""
    sql = (
        f"SELECT CAST(MAX({clock}) AS DATE) FROM {warehouse.schema}.{table} "
        f"WHERE CAST({clock} AS TIMESTAMP) <= TIMESTAMP '{now[:10]} {now[11:19]}' AND {where}"
    )
    return str(warehouse.run(sql)[0][0])


def _days(reply):
    assert reply.verdict in ("defined", "composed"), (reply.message, reply.warehouse_error)
    assert reply.not_measured == [] and reply.null_reasons == {}
    return [None if m.data_through is None else str(m.data_through) for m in reply.time.measures]


@pytest.mark.parametrize(
    ("call", "days"),
    [
        ({"metrics": ["mrr"]}, ["2026-02-10"]),
        ({"metrics": ["mrr"], "by": ["account.plan"]}, ["2026-02-10"]),
        # the last row of the kind is of January 31, the table's is not
        ({"metrics": ["base_mrr"]}, ["2026-02-10"]),
        ({"metrics": ["mrr"], "where": ["kind = 'base'"]}, ["2026-02-10"]),
        ({"metrics": ["mrr"], "where": ["account.plan = 'free'"]}, ["2026-02-10"]),
        # read on the first day, and the table ends on the last one
        ({"metrics": ["opening_mrr"]}, ["2026-02-10"]),
        ({"metrics": [{"change": "mrr - opening_mrr"}]}, ["2026-02-10", "2026-02-10"]),
        ({"metrics": [{"monthly": "avg(mrr per month)"}]}, ["2026-02-10"]),
        # two tables: each has its own day, and the call the earlier one
        ({"metrics": ["mrr", "seats"]}, ["2026-02-10", "2026-02-08"]),
        ({"metrics": ["mrr_per_seat"]}, ["2026-02-10", "2026-02-08"]),
        (
            {"metrics": ["mrr"], "for": ["account with seats > 3 over all time"]},
            ["2026-02-10", "2026-02-08"],
        ),
    ],
)
def test_a_call_of_balances_gives_the_last_day_of_their_tables(ask, verifier_warehouse, call, days):
    rest = dict(call)
    reply = ask(*rest.pop("metrics"), **rest)
    assert _days(reply) == days
    assert str(reply.time.data_through) == min(days)
    assert {m.data_through_from for m in reply.time.measures} == {"last_row"}
    tables = {"2026-02-10": ("balances", "held_on"), "2026-02-08": ("seats", "counted_at")}
    for day in days:
        assert _last_row(verifier_warehouse, *tables[day], NOW) == day


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["orders"]},
        {"metrics": ["accounts"]},
        # a day for the balance alone would read as the call's
        {"metrics": ["mrr", "orders"]},
        {"metrics": [{"per_order": "mrr / orders"}]},
        {"metrics": ["mrr"], "for": ["account with orders > 0 over all time"]},
        # the condition leaves rows out, so the table's last one is not read
        {"metrics": ["mrr"], "where": ["held_on < '2026-02-01'"]},
        {"metrics": ["mrr"], "where": ["kind = 'base' and held_on <= '2026-02-28'"]},
    ],
)
def test_any_other_call_with_no_window_and_no_grain_has_none(ask, call):
    rest = dict(call)
    reply = ask(*rest.pop("metrics"), **rest)
    assert _days(reply) == [None] * len(reply.time.measures)
    assert reply.time.data_through is None
    assert {m.data_through_from for m in reply.time.measures} == {None}


@pytest.mark.parametrize(
    ("metric", "now", "day"),
    [
        ("mrr", "2026-02-10T00:00:00Z", "2026-02-10"),  # a date is read as its first moment
        ("mrr", "2026-02-09T23:59:59Z", None),
        ("mrr", "2026-02-01T00:00:00Z", None),  # January 31 was not read as the last one
        ("seats", "2026-02-08T18:30:00Z", "2026-02-08"),
        ("seats", "2026-02-08T18:29:59Z", None),  # counted on this day, and after now
        ("seats", "2026-02-09T00:00:00Z", "2026-02-08"),
    ],
)
def test_a_row_dated_after_now_leaves_the_day_unknown(ask, verifier_warehouse, metric, now, day):
    reply = ask(metric, now=now)
    assert _days(reply) == [day]
    assert reply.time.data_through == reply.time.measures[0].data_through
    if day is not None:
        table, clock = ("balances", "held_on") if metric == "mrr" else ("seats", "counted_at")
        assert _last_row(verifier_warehouse, table, clock, now) == day


def test_the_same_day_as_a_window_gives(ask):
    for metric in ("mrr", "seats", "opening_mrr", "base_mrr"):
        dated = ask(metric, time={"from": "2026-01", "to": "2026-02"})
        assert dated.time.data_through == ask(metric).time.data_through


def test_a_callers_rows_end_where_they_end(shop, ask, verifier_warehouse):
    second = RowCondition(where="account_id = :id", params={"id": 2})
    reply = ask("mrr", caller_view=CallerView(row_conditions={"account": second}))
    assert reply.rows is not None and [float(v) for v in reply.rows[0]] == [5]
    assert _days(reply) == ["2026-01-31"]
    assert _last_row(verifier_warehouse, "balances", "held_on", NOW, "account_id = 2") == (
        "2026-01-31"
    )


def test_no_statement_is_added_and_a_dated_call_reads_what_it_read(ask):
    purposes = [entry["for"] for entry in ask("mrr").model_dump()["sql_also"]]
    assert "data_through" not in purposes and purposes.count("unmatched") == 1
    dated = ask("mrr", time={"from": "2026-01", "to": "2026-02"}).model_dump()["sql_also"]
    assert not any("_last" in entry["sql"] for entry in dated)
    grouped = ask("mrr", time={"grain": "month"}).model_dump()["sql_also"]
    assert not any("_last" in entry["sql"] for entry in grouped)


DAYS = ("time.data_through", "time.measures[].data_through", "time.measures[].data_through_from")


def test_a_dry_run_names_the_days_a_run_gives(ask):
    dry = ask("mrr", dry_run=True)
    assert dry.time.data_through is None
    assert {dry.null_reasons.get(path) for path in DAYS} == {"dry_run"}
    assert "time.data_through" not in ask("mrr", "orders", dry_run=True).null_reasons


@pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
def test_a_failed_count_of_the_closing_day_costs_the_last_day_too(ask, verifier_warehouse):
    counts = {e["sql"] for e in ask("mrr").model_dump()["sql_also"] if e["for"] == "unmatched"}

    class Executor:
        supports_parameters = True

        def execute(self, sql, params=()):
            if sql in counts:
                raise RuntimeError("no count today")
            with duckdb.connect(verifier_warehouse.connection["path"]) as db:
                cursor = db.execute(sql, list(params))
                names = [column[0] for column in cursor.description]
                return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    reply = ask("mrr", connection=Executor())
    assert [float(value) for value in reply.rows[0]] == [20]
    assert [(entry.check, entry.reason) for entry in reply.not_measured] == [
        ("unmatched", "warehouse_error")
    ]
    assert reply.time.data_through is None and reply.time.measures[0].data_through is None
    assert reply.null_reasons == dict.fromkeys(("unmatched", "columns[].read_on", *DAYS), "failed")


def test_the_text_of_the_answer_is_what_it_was(ask):
    assert "No window: every row is read. mrr dated by held_on." in render_text(ask("mrr"))
