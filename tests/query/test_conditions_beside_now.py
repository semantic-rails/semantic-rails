"""A condition between a column that holds an instant and a derived one made with `now()`, by every way
to the two: which of them came first does not depend on the package's zone, nor on whether they are
read from the counted table or looked up. The right rows are counted here, with no SQL.
"""

from __future__ import annotations

import datetime as dt
import operator

import pytest

from semantic_rails import query

NOW = dt.datetime(2026, 7, 1, 2, 30)
PEOPLE = [  # seen, left (both in UTC): each within some hours of now, and of each other
    (dt.datetime(2026, 7, 1, 2, 0), None),
    (dt.datetime(2026, 7, 1, 3, 30), None),
    (dt.datetime(2026, 6, 30, 22, 0), None),
    (dt.datetime(2026, 7, 1, 8, 0), None),
    (dt.datetime(2026, 6, 30, 9, 0), dt.datetime(2026, 6, 30, 9, 0)),
    (dt.datetime(2026, 6, 30, 9, 0), dt.datetime(2026, 6, 30, 12, 0)),
    (dt.datetime(2026, 6, 30, 9, 0), dt.datetime(2026, 6, 30, 3, 0)),
]
DERIVED = {  # what is written, and the moment it gives for one who left then
    "until_now": ("coalesce(left_utc, now())", lambda left: left or NOW),
    "hour_ago": ("date_add('hour', -1, now())", lambda left: NOW - dt.timedelta(hours=1)),
    "gone_or_now": ("if(left_utc is null, now(), left_utc)", lambda left: left or NOW),
}
TESTS = {"<": operator.lt, ">=": operator.ge, "=": operator.eq}
LISTED = f"dimensions: [seen_at, {', '.join(DERIVED)}]\n"
WRITTEN = "derived:\n" + "".join(f'  {name}: "{text}"\n' for name, (text, _) in DERIVED.items())
MODELS = {
    "people": f"table: people\nkeys: {{person: primary person}}\n{WRITTEN}{LISTED}"
    "measures: {people: count()}\n",
    "stays": f"table: stays\nkeys: {{person: unique stay}}\nvalid: [since, until]\n{WRITTEN}{LISTED}",
    "badges": f"table: badges\nkeys: {{badge_no: primary badge}}\n{WRITTEN}"
    f"  badge_no: coalesce(printed_no, 0)\n{LISTED}",
    "visits": "table: visits\nclocks: [came_at]\nmeasures: {visits: count()}\nkeys:\n"
    "  visit: primary visit\n  person: foreign person\n  stay: foreign stay\n  badge: foreign badge\n",
}
GRAPH = """\
entities: [visit, person, stay, badge]
links:
  visit ->? person: visits
  visit ->? stay: visits
  visit ->? badge: visits
"""
WAYS = {"counted": ("people", ""), "counted, by its entity": ("people", "person.")}
WAYS |= {"looked up": ("visits", "person.")}
WAYS |= {"at a moment": ("visits", "stay."), "by a computed key": ("visits", "badge.")}


def tables() -> dict:
    held = [("seen_at", "instant"), ("left_utc", "timestamp?")]
    rows = [(f"{seen}+00:00", left and f"{left}") for seen, left in PEOPLE]
    numbered = list(enumerate(rows))
    dated = [("since", "date"), ("until", "date")]
    return {
        "people": ([("person", "int"), *held], [(n, *row) for n, row in numbered]),
        "stays": (
            [("person", "int"), *dated, *held],
            [(n, "2020-01-01", "2030-01-01", *row) for n, row in numbered],
        ),
        # number 0 is not printed
        "badges": ([("printed_no", "int?"), *held], [(n or None, *row) for n, row in numbered]),
        "visits": (
            [("visit", "int"), ("person", "int"), ("stay", "int"), ("badge", "int")]
            + [("came_at", "timestamp")],
            # the last one names nobody
            [(n, n, n, n, "2026-06-30 12:00:00") for n in range(len(PEOPLE) + 1)],
        ),
    }


@pytest.fixture(scope="module", params=["America/New_York", "Asia/Tokyo", "UTC"])
def visits(request, duckdb_built, tmp_path_factory):
    return duckdb_built(
        tmp_path_factory.mktemp("visits"),
        graph=GRAPH,
        models=MODELS,
        tables=tables(),
        timezone=request.param,
    )


@pytest.mark.parametrize("way", list(WAYS))
@pytest.mark.parametrize("name", list(DERIVED))
def test_which_came_first_is_the_same_by_every_way(visits, way, name):
    metric, chain = WAYS[way]
    for sign, holds in TESTS.items():
        where = f"{chain}{name} {sign} {chain}seen_at"
        call = {"metrics": [metric], "where": [where], "time": {"now": f"{NOW.isoformat()}Z"}}
        result = query(visits.package, call, connection=visits.connection)
        assert result.rows is not None, result.message
        moment = DERIVED[name][1]
        right = sum(holds(moment(left), seen) for seen, left in PEOPLE)
        assert result.rows == [[right]], where
