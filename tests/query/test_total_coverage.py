"""Coverage and paging of totals and daily rows on each warehouse."""

from datetime import date, timedelta

import pytest

from semantic_rails import catalog, export, query, render_text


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
  peak: max(amount)
  first_value: {is: min(amount), allow: [avg]}
  first_record: {is: min(observed_day), allow: [avg]}
  first_text: min(note)
""",
            "deliveries": "table: deliveries\nclocks: [received_at]\nmeasures: {received: count()}",
            "items": "table: items\nmeasures: {items: count()}",
        },
        metrics="daily_peak: avg(peak per day)\ntwice_daily_peak: daily_peak * 2",
        tables={
            "observations": (
                [
                    ("observed_day", "date"),
                    ("recorded_at", "timestamp"),
                    ("amount", "int"),
                    ("note", "text"),
                ],
                [(str(day), f"{day} 10:00:00", i, "4") for i, day in enumerate(days)],
            ),
            "deliveries": ([("received_at", "date")], []),
            "items": ([("id", "int")], []),
        },
    )


def test_temporal_extrema_governance(verifier_warehouse, history, tmp_path):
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

    assert set(catalog(history, name="peak").entries[0].allows) == {"min", "max", "previous"}
    call = {
        "metrics": [
            "twice_daily_peak",
            {"med": "median(peak per day)"},
            {"added": "peak + 1"},
            {"mean": "avg(first_value per day)"},
        ]
    }
    result = query(history, call, connection=verifier_warehouse.connection)
    assert result.verdict == "composed", (result.message, result.warehouse_error)
    assert [float(v) for v in result.rows[0]] == [50, 25, 51, 25]
    empty = query(
        history,
        {"metrics": ["twice_daily_peak"], "where": ["recorded_at < '2000-01-01'"]},
        connection=verifier_warehouse.connection,
    )
    assert empty.rows == [[None]], (empty.message, empty.warehouse_error)
    for name, allowed in (("peak", True), ("first_date", False), ("last_stamp", False)):
        result = query(
            history,
            {"metrics": [name], "time": {"grain": "day"}, "having": [f"{name} > 49"]},
            connection=verifier_warehouse.connection,
        )
        if allowed:
            assert result.rows == [["2025-02-20", 50]]
        else:
            assert result.verdict == "not_available" and result.warehouse_error is None
    path = tmp_path / "peaks.csv"
    saved = export(history, call, path, connection=verifier_warehouse.connection)
    assert saved.rows == 1 and path.is_file(), saved.message
    for name in ("first_record", "first_text"):
        invalid = {
            "metrics": [{"mean": f"avg({name} per day)"}],
            "where": ["recorded_at < '2000-01-01'"],
        }
        refused = query(history, invalid, connection=verifier_warehouse.connection)
        assert refused.reason == "forbidden_by_rule" and refused.warehouse_error is None
        assert "numeric" in refused.message
        destination = tmp_path / f"{name}.csv"
        saved = export(history, invalid, destination, connection=verifier_warehouse.connection)
        assert saved.reason == "forbidden_by_rule" and not destination.exists()
    forbidden = query(
        history,
        {"metrics": [{"med": "median(first_value per day)"}]},
        connection=verifier_warehouse.connection,
    )
    assert forbidden.reason == "forbidden_by_rule"


def test_extrema_numeric_storage(verifier_warehouse, monkeypatch):
    wh = verifier_warehouse
    table = f"{wh.schema}.amounts"
    if wh.name == "postgres":
        for name, base in (
            ("amount", "numeric(18,2)"),
            ("nested_amount", f"{wh.schema}.amount"),
            ("uint64", "text"),
            ("nested_text", f"{wh.schema}.uint64"),
        ):
            wh.run(f"CREATE DOMAIN {wh.schema}.{name} AS {base}")
        wh.run(f"CREATE TYPE {wh.schema}.int8 AS ENUM ('12')")
        wh.run(
            f"CREATE TABLE {table} (n {wh.schema}.nested_amount, v {wh.schema}.nested_text, label {wh.schema}.int8)"
        )
        monkeypatch.setenv("PGOPTIONS", f"-csearch_path={wh.schema},pg_catalog")
    elif wh.name == "duckdb":
        wh.run(f"CREATE TABLE {table} (n DECIMAL(18, 2), v BIGNUM, label VARCHAR)")
    else:
        wh.run(
            f"CREATE TABLE {table} (n Decimal(18,2), v String, label Enum8('12' = 1)) ENGINE = Memory"
        )
    wh.run(f"INSERT INTO {table} VALUES (12.5, '9007199254740993', '12')")
    package = wh.build(
        graph="entities: []",
        tables={},
        models={
            "amounts": """table: amounts
measures: {peak: max(n), wide: max(v), tagged: max(label)}
"""
        },
    )
    call = {"metrics": [{"twice": "peak * 2"}]}
    result = query(package, call, connection=wh.connection)
    assert result.rows == [["25.00"]], (result.message, result.warehouse_error)
    # DuckDB converts BIGNUM multiplication to floating point. Its rounded result could
    # discard the row at this boundary. Text and user-defined types also require a refusal.
    for measure in ("wide", "tagged"):
        call = {"metrics": [{"twice": f"{measure} * 2"}], "having": ["twice > 18014398509481984"]}
        result = query(package, call, connection=wh.connection)
        assert result.reason == "forbidden_by_rule" and result.warehouse_error is None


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


def test_the_text_names_the_month_that_the_data_ends_in(verifier_warehouse, history):
    for last, named in (("2025-02", True), ("2025-01", False)):
        time = {"from": "2025-01", "to": last, "grain": "month"}
        call = {"metrics": ["observed"], "time": time}
        text = render_text(query(history, call, connection=verifier_warehouse.connection))
        sentence = "The month of 2025-02-01 ends after the data's last day (2025-02-20)."
        assert (sentence in text) is named and ("ends after" in text) is named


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
            "reviews": """\
table: reviews
keys: {account_id: foreign account}
clocks: [reviewed_at]
measures: {reviews: count()}
""",
        },
        tables={
            "accounts": ([("id", "int"), ("opened_at", "date")], [(1, "2025-01-31")]),
            "invoices": (
                [("id", "int"), ("account_id", "int"), ("billed_at", "date")],
                [(1, 1, "2025-02-01"), (2, 1, "2026-02-01")],
            ),
            "reviews": ([("account_id", "int"), ("reviewed_at", "date")], [(1, "2024-03-01")]),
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

    past_cohort = {"for": ["account with reviews > 0 over 2024"]}
    reply = total(["accounts"], **past_cohort)
    assert reply.rows == [[1]]
    assert reply.time.partial_periods == []
    assert "window lies after" not in render_text(reply)
    reply = total(["accounts", "reviews"], **past_cohort)
    assert [(p.why, p.measures) for p in reply.time.partial_periods] == [
        ("data_not_through", ["reviews"])
    ]
    assert "last day (2024-03-01) for reviews" in render_text(reply)

    # A cohort counted over the call's own window ends with that window's data.
    for scope in ("", " over window"):
        reply = total(["accounts"], **{"for": [f"account with reviews > 0{scope}"]})
        assert reply.rows == [[0]]
        assert [(p.why, p.measures) for p in reply.time.partial_periods] == [
            ("data_not_through", ["reviews"])
        ]
        assert "last day (2024-03-01) for reviews" in render_text(reply)

    conversion = {"converted": "conversion(accounts, invoices per account, within 7 days)"}
    reply = total([conversion])
    assert reply.rows == [[1.0]]
    assert reply.time.partial_periods == []
    # The matched measure's data ends before the window does: the conversion is incomplete.
    late = {"matched": "conversion(invoices, accounts per account, within 7 days)"}
    reply = total([late], time={"from": "2025-02", "to": "2025-02", "now": "2026-04-01"})
    assert [(p.why, p.measures) for p in reply.time.partial_periods] == [
        ("data_not_through", ["accounts"])
    ]
    # Once also requested as a January total, invoices has no history in that window.
    reply = total([conversion, "invoices"])
    assert reply.rows == [[1.0, 0]]
    assert [(p.why, p.measures) for p in reply.time.partial_periods] == [
        ("before_first_row", ["invoices"])
    ]

    # By month, each table is partial in the month it ends in, and so is one only a cohort reads.
    # The accounts end on the last day of theirs.
    months = {"from": "2024-01", "to": "2026-03", "grain": "month", "now": "2026-04-01"}
    reply = total(["accounts", "invoices"], time=months, **{"for": ["account with reviews > 0"]})
    assert [(str(p.period), p.why, p.measures) for p in reply.time.partial_periods] == [
        ("2024-03-01", "data_not_through", ["reviews"]),
        ("2026-02-01", "data_not_through", ["invoices"]),
    ]
