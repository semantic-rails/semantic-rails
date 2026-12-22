"""A summary's median reads a value column of any type, by the SQL each hosted warehouse is sent.

The expression is run on DuckDB. No hosted warehouse is asked: a macro stands in for each function
DuckDB does not have, by its documented meaning. `tests/unit/_dialects/test_warehouse_contracts.py`
holds what each warehouse refuses to compile.
"""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import query
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlField, SqlIdentifier, SqlSelect, SqlTableRef

MACROS = {
    # A number is written as itself, or as its text where a float would drop a digit, which has to
    # be asked for; the float of a text is what the text reads as, and a boolean has none.
    "bigquery": [
        "to_json(x, stringify_wide_numbers := false) AS CASE "
        "WHEN typeof(x) = 'DOUBLE' OR stringify_wide_numbers THEN CAST(x AS VARCHAR) "
        "ELSE error('a number a float does not hold') END",
        "lax_float64(j) AS TRY_CAST(j AS DOUBLE)",
    ],
    "databricks": ["substring_index(x, mark, n) AS split_part(x, mark, n)"],
    "athena": [],
}
VALUES = {
    "BIGINT": ("9007199254740993", 9007199254740992.0),
    "DECIMAL(18,2)": ("1234567890123456.78", 1234567890123456.78),
    "DOUBLE": ("0.30000000000000004", 0.30000000000000004),
    "DATE": ("'2026-02-01'", None),
    "TIME": ("'10:20:30'", None),
    "TIMESTAMP": ("'2026-02-01 03:00:00'", None),
    "TIMESTAMPTZ": ("'2026-02-01 03:00:00+00'", None),
    "BOOLEAN": ("true", None),
    "VARCHAR": ("'late'", None),
}


@pytest.mark.parametrize("column_type", VALUES)
@pytest.mark.parametrize("warehouse", MACROS)
def test_a_value_is_its_number_or_blank(warehouse, column_type):
    stored, expected = VALUES[column_type]
    number = dialect_for_warehouse(warehouse).number_or_blank(SqlIdentifier(["answer", "best"]))
    read = SqlSelect([SqlField(number, "number")], SqlTableRef("answer", "answer"))
    with duckdb.connect() as db:
        for macro in MACROS[warehouse]:
            db.execute(f"CREATE MACRO {macro}")
        db.execute(f"CREATE TABLE answer (best {column_type})")
        db.execute(f"INSERT INTO answer VALUES ({stored}), (NULL)")
        found = db.execute(render_statement(read, warehouse).sql).fetchall()
    assert found == [(expected,), (None,)]


def test_a_databricks_float_widens_to_the_double_it_holds():
    number = dialect_for_warehouse("databricks").number_or_blank(SqlIdentifier(["answer", "best"]))
    read = SqlSelect([SqlField(number, "number")], SqlTableRef("answer", "answer"))
    with duckdb.connect() as db:
        db.execute(f"CREATE MACRO {MACROS['databricks'][0]}")
        db.execute("CREATE TABLE answer AS SELECT CAST(0.1 AS FLOAT) AS best")
        found = db.execute(render_statement(read, "databricks").sql).fetchall()
    assert found == [(0.10000000149011612,)]


SHIPS = """\
table: ships
clocks: [shipped_at]
dimensions: [due_at]
measures:
  last_paid: max(paid_at)
"""


def test_bigquery_reads_the_types_of_two_columns_with_no_outer_join(package_writer, tmp_path):
    """BigQuery refuses an outer join that has no equality between its sides, which is how the
    other warehouses' probe reads the type of a blank. Both forms give one row of the types."""
    call = {"metrics": ["last_paid"], "by": ["due_at"], "having": ["last_paid > due_at"]}
    found = {}
    with duckdb.connect() as db:
        db.execute("CREATE TABLE ships (shipped_at DATE, due_at DATE, paid_at TIMESTAMP)")
        for warehouse in ("bigquery", "athena"):
            package = package_writer(
                tmp_path / warehouse,
                warehouse,
                "main",
                graph="entities: []\n",
                models={"ships": SHIPS},
            )
            asked = query(package, call, dry_run=True).sql_also
            (probe,) = (s.sql for s in asked if s.for_ == "comparison_types")
            assert ("LEFT JOIN" in probe) is (warehouse == "athena")
            for held in ("", "INSERT INTO ships VALUES ('2026-02-01', '2026-02-02', NULL)"):
                db.execute(held or "DELETE FROM ships")
                found[warehouse, held] = db.execute(probe.replace("`", '"')).fetchall()
    assert set(map(tuple, found.values())) == {(("TIMESTAMP", "DATE"),)}
