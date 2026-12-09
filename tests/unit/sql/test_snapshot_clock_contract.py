"""Snapshot and now() reads compile as a bound instant across warehouse dialects."""

import pytest

from semantic_rails import query
from semantic_rails.loader import load_package_texts

WAREHOUSES = (
    "duckdb",
    "postgres",
    "snowflake",
    "bigquery",
    "databricks",
    "clickhouse",
    "motherduck",
    "ducklake",
    "athena",
)


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_single_level_and_now_compile(warehouse):
    loaded = load_package_texts(
        {
            "package.yml": f"package: levels\nwarehouse: {warehouse}\nschema: analytics\n",
            "graph.yml": "entities: []",
            "models/levels.yml": """
table: levels
clocks: [at_day]
snapshot: {every: at_day}
derived:
  age_days: date_diff('day', at_day, now())
  midnight: date_diff('day', '2025-01-01 23:59:00', now())
  replay_day: date_trunc('day', coalesce(now(), now()))
dimensions: [age_days, midnight, replay_day]
measures: {balance: last(amount)}
""",
        }
    )
    assert loaded.package is not None, loaded.findings
    result = query(
        loaded.package,
        {
            "metrics": ["balance"],
            "by": ["age_days", "midnight", "replay_day"],
            "time": {"now": "2025-01-02T03:04:05Z"},
        },
        dry_run=True,
    )
    assert result.verdict == "defined", result.message
    assert "2025-01-02 03:04:05" in result.sql
    assert "NOW()" not in result.sql.upper()
    if warehouse == "athena":
        assert "DATE_DIFF('day', CAST(TIMESTAMP '2025-01-01 23:59:00' AS DATE)" in result.sql
    if warehouse == "databricks":
        assert "UNIX_DATE(" in result.sql
        assert "TIMESTAMPDIFF(DAY" not in result.sql
    if warehouse == "bigquery":
        assert "COALESCE(CAST('2025-01-02 03:04:05' AS DATETIME)," in result.sql


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_replay_clock_compares_with_native_timestamps(warehouse):
    loaded = load_package_texts(
        {
            "package.yml": f"package: moments\nwarehouse: {warehouse}\nschema: analytics\ntimezone: America/Los_Angeles",
            "graph.yml": "entities: []",
            "models/moments.yml": """
table: moments
derived:
  replay: now()
  later: coalesce(now(), occurred_at)
measures:
  before_replay: count() where occurred_at < replay
  before_later: count() where occurred_at < later
  last_seen: max(occurred_at)
  last_replay: max(replay)
""",
        }
    )
    assert loaded.package is not None, loaded.findings
    result = query(
        loaded.package,
        {
            "metrics": ["before_replay", "before_later", "last_seen", "last_replay"],
            "having": ["last_seen < last_replay"],
            "time": {"now": "2025-01-02T03:04:05Z"},
        },
        dry_run=True,
    )
    assert result.verdict == "defined", result.message
    assert "2025-01-02 03:04:05" in result.sql
    if warehouse in {"duckdb", "postgres", "motherduck", "ducklake"}:
        assert "TIMEZONE('UTC', CAST(moments_1.occurred_at AS TIMESTAMPTZ))" in result.sql
        assert "TIMEZONE('UTC', CAST(MAX(moments_1.occurred_at) AS TIMESTAMPTZ))" in result.sql
        return
    if warehouse == "clickhouse":
        assert "toDateTime64('2025-01-02 03:04:05', 6, 'UTC')" in result.sql
        return
    if warehouse == "athena":
        assert "CAST(TIMESTAMP '2025-01-02 03:04:05' AS TIMESTAMP)" in result.sql
        return
    if warehouse in {"snowflake", "databricks"}:
        assert "CAST('2025-01-02 03:04:05' AS TIMESTAMP_NTZ)" in result.sql
        for value in ("moments_1.occurred_at", "MAX(moments_1.occurred_at)"):
            if warehouse == "snowflake":
                assert (
                    f"TYPEOF(TO_VARIANT({value})) IN ('TIMESTAMP_LTZ', 'TIMESTAMP_TZ')"
                    in result.sql
                )
                assert f"CONVERT_TIMEZONE('UTC', {value})" in result.sql
            else:
                assert (
                    f"SUBSTRING_INDEX(LOWER(TYPEOF({value})), '(', 1) IN ('timestamp', 'timestamp_ltz')"
                    in result.sql
                )
                assert f"UNIX_MICROS(CAST({value} AS TIMESTAMP_LTZ))" in result.sql
                assert "MAKE_DT_INTERVAL(" in result.sql
            assert f"ELSE CAST({value} AS TIMESTAMP_NTZ)" in result.sql
        return
    instant = "CAST('2025-01-02 03:04:05' AS DATETIME)"

    def utc_datetime(value):
        return (
            f"CAST(CASE WHEN TYPEOF({value}) = 'TIMESTAMP' "
            f"THEN DATETIME(CAST({value} AS TIMESTAMP), 'UTC') ELSE CAST({value} AS DATETIME) END AS DATETIME)"
        )

    event = utc_datetime("moments_1.occurred_at")
    assert f"{event} < {instant}" in result.sql
    assert f"COALESCE({instant}, {event})" in result.sql
    assert f"{utc_datetime('MAX(moments_1.occurred_at)')} <" in result.sql


def test_databricks_replay_hours_keep_a_skipped_session_hour():
    loaded = load_package_texts(
        {
            "package.yml": "package: moments\nwarehouse: databricks\nschema: analytics",
            "graph.yml": "entities: []",
            "models/moments.yml": """
table: moments
derived:
  age: date_diff('hour', occurred_at, now())
measures: {ages: sum(age)}
""",
        }
    )
    assert loaded.package is not None, loaded.findings
    result = query(
        loaded.package, {"metrics": ["ages"], "time": {"now": "2026-03-08T03:10:00Z"}}, dry_run=True
    )
    assert result.verdict == "defined", result.message
    assert "UNIX_DATE(" in result.sql and "HOUR(CAST(" in result.sql
    assert "TIMESTAMPDIFF" not in result.sql and "DATE_TRUNC" not in result.sql
