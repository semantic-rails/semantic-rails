"""The least and the greatest of times with a zone, where its clocks change.

When the clocks go back, an hour comes twice: a later moment may show an earlier clock, or the same
one. Python compares two times of one zone by the clock, the warehouse by the moment. So here is
what plain SQL says of the rows, in microseconds since 1970, next to the summaries read from them.
"""

from __future__ import annotations

import datetime as dt

import duckdb
import pytest

from semantic_rails import query

MODELS = {
    "sights": """\
table: sights
keys: {sight: primary sight}
clocks: [noted_on]
dimensions: [kind, seen_at]
measures:
  sights: count()
  seen: max(seen_at) by noted_on
"""
}
COLUMNS = [("sight", "int"), ("kind", "text"), ("noted_on", "date"), ("seen_at", "instant")]
# Two moments in UTC on either side of the change, and whether both show the same clock. In New York
# the clocks go back at 06:00 UTC on 1 November 2026 and forward at 07:00 on 8 March; in Berlin at
# 01:00 UTC on 25 October and on 29 March.
MOMENTS = {
    "New York, back": ("America/New_York", "2026-11-01 05:40", "2026-11-01 06:30", False),
    "New York, back, one clock": ("America/New_York", "2026-11-01 05:30", "2026-11-01 06:30", True),
    "New York, forward": ("America/New_York", "2026-03-08 06:40", "2026-03-08 07:30", False),
    "Berlin, back": ("Europe/Berlin", "2026-10-25 00:40", "2026-10-25 01:30", False),
    "Berlin, back, one clock": ("Europe/Berlin", "2026-10-25 00:30", "2026-10-25 01:30", True),
    "Berlin, forward": ("Europe/Berlin", "2026-03-29 00:40", "2026-03-29 01:30", False),
    "UTC in November": ("UTC", "2026-11-01 05:40", "2026-11-01 06:30", False),
    "UTC in October": ("UTC", "2026-10-25 00:40", "2026-10-25 01:30", False),
}
CALLS = {
    "a value": {"metrics": ["seen"], "by": ["kind"]},
    "a group": {"metrics": ["sights"], "by": ["seen_at"]},
    "one of two groups": {"metrics": ["sights"], "by": ["kind", "seen_at"]},
    "a listing": {"metrics": [], "by": ["seen_at"]},
}


def micros(text: str) -> int:
    since = dt.datetime.fromisoformat(text) - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    return since // dt.timedelta(microseconds=1)


@pytest.mark.parametrize("place", CALLS)
@pytest.mark.parametrize("change", MOMENTS)
def test_times_are_summarized_by_their_moment(tmp_path, duckdb_built, change, place):
    zone, earlier, later, one_clock = MOMENTS[change]
    rows = [(1, "a", "2026-01-02", f"{earlier}:00+00"), (2, "b", "2026-01-02", f"{later}:00+00")]
    built = duckdb_built(
        tmp_path,
        graph="entities: [sight]\n",
        models=MODELS,
        tables={"sights": (COLUMNS, rows)},
        timezone=zone,
    )
    with duckdb.connect(built.connection["path"]) as db:
        expected = db.execute(
            "SELECT epoch_us(min(seen_at)), epoch_us(max(seen_at)), count(DISTINCT seen_at) "
            "FROM shop.sights"
        ).fetchone()
    result = query(built.package, CALLS[place], connection=built.connection)
    assert result.rows_total == 2, result.message
    column = "seen" if place == "a value" else "seen_at"
    found = result.column_summaries[column]
    assert (micros(found.min), micros(found.max)) == expected[:2]
    assert found.values == (None if place == "a value" else expected[2])
    # Read from the rows, but where their number of different times is the warehouse's to count: of
    # two times that show one clock, the driver decides whether Python tells them apart.
    if not one_clock or place == "a value":
        asked = "column_summaries" in [s.for_ for s in result.sql_also]
        assert asked == (place == "one of two groups")
