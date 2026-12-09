"""Model coverage and filtered per-period statistics on the same small daily dataset."""

import pytest

from semantic_rails import query, render_text


@pytest.fixture(scope="module")
def recorded(verifier_warehouse):
    model = """table: entries
as_of: 2026-01-06
clocks: [recorded_on]
dimensions: [kind]
measures:
  entries: count()
  trials: {is: "sum(amount) where kind = 'trial'", empty: zero}
  trials_plain: sum(amount) where kind = 'trial'
  trials_blank: {is: "sum(amount) where kind = 'trial'", empty: blank}
"""
    package = verifier_warehouse.build(
        graph="entities: [account]",
        timezone="America/New_York",
        models={
            "entries": model,
            "status": "table: entries\nas_of: '2026-01-05'\nmeasures: {statuses: count()}",
            "events": "table: entries\nclocks: [recorded_on]\nmeasures: {events: count()}",
            "pending": "table: pending\nclocks: [recorded_on]\nmeasures: {pending: count()}",
            "balances": """table: entries
keys: {account_id: foreign account}
clocks: [recorded_on]
snapshot: {of: account, every: recorded_on}
measures:
  trial_balance: {is: "last(amount) where kind = 'trial'", empty: zero}
  plain_balance: last(amount) where kind = 'trial'
""",
        },
        tables={
            "entries": (
                [
                    ("recorded_on", "date"),
                    ("kind", "text"),
                    ("amount", "int?"),
                    ("account_id", "int"),
                ],
                [
                    ("2026-01-01", "paid", 10, 1),
                    ("2026-01-02", "trial", 6, 1),
                    ("2026-01-03", "paid", 10, 1),
                    ("2026-01-04", "trial", None, 1),
                ],
            ),
            "pending": ([("recorded_on", "date")], []),
        },
    )

    def run(**call):
        reply = query(package, call, connection=verifier_warehouse.connection)
        assert reply.verdict in ("defined", "composed"), (reply.message, reply.warehouse_error)
        return reply

    return run


def test_declared_as_of_and_fill_coverage(recorded):
    reply = recorded(metrics=["statuses"])
    assert reply.rows == [[4]]
    assert str(reply.time.as_of) == "2026-01-05"
    assert "Data as of 2026-01-05" in render_text(reply)
    mixed = recorded(metrics=["statuses", "entries"])
    assert mixed.time.as_of is None
    assert {m.measure: str(m.declared_through) for m in mixed.time.measures} == {
        "statuses": "2026-01-05",
        "entries": "2026-01-06",
    }
    window = {
        "from": "2026-01-04",
        "to": "2026-01-08",
        "grain": "day",
        "fill": "zero",
        "now": "2026-01-07",
    }
    reply = recorded(metrics=["entries"], time=window)
    assert reply.time.as_of is None
    assert str(reply.time.data_through) == "2026-01-04"
    assert str(reply.time.coverage_through) == "2026-01-06"
    assert reply.rows == [["2026-01-04", 1], ["2026-01-05", 0], ["2026-01-06", 0]]
    assert (reply.time.empty_periods.filled, reply.time.empty_periods.omitted) == (2, 2)
    # In the package's zone, the call's instant is still January 5.
    replay = recorded(metrics=["entries"], time={**window, "now": "2026-01-06T03:00:00Z"})
    assert str(replay.time.coverage_through) == "2026-01-05"
    assert replay.rows == [["2026-01-04", 1], ["2026-01-05", 0]]
    covered = recorded(metrics=["entries"], time={"from": "2026-01-05", "to": "2026-01-06"})
    assert covered.rows == [[0]] and covered.time.partial_periods == []
    assert recorded(metrics=["events", "entries"], time=window).rows == [["2026-01-04", 1, 1]]
    unknown = recorded(metrics=["pending", "entries"], time=window)
    assert unknown.rows == [["2026-01-04", 0, 1]]
    assert unknown.time.coverage_through is None
    plain = recorded(metrics=["events"], time=window)
    assert plain.rows == [["2026-01-04", 1]]
    assert "coverage_through" not in plain.time.model_dump()


def test_per_grain_empty_measure_periods(recorded, verifier_warehouse):
    metrics = [
        {f"avg_{m}": f"avg({m} per day)"} for m in ("trials", "trials_plain", "trials_blank")
    ]
    # Conditional daily sums: zero, six, zero and NULL. The last day has a matching
    # row whose amount is blank, so AVG excludes it. Without zeros only the six remains.
    reference = verifier_warehouse.run(
        "SELECT AVG(daily) FROM (SELECT CASE WHEN COUNT(CASE WHEN kind='trial' THEN 1 END)=0 "
        "THEN 0 WHEN COUNT(CASE WHEN kind='trial' THEN amount END)=0 THEN NULL "
        "ELSE SUM(CASE WHEN kind='trial' THEN amount END) END AS daily "
        f"FROM {verifier_warehouse.schema}.entries GROUP BY recorded_on) AS days"
    )
    assert recorded(metrics=metrics).rows == [[float(reference[0][0]), 6, 6]] == [[2, 6, 6]]
    assert recorded(metrics=metrics, where=["kind = 'trial'"]).rows == [[6, 6, 6]]
    filled = recorded(metrics=metrics, time={"grain": "month", "fill": "zero"})
    assert filled.rows == [["2026-01-01", 2, 2, 6]]
    balances = recorded(
        metrics=[{"zeroed": "avg(trial_balance per day)"}, {"plain": "avg(plain_balance per day)"}]
    )
    assert balances.rows == [[2, 6]]
