"""A column compared with a literal of another type.

What a warehouse compares by an implicit cast differs from one to the next, and with the rows, so
such a comparison is sent as written. Only when the warehouse refuses it does the engine read the
column's type and say which literal to change; a call that is answered runs the statements it
always ran.

Under a row condition the type is read first, and a literal is written as its column's own type."""

from __future__ import annotations

import re

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, export, query

GRAPH = "entities: [bike, repair]\nlinks:\n  repair -> bike: repairs\n"
MODELS = {
    "bikes": """table: bikes
keys: {bike_id: primary bike}
derived: {frame_label: "concat(frame_size, ' cm')"}
dimensions: [frame_size, gears, bought_on, electric, frame_label]
measures:
  bikes: count()
  small_bikes: count() where frame_size < 56
""",
    "repairs": """table: repairs
keys: {repair_id: primary repair, bike_id: foreign bike}
clocks: [logged_at]
dimensions: [part_code]
measures:
  repairs: count()
  last_part: max(part_code)
""",
}
TABLES = {
    "bikes": (
        [
            ("bike_id", "int"),
            ("frame_size", "text?"),
            ("gears", "int?"),
            ("bought_on", "date?"),
            ("electric", "bool?"),
        ],
        [
            (1, "54", 3, "2001-01-01", True),
            (2, "58", 5, "2002-01-01", False),
            (3, None, None, None, None),
        ],
    ),
    "repairs": (
        [("repair_id", "int"), ("bike_id", "int"), ("logged_at", "timestamp"), ("part_code", "text")],
        [(1, 1, "2026-01-05 10:00:00", "7"), (2, 1, "2026-01-06 10:00:00", "8"), (3, 2, "2026-02-01 10:00:00", "9")],
    ),
}  # fmt: skip


@pytest.fixture(scope="module")
def package(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


SMALL = {"metrics": ["bikes"], "where": ["bike.frame_size < 56"]}
REFUSED = {
    "where": (SMALL, "where[0]", "bike.frame_size is a text column", "bike.frame_size < '56'"),
    "listing": (
        {"by": ["bike"], "where": ["bike.gears = 3", "bike.frame_size >= 56"]},
        "where[1]",
        "bike.frame_size is a text column",
        "bike.frame_size >= '56'",
    ),
    "having": (
        {"metrics": ["bikes"], "by": ["frame_size"], "having": ["frame_size > 56"]},
        "having[0]",
        "frame_size is a text column",
        "frame_size > '56'",
    ),
    "having_on_a_count": (
        {"metrics": ["bikes"], "having": ["bikes > 'many'"]},
        "having[0]",
        "bikes is a number column, and 'many' is not a number",
        "bikes > 10",
    ),
    "for": (
        {"metrics": ["repairs"], "for": ["bike with (repairs where part_code > 7) > 0"]},
        "for[0]",
        "part_code is a text column",
        "part_code > '7'",
    ),
    "composed": (
        {"metrics": ["repairs", {"late": "(repairs where part_code >= 8)"}]},
        "metrics[1]",
        "part_code is a text column",
        "part_code >= '8'",
    ),
    "a_type_the_package_says": (
        {"metrics": ["bikes"], "where": ["frame_label < 56"]},
        "where[0]",
        "frame_label is a text column",
        "frame_label < '56'",
    ),
    "text_that_is_no_number": (
        {"metrics": ["bikes"], "where": ["gears = 'many'"]},
        "where[0]",
        "gears is a number column, and 'many' is not a number",
        "gears = 10",
    ),
}  # fmt: skip


@pytest.mark.parametrize(
    ("call", "at", "problem", "fix"), list(REFUSED.values()), ids=list(REFUSED)
)
def test_a_refused_literal_is_named_with_the_one_to_write(
    verifier_warehouse, package, call, at, problem, fix
):
    result = query(package, call, connection=verifier_warehouse.connection)
    assert (result.verdict, result.reason, result.rows) == ("invalid_request", None, None), (
        result.message,
        result.warehouse_error,
    )
    ((error),) = result.errors
    assert error.at == at and problem in error.problem and error.fix.endswith(fix)
    assert result.warehouse_error is None


def test_the_literal_the_reply_writes_is_answered(verifier_warehouse, package):
    call = {**SMALL, "where": ["bike.frame_size < '56'"]}
    assert query(package, call, connection=verifier_warehouse.connection).rows == [[1]]


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("bought_on >= '2002-01-01'", 1),
        ("bought_on >= 2002-01-01", 1),
        ("gears = '5'", 1),
        ("gears in ('3', '5')", 2),
        ("frame_size in ('54')", 1),
        ("electric = true", 1),
    ],
)
def test_a_literal_the_warehouse_casts_is_answered(verifier_warehouse, package, condition, count):
    call = {"metrics": ["bikes"], "where": [condition]}
    result = query(package, call, connection=verifier_warehouse.connection)
    assert (result.verdict, result.rows) == ("defined", [[count]]), result.warehouse_error


def test_a_clock_is_compared_with_a_whole_period(verifier_warehouse, package):
    call = {"metrics": ["repairs"], "where": ["logged_at = 2026-01"]}
    assert query(package, call, connection=verifier_warehouse.connection).rows == [[2]]
    # and is not blamed for another literal's fault
    call["where"].append("bike.frame_size < 56")
    result = query(package, call, connection=verifier_warehouse.connection)
    assert [error.at for error in result.errors] == ["where[1]"]


# ---------------------------------------------------------------- DuckDB, statement by statement


class Recorder:
    """An executor that runs each statement on DuckDB and keeps its text."""

    supports_parameters = True

    def __init__(self, path):
        self.path, self.sent = path, []

    def execute(self, sql, params=()):
        self.sent.append(sql)
        with duckdb.connect(self.path, read_only=True) as db:
            found = db.execute(re.sub(r"\$\d+", "?", sql), list(params))
            names = [column[0] for column in found.description]
            return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


@pytest.fixture
def built(tmp_path, duckdb_built):
    return duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables=TABLES)


@pytest.fixture
def recorder(built):
    return Recorder(built.connection["path"])


@pytest.mark.parametrize(
    "condition",
    [
        "frame_size = 56",  # DuckDB casts the column's text, as long as every value is a number
        "frame_size in (54, 58)",
        "gears > '3'",
        "electric = 1",
        "gears != true",
        "bought_on < '2030-01-01'",
    ],
)
def test_an_answered_call_sends_no_type_check(built, recorder, condition):
    result = query(built.package, {"metrics": ["bikes"], "where": [condition]}, connection=recorder)
    assert result.verdict == "defined", result.warehouse_error
    assert recorder.sent and not any("operand_types" in sql for sql in recorder.sent)


def test_a_refused_call_sends_one_type_check_that_reads_no_row(built, recorder):
    assert query(built.package, SMALL, connection=recorder).verdict == "invalid_request"
    assert ["operand_types" in sql for sql in recorder.sent] == [False, True]
    assert "FALSE" in recorder.sent[1]
    # a type the package itself says takes no statement
    recorder.sent.clear()
    label = {"metrics": ["bikes"], "where": ["frame_label < 56"]}
    assert query(built.package, label, connection=recorder).verdict == "invalid_request"
    assert len(recorder.sent) == 1


def test_an_error_over_something_else_stays_the_warehouses(built):
    """A column the table lacks, beside a literal DuckDB would have cast; and a condition the
    package wrote, which no change to the call mends."""
    with duckdb.connect(built.connection["path"]) as db:
        db.execute("ALTER TABLE shop.bikes DROP COLUMN electric")
    missing = {"metrics": ["bikes"], "where": ["frame_size = 56", "electric = true"]}
    for call in (missing, {"metrics": ["small_bikes"]}):
        result = query(built.package, call, connection=built.connection)
        assert (result.verdict, result.errors) == ("failed", [])
        assert "Binder Error" in result.warehouse_error.message


def test_an_export_names_the_literal_and_writes_no_file(verifier_warehouse, package, tmp_path):
    (tmp_path / "out").mkdir()
    path = tmp_path / "out" / "small.csv"
    for call, fix in (
        (SMALL, "write bike.frame_size < '56'"),
        (REFUSED["having"][0], "write frame_size > '56'"),
    ):
        report = export(package, call, path, connection=verifier_warehouse.connection)
        assert (report.verdict, report.reason, report.sql) == ("invalid_request", None, None)
        assert [error.fix for error in report.errors] == [fix]
        assert list(path.parent.iterdir()) == []


# ---------------------------------------------------------------- under a caller's view


def test_a_hidden_column_is_stopped_before_its_type_is_read(built, recorder):
    view = CallerView(hidden_names=frozenset(["bike.frame_size"]))
    for literal in ("56", "'56'"):
        call = {"metrics": ["bikes"], "where": [f"bike.frame_size < {literal}"]}
        result = query(built.package, call, caller_view=view, connection=recorder)
        assert (result.verdict, result.reason) == ("not_available", "not_permitted")
        assert result.errors == [] and "text" not in result.message
    assert recorder.sent == []


VIEW = CallerView(
    hidden_names=frozenset(["bike.gears", "last_part"]),
    row_conditions={"bike": RowCondition(where="electric = :l", params={"l": True})},
    sees_sql=False,
)


def test_the_reply_under_a_view_names_only_what_the_call_wrote(verifier_warehouse, package):
    options = dict(caller_view=VIEW, connection=verifier_warehouse.connection)
    result = query(package, SMALL, **options)
    assert [error.fix for error in result.errors] == ["write bike.frame_size < '56'"]
    text = result.model_dump_json().lower()
    words = ("gears", "last_part", "electric", "varchar", "operator", "string")
    assert not any(word in text for word in words)
    answered = query(package, {**SMALL, "where": ["bike.frame_size < '56'"]}, **options)
    assert answered.rows == [[1]]


def test_under_a_row_condition_the_type_is_read_first_and_through_it(built, recorder):
    result = query(built.package, SMALL, caller_view=VIEW, connection=recorder)
    assert result.verdict == "invalid_request"
    (types,) = recorder.sent
    assert "electric" in types and "WHERE" in types and "small_bikes" not in types


def test_a_number_tested_on_a_text_maximum_keeps_its_own_refusal(built):
    """The engine refuses it by rule before the answer is sent, so no literal is explained."""
    call = {"metrics": ["repairs", "last_part"], "having": ["last_part > 7"]}
    result = query(built.package, call, connection=built.connection)
    assert (result.verdict, result.reason) == ("not_available", "forbidden_by_rule")
