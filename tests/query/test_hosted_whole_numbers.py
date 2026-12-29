"""A number cast to a whole one, by the SQL Databricks is sent, run on DuckDB.

Databricks is not asked: a macro stands in for each function DuckDB does not have, by its documented
meaning. Its cast to a BIGINT cuts a fraction off and DuckDB's rounds one, so the cast is run here
to a type that keeps the fraction: a value the statement has not rounded by then shows it.
"""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlField, SqlIdentifier, SqlLiteral, SqlSelect, SqlTableRef

MACROS = [
    "substring_index(x, mark, n) AS split_part(x, mark, n)",
    "bround(x) AS round_even(x, 0)",  # a half to the even number
]
# What a column of each type holds, and the nearest whole number: a half of a decimal or of a text
# goes away from zero, and a half of a float to the even number, as DuckDB casts them.
NEAREST = {
    "DECIMAL(6,2)": {"1.75": 2, "1.20": 1, "0.50": 1, "2.50": 3, "-2.50": -3, "-0.49": 0, "3": 3},
    "DECIMAL(38,0)": {"123456789012345678": 123456789012345678, "-7": -7},
    "DOUBLE": {"4.6": 5, "4.4": 4, "0.5": 0, "2.5": 2, "3.5": 4, "-2.5": -2, "5": 5},
    "FLOAT": {"4.6": 5, "4.4": 4, "0.5": 0, "2.5": 2, "3.5": 4, "-2.5": -2, "5": 5},
    "VARCHAR": {
        "1.75": 2,
        "2.5": 3,
        "-2.5": -3,
        "42": 42,
        "123456789012345678": 123456789012345678,
    },
    "BIGINT": {"9223372036854775807": 9223372036854775807, "-7": -7},
    "INTEGER": {"2147483647": 2147483647, "0": 0},
    "BOOLEAN": {"true": 1, "false": 0},
}


@pytest.mark.parametrize("logical_type", ["integer", "bigint"])
@pytest.mark.parametrize("column_type", NEAREST)
def test_databricks_rounds_to_the_nearest_whole_number(column_type, logical_type):
    nearest = NEAREST[column_type]
    column = SqlIdentifier(["visits", "held"])
    whole = dialect_for_warehouse("databricks").scalar_call(
        "CAST", [column, SqlLiteral(logical_type)]
    )
    read = SqlSelect([SqlField(whole, "whole")], SqlTableRef("visits", "visits"))
    sql = render_statement(read, "databricks").sql
    with duckdb.connect() as db:
        for macro in MACROS:
            db.execute(f"CREATE MACRO {macro}")
        db.execute(f"CREATE TABLE visits (held {column_type})")
        db.executemany("INSERT INTO visits VALUES (?)", [[text] for text in [*nearest, None]])
        found = db.execute(sql.replace("AS BIGINT)", "AS DECIMAL(38,18))")).fetchall()
    assert found == [*((number,) for number in nearest.values()), (None,)]
