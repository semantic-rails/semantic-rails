"""Snapshot and now() reads compile as a bound instant across warehouse dialects."""

import pytest

from semantic_rails import query
from semantic_rails.loader import load_package_texts


@pytest.mark.parametrize(
    "warehouse",
    [
        "duckdb",
        "postgres",
        "snowflake",
        "bigquery",
        "databricks",
        "clickhouse",
        "motherduck",
        "ducklake",
        "athena",
    ],
)
def test_single_level_and_now_compile(warehouse):
    loaded = load_package_texts(
        {
            "package.yml": f"package: levels\nwarehouse: {warehouse}\nschema: analytics\n",
            "graph.yml": "entities: []",
            "models/levels.yml": """
table: levels
clocks: [at_day]
snapshot: {every: at_day}
derived: {age_days: "date_diff('day', at_day, now())"}
dimensions: [age_days]
measures: {balance: last(amount)}
""",
        }
    )
    assert loaded.package is not None, loaded.findings
    result = query(
        loaded.package,
        {
            "metrics": ["balance"],
            "by": ["age_days"],
            "time": {"now": "2025-01-02T03:04:05Z"},
        },
        dry_run=True,
    )
    assert result.verdict == "defined", result.message
    assert "2025-01-02 03:04:05" in result.sql
    assert "NOW()" not in result.sql.upper()
    if warehouse == "athena":
        assert "DATE_DIFF('day', CAST(" in result.sql
