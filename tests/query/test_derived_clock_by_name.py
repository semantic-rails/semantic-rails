"""A clock written under `derived:` answers by its name as it does written out, in a package whose
zone is not UTC. `now()` is a UTC time, and what is counted from it is read in UTC too. The right
answers are worked out here from the moments themselves, with no SQL.
"""

from __future__ import annotations

import datetime as dt

import pytest

from semantic_rails import query

NOW = dt.datetime(2026, 7, 1, 2, 30)
REPAIRS = [  # opened and closed, both in UTC
    (dt.datetime(2026, 7, 1, 2, 0), None),
    (dt.datetime(2026, 6, 30, 23, 10), None),
    (dt.datetime(2026, 6, 30, 12, 0), None),
    (dt.datetime(2026, 6, 29, 20, 0), dt.datetime(2026, 6, 30, 8, 0)),
    (dt.datetime(2026, 6, 30, 1, 0), dt.datetime(2026, 6, 30, 23, 0)),
]
UNTIL_NOW, STILL_OPEN, A_DAY_AGO = (
    "coalesce(closed_utc, now())",
    "if(closed_utc is null, now(), closed_utc)",
    "date_add('day', -1, now())",
)
MODEL = f"""\
table: repairs
keys: {{repair: primary repair}}
derived:
  until_now: {UNTIL_NOW}
  still_open: {STILL_OPEN}
  a_day_ago: {A_DAY_AGO}
measures:
  repairs: count()
  days_open: max(date_diff('day', opened_at, until_now))
  days_written_out: max(date_diff('day', opened_at, {UNTIL_NOW}))
  hours_open: max(date_diff('hour', opened_at, still_open))
  hours_written_out: max(date_diff('hour', opened_at, {STILL_OPEN}))
  hours_moved: max(date_diff('hour', opened_at, date_add('hour', 1, until_now)))
  hours_since: max(date_diff('hour', a_day_ago, opened_at))
  hours_since_written_out: max(date_diff('hour', {A_DAY_AGO}, opened_at))
"""
NAMES = [line.split(":")[0].strip() for line in MODEL.split("measures:\n")[1].splitlines()][1:]
CALL = {
    "metrics": NAMES,
    "by": ["repair"],
    "order": ["repair"],
    "time": {"now": f"{NOW.isoformat()}Z"},
}


def days(start: dt.datetime, end: dt.datetime) -> int:
    """The midnights of UTC between the two."""
    return (end.date() - start.date()).days


def hours(start: dt.datetime, end: dt.datetime) -> int:
    first, last = (moment.replace(minute=0) for moment in (start, end))
    return round((last - first) / dt.timedelta(hours=1))


def right() -> list[list[int]]:
    rows = []
    for number, (opened, closed) in enumerate(REPAIRS):
        end = closed or NOW
        open_days, open_hours = days(opened, end), hours(opened, end)
        moved = hours(opened, end + dt.timedelta(hours=1))
        since = hours(NOW - dt.timedelta(days=1), opened)
        rows.append([number, open_days, open_days, open_hours, open_hours, moved, since, since])
    return rows


@pytest.mark.parametrize("zone", ["America/New_York", "Asia/Tokyo", "UTC"])
def test_a_derived_clock_answers_by_its_name_as_it_does_written_out(duckdb_built, tmp_path, zone):
    held = [
        (number, f"{opened}+00:00", closed and f"{closed}")
        for number, (opened, closed) in enumerate(REPAIRS)
    ]
    columns = [("repair", "int"), ("opened_at", "instant"), ("closed_utc", "timestamp?")]
    desk = duckdb_built(
        tmp_path,
        graph="entities: [repair]\n",
        models={"repairs": MODEL},
        tables={"repairs": (columns, held)},
        timezone=zone,
    )
    reply = query(desk.package, CALL, connection=desk.connection)
    assert reply.rows == right(), reply.message
