"""Coverage and paging of totals and daily rows on each warehouse."""

from datetime import date, timedelta

import pytest

from semantic_rails import catalog, query, render_text


@pytest.fixture(scope="module")
def history(verifier_warehouse):
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(51)]
    return verifier_warehouse.build(
        graph="entities: []",
        models={
            "observations": """\
table: observations
clocks: [recorded_at]
measures:
  observed: count()
  first_date: min(observed_day)
  last_stamp: max(recorded_at)
  largest_value: max(cast(amount, 'double'))
""",
            "deliveries": "table: deliveries\nclocks: [received_at]\nmeasures: {received: count()}",
            "items": "table: items\nmeasures: {items: count()}",
        },
        tables={
            "observations": (
                [("observed_day", "date"), ("recorded_at", "timestamp"), ("amount", "int")],
                [(str(day), f"{day} 10:00:00", i) for i, day in enumerate(days)],
            ),
            "deliveries": ([("received_at", "date")], []),
            "items": ([("id", "int")], []),
        },
    )


def test_temporal_extrema_governance(verifier_warehouse, history):
    for measure in ("first_date", "last_stamp"):
        assert set(catalog(history, name=measure).entries[0].allows) == {"min", "max", "previous"}
        for formula in (f"avg({measure})", f"median({measure} per day)", f"{measure} * 2"):
            reply = query(
                history, {"metrics": [{"value": formula}]}, connection=verifier_warehouse.connection
            )
            assert reply.reason == "forbidden_by_rule", (formula, reply.message)
        reply = query(history, {"metrics": [measure]}, connection=verifier_warehouse.connection)
        assert str(reply.rows[0][0]).startswith(
            "2025-01-01" if measure == "first_date" else "2025-02-20"
        )
    assert "avg" in catalog(history, name="largest_value").entries[0].allows
    reply = query(
        history,
        {"metrics": [{"mean_value": "avg(largest_value)"}]},
        connection=verifier_warehouse.connection,
    )
    assert reply.rows == [[25.0]]


def test_total_before_or_without_data(verifier_warehouse, history):
    def total(metrics, **call):
        reply = query(
            history, {"metrics": metrics, **call}, connection=verifier_warehouse.connection
        )
        assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
        return reply

    before = {"from": "2024-12", "to": "2024-12"}
    reply = total(["observed", "received", "items"], time=before)
    assert reply.rows == [[0, 0, 0]]
    assert [(p.period, p.why, p.measures) for p in reply.time.partial_periods] == [
        (date(2024, 12, 1), "empty_source", ["received", "items"]),
        (date(2024, 12, 1), "before_first_row", ["observed"]),
    ]
    assert "before the first source row for observed" in render_text(reply)
    for measure in ("received", "items"):
        reply = total([measure])
        assert reply.rows == [[0]]
        assert [(p.period, p.why) for p in reply.time.partial_periods] == [(None, "empty_source")]
        assert f"No source rows are visible for {measure}" in render_text(reply)

    preview = query(history, {"metrics": ["items"]}, dry_run=True)
    assert preview.null_reasons["time.partial_periods"] == "dry_run"
    assert total(["observed"]).time.partial_periods is None
    first = {"from": "2025-01-01", "to": "2025-01-01"}
    assert total(["observed"], time=first).time.partial_periods == []
    filtered = total(["observed"], time=first, where=["recorded_at < '2024-01-01'"])
    assert filtered.rows == [[0]]
    assert filtered.time.partial_periods == []


def test_default_limit_warns_about_remaining_periods(verifier_warehouse, history):
    call = {"metrics": ["observed"], "time": {"grain": "day"}}
    page = query(history, call, connection=verifier_warehouse.connection)
    assert (len(page.rows), page.rows_total, page.next_offset) == (50, 51, 50)
    assert "Row limit 50 reached" in render_text(page)
    assert "Later periods" in render_text(page)
    last = query(
        history, {**call, "offset": page.next_offset}, connection=verifier_warehouse.connection
    )
    assert (last.rows, last.next_offset) == ([["2025-02-20", 1]], None)
    assert "Row limit" not in render_text(last)


def test_total_coverage_follows_answer_measures(verifier_warehouse):
    package = verifier_warehouse.build(
        graph="entities: [account, invoice]",
        models={
            "accounts": """\
table: accounts
keys: {id: primary account}
clocks: [opened_at]
measures: {accounts: count()}
""",
            "invoices": """\
table: invoices
keys: {id: primary invoice, account_id: foreign account}
clocks: [billed_at]
measures: {invoices: count()}
""",
        },
        tables={
            "accounts": ([("id", "int"), ("opened_at", "date")], [(1, "2025-01-31")]),
            "invoices": (
                [("id", "int"), ("account_id", "int"), ("billed_at", "date")],
                [(1, 1, "2025-02-01"), (2, 1, "2026-02-01")],
            ),
        },
    )

    def total(metrics, **call):
        reply = query(
            package,
            {
                "metrics": metrics,
                "time": {"from": "2025-01", "to": "2025-01", "now": "2026-04-01"},
                **call,
            },
            connection=verifier_warehouse.connection,
        )
        assert reply.verdict in ("composed", "defined"), (reply.message, reply.warehouse_error)
        return reply

    for scope in ("2026", "all time"):
        reply = total(["accounts"], **{"for": [f"account with invoices > 0 over {scope}"]})
        assert reply.rows == [[1]]
        assert reply.time.partial_periods == []

    conversion = {"converted": "conversion(accounts, invoices per account, within 7 days)"}
    reply = total([conversion])
    assert reply.rows == [[1.0]]
    assert reply.time.partial_periods == []
    # Once also requested as a January total, invoices has no history in that window.
    reply = total([conversion, "invoices"])
    assert reply.rows == [[1.0, 0]]
    assert [(p.why, p.measures) for p in reply.time.partial_periods] == [
        ("before_first_row", ["invoices"])
    ]
