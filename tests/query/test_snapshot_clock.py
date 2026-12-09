"""Opening and closing levels and a replayable clock on a table with one row per day."""

import pytest

from semantic_rails import check_package, query


@pytest.fixture(scope="module")
def levels(verifier_warehouse):
    return verifier_warehouse.build(
        graph="entities: []",
        models={
            "levels": """
table: levels
clocks: [on_day]
snapshot: {every: on_day}
derived:
  replay_day: date_trunc('day', now())
  age_days: date_diff('day', on_day, now())
dimensions: [replay_day]
measures:
  opening: first(amount)
  closing: last(amount)
  age_at_close: last(age_days)
  carried: {is: last(amount), gaps: carry_forward}
"""
        },
        timezone="America/Los_Angeles",
        tables={
            "levels": (
                [("on_day", "timestamp?"), ("amount", "int")],
                [
                    ("2026-01-05 15:00:00", 2),
                    ("2026-01-18 15:00:00", 8),
                    ("2026-02-05 15:00:00", 3),
                ],
            )
        },
    )


def test_entityless_snapshot_and_replay_clock(verifier_warehouse, levels):
    connection = verifier_warehouse.connection
    for hour, day in (("06", "2026-03-01"), ("10", "2026-03-02")):
        result = query(
            levels,
            {
                "metrics": ["opening", "closing", "carried", "age_at_close"],
                "by": ["replay_day"],
                "time": {"from": "2026-01", "to": "2026-01", "now": f"2026-03-02T{hour}:00:00Z"},
            },
            connection=connection,
        )
        assert result.verdict == "defined", (result.message, result.warehouse_error)
        (row,) = result.rows
        assert row[0] == day and [int(n) for n in row[1:]] == [2, 8, 8, 43]
        assert [str(col.read_on[0].day) for col in result.columns[1:]] == [
            "2026-01-05",
            "2026-01-18",
            "2026-01-18",
            "2026-01-18",
        ]

    def check_grain():
        report = check_package(levels, only=["snapshot_grain"], connection=connection)
        (item,) = report.live.items
        return item.status, item.counts["repeated_pairs"]

    assert check_grain() == ("ok", 0)
    verifier_warehouse.run(
        f"INSERT INTO {verifier_warehouse.schema}.levels VALUES ('2026-01-06 03:00:00', 12)"
    )
    assert check_grain() == ("fail", 1)
    verifier_warehouse.run(f"INSERT INTO {verifier_warehouse.schema}.levels VALUES (NULL, 99)")
    result = query(levels, {"metrics": ["carried"]}, connection=connection)
    assert result.rows == [[3]]
    undated = query(
        levels, {"metrics": ["carried"], "where": ["on_day is null"]}, connection=connection
    )
    assert undated.rows == [[None]]


def test_replay_clock_with_zoned_and_plain_timestamps(verifier_warehouse):
    wh = verifier_warehouse
    offset = "" if wh.name == "clickhouse" else "+00:00"
    times = ["2026-01-01 23:59:00", "2026-01-02 00:00:00", "2026-01-02 01:00:00"]
    package = wh.build(
        graph="entities: []",
        models={
            "moments": """
table: moments
clocks: [plain_at]
derived:
  replay: now()
  later: coalesce(now(), occurred_at)
  age_days: date_diff('day', occurred_at, now())
measures:
  latest_event: max(occurred_at)
  latest_replay: max(replay) where occurred_at is not null
  before_instant: count() where occurred_at < replay
  before_timestamp: count() where replay > plain_at
  before_later: count() where occurred_at < later
  total_age: sum(age_days)
"""
        },
        tables={
            "moments": (
                [("occurred_at", "instant"), ("plain_at", "timestamp")],
                [(ts + offset, ts) for ts in times],
            )
        },
        timezone="America/Los_Angeles",
    )
    result = query(
        package,
        {
            "metrics": ["before_instant", "before_timestamp", "before_later", "total_age"],
            "time": {"now": "2026-01-02T00:30:00Z"},
        },
        connection=wh.connection,
    )
    assert result.rows == [[2, 2, 2, 1]], (result.message, result.warehouse_error)
    temporal_average = query(
        package,
        {"metrics": [{"mean": "avg(latest_replay per day)"}]},
        connection=wh.connection,
    )
    assert temporal_average.reason == "forbidden_by_rule"
    assert temporal_average.warehouse_error is None
    for condition, expected, window in (
        ("latest_event < latest_replay", 0, {}),
        ("latest_event > latest_replay", 1, {}),
        (
            "latest_event < latest_replay",
            0,
            {"from": "2026-01", "to": "2026-01", "grain": "day", "fill": "zero"},
        ),
        (
            "latest_event > latest_replay",
            1,
            {"from": "2026-01", "to": "2026-01", "grain": "day", "fill": "zero"},
        ),
    ):
        grouped = query(
            package,
            {
                "metrics": ["latest_event", "latest_replay"],
                "time": {"now": "2026-01-02T00:30:00Z", **window},
                "having": [condition],
            },
            connection=wh.connection,
        )
        assert grouped.rows is not None, (grouped.message, grouped.warehouse_error)
        assert len(grouped.rows) == expected
