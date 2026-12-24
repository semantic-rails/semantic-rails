"""A text that `concat(...)` joins from parts that may be blank, and may be no text.

One package and its answers, worked out from the rows by hand: on DuckDB and, where their host is
set, on PostgreSQL and ClickHouse; and by the SQL each hosted warehouse is sent, run on DuckDB. No
hosted warehouse is asked here: a macro stands in for its CONCAT, which is blank when a part is.
`test_every_statement.py` asks the warehouses themselves.
"""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import query
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlField, SqlIdentifier, SqlLiteral, SqlSelect, SqlTableRef

GRAPH = "entities: [room]\n"
MODELS = {
    "stays": """\
table: stays
keys: {room: foreign room}
derived:
  room: concat(building, floor_no)
  door: concat(building, floor_no)
  guest: concat(first_name, ' ', last_name)
  arrival: concat('on ', arrived_on)
dimensions: [door, guest, arrival]
measures:
  stays: count()
  guests: count_distinct(guest)
""",
    "rooms": "table: rooms\nkeys: {room_id: primary room}\ndimensions: [wing]\n",
}
TABLES = {
    "stays": (
        [
            ("first_name", "text?"),
            ("last_name", "text?"),
            ("building", "text?"),
            ("floor_no", "int?"),
            ("arrived_on", "date?"),
        ],
        [
            ("Ada", "Lovelace", "B", 2, "2026-01-05"),
            ("Prince", None, "Annex", None, "2026-01-05"),
            ("Prince", None, "Annex", None, None),
            ("Cher", None, "B", 2, "2026-01-06"),
            (None, None, None, None, None),
        ],
    ),
    "rooms": ([("room_id", "text"), ("wing", "text")], [("B2", "East"), ("Annex", "Garden")]),
}
# (a call, its rows). Where every part is blank the text is empty, and not blank.
ANSWERS = {
    "texts": (
        {"metrics": ["stays"], "by": ["guest"]},
        [(" ", 1), ("Ada Lovelace", 1), ("Cher ", 1), ("Prince ", 2)],
    ),
    "a_number": ({"metrics": ["stays"], "by": ["door"]}, [("", 1), ("Annex", 2), ("B2", 2)]),
    "a_date": (
        {"metrics": ["stays"], "by": ["arrival"]},
        [("on ", 2), ("on 2026-01-05", 2), ("on 2026-01-06", 1)],
    ),
    "counted": ({"metrics": ["guests"]}, [(4,)]),
    "filtered": ({"metrics": ["stays"], "where": ["door = 'Annex'"]}, [(2,)]),
    "a_key": (
        {"metrics": ["stays"], "by": ["room.wing"]},
        [("East", 2), ("Garden", 2), (None, 1)],
    ),
}


@pytest.fixture(scope="module")
def package(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


@pytest.mark.parametrize(("call", "expected"), ANSWERS.values(), ids=ANSWERS)
def test_a_blank_part_reads_as_no_text(verifier_warehouse, package, call, expected):
    result = query(package, call, connection=verifier_warehouse.connection)
    assert result.warehouse_error is None, result.warehouse_error
    assert result.rows is not None, result.message
    assert [tuple(row) for row in result.rows] == expected


# How each hosted warehouse's CONCAT reads a part: as its text, and on Athena as a text or not at
# all.
AS_TEXT = "CAST(x AS VARCHAR)"
PART = {
    "snowflake": AS_TEXT,
    "bigquery": AS_TEXT,
    "databricks": AS_TEXT,
    "athena": "CASE WHEN typeof(x) = 'VARCHAR' THEN x ELSE error('CONCAT takes a text') END",
}


@pytest.fixture
def stand_in():
    with duckdb.connect() as db:

        def set_up(warehouse):
            db.execute(f"CREATE MACRO part(x) AS {PART[warehouse]}")
            db.execute(
                "CREATE MACRO concat(a, b) AS part(a) || part(b), "
                "(a, b, c) AS part(a) || part(b) || part(c)"
            )
            return db

        yield set_up


@pytest.mark.parametrize(("call", "expected"), ANSWERS.values(), ids=ANSWERS)
@pytest.mark.parametrize("warehouse", PART)
def test_a_blank_part_reads_as_no_text_in_the_sql_of_a_hosted_warehouse(
    stand_in, package_writer, table_sql, tmp_path, warehouse, call, expected
):
    package = package_writer(tmp_path / "shop", warehouse, "main", graph=GRAPH, models=MODELS)
    sql = query(package, call, dry_run=True).sql
    db = stand_in(warehouse)
    for statement in table_sql("duckdb", "main", TABLES):
        db.execute(statement)
    assert db.execute(sql.replace("`", '"')).fetchall() == expected


# A value of each type, and its text on DuckDB.
VALUES = {
    "VARCHAR": ("'late'", "late"),
    "BIGINT": ("7", "7"),
    "DECIMAL(9,2)": ("1.50", "1.50"),
    "DOUBLE": ("0.5", "0.5"),
    "DATE": ("'2026-01-05'", "2026-01-05"),
    "TIMESTAMP": ("'2026-01-05 10:00:00'", "2026-01-05 10:00:00"),
    "BOOLEAN": ("true", "true"),
}


@pytest.mark.parametrize("column_type", VALUES)
@pytest.mark.parametrize("warehouse", PART)
def test_a_part_of_any_type_is_joined_as_its_text(stand_in, warehouse, column_type):
    stored, text = VALUES[column_type]
    held, join = SqlIdentifier(["a", "held"]), dialect_for_warehouse(warehouse).scalar_call
    fields = [
        SqlField(join("CONCAT", [held, SqlLiteral("|"), held]), "with_a_text"),
        SqlField(join("CONCAT", [held, held]), "alone"),
    ]
    db = stand_in(warehouse)
    db.execute(f"CREATE TABLE answer (held {column_type})")
    db.execute(f"INSERT INTO answer VALUES ({stored}), (NULL)")
    read = SqlSelect(fields, SqlTableRef("answer", "a"))
    found = db.execute(render_statement(read, warehouse).sql).fetchall()
    assert found == [(f"{text}|{text}", text + text), ("|", "")]
