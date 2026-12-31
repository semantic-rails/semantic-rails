"""The version a dated lookup reads, where the zone's clocks change.

When the clocks go back, an hour is shown twice: a later moment may show an earlier clock, or the
same one. A version holds from `valid_from` up to `valid_to`, and a call reads it at the moment
each counted row happened. So here is what plain SQL says over the stored moments, where no zone
plays a part, next to what a call reads through the dated table.
"""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = (
    "entities: [order, account, org]\nlinks:\n  order -> account: orders\n  order -> org: orders\n"
)
MODELS = {
    "account_versions": """\
table: account_versions
keys: {account_id: unique account, org_id: foreign org}
valid: [valid_from, valid_to]
dimensions: [tier]
""",
    "orders": """\
table: orders
keys: {order_id: primary order, org_id: foreign org, account_id: foreign account}
clocks: [placed_at]
measures:
  orders: count() by placed_at
""",
    "balances": """\
table: balances
keys: {account_id: foreign account}
clocks: [balance_at]
snapshot: {of: account, every: balance_at}
measures:
  balance: last(amount)
""",
    "orgs": "table: orgs\nkeys: {org_id: primary org}\n",
}
NOW = {"now": "2026-12-01T00:00:00Z"}
# The versions of account 7 as (tier, org, from, to) and the moments of its orders, in UTC.
# In New York the clocks go back at 06:00 UTC on 1 November 2026, so 01:00 to 01:59 is shown from
# 05:00 and again from 06:00, and forward at 07:00 UTC on 8 March. In Berlin they go back at
# 01:00 UTC on 25 October. Lord Howe sets its clock back by half an hour at 15:00 UTC on 4 April.
TWO = [("basic", 1, None, "{day} 05:50"), ("gold", 2, "{day} 05:50", None)]
THREE = [
    ("basic", 1, None, "{day} 05:50"),
    ("silver", 1, "{day} 05:50", "{day} 06:20"),
    ("gold", 2, "{day} 06:20", None),
]
LATE = [("gold", 2, "{day} 05:50", None)]  # no version before 05:50
ORDERS = ["{day} 05:30", "{day} 05:40", "{day} 05:55", "{day} 06:00", "{day} 06:10", "{day} 06:30"]
CHANGES = {
    "New York, back": ("America/New_York", "2026-11-01", 0),
    "New York, the day before": ("America/New_York", "2026-10-31", 0),
    "New York, forward": ("America/New_York", "2026-03-08", 60),
    "Berlin, back": ("Europe/Berlin", "2026-10-25", -300),
    "Lord Howe, back by half an hour": ("Australia/Lord_Howe", "2026-04-04", 540),
    "UTC": ("UTC", "2026-11-01", 0),
}
BY_MOMENT = """\
SELECT o.order_id, v.tier FROM orders o LEFT JOIN account_versions v
  ON v.account_id = o.account_id AND (v.valid_from IS NULL OR v.valid_from <= o.placed_at)
  AND (v.valid_to IS NULL OR v.valid_to > o.placed_at)
ORDER BY 1, 2"""


def _at(text, day, shift, end):
    """A moment of the case: the text's time on its day, `shift` minutes later, as stored. A
    day alone is itself."""
    if text is None or text == day:
        return text
    hours, minutes = map(int, text.format(day=day)[-5:].split(":"))
    total = hours * 60 + minutes + shift
    return f"{day} {total // 60:02d}:{total % 60:02d}:00{end}"


def _built(tmp_path, duckdb_built, change, versions, kind, dated=("instant", "instant")):
    zone, day, shift = CHANGES[change]
    end = "+00" if kind == "instant" else ""
    ends = ["+00" if each == "instant" else "" for each in dated]
    tables = {
        "account_versions": (
            [
                ("account_id", "int"),
                ("org_id", "int"),
                ("tier", "text"),
                ("valid_from", f"{dated[0]}?"),
                ("valid_to", f"{dated[1]}?"),
            ],
            [
                (7, org, tier, _at(start, day, shift, ends[0]), _at(stop, day, shift, ends[1]))
                for tier, org, start, stop in versions
            ],
        ),
        "orders": (
            [("order_id", "int"), ("account_id", "int"), ("org_id", "int"), ("placed_at", kind)],
            [(n, 7, 1 + n % 2, _at(at, day, shift, end)) for n, at in enumerate(ORDERS)],
        ),
        "balances": (
            [("account_id", "int"), ("balance_at", kind), ("amount", "int")],
            [(7, _at("{day} 06:10", day, shift, end), 100)],
        ),
        "orgs": ([("org_id", "int")], [(1,), (2,)]),
    }
    return duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables=tables, timezone=zone)


def _by_moment(built, sql=BY_MOMENT):
    with duckdb.connect(built.connection["path"]) as db:
        db.execute("SET TimeZone = 'UTC'; SET schema = 'shop'")
        return db.execute(sql).fetchall()


@pytest.mark.parametrize("kind", ["instant", "timestamp"])
@pytest.mark.parametrize("versions", [TWO, THREE, LATE], ids=["two", "three", "one, late"])
@pytest.mark.parametrize("change", CHANGES)
def test_an_order_reads_the_version_of_its_moment(tmp_path, duckdb_built, change, versions, kind):
    built = _built(tmp_path, duckdb_built, change, versions, kind, (kind, kind))
    expected = _by_moment(built)
    assert len(expected) == len(ORDERS)  # by moments, each order has one version or none
    call = {"metrics": ["orders"], "by": ["order", "account.tier"], "time": NOW, "limit": 100}
    result = query(built.package, call, connection=built.connection)
    assert result.rows is not None, result.message
    assert sorted((row[0], row[1]) for row in result.rows) == sorted(expected, key=str)
    assert all(row[2] == 1 for row in result.rows)
    # the counts beside the answer say the same: how many orders found no version
    without = sum(tier is None for _, tier in expected)
    found = [u.rows for u in result.unmatched if (u.step, u.case) == ("account", "no_version")]
    assert found == [without]
    total = query(built.package, {"metrics": ["orders"], "time": NOW}, connection=built.connection)
    assert total.rows == [[len(ORDERS)]]


@pytest.mark.parametrize("change", ["New York, back", "Berlin, back"])
def test_a_balance_reads_the_version_of_its_moment(tmp_path, duckdb_built, change):
    built = _built(tmp_path, duckdb_built, change, TWO, "instant")
    call = {"metrics": ["balance"], "by": ["account.tier"], "time": NOW}
    result = query(built.package, call, connection=built.connection)
    # the balance was read twenty minutes after the account became gold
    assert result.rows == [["gold", 100]], result.message


@pytest.mark.parametrize("org", [1, 2])
@pytest.mark.parametrize("change", ["New York, back", "New York, the day before"])
def test_under_a_row_condition_a_version_is_read_at_the_orders_moment(
    tmp_path, duckdb_built, change, org
):
    """A caller of one org reads a version's tier where the version that holds at the order's
    moment is that org's own, and a blank where it is another's."""
    built = _built(tmp_path, duckdb_built, change, TWO, "instant")
    expected = _by_moment(
        built,
        BY_MOMENT.replace(
            "v.tier FROM", "CASE WHEN v.org_id = o.org_id THEN v.tier END FROM"
        ).replace("ORDER BY", f"WHERE o.org_id = {org} ORDER BY"),
    )
    own_rows = RowCondition(where="org = :callers_org", params={"callers_org": org})
    call = {"metrics": ["orders"], "by": ["order", "account.tier"], "time": NOW, "limit": 100}
    view = CallerView(row_conditions={"org": own_rows})
    result = query(built.package, call, connection=built.connection, caller_view=view)
    assert result.rows is not None, result.message
    assert sorted((row[0], row[1]) for row in result.rows) == sorted(expected, key=str)


@pytest.mark.parametrize("kind", ["instant", "timestamp"])
def test_a_version_dated_by_a_day_begins_with_the_first_of_two_midnights(
    tmp_path, duckdb_built, kind
):
    """On the Azores the clocks go back from 01:00 to 00:00 on 25 October 2026, at 01:00 UTC, so
    that day's first hour is shown twice. A version dated from that day is read by every order
    whose clock shows the day: those of the first pass too, which lie before the moment that
    DuckDB makes of `2026-10-25 00:00` there, the second midnight."""
    zone, day = "Atlantic/Azores", "2026-10-25"
    end = "+00" if kind == "instant" else ""
    stored = ["2026-10-24 23:30", f"{day} 00:10", f"{day} 00:50", f"{day} 01:10", f"{day} 01:50"]
    tables = {
        "account_versions": (
            [
                ("account_id", "int"),
                ("org_id", "int"),
                ("tier", "text"),
                ("valid_from", "date?"),
                ("valid_to", "date?"),
            ],
            [(7, 1, "basic", None, day), (7, 2, "gold", day, None)],
        ),
        "orders": (
            [("order_id", "int"), ("account_id", "int"), ("org_id", "int"), ("placed_at", kind)],
            [(n, 7, 1, f"{at}:00{end}") for n, at in enumerate(stored)],
        ),
        "balances": ([("account_id", "int"), ("balance_at", kind), ("amount", "int")], []),
        "orgs": ([("org_id", "int")], [(1,), (2,)]),
    }
    built = duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables=tables, timezone=zone)
    call = {"metrics": ["orders"], "by": ["order", "account.tier"], "time": NOW, "limit": 100}
    result = query(built.package, call, connection=built.connection)
    assert result.rows is not None, result.message
    # 23:30 UTC the day before shows 23:30 of the 24th; every later one shows the 25th
    tiers = ["basic", "gold", "gold", "gold", "gold"]
    assert sorted((row[0], row[1]) for row in result.rows) == list(enumerate(tiers))


@pytest.mark.parametrize("kind", ["instant", "timestamp"])
@pytest.mark.parametrize("change", ["New York, back", "Lord Howe, back by half an hour", "UTC"])
def test_versions_dated_by_days_begin_at_midnight_on_the_zones_clock(
    tmp_path, duckdb_built, change, kind
):
    """A date has no time of day: it is its own day in every zone, so the version of a day is
    read by every order whose clock shows that day, in the hour that comes twice too."""
    zone, day, _ = CHANGES[change]
    versions = [("basic", 1, None, day), ("gold", 2, day, None)]
    built = _built(tmp_path, duckdb_built, change, versions, kind, ("date", "date"))
    # a plain timestamp is stored in UTC
    moment = "o.placed_at" if kind == "instant" else "timezone('UTC', o.placed_at)"
    by_day = BY_MOMENT.replace("o.placed_at", f"CAST(timezone('{zone}', {moment}) AS DATE)")
    expected = _by_moment(built, by_day)
    call = {"metrics": ["orders"], "by": ["order", "account.tier"], "time": NOW, "limit": 100}
    result = query(built.package, call, connection=built.connection)
    assert result.rows is not None, result.message
    assert sorted((row[0], row[1]) for row in result.rows) == sorted(expected, key=str)


LISTED = {
    "zone_terms": """\
table: zone_terms
keys: {zone_id: unique zone}
valid: [valid_from, valid_to]
""",
    "trips": """\
table: trips
keys: {zone_id: foreign zone}
clocks: [trip_at]
dimensions: [label]
measures:
  trips: count()
""",
}
TRIPS = ["05:40", "05:55", "06:10", "06:55"]


@pytest.mark.parametrize("listed", ["until 05:50", "from 05:50"])
@pytest.mark.parametrize("change", ["New York, back", "New York, the day before"])
def test_a_condition_on_a_dated_entity_is_tested_at_the_trips_moment(
    tmp_path, duckdb_built, change, listed
):
    """The caller may see the trips of zone 1, which is listed until, or from, 05:50 UTC: a trip is
    theirs when the zone was listed at the trip's own moment. In New York on 1 November 2026 the
    trip of 06:10 UTC shows 01:10, before the 01:50 that 05:50 UTC shows."""
    zone, day, _ = CHANGES[change]
    edge = f"{day} 05:50:00+00"
    term = (1, None, edge) if listed == "until 05:50" else (1, edge, None)
    tables = {
        "zone_terms": (
            [("zone_id", "int"), ("valid_from", "instant?"), ("valid_to", "instant?")],
            [term, (2, None, None)],
        ),
        "trips": (
            [("zone_id", "int"), ("trip_at", "instant"), ("label", "text")],
            [(z, f"{day} {at}:00+00", f"zone {z} at {at}") for at in TRIPS for z in (1, 2)],
        ),
    }
    built = duckdb_built(
        tmp_path, graph="entities: [zone]\n", models=LISTED, tables=tables, timezone=zone
    )
    by_moment = """\
SELECT t.label FROM trips t JOIN zone_terms z ON z.zone_id = t.zone_id
  AND (z.valid_from IS NULL OR z.valid_from <= t.trip_at)
  AND (z.valid_to IS NULL OR z.valid_to > t.trip_at)
WHERE z.zone_id = 1 ORDER BY 1"""
    expected = [list(row) for row in _by_moment(built, by_moment)]
    assert len(expected) == (1 if listed == "until 05:50" else 3)
    view = CallerView(row_conditions={"zone": RowCondition(where="zone = :z", params={"z": 1})})
    result = query(built.package, {"by": ["label"]}, connection=built.connection, caller_view=view)
    assert result.rows == expected, result.message
    counted = query(
        built.package, {"metrics": ["trips"]}, connection=built.connection, caller_view=view
    )
    assert counted.rows == [[len(expected)]], counted.message


VISITS = "table: visits\nkeys: {visit_id: primary visit, account_id: foreign account}\nmeasures: {visits: count()}\n"


@pytest.mark.parametrize("now", ["05:40", "05:55", "06:10", "06:55"])
def test_a_row_with_no_clock_reads_the_version_of_now(tmp_path, duckdb_built, now):
    """A visit has no clock, so it reads its account's tier as of now. The account became gold at
    05:50 UTC on 1 November 2026; in New York 06:10 UTC shows 01:10, before the 01:50 of then."""
    tables = {
        "account_versions": (
            [
                ("account_id", "int"),
                ("tier", "text"),
                ("valid_from", "instant?"),
                ("valid_to", "instant?"),
            ],
            [
                (7, "basic", None, "2026-11-01 05:50:00+00"),
                (7, "gold", "2026-11-01 05:50:00+00", None),
            ],
        ),
        "visits": ([("visit_id", "int"), ("account_id", "int")], [(1, 7)]),
    }
    models = {
        "account_versions": MODELS["account_versions"].replace(", org_id: foreign org", ""),
        "visits": VISITS,
    }
    built = duckdb_built(
        tmp_path,
        graph="entities: [visit, account]\nlinks:\n  visit -> account: visits\n",
        models=models,
        tables=tables,
        timezone="America/New_York",
    )
    call = {"metrics": ["visits"], "by": ["account.tier"], "time": {"now": f"2026-11-01T{now}:00Z"}}
    result = query(built.package, call, connection=built.connection)
    assert result.rows == [["basic" if now < "05:50" else "gold", 1]], result.message


JOINED = {
    "events": """\
table: events
keys: {event_id: primary event, org_id: foreign org}
measures: {events: count()}
""",
    "members": """\
table: members
keys: {member_id: primary member, org_id: foreign org, plan_id: foreign plan}
clocks: [joined_at]
""",
    "guests": "table: guests\nkeys: {guest_id: primary guest, plan_id: foreign plan}\n",
    "visits": """\
table: visits
keys: {guest_id: foreign guest, org_id: foreign org}
clocks: [visited_at]
""",
    "plan_tiers": """\
table: plan_tiers
keys: {plan_id: unique plan, level_id: foreign level}
valid: [valid_from, valid_to]
dimensions: [tier]
""",
}
JOINED_GRAPH = """\
entities: [event, org, member, guest, plan, level]
links:
  event -> org: events
  guest <-> org: visits
  guest -> plan: guests
  member -> org: members
  member -> plan: members
  plan -> level: plan_tiers
"""
FROM_0550 = [("gold", "05:50", None)]
FROM_0620 = [("gold", "06:20", None)]
IN_TURN = [("basic", None, "05:50"), ("silver", "05:50", "06:20"), ("gold", "06:20", None)]


def _events_by_plan(tmp_path, duckdb_built, day, kind, at_times, versions, name):
    """One event of an org whose member joined at the first of the times, and whose guest came at
    each of them, by a name read past any(): the rows, and how many rows and keys each check of
    the plan's versions counts."""
    end = "+00" if kind == "instant" else ""

    def at(time):
        return None if time is None else f"{day} {time}:00{end}"

    levels = {"basic": 1, "silver": 2, "gold": 3}
    tables = {
        "events": ([("event_id", "int"), ("org_id", "int")], [(1, 1)]),
        "members": (
            [("member_id", "int"), ("org_id", "int"), ("plan_id", "int"), ("joined_at", kind)],
            [(1, 1, 7, at(at_times[0]))],
        ),
        "guests": ([("guest_id", "int"), ("plan_id", "int")], [(5, 7)]),
        "visits": (
            [("guest_id", "int"), ("org_id", "int"), ("visited_at", kind)],
            [(5, 1, at(time)) for time in at_times],
        ),
        "plan_tiers": (
            [
                ("plan_id", "int"),
                ("level_id", "int"),
                ("tier", "text"),
                ("valid_from", f"{kind}?"),
                ("valid_to", f"{kind}?"),
            ],
            [(7, levels[tier], tier, at(start), at(stop)) for tier, start, stop in versions],
        ),
    }
    built = duckdb_built(
        tmp_path, graph=JOINED_GRAPH, models=JOINED, tables=tables, timezone="America/New_York"
    )
    call = {"metrics": ["events"], "by": [name], "time": NOW}
    result = query(built.package, call, connection=built.connection)
    assert result.rows is not None, result.message
    names = {None: None} | {level: tier for tier, level in levels.items()}
    rows = [[names[key] if name.endswith("level") else key, count] for key, count in result.rows]
    checks = {"no_version", "two_versions"}
    counts = {u.case: (u.rows, u.keys) for u in result.unmatched if u.case in checks}
    return sorted(rows, key=str), counts


@pytest.mark.parametrize(
    "name", ["org.any(member).plan.tier", "org.any(member).plan.level", "org.any(guest).plan.tier"]
)
@pytest.mark.parametrize("kind", ["instant", "timestamp"])
@pytest.mark.parametrize("day", ["2026-11-01", "2026-10-31"], ids=["back", "the day before"])
@pytest.mark.parametrize(
    ("time", "versions", "tier"),
    [
        ("06:10", FROM_0550, "gold"),  # shows 01:10, before the 01:50 that 05:50 shows
        ("05:30", FROM_0620, None),  # shows 01:30, after the 01:20 that 06:20 shows
        ("05:30", IN_TURN, "basic"),  # shows a time that basic and gold both hold
    ],
    ids=["found", "not found", "one of three"],
)
def test_the_counts_past_any_read_the_version_of_the_members_moment(
    tmp_path, duckdb_built, time, versions, tier, day, kind, name
):
    """The counts beside the answer say what the answer shows: the plan has no version at the
    moment the member joined, or the guest came, only where the tier is blank, and never has two."""
    rows, counts = _events_by_plan(tmp_path, duckdb_built, day, kind, [time], versions, name)
    assert rows == [[tier, 1]]
    missing = int(tier is None)
    assert counts == {"no_version": (missing, missing), "two_versions": (0, 0)}


@pytest.mark.parametrize("kind", ["instant", "timestamp"])
@pytest.mark.parametrize("day", ["2026-11-01", "2026-10-31"], ids=["back", "the day before"])
def test_a_guest_who_came_twice_at_one_shown_time_meets_one_version_each_time(
    tmp_path, duckdb_built, day, kind
):
    """On 1 November both 05:30 and 06:30 UTC show 01:30 in New York. The guest's plan was
    basic at the first and gold at the second, and had one version at each."""
    rows, counts = _events_by_plan(
        tmp_path, duckdb_built, day, kind, ["05:30", "06:30"], IN_TURN, "org.any(guest).plan.tier"
    )
    assert rows == [["basic", 1], ["gold", 1]]
    assert counts == {"no_version": (0, 0), "two_versions": (0, 0)}
