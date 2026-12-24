"""How each hosted warehouse is asked to cast to a whole number, without a warehouse."""

from __future__ import annotations

import pytest

from semantic_rails import query
from semantic_rails.loader import load_package_texts

# Each warehouse's form of a cast to a whole number that gives the nearest one, legal for a column
# of any type its own cast takes.
NEAREST_WHOLE = {
    "snowflake": "CAST({x} AS BIGINT)",
    "bigquery": "CAST({x} AS INT64)",
    "databricks": (
        "CASE WHEN (SUBSTRING_INDEX(LOWER(TYPEOF({x})), '(', 1) IN ('float', 'double')) "
        "THEN CAST(BROUND(CAST(CAST({x} AS STRING) AS DOUBLE)) AS BIGINT) "
        "WHEN (SUBSTRING_INDEX(LOWER(TYPEOF({x})), '(', 1) "
        "IN ('tinyint', 'smallint', 'int', 'bigint', 'timestamp')) THEN CAST({x} AS BIGINT) "
        "ELSE CAST(ROUND(CAST({x} AS DECIMAL(38,18))) AS BIGINT) END"
    ),
    "athena": "CAST({x} AS BIGINT)",
}


@pytest.mark.parametrize("logical_type", ["integer", "bigint"])
@pytest.mark.parametrize("warehouse", NEAREST_WHOLE)
def test_a_cast_to_a_whole_number_gives_the_nearest_one(warehouse, logical_type):
    """Databricks alone of these cuts the fraction off, and its type test runs with the statement,
    so each branch is one that compiles for a number, a text, a boolean and an interval. Its plain
    cast stays for a whole number, where a filter on the column still reaches the table."""
    loaded = load_package_texts(
        {
            "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop",
            "graph.yml": "entities: []",
            "models/visits.yml": (
                f"table: visits\nmeasures:\n  billed: sum(cast(hours, '{logical_type}'))\n"
                "  exact: sum(cast(hours, 'double'))\n"
            ),
        }
    )
    assert loaded.package, loaded.findings
    out = query(loaded.package, {"metrics": ["billed", "exact"]}, dry_run=True)
    assert f"SUM({NEAREST_WHOLE[warehouse].format(x='visits_1.hours')})" in out.sql
    double = "FLOAT64" if warehouse == "bigquery" else "DOUBLE"
    assert f"SUM(CAST(visits_1.hours AS {double}))" in out.sql
