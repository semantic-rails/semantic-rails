"""Every kind of statement the engine writes, run at least once on DuckDB and on each hosted
warehouse: Snowflake, Databricks, MotherDuck, BigQuery and Athena.

On a hosted warehouse it runs only when that warehouse's switch is set (`.env.example`), in a schema
of its own that is dropped after the module. CI sets no switch, so there it runs on DuckDB alone. It
is kept small, because every statement on a hosted warehouse costs money. The answers are the same
on every warehouse. The other modules of this folder hold the engine's answers in depth.

The data has one row of each kind that is hard to count. Of six visits, one names no site (5), one
names a site that no table holds (6), and two (2 and 3) meet two versions of their site's plan.
Visit 3 is on 1 February in UTC and on 31 January in Denver, the package's zone. Site 3 has no
visit, no tag, and no stock on the last day or on 29 January, between two days it was counted on. A bill's clock is a date, on the first of a month, and
a signal's clock has an offset, which puts it in another month than its written time read as UTC
would. The answers below are worked out from these rows by hand.

A second package is in UTC, over one table that holds each moment four times: as a date, as a plain
timestamp, and as an instant of each kind. All four count it in the same month, in a session that
begins in another zone, except on Athena, whose sessions are all in UTC.

One call asks for weeks, on Snowflake in a session that begins with Sunday as the first day of a
week, as an account or a user may set it. The other warehouses have no such setting.

`check` and `profile` are run once each, on that table. The check for the gaps of a snapshot is run on
the stock.

A run on a hosted warehouse ends by printing how long the checks of each call took, and which of them
ended past the time that a call gives them.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest

from semantic_rails import (
    CallerView,
    Package,
    RowCondition,
    _answer,
    check_package,
    load_package,
    query,
)
from semantic_rails._connection import WarehouseConnection, binds_parameters
from semantic_rails.api import profile
from semantic_rails.result import OtherStatement, QueryResult

GRAPH = "entities: [site, tag]\nlinks:\n  site <-> tag: site_tags\n"
MODELS = {
    "visits": """\
table: visits
keys:
  site_id: foreign site
clocks: [visited_at]
derived:
  party: cast(party_text, 'integer')
  stop: concat(channel, '-', site_id)
dimensions: [channel, booked_channel, party, stop]
measures:
  visits: count()
  spend: sum(amount) as usd
  peak: max(amount)
  people: sum(party)
""",
    "sites": """\
table: sites
keys:
  site_id: primary site
dimensions: [city, is_open]
measures:
  sites: count()
""",
    "site_plans": """\
table: site_plans
keys:
  site_id: unique site
valid: [valid_from, valid_to]
dimensions: [plan]
""",
    "site_tags": "table: site_tags\nkeys:\n  site_id: foreign site\n  tag: foreign tag\n",
    "stock": """\
table: stock
keys:
  site_id: foreign site
clocks: [counted_at]
snapshot: {of: site, every: counted_at}
measures:
  units: last(on_hand)
""",
    "bills": "table: bills\nclocks: [billed_on]\nmeasures:\n  billed: sum(units)\n",
    "signals": """\
table: signals
clocks: [heard_at]
derived:
  midnights: date_diff('day', heard_at, ended_at)
measures:
  signals: count()
  nights: sum(midnights)
""",
}
TABLES = {
    "visits": (
        [
            ("visit_id", "int"),
            ("site_id", "int?"),
            ("visited_at", "timestamp"),
            ("amount", "money"),
            ("channel", "text"),
            ("booked_channel", "text"),
            ("party_text", "text"),
        ],
        [
            (1, 1, "2026-01-05 10:00:00", "1.00", "web", "web", "1"),
            (2, 1, "2026-01-20 10:00:00", "4.00", "shop", "web", "2"),
            (3, 1, "2026-02-01 03:00:00", "5.00", "web", "web", "2"),
            (4, 2, "2026-02-02 10:00:00", "2.50", "web", "web", "none"),
            (5, None, "2026-02-03 10:00:00", "7.25", "web", "web", "none"),
            (6, 99, "2026-02-03 11:00:00", "3.00", "shop", "shop", "none"),
        ],
    ),
    "sites": (
        [("site_id", "int"), ("city", "text"), ("is_open", "bool")],
        [(1, "Oslo", True), (2, "Lima", False), (3, "Oslo", True)],
    ),
    "site_plans": (
        [
            ("site_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("plan", "text"),
        ],
        [
            (1, "2025-01-01 00:00:00", None, "basic"),
            (1, "2026-01-10 00:00:00", None, "pro"),
            (2, "2025-01-01 00:00:00", None, "basic"),
        ],
    ),
    "site_tags": (
        [("site_id", "int"), ("tag", "text")],
        [(1, "indoor"), (1, "kiosk"), (2, "kiosk")],
    ),
    "stock": (
        [("site_id", "int"), ("counted_at", "timestamp"), ("on_hand", "int")],
        [
            (1, "2026-01-30 12:00:00", 5),
            (1, "2026-01-31 12:00:00", 7),
            (2, "2026-01-29 12:00:00", 2),
            (2, "2026-01-30 12:00:00", 1),
            (2, "2026-01-31 12:00:00", 4),
            (3, "2026-01-28 12:00:00", 8),
            (3, "2026-01-30 12:00:00", 9),
        ],
    ),
    "bills": (
        [("billed_on", "date"), ("units", "int")],
        [("2026-01-01", 1), ("2026-02-01", 2), ("2026-03-01", 4)],
    ),
    # In Denver: 3:00 to 20:00 on 1 February, 4:00 on 1 February to 0:30 on the 2nd, and 23:00 on
    # 31 January to 0:00 on 1 February, so 0, 1 and 1 midnights. By their written days they have
    # none, and in UTC only the first two have one.
    "signals": (
        [("heard_at", "instant"), ("ended_at", "instant")],
        [
            ("2026-02-01 05:00:00-05:00", "2026-02-01 22:00:00-05:00"),
            ("2026-02-01 06:00:00-05:00", "2026-02-01 23:30:00-08:00"),
            ("2026-02-01 08:00:00+02:00", "2026-02-01 09:00:00+02:00"),
        ],
    ),
    "pipeline_loads": (
        [("table_name", "text"), ("loaded_from", "date?"), ("loaded_through", "date")],
        [("bills", "2026-02-01", "2026-03-01"), ("visits", None, "2026-02-28")],
    ),
}
LOADS = (
    "loads: {table: pipeline_loads, name: table_name, from: loaded_from, through: loaded_through}\n"
)
LOADS_CALL = {
    "metrics": ["billed"],
    "time": {
        "from": "2026-01",
        "to": "2026-03",
        "grain": "month",
        "fill": "zero",
        "now": "2026-03-20T12:00:00Z",
    },
}

MONTHLY = {"grain": "month", "now": "2026-03-01T12:00:00Z"}
NO_SITE = {("site", "blank_key"): (1, None), ("site", "no_member"): (1, 1)}
# name: (the call, its answer). `unmatched` leaves out the counts of 0. A summary is a column's
# different values on a group or time column, and its least, greatest and median on a value column.
CASES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    # The page is full, so its rows are counted by a statement. The mean of 10.00 over 3 visits
    # has more digits than a float's text holds on some warehouses.
    "month_and_lookup": (
        {
            "metrics": ["visits", "spend", {"mean": "spend / visits"}],
            "by": ["site.city"],
            "time": MONTHLY,
            "limit": 2,
        },
        {
            "rows": [
                ["2026-01-01", "Oslo", 3, 10, 3.333333333333],
                ["2026-02-01", "Lima", 1, 2.5, 2.5],
            ],
            "rows_total": 3,
            "totals": {"visits": 6, "spend": 22.75, "mean": 3.791666666667},
            "data_through": {"visits": dt.date(2026, 2, 3), "spend": dt.date(2026, 2, 3)},
            "unmatched": {"visits": NO_SITE, "spend": NO_SITE},
            "summaries": {
                "month": 2,
                "site.city": 2,
                "visits": (1, 3, 2),
                "spend": (2.5, 10.25, 10),
                "mean": (2.5, 5.125, 3.333333333333),
            },
            "for": [],
        },
    ),
    # Visits 2 and 3 meet both versions of site 1's plan: each counts under both, once in total.
    "overlapping_versions": (
        {"metrics": ["visits"], "by": ["site.plan"]},
        {
            "rows": [["basic", 4], ["pro", 2], [None, 2]],
            "rows_total": 3,
            "totals": {"visits": 6},
            "data_through": {},
            "unmatched": {"visits": {**NO_SITE, ("site", "two_versions"): (2, 1)}},
            "summaries": {"site.plan": 2, "visits": (2, 4, 2)},
            "for": [],
        },
    ),
    "boolean_group": (
        {"metrics": ["visits"], "by": ["site.is_open"]},
        {
            "rows": [[False, 1], [True, 3], [None, 2]],
            "rows_total": 3,
            "totals": {"visits": 6},
            "data_through": {},
            "unmatched": {"visits": NO_SITE},
            "summaries": {"site.is_open": 2, "visits": (1, 3, 2)},
            "for": [],
        },
    ),
    # One part of the text is a number, and it is blank for visit 5.
    "joined_text": (
        {"metrics": ["visits"], "by": ["stop"]},
        {
            "rows": [["shop-1", 1], ["shop-99", 1], ["web-", 1], ["web-1", 2], ["web-2", 1]],
            "rows_total": 5,
            "totals": {"visits": 6},
            "data_through": {},
            "unmatched": {},
            "summaries": {"stop": 5, "visits": (1, 2, 1)},
            "for": [],
        },
    ),
    # Two compared columns and a product of a max() ask the warehouse for their types first. Only
    # site 1 of the three has more than one visit; its web visits booked on the web are 1 and 3.
    "compared_columns_and_for": (
        {
            "metrics": [{"double": "peak * 2"}],
            "by": ["channel"],
            "where": ["channel = booked_channel"],
            "for": ["site with visits > 1"],
        },
        {
            "rows": [["web", 10]],
            "rows_total": 1,
            "totals": {"double": 10},
            "data_through": {},
            "unmatched": {
                "peak": {("site", "filter_untested"): (1, None)},
                "visits": {("site", "blank_key"): (1, None)},
            },
            "summaries": {"channel": 1, "double": (10, 10, 10)},
            "for": [([1], 3)],
        },
    ),
    "snapshot": (
        {"metrics": ["units"], "by": ["site.city"], "time": MONTHLY},
        {
            "rows": [["2026-01-01", "Lima", 4], ["2026-01-01", "Oslo", 7]],
            "rows_total": 2,
            "totals": {"units": 11},
            "data_through": {"units": dt.date(2026, 1, 31)},
            "unmatched": {"units": {("site", "snapshot_missing"): (None, 1)}},
            "summaries": {"month": 1, "site.city": 2, "units": (4, 7, 5.5)},
            "for": [],
        },
    ),
    "any_member": (
        {"metrics": ["sites"], "by": ["any(tag)"]},
        {
            "rows": [["indoor", 1], ["kiosk", 2], [None, 1]],
            "rows_total": 3,
            "totals": {"sites": 3},
            "data_through": {},
            "unmatched": {"sites": {("site.any(tag)", "no_any_member"): (1, None)}},
            "summaries": {"site.any(tag)": 2, "sites": (1, 2, 1)},
            "for": [],
        },
    ),
    # A date is its own day in Denver, and an instant is shown there by its offset, as a clock and
    # in a difference of days. The bill of 1 March is past the window, and data-through still sees
    # it.
    "date_and_offset_clocks": (
        {
            "metrics": ["billed", "signals", "nights"],
            "time": {**MONTHLY, "from": "2026-01", "to": "2026-02"},
        },
        {
            "rows": [["2026-01-01", 1, 1, 1], ["2026-02-01", 2, 2, 1]],
            "rows_total": 2,
            "totals": {"billed": 3, "signals": 3, "nights": 2},
            "data_through": {
                "billed": dt.date(2026, 3, 1),
                "signals": dt.date(2026, 2, 1),
                "nights": dt.date(2026, 2, 1),
            },
            "unmatched": {},
            "summaries": {
                "month": 2,
                "billed": (1, 2, 1.5),
                "signals": (1, 2, 1.5),
                "nights": (1, 1, 1),
            },
            "for": [],
        },
    ),
}

UTC_MODELS = {
    "moments": """\
table: moments
clocks: [on_day, plain, shown, offset_at]
measures:
  day_units: sum(units) by on_day
  plain_units: sum(units) by plain
  shown_units: sum(units) by shown
  offset_units: sum(units) by offset_at
""",
}
# Snowflake's default zone, and the one that a session begins in elsewhere.
LOS_ANGELES = "America/Los_Angeles"
# Each row is in another month in Los Angeles, or by its own offset. The last is on 1 March, past the
# window.
UTC_TABLES = {
    "moments": (
        [
            ("on_day", "date"),
            ("plain", "timestamp"),
            ("shown", "local_instant"),
            ("offset_at", "instant"),
            ("units", "int"),
        ],
        [
            (on_day, f"{on_day} {time}", f"{on_day} {time}+00:00", offset_at, units)
            for on_day, time, offset_at, units in (
                ("2026-01-01", "04:00:00", "2025-12-31 20:00:00-08:00", 1),
                ("2026-02-01", "03:00:00", "2026-01-31 22:00:00-05:00", 2),
                ("2026-02-28", "23:00:00", "2026-03-01 08:00:00+09:00", 8),
                ("2026-03-01", "03:00:00", "2026-02-28 19:00:00-08:00", 4),
            )
        ],
    ),
}


def _times(call: str, rows_s: float, checks: list[tuple[str, float]], shared_s: float) -> str:
    """What the checks of one call took, each with the seconds since the rows came at which it ended.
    They run one after another, and share `shared_s` seconds, or as long as the rows took when that
    is longer."""
    limit = max(shared_s, rows_s)
    ended, spent = [], 0.0
    for name, took in checks:
        spent += took
        ended.append((name, spent))
    late = [name for name, at in ended if at > limit]
    told = ", ".join(f"{name} {at:.1f}" for name, at in ended) or "none"
    verdict = f"PAST {limit:.0f} s: {', '.join(late)}" if late else f"all within {limit:.0f} s"
    return f"{call}: rows in {rows_s:.1f} s; checks ended at {told}; {verdict}"


@pytest.fixture(scope="module")
def timed_checks(hosted_or_duckdb, print_at_the_end):
    """Times the checks of each call on a hosted warehouse, and gives them longer on Athena.

    The checks of a call share 10 seconds, 20 on Athena (`_checks_s`), and one that is not done by
    then is not measured. The calls here have up to seven, and Athena takes a second or more for each. This
    module tests what a warehouse makes of each statement, so on Athena every one gets its time. What
    a caller would have missed is in the times that the run prints (`_times`)."""
    if hosted_or_duckdb.name == "duckdb":
        yield
        return
    calls: dict[WarehouseConnection, tuple[str, list[tuple[str, float]], list[float]]] = {}
    run, shared_s = WarehouseConnection.run, _answer._checks_s(hosted_or_duckdb.name)

    def timed(self, *args, purpose, limit_s=None, **options):
        test = os.environ["PYTEST_CURRENT_TEST"].split("::")[-1].split(" ")[0]
        _, checks, others = calls.setdefault(self, (test, [], []))
        before = self.seconds
        try:
            return run(self, *args, purpose=purpose, limit_s=limit_s, **options)
        finally:
            took = self.seconds - before
            if limit_s is None:  # the rows, or the types that a call asks for before them
                others.append(took)
            else:
                checks.append((purpose, took))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(WarehouseConnection, "run", timed)
        if hosted_or_duckdb.name == "athena":
            patch.setattr(_answer, "_CHECKS_S", 100.0)
        yield
    for test, checks, others in calls.values():
        print_at_the_end(_times(test, others[-1], checks, shared_s))


@pytest.fixture(scope="module")
def package(hosted_or_duckdb, timed_checks):
    return hosted_or_duckdb.build(
        graph=GRAPH, models=MODELS, tables=TABLES, timezone="America/Denver"
    )


def _dated_by_loads(package: Package, folder: Path) -> Package:
    """A copy of the package whose bills take their covered days from the loads table."""
    shutil.copytree(package.root, folder)
    for name, line in {"package.yml": LOADS, "models/bills.yml": "as_of: loads\n"}.items():
        path = folder / name
        path.write_text(path.read_text(encoding="utf-8") + line, encoding="utf-8")
    return load_package(folder)


UTC_UNITS = ["day_units", "plain_units", "shown_units", "offset_units"]
UTC_CALL = {"metrics": UTC_UNITS, "time": {**MONTHLY, "from": "2026-01", "to": "2026-02"}}


@pytest.fixture(scope="module")
def utc_package(hosted_or_duckdb, timed_checks):
    return hosted_or_duckdb.build(
        graph="entities: []\n", models=UTC_MODELS, tables=UTC_TABLES, name="utc_shop"
    )


@pytest.fixture(scope="module")
def ask(hosted_or_duckdb, package) -> Callable[[dict[str, Any]], QueryResult]:
    """The reply to a call, asked of the warehouse once in the module."""
    replies: dict[str, QueryResult] = {}

    def asked(call: dict[str, Any]) -> QueryResult:
        key = json.dumps(call)
        if key not in replies:
            connection = hosted_or_duckdb.connection
            replies[key] = query(package, call, connection=connection, timeout_s=120)
        return replies[key]

    return asked


def _plain(value: Any) -> Any:
    """A number, or a decimal's text, as a float of twelve places; anything else as it is."""
    if isinstance(value, bool):
        return value
    try:
        return round(float(value), 12)
    except (TypeError, ValueError):
        return value


def _summary(summary: Any) -> Any:
    if summary.values is not None:
        return summary.values
    return tuple(_plain(v) for v in (summary.min, summary.max, summary.median))


def _seen(result: QueryResult) -> dict[str, Any]:
    unmatched: dict[str, Any] = {}
    for case in result.unmatched or []:
        if case.rows or case.keys:
            unmatched.setdefault(case.measure, {})[case.step, case.case] = (case.rows, case.keys)
    return {
        "rows": [[_plain(value) for value in row] for row in result.rows or []],
        "rows_total": result.rows_total,
        "totals": {c.name: _plain(c.total) for c in result.columns if hasattr(c, "total")},
        "data_through": {m.measure: m.data_through for m in result.time.measures if m.data_through},
        "unmatched": unmatched,
        "summaries": {name: _summary(s) for name, s in (result.column_summaries or {}).items()},
        "for": [([p.entities for p in entry.passing], entry.of) for entry in result.for_],
    }


@pytest.mark.parametrize(("call", "expected"), CASES.values(), ids=CASES)
def test_every_statement_runs_and_answers(ask, call, expected):
    result = ask(call)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows is not None, result.message
    assert _seen(result) == expected


IN_OSLO = CallerView(row_conditions={"site": RowCondition(where="city = :c", params={"c": "Oslo"})})


# A value the call tests, lists and adds up, which only the visits of site 1 have.
PARTIES = {"metrics": ["visits", "people"], "by": ["party"], "where": ["party > 1"]}


def test_a_call_under_a_row_condition(hosted_or_duckdb, package):
    """The types and the values that a call relies on are asked first, and then the call is answered
    for the rows of site 1 alone. A connection that binds no value refuses it."""
    call, _ = CASES["month_and_lookup"]
    result, parties = (
        query(
            package,
            each,
            connection=hosted_or_duckdb.connection,
            caller_view=IN_OSLO,
            timeout_s=120,
        )
        for each in (call, PARTIES)
    )
    if not binds_parameters(hosted_or_duckdb.name, hosted_or_duckdb.connection):
        for refused in (result, parties):
            assert (refused.verdict, refused.reason) == ("not_available", "unsupported")
        return
    assert parties.warehouse_error is None, parties.warehouse_error
    assert parties.rows is not None, parties.message
    assert not parties.not_measured
    assert _seen(parties)["rows"] == [[2, 2, 4]]
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows is not None, result.message
    assert not result.not_measured
    assert {"comparison_types", "computed_values"} <= {s.for_ for s in result.sql_also}
    seen = _seen(result)
    assert seen["rows"] == [["2026-01-01", "Oslo", 3, 10, 3.333333333333]]
    assert seen["totals"] == {"visits": 3, "spend": 10, "mean": 3.333333333333}


def test_no_reply_goes_without_a_check(ask):
    """A check the warehouse refuses costs its own field and no more, so an answer alone does not
    show that every statement ran. The two calls below, whose sessions differ, say so themselves."""
    replies = {name: ask(call) for name, (call, _) in CASES.items()}
    assert all(reply.rows for reply in replies.values())
    missed = {name: reply.not_measured for name, reply in replies.items() if reply.not_measured}
    assert missed == {}


def _begin_in_los_angeles(warehouse: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each new session is in the zone of Los Angeles until it is told another, as the settings of a
    warehouse, a project or a machine may have it. Only this test's connections are changed."""
    if warehouse == "databricks":
        from databricks import sql

        connect = sql.connect

        def begin(*, session_configuration=None, **options):
            began = {"timezone": LOS_ANGELES, **(session_configuration or {})}
            return connect(**options, session_configuration=began)

        monkeypatch.setattr(sql, "connect", begin)
    elif warehouse == "bigquery":  # a job takes from its client what it does not say itself
        from google.cloud import bigquery

        client_of = bigquery.Client

        def begin_job(**options):
            client = client_of(**options)
            jobs = client.default_query_job_config
            jobs.connection_properties = [bigquery.ConnectionProperty("time_zone", LOS_ANGELES)]
            client.default_query_job_config = jobs
            return client

        monkeypatch.setattr(bigquery, "Client", begin_job)
    else:
        import duckdb

        open_file = duckdb.connect

        def begin_cursors(*path, **options):
            connection = open_file(*path, **options)
            connection.execute(f"SET GLOBAL TimeZone = '{LOS_ANGELES}'")  # a new cursor's zone
            return connection

        monkeypatch.setattr(duckdb, "connect", begin_cursors)


def test_in_utc_every_type_of_clock_counts_a_moment_in_the_same_month(
    hosted_or_duckdb, utc_package, monkeypatch
):
    """The engine puts its session in the zone it needs, whatever zone the session begins in. Where
    that is UTC already, this could not fail. On Snowflake it is the user's own zone, which the test
    asks for. Every session of Athena is in UTC, so there this holds the types of the clocks alone."""
    if hosted_or_duckdb.name == "snowflake":
        ((_, zone, *_),) = hosted_or_duckdb.run("SHOW PARAMETERS LIKE 'TIMEZONE' IN SESSION")
        assert zone not in ("UTC", "Etc/UTC"), "run this as a user whose TIMEZONE is not UTC"
    elif hosted_or_duckdb.name != "athena":
        _begin_in_los_angeles(hosted_or_duckdb.name, monkeypatch)
    result = query(utc_package, UTC_CALL, connection=hosted_or_duckdb.connection, timeout_s=120)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.not_measured == []
    assert _seen(result) == {
        "rows": [["2026-01-01", 1, 1, 1, 1], ["2026-02-01", 10, 10, 10, 10]],
        "rows_total": 2,
        "totals": dict.fromkeys(UTC_UNITS, 11),
        "data_through": dict.fromkeys(UTC_UNITS, dt.date(2026, 3, 1)),
        "unmatched": {},
        "summaries": {"month": 2, **dict.fromkeys(UTC_UNITS, (1, 10, 5.5))},
        "for": [],
    }


def test_a_week_starts_on_monday_where_a_session_begins_with_sunday(
    hosted_or_duckdb, package, monkeypatch
):
    """The bills are on a Thursday and two Sundays, so each is in another week by either day. Only
    Snowflake has such a setting. No account or user is changed: the session is given WEEK_START 7
    as it opens, and what the engine asks for at its login is set after that."""
    first_days = []
    if hosted_or_duckdb.name == "snowflake":
        import snowflake.connector

        connect = snowflake.connector.connect

        def begin(*, session_parameters, **options):
            began = {**session_parameters, "WEEK_START": 7}
            connection = connect(**options, session_parameters=began)
            with connection.cursor() as cursor:
                # Sunday is 7 by the ISO day of the week, which no parameter moves
                cursor.execute("SELECT DAYOFWEEKISO(DATE_TRUNC('week', DATE '2026-02-04'))")
                first_days.extend(cursor.fetchone())
                if "WEEK_START" in session_parameters:
                    asked = int(session_parameters["WEEK_START"])
                    cursor.execute(f"ALTER SESSION SET WEEK_START = {asked}")
            return connection

        monkeypatch.setattr(snowflake.connector, "connect", begin)
    call = {"metrics": ["billed"], "time": {**MONTHLY, "grain": "week"}}
    result = query(package, call, connection=hosted_or_duckdb.connection, timeout_s=120)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.not_measured == []
    assert set(first_days) <= {7}  # on Snowflake, the session did begin that way
    assert _seen(result)["rows"] == [["2025-12-29", 1], ["2026-01-26", 2], ["2026-02-23", 4]]


def test_check_and_profile_read_the_table_the_package_names(hosted_or_duckdb, utc_package):
    """They find a table in the warehouse's own catalog, which no call reads."""
    connection = hosted_or_duckdb.connection
    checked = check_package(utc_package, live=True, connection=connection)
    assert [(item.check, item.status) for item in checked.live.items] == [("columns_exist", "ok")]
    seen = profile(utc_package, "moments", connection=connection)
    assert seen.rows == 4, seen.message
    assert [column.name.lower() for column in seen.columns] == [
        "on_day",
        "plain",
        "shown",
        "offset_at",
        "units",
    ]


def test_check_finds_the_day_a_snapshot_misses(hosted_or_duckdb, package):
    """The counts, the closing day and the example are a statement each."""
    connection = hosted_or_duckdb.connection
    report = check_package(package, only=["snapshot_gaps"], connection=connection, timeout_s=120)
    (item,) = report.live.items
    assert item.status == "warn", (item.message, item.warehouse_error)
    assert item.counts == {
        "expected_pairs": 8,  # site 1 on two days, sites 2 and 3 on three each
        "missing_pairs": 1,
        "gap_rate": 1 / 8,
        "entities_with_gaps": 1,
        "dates_held": 4,
        "days_between_first_and_last": 3,
        "closing_days": [{"date": "2026-01-31", "missing": 1}],
        "gap_setting": "none",
    }
    assert [(example.key, str(example.date)) for example in item.examples] == [(3, "2026-01-29")]


def test_the_covered_days_are_read_from_the_loads_table(hosted_or_duckdb, package, tmp_path):
    """The first bill is from before the first covered day, so its month is blank."""
    dated = _dated_by_loads(package, tmp_path / "shop")
    connection = hosted_or_duckdb.connection
    result = query(dated, LOADS_CALL, connection=connection, timeout_s=120)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.not_measured == []
    assert _seen(result)["rows"] == [["2026-01-01", None], ["2026-02-01", 2], ["2026-03-01", 4]]
    assert (result.time.coverage_from, result.time.coverage_through) == (
        dt.date(2026, 2, 1),
        dt.date(2026, 3, 1),
    )
    report = check_package(dated, only=["load_dates"], connection=connection, timeout_s=120)
    assert {item.subject.file: item.status for item in report.live.items} == {
        "package.yml": "ok",
        "models/bills.yml": "warn",
    }


def test_the_calls_hold_every_kind_of_statement(package_writer, tmp_path):
    """With nothing run: a kind of statement added to the engine needs a call here."""
    package = package_writer(tmp_path / "shop", "snowflake", "shop", graph=GRAPH, models=MODELS)
    written = [s for call, _ in CASES.values() for s in query(package, call, dry_run=True).sql_also]
    call, _ = CASES["month_and_lookup"]
    binds = SimpleNamespace(supports_parameters=True, execute=lambda sql, params=(): [])
    written += query(package, call, dry_run=True, caller_view=IN_OSLO, connection=binds).sql_also
    dated = _dated_by_loads(package, tmp_path / "dated")
    written += query(dated, LOADS_CALL, dry_run=True).sql_also
    kinds = {statement.for_ for statement in written}
    assert kinds == set(get_args(OtherStatement.model_fields["for_"].annotation))
    # The counts of a `for` entry are a statement of their own among the unmatched counts.
    assert any('AS "for_entry"' in statement.sql for statement in written)


def test_the_printed_times_name_a_check_that_a_caller_would_miss():
    checks = [("unmatched", 4.0), ("total", 5.5), ("column_summaries", 1.0)]
    ended = "checks ended at unmatched 4.0, total 9.5, column_summaries 10.5"
    assert _times("a_call", 2.0, checks, 10) == (
        f"a_call: rows in 2.0 s; {ended}; PAST 10 s: column_summaries"
    )
    assert _times("a_call", 12.0, checks, 10) == f"a_call: rows in 12.0 s; {ended}; all within 12 s"
