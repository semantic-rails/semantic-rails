"""The SQL of a clock on the hosted warehouses, in a package whose zone is not UTC.

The statement reads the clock's type where it runs: a date is its own day, a plain timestamp is
stored in UTC, and an instant (a timestamp with a zone) is shown in the package's zone. In UTC a
clock is read as it is, and on Snowflake and BigQuery in the session's zone.
`tests/query/test_hosted_clock_types.py` runs these expressions.
"""

from __future__ import annotations

import re

import pytest

from semantic_rails import query
from semantic_rails._live_checks import _clock_kind, _utc_time, _wall_time
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.loader import load_package_texts
from semantic_rails.sql_ast import SqlIdentifier


def _athena_wall_time(instant: str) -> str:
    """An instant's time in UTC and Denver's offset at that moment: a cast of an instant shown in
    Denver gives its time in UTC on Athena."""
    shown = f"AT_TIMEZONE({instant}, 'America/Denver')"
    return (
        f"DATE_ADD('minute', TIMEZONE_HOUR({shown}) * 60 + TIMEZONE_MINUTE({shown}), "
        f"CAST(AT_TIMEZONE({instant}, 'UTC') AS TIMESTAMP))"
    )


# `{at}` as its wall time in Denver.
WALL_TIME = {
    "snowflake": (
        "CASE WHEN TYPEOF(TO_VARIANT({at})) = 'DATE' THEN CAST({at} AS TIMESTAMP_NTZ) "
        "WHEN (TYPEOF(TO_VARIANT({at})) IN ('TIMESTAMP_LTZ', 'TIMESTAMP_TZ')) "
        "THEN CAST(CONVERT_TIMEZONE('America/Denver', {at}) AS TIMESTAMP_NTZ) "
        "ELSE CONVERT_TIMEZONE('UTC', 'America/Denver', CAST({at} AS TIMESTAMP_NTZ)) END"
    ),
    "bigquery": (
        "CASE WHEN TYPEOF({at}) = 'DATE' THEN CAST({at} AS DATETIME) "
        "ELSE DATETIME(CAST({at} AS TIMESTAMP), 'America/Denver') END"
    ),
    "databricks": (
        "CASE WHEN SUBSTRING_INDEX(LOWER(TYPEOF({at})), '(', 1) = 'date' "
        "THEN CAST(CAST({at} AS TIMESTAMP) AS TIMESTAMP_NTZ) "
        "WHEN (SUBSTRING_INDEX(LOWER(TYPEOF({at})), '(', 1) IN ('timestamp', 'timestamp_ltz')) "
        "THEN CONVERT_TIMEZONE('UTC', 'America/Denver', CAST('1970-01-01' AS TIMESTAMP_NTZ) + "
        "MAKE_DT_INTERVAL(0, 0, 0, UNIX_MICROS(CAST({at} AS TIMESTAMP_LTZ)) "
        "* CAST('0.000001' AS DECIMAL(7,6)))) "
        "ELSE CONVERT_TIMEZONE('UTC', 'America/Denver', CAST({at} AS TIMESTAMP)) END"
    ),
    "athena": (
        "CASE WHEN LOWER(TYPEOF({at})) = 'date' THEN CAST({at} AS TIMESTAMP) "
        "WHEN LOWER(TYPEOF({at})) LIKE '%with time zone' THEN "
        + _athena_wall_time("CAST({at} AS TIMESTAMP WITH TIME ZONE)")
        + " ELSE "
        + _athena_wall_time("WITH_TIMEZONE(CAST({at} AS TIMESTAMP), 'UTC')")
        + " END"
    ),
}
CLOCKS = ("bills.billed_on", "stock.stock_day", "plans.starts_on", "plans.ends_on")
MODELS = {
    "graph.yml": "entities: [account, bill, shop]\nlinks:\n  bill -> account: bills\n  bill -> shop: bills\n",
    "models/accounts.yml": """\
table: accounts
keys:
  account_id: primary account
measures:
  accounts: count()
""",
    "models/bills.yml": """\
table: bills
keys:
  bill_id: primary bill
  account_id: foreign account
  shop_id: foreign shop
clocks: [billed_on]
measures:
  billed: sum(amount)
""",
    "models/plans.yml": """\
table: plans
keys:
  shop_id: unique shop
valid: [starts_on, ends_on]
dimensions: [plan]
""",
    "models/stock.yml": """\
table: stock
clocks: [stock_day]
snapshot: {every: stock_day}
measures:
  held: last(units)
""",
}
MONTHS = {"from": "2026-01", "to": "2026-02", "grain": "month", "now": "2026-03-01T12:00:00Z"}
CALLS = {
    "window, grain and dated lookup": {
        "metrics": ["billed"],
        "by": ["shop.plan"],
        "time": MONTHS,
    },
    "dated lookup past any()": {
        "metrics": ["accounts"],
        "by": ["any(bill).shop.plan"],
        "time": {"now": MONTHS["now"]},
    },
    "snapshot": {"metrics": ["held"], "time": MONTHS},
    "two clocks, filled up to the data": {
        "metrics": ["billed", "held"],
        "time": {"grain": "month", "fill": "zero", "now": MONTHS["now"]},
    },
}


def _statements(warehouse, zone, call):
    package = f"package: days\nwarehouse: {warehouse}\nschema: main\ntimezone: {zone}\n"
    loaded = load_package_texts({"package.yml": package, **MODELS})
    assert loaded.package is not None, loaded.findings
    result = query(loaded.package, call, dry_run=True)
    assert result.verdict == "defined", result.message
    return [result.sql, *(other.sql for other in result.sql_also)]


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.parametrize("warehouse", WALL_TIME)
def test_every_read_of_a_clock_takes_its_wall_time_by_its_type(warehouse, call):
    sent = _statements(warehouse, "America/Denver", call)
    assert any("TYPEOF" in sql for sql in sent)
    for sql in sent:
        for clock in CLOCKS:
            table, column = clock.split(".")
            for at in set(re.findall(rf"\b{table}_\d+\.{column}\b", sql)):
                sql = sql.replace(WALL_TIME[warehouse].format(at=at), "")
        # with those taken out, no other conversion to the zone is left
        assert "America/Denver" not in sql


@pytest.mark.parametrize("warehouse", WALL_TIME)
def test_the_window_compares_the_wall_time(warehouse):
    page = _statements(warehouse, "America/Denver", {"metrics": ["billed"], "time": MONTHS})[0]
    wall = WALL_TIME[warehouse].format(at="bills_1.billed_on")
    typed = "TIMESTAMP " if warehouse == "athena" else ""
    assert f"{wall} >= {typed}'2026-01-01" in page
    assert f"{wall} < {typed}'2026-03-01" in page


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.parametrize("warehouse", WALL_TIME)
def test_in_utc_a_clock_is_read_with_no_test_of_its_type(warehouse, call):
    for sql in _statements(warehouse, "UTC", call):
        # a summary's median may test a value column, never a clock
        assert not re.search(r"TYPEOF\((?!answer\.)", sql) and "TIMEZONE" not in sql.upper()
        assert warehouse == "snowflake" or "TIMESTAMP_LTZ" not in sql


# `{at}` as its wall time in the session's zone.
IN_SESSION = {
    "snowflake": "CAST(CAST({at} AS TIMESTAMP_LTZ) AS TIMESTAMP_NTZ)",
    "bigquery": "CAST({at} AS DATETIME)",
}


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
@pytest.mark.parametrize("warehouse", IN_SESSION)
def test_in_utc_a_clock_is_read_in_the_session_and_its_window_on_the_column(warehouse, call):
    """A day compares with the bare column, so the warehouse can still skip partitions. Every other
    read is cast: on Snowflake a TIMESTAMP_TZ would give the day of its own offset, and BigQuery
    refuses a DATETIME beside a TIMESTAMP, or a time of day beside a DATE."""
    days = 0
    for sql in _statements(warehouse, "UTC", call):
        for clock in CLOCKS:
            table, column = clock.split(".")
            for at in set(re.findall(rf"\b{table}_\d+\.{column}\b", sql)):
                sql = sql.replace(IN_SESSION[warehouse].format(at=at), "")
                sql, bare = re.subn(rf"(MIN\()?{at}\)? (>=|<) '\d{{4}}-\d\d-\d\d'", "", sql)
                days += bare
                assert at not in sql
    assert days or "from" not in call["time"]


@pytest.mark.parametrize("warehouse", IN_SESSION)
def test_in_utc_a_condition_on_the_clock_compares_with_the_column(warehouse):
    call = {"metrics": ["billed"], "where": ["billed_on >= '2026-01-05'"], "time": MONTHS}
    page = _statements(warehouse, "UTC", call)[0]
    assert "AND bills_1.billed_on >= '2026-01-05'" in page


@pytest.mark.parametrize(
    ("warehouse", "starts", "ends"),
    [
        ("snowflake", "plans_1.starts_on", "plans_1.ends_on"),
        # a DATE is not compared with a text that holds a time of day
        ("bigquery", "CAST(plans_1.starts_on AS DATETIME)", "CAST(plans_1.ends_on AS DATETIME)"),
    ],
)
def test_in_utc_a_dated_table_read_at_now_compares_its_columns(warehouse, starts, ends):
    visits = """\
table: visits
keys:
  visit_id: primary visit
  shop_id: foreign shop
measures:
  visits: count()
"""
    package = f"package: days\nwarehouse: {warehouse}\nschema: main\n"
    models = {
        "graph.yml": "entities: [visit, shop]\nlinks:\n  visit -> shop: visits\n",
        "models/visits.yml": visits,
        "models/plans.yml": MODELS["models/plans.yml"],
    }
    loaded = load_package_texts({"package.yml": package, **models})
    assert loaded.package is not None, loaded.findings
    call = {"metrics": ["visits"], "by": ["shop.plan"], "time": {"now": MONTHS["now"]}}
    page = query(loaded.package, call, dry_run=True).sql
    assert page is not None and "TIMESTAMP_LTZ" not in page
    assert f" {starts} <= '2026-03-01 12:00:00'" in page
    assert f" {ends} > '2026-03-01 12:00:00'" in page


@pytest.mark.parametrize("zone", ["UTC", "America/Denver"])
def test_bigquery_compares_and_moves_every_moment_as_a_datetime(zone):
    """BigQuery compares no DATETIME with a TIMESTAMP, and its DATETIME_ADD takes no TIMESTAMP: not
    in a conversion between two tables, a filter between two columns, or a column moved in time."""
    signups = """\
table: signups
keys:
  signup_id: primary signup
  visitor: foreign visitor
clocks: [signed_up_at]
dimensions: [invited_at]
derived:
  trial_ends: date_add('day', 14, signed_up_at)
measures:
  signups: count()
  last_trial: max(trial_ends)
"""
    purchases = """\
table: purchases
keys:
  purchase_id: primary purchase
  visitor: foreign visitor
clocks: [bought_at]
measures:
  purchases: count()
"""
    models = {
        "graph.yml": "entities: [signup, purchase, visitor]\n",
        "models/signups.yml": signups,
        "models/purchases.yml": purchases,
    }
    package = f"package: days\nwarehouse: bigquery\nschema: main\ntimezone: {zone}\n"
    loaded = load_package_texts({"package.yml": package, **models})
    assert loaded.package is not None, loaded.findings
    bought = {"bought": "conversion(signups, purchases per visitor, within 7 days)"}
    call = {"metrics": [bought, "last_trial"], "where": ["signed_up_at > invited_at"]}
    out = query(loaded.package, call, dry_run=True)
    page = out.sql
    assert page is not None, (out.message, out.errors)
    signed_up = "CAST(signups_1.signed_up_at AS DATETIME)"
    assert "CAST(purchases_1.bought_at AS DATETIME) AS t" in page
    assert f"converted.t >= {signed_up} " in page
    assert f"converted.t < DATETIME_ADD({signed_up}, INTERVAL (7) DAY)" in page
    assert f"MAX(DATETIME_ADD({signed_up.replace('_1', '_2')}, INTERVAL (14) DAY))" in page
    assert f"{signed_up} > CAST(signups_1.invited_at AS DATETIME)" in page


SHOWN_IN_DENVER = (
    "CAST(CASE WHEN (TYPEOF(TO_VARIANT({at})) IN ('TIMESTAMP_LTZ', 'TIMESTAMP_TZ')) "
    "THEN CAST(CONVERT_TIMEZONE('America/Denver', {at}) AS TIMESTAMP_NTZ) "
    "ELSE CAST({at} AS TIMESTAMP_NTZ) END AS TIMESTAMP_NTZ)"
)


@pytest.mark.parametrize(
    ("zone", "shown"),
    [
        ("UTC", "CAST(CAST({at} AS TIMESTAMP_LTZ) AS TIMESTAMP_NTZ)"),
        ("America/Denver", SHOWN_IN_DENVER),
    ],
)
def test_snowflake_counts_days_between_two_columns_in_the_package_zone(zone, shown):
    """An instant is on its day in the package's zone, never on that of its own offset."""
    models = {
        "graph.yml": "entities: []\n",
        "models/bills.yml": """\
table: bills
clocks: [billed_on]
derived:
  days_to_pay: date_diff('day', billed_on, paid_at)
  days_from_start: date_diff('day', '2026-01-01', date_trunc('day', paid_at))
dimensions: [days_to_pay, days_from_start]
measures:
  bills: count()
""",
    }
    package = f"package: days\nwarehouse: snowflake\nschema: main\ntimezone: {zone}\n"
    loaded = load_package_texts({"package.yml": package, **models})
    assert loaded.package is not None, loaded.findings
    call = {"metrics": ["bills"], "by": ["days_to_pay"]}
    start, end = (shown.format(at=f"bills_1.{column}") for column in ("billed_on", "paid_at"))
    assert f"DATEDIFF('day', {start}, {end})" in query(loaded.package, call, dry_run=True).sql
    if zone != "UTC":  # a text and a date are no instant, so neither is tested for one
        call = {"metrics": ["bills"], "by": ["days_from_start"]}
        sql = query(loaded.package, call, dry_run=True).sql
        assert "DATEDIFF('day', CAST('2026-01-01' AS TIMESTAMP_NTZ), CAST(CAST(DATE_TRUNC(" in sql


# How each warehouse's date_diff reads an instant in Denver, by its type; ClickHouse reads one with
# no zone in its type as stored in UTC.
IN_DENVER = {
    "bigquery": "WHEN TYPEOF({at}) = 'TIMESTAMP' THEN DATETIME(CAST({at} AS TIMESTAMP), '{zone}')",
    "databricks": "IN ('timestamp', 'timestamp_ltz')) THEN CONVERT_TIMEZONE('UTC', '{zone}', ",
    "athena": "LIKE '%with time zone' THEN DATE_ADD('minute', TIMEZONE_HOUR(AT_TIMEZONE(CAST({at} AS TIMESTAMP WITH TIME ZONE)",
    "clickhouse": (
        "CASE WHEN POSITION(toTypeName({at}), '''') > 0 "
        "THEN toString(toDateTime64({at}, 6, '{zone}')) "
        "ELSE toString(toDateTime64({at}, 6, 'UTC')) END"
    ),
}


def _date_diff(warehouse, zone, end):
    model = f"""\
table: bills
clocks: [billed_on]
derived:
  days: date_diff('day', opened_at, {end})
dimensions: [days]
measures:
  bills: count()
"""
    package = f"package: days\nwarehouse: {warehouse}\nschema: main\ntimezone: {zone}\n"
    texts = {"package.yml": package, "graph.yml": "entities: []\n", "models/bills.yml": model}
    loaded = load_package_texts(texts)
    assert loaded.package is not None, loaded.findings
    call = {"metrics": ["bills"], "by": ["days"], "time": {"now": MONTHS["now"]}}
    return query(loaded.package, call, dry_run=True).sql


@pytest.mark.parametrize("warehouse", IN_DENVER)
def test_date_diff_reads_an_instant_in_the_package_zone_by_its_type(warehouse):
    sql = _date_diff(warehouse, "America/Denver", "paid_at")
    for column in ("opened_at", "paid_at"):
        shown = IN_DENVER[warehouse].format(at=f"bills_1.{column}", zone="America/Denver")
        assert shown in sql
    in_utc = _date_diff(warehouse, "UTC", "paid_at").upper()
    assert "TYPEOF" not in in_utc and "TOTYPENAME" not in in_utc


@pytest.mark.parametrize("end", ["now()", "coalesce(paid_at, now())", "date_add('day', 1, now())"])
@pytest.mark.parametrize("warehouse", ["duckdb", "snowflake", *IN_DENVER])
def test_date_diff_beside_now_counts_in_utc_in_every_package(warehouse, end):
    """now() is a UTC time, and what is counted from it is read in UTC too."""
    assert "America/Denver" not in _date_diff(warehouse, "America/Denver", end)


@pytest.mark.parametrize("warehouse", WALL_TIME)
@pytest.mark.parametrize("catalog_type", ["DATE", "TIMESTAMP"])
def test_a_live_check_reads_a_clock_as_a_call_does(warehouse, catalog_type):
    at, dialect = SqlIdentifier(["t", "at"]), dialect_for_warehouse(warehouse)
    kind = _clock_kind(catalog_type, warehouse)
    assert _wall_time(at, kind, "UTC", dialect) is at
    found = _wall_time(at, kind, "America/Denver", dialect)
    # the catalog names a date's type, so a check needs no test of it
    assert found == (at if kind == "date" else dialect.wall_time(at, "America/Denver"))


@pytest.mark.parametrize(
    ("warehouse", "catalog_type"),
    [("snowflake", "TIMESTAMP_TZ"), ("snowflake", "TIMESTAMP_LTZ"), ("databricks", "TIMESTAMP")],
)
def test_a_live_check_compares_an_instant_in_utc_not_in_session_time(warehouse, catalog_type):
    at, dialect = SqlIdentifier(["t", "at"]), dialect_for_warehouse(warehouse)
    kind = _clock_kind(catalog_type, warehouse)
    assert kind == "instant"
    assert _utc_time(at, kind, "America/Denver", dialect) == dialect.replay_peer(at)
    in_utc = dialect.replay_peer(at) if warehouse == "snowflake" else at
    assert _utc_time(at, kind, "UTC", dialect) == in_utc
    # a day of the clock: Snowflake would cut a TIMESTAMP_TZ by its own offset
    assert _wall_time(at, kind, "UTC", dialect) == in_utc
