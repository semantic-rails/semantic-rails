"""Model coverage and filtered per-period statistics on the same small daily dataset."""

import pytest

from semantic_rails import CallerView, query, render_text


@pytest.fixture(scope="module")
def recorded(verifier_warehouse):
    model = """table: entries
as_of: 2026-01-06
keys: {event_id: primary entry, account_id: foreign account}
clocks: [recorded_on]
dimensions: [kind]
measures:
  entries: count()
  trials: {is: "sum(amount) where kind = 'trial'", empty: zero}
  trials_plain: sum(amount) where kind = 'trial'
  trials_blank: {is: "sum(amount) where kind = 'trial'", empty: blank}
"""
    package = verifier_warehouse.build(
        graph="entities: [account, entry, renewal]",
        timezone="America/New_York",
        models={
            "entries": model,
            "status": """table: entries
as_of: '2026-01-05'
derived: {stage: kind}
dimensions: [stage]
measures: {statuses: count()}""",
            "events": """table: entries
keys: {account_id: foreign account}
clocks: [recorded_on]
derived: {category: kind}
dimensions: [category]
measures: {events: count()}""",
            "confirmed": """table: entries
as_of: 2026-01-03
keys: {account_id: foreign account}
clocks: [recorded_on]
measures: {confirmed: count()}""",
            "pending": "table: pending\nclocks: [recorded_on]\nmeasures: {pending: count()}",
            "renewals": """table: renewals
as_of: 2025-12-31
keys: {renewal_id: primary renewal, account_id: foreign account}
clocks: [renewed_on]
measures: {renewals: count()}
""",
            "games": """table: games
as_of: 2026-01-10
clocks: [played_on]
dimensions: [team]
measures: {games: count()}""",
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
            "games": (
                [("played_on", "date"), ("team", "text")],
                [("2026-01-29", "red"), ("2026-02-06", "blue")],
            ),
            "entries": (
                [
                    ("recorded_on", "date"),
                    ("kind", "text"),
                    ("amount", "int?"),
                    ("account_id", "int"),
                    ("event_id", "int"),
                ],
                [
                    ("2026-01-01", "paid", 10, 1, 1),
                    ("2026-01-02", "trial", 6, 1, 2),
                    ("2026-01-03", "paid", 10, 1, 3),
                    ("2026-01-04", "trial", None, 1, 4),
                ],
            ),
            "pending": ([("recorded_on", "date")], []),
            "renewals": (
                [("renewal_id", "int"), ("account_id", "int"), ("renewed_on", "date")],
                [(1, 1, "2025-12-30")],
            ),
        },
    )

    def run(*, caller_view=None, **call):
        reply = query(
            package, call, connection=verifier_warehouse.connection, caller_view=caller_view
        )
        assert reply.verdict in ("defined", "composed"), (reply.message, reply.warehouse_error)
        return reply

    return run


def test_a_call_with_no_window_has_the_earliest_of_the_declared_days(recorded):
    def days(*metrics, **call):
        time = recorded(metrics=list(metrics), **call).time
        return [None if day is None else str(day) for day in (time.as_of, time.coverage_through)]

    assert days("statuses") == ["2026-01-05", "2026-01-05"]
    assert days("statuses", "entries") == [None, "2026-01-05"]
    assert days("entries", {"ratio": "confirmed / statuses"}) == [None, "2026-01-03"]
    # a cohort's rows are another question than the metric's, as with a window
    assert days("entries", **{"for": ["account with renewals > 0 over 2025"]}) == [
        None,
        "2026-01-06",
    ]
    # never after the call's own day in the package's timezone: January 1 in New York
    early = {"now": "2026-01-02T03:00:00Z"}
    assert days("statuses", "entries", time=early) == [None, "2026-01-01"]
    # a table that declares no day, and whose last row is not read, leaves it unknown
    assert days("entries", "events") == [None, None]
    assert days("entries", "plain_balance") == [None, None]
    assert "coverage_through" not in recorded(metrics=["events"]).time.model_dump()
    balance = recorded(metrics=["plain_balance"]).time
    assert str(balance.data_through) == "2026-01-04" and balance.coverage_through is None


def test_declared_as_of_and_fill_coverage(recorded):
    reply = recorded(metrics=["statuses"])
    assert reply.rows == [[4]]
    assert str(reply.time.as_of) == "2026-01-05"
    assert "Data as of 2026-01-05" in render_text(reply)
    for dimension, model, date in (
        ("stage", "status", "2026-01-05"),
        ("kind", "entries", "2026-01-06"),
    ):
        listing = recorded(by=[dimension])
        assert listing.rows == [["paid"], ["trial"]]
        assert str(listing.time.as_of) == date
        (source,) = listing.time.measures
        assert (source.measure, source.coverage_model, str(source.declared_through)) == (
            "",
            model,
            date,
        )
        assert source.clock is None and source.clock_set_by is None
        assert f"Data as of {date} (declared by {model})" in render_text(listing)
        restricted = recorded(by=[dimension], caller_view=CallerView(sees_sql=False))
        assert str(restricted.time.as_of) == date
        assert restricted.time.measures[0].coverage_model is None
        assert restricted.null_reasons["time.measures[].coverage_model"] == "withheld_from_caller"
        assert f"Data as of {date} (model declaration)" in render_text(restricted)
        assert model not in render_text(restricted)
    cohort = {"for": ["account with renewals > 0 over 2025"]}
    for dimension, date in (("kind", "2026-01-06"), ("category", None)):
        listing = recorded(by=[dimension], **cohort)
        assert listing.rows == [["paid"], ["trial"]]
        assert (listing.time.as_of.isoformat() if listing.time.as_of else None) == date
        text = render_text(listing)
        if date:
            assert f"Data as of {date} (declared by entries)." in text
        else:
            assert "Data as of" not in text
        source = next(m for m in listing.time.measures if m.measure == "renewals")
        assert (str(source.declared_through), source.coverage_model) == ("2025-12-31", "renewals")
        assert "renewals: declared coverage through 2025-12-31 (model renewals)." in text
    private = recorded(by=["kind"], caller_view=CallerView(sees_sql=False), **cohort)
    assert all(m.coverage_model is None for m in private.time.measures)
    assert "Data as of 2026-01-06 (model declaration)." in render_text(private)
    assert "renewals: declared coverage through 2025-12-31." in render_text(private)
    mixed = recorded(metrics=["statuses", "entries"])
    assert mixed.time.as_of is None
    assert {m.measure: str(m.declared_through) for m in mixed.time.measures} == {
        "statuses": "2026-01-05",
        "entries": "2026-01-06",
    }
    assert "statuses: declared coverage through 2026-01-05 (model status)." in render_text(mixed)
    assert "entries: declared coverage through 2026-01-06 (model entries)." in render_text(mixed)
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
    # The missing 5th and 6th are covered, while the matching NULL on the 4th stays blank.
    assert filled.rows == [["2026-01-01", 1.2, 1.2, 6]]
    assert [column.per.members for column in filled.columns[1:]] == [6, 6, 2]

    # Retain the two paid days, filling the gap between them. Replay and declared
    # coverage bound both the inner statistic and the corresponding daily series.
    period = {
        "from": "2026-01-01",
        "to": "2026-01-31",
        "now": "2026-01-04T12:00:00Z",
        "fill": "zero",
    }
    paid = {"where": ["kind = 'paid'"]}
    daily = recorded(metrics=["entries"], time={**period, "grain": "day"}, **paid)
    assert [n for _, n in daily.rows] == [1, 0, 1, 0]
    average = recorded(
        metrics=[{"daily": "avg(entries per day)"}], time={**period, "grain": "month"}, **paid
    )
    assert average.rows == [["2026-01-01", sum(n for _, n in daily.rows) / len(daily.rows)]]
    assert average.columns[-1].per.members == 4

    # Weeks can cross months. The overlapping part belongs to each output month's
    # own statistic, including the two covered weeks with no rows in December.
    weekly = recorded(
        metrics=[{"weekly": "avg(entries per week)"}],
        by=["kind"],
        time={"from": "2025-12-27", "to": "2026-01-06", "grain": "month", "fill": "zero"},
    )
    assert weekly.rows == [
        ["2025-12-01", "paid", 0],
        ["2025-12-01", "trial", 0],
        ["2026-01-01", "paid", 1],
        ["2026-01-01", "trial", 1],
    ]
    assert weekly.time.empty_periods.filled == 2
    past_coverage = {"from": "2026-01-20", "to": "2026-01-25", "grain": "month", "fill": "zero"}
    metric = {"daily": "avg(entries per day)"}
    assert recorded(metrics=[metric], time=past_coverage).rows == [["2026-01-01", None]]
    assert recorded(metrics=[metric, "entries"], time=past_coverage).rows == [
        ["2026-01-01", None, 0]
    ]
    for bounds in ({}, {"from": "2026-01-25", "to": "2026-02-10"}):
        grouped = recorded(
            metrics=[{"daily": "avg(games per day)"}],
            by=["team"],
            time={**bounds, "grain": "month", "fill": "zero"},
        )
        assert grouped.rows == [
            ["2026-01-01", "blue", None],
            ["2026-01-01", "red", 1],
            ["2026-02-01", "blue", 1],
        ]
    mixed = recorded(
        metrics=[{"daily": "avg(entries per day)"}, "entries"],
        time={"grain": "month", "fill": "zero"},
    )
    assert mixed.rows == [["2026-01-01", 4 / 6, 4]]
    combined = recorded(
        metrics=[
            {"mixed": "avg(trials + trials_plain per day)"},
            {"all_zero": "avg(trials + trials per day)"},
            {"with_blank": "avg(trials + trials_blank per day)"},
        ]
    )
    assert combined.rows == [[12, 4, 12]]
    balances = recorded(
        metrics=[{"zeroed": "avg(trial_balance per day)"}, {"plain": "avg(plain_balance per day)"}]
    )
    assert balances.rows == [[2, 6]]
    snapshot = recorded(
        metrics=[{"zeroed": "avg(trial_balance per day)"}, {"plain": "avg(plain_balance per day)"}],
        time={**period, "from": "2025-12-30", "grain": "month"},
    )
    assert snapshot.rows == [["2025-12-01", 0, None], ["2026-01-01", 2, 6]]


def test_cohort_and_conversion_coverage(recorded):
    # The selected source can contain newer rows than its owner has declared complete.
    # An older, independently scoped cohort source cannot change that declaration.
    total = recorded(
        metrics=["confirmed"],
        time={"from": "2026-01-04", "to": "2026-01-04"},
        **{"for": ["account with renewals > 0 over 2025"]},
    )
    assert total.rows == [[1]] and str(total.time.coverage_through) == "2026-01-03"
    observed = next(m for m in total.time.measures if m.measure == "confirmed")
    assert str(observed.data_through) == "2026-01-04"
    assert [(p.why, p.measures) for p in total.time.partial_periods] == [
        ("data_not_through", ["confirmed"])
    ]
    assert "coverage date (2026-01-03) for confirmed" in render_text(total)
    by_day = {"from": "2026-01-03", "to": "2026-01-06", "grain": "day"}
    daily = recorded(metrics=["confirmed"], time=by_day)
    assert daily.rows == [["2026-01-03", 1], ["2026-01-04", 1]]
    assert [(str(p.period), p.why) for p in daily.time.partial_periods] == [
        ("2026-01-04", "data_not_through")
    ]

    # Replay during January 2 in New York. Both measures are selected, but only the
    # later declaration is clipped by the replay day. Each warning names its own date.
    local_window = {"from": "2026-01-04", "to": "2026-01-04", "now": "2026-01-03T01:00:00Z"}
    replay = recorded(metrics=["confirmed", "renewals"], time=local_window)
    assert str(replay.time.coverage_through) == "2025-12-31"
    assert [(p.why, p.measures) for p in replay.time.partial_periods] == [
        ("data_not_through", ["confirmed", "renewals"])
    ]
    text = render_text(replay)
    assert "coverage date (2026-01-02) for confirmed" in text
    assert "coverage date (2025-12-31) for renewals" in text

    # One source has unknown coverage; the other's declaration still marks its total.
    empty = recorded(metrics=["confirmed", "pending"], time=local_window)
    assert empty.time.coverage_through is None
    assert [(p.why, p.measures) for p in empty.time.partial_periods] == [
        ("empty_source", ["pending"]),
        ("data_not_through", ["confirmed"]),
    ]

    window = {"from": "2026-01-04", "to": "2026-01-06", "grain": "day", "fill": "zero"}
    for scope in ("2025", "all time"):
        reply = recorded(
            metrics=["entries"], time=window, **{"for": [f"account with renewals > 0 over {scope}"]}
        )
        assert str(reply.time.coverage_through) == "2026-01-06"
        assert reply.rows == [["2026-01-04", 1], ["2026-01-05", 0], ["2026-01-06", 0]]
    rate = {"rate": "conversion(entries, renewals per account, within 7 days)"}
    converted = recorded(metrics=[rate], time=window)
    assert str(converted.time.coverage_through) == "2026-01-06"
    assert converted.rows == [["2026-01-04", 0], ["2026-01-05", None], ["2026-01-06", None]]
    paired = recorded(metrics=[rate, "renewals"], time=window)
    assert str(paired.time.coverage_through) == "2025-12-31"
    assert recorded(metrics=[rate]).time.as_of is None
    by_day = recorded(
        metrics=["entries"],
        time={"grain": "day", "fill": "zero"},
        **{"for": ["account with entries > 0"]},
    )
    assert [(str(p.period), p.entities) for p in by_day.for_[0].passing] == [
        (day, int(count)) for day, count in by_day.rows
    ]
