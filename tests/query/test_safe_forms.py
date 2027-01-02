"""The short list of operations no value can stop (`_statements._safe_forms`).

Under a caller's row conditions, an operation on the list stands where a statement writes it, and
every other one is computed before the answer or refused. Held here:

- `LISTED`: each entry, and what it relies on: nothing, or the type of a column.
- Each entry runs on DuckDB over values at each end of every type, which is where one that can stop
  would.
- `NOT_LISTED`: the operations nearest to them that a value can stop.
- `DECIDING`: the tests that decide which rows there are, where nothing is computed first.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace as Made
from typing import Any

import pytest

from semantic_rails._dialects.registry import dialect_for_warehouse
from semantic_rails._statements._safe_forms import Names, decides, needs
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import (
    SqlAggregateFilter,
    SqlBinary,
    SqlCall,
    SqlCallWithOrder,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlCte,
    SqlExists,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlIndexAccess,
    SqlInQuery,
    SqlInterval,
    SqlIsNull,
    SqlJoin,
    SqlLike,
    SqlLikeOf,
    SqlLiteral,
    SqlOrderTerm,
    SqlParameter,
    SqlSelect,
    SqlTableRef,
    SqlWindow,
)
from semantic_rails.sql_preparation import ParameterSlot

DUCKDB = dialect_for_warehouse("duckdb")
# The rows of `things`, read as a and as b: a value at each end of every type, and a blank one.
TABLE = """
CREATE TABLE things AS SELECT * FROM (VALUES
  (9223372036854775807, 'n/a', true, TIMESTAMP '294247-01-10 04:00:54.775806', 1.7e308::DOUBLE),
  ((-9223372036854775807 - 1)::BIGINT, '', false, TIMESTAMP '290309-12-22 (BC) 00:00:00', 'nan'::DOUBLE),
  (0, '9', true, TIMESTAMP '1970-01-01', 0::DOUBLE),
  (NULL, NULL, NULL, NULL, NULL)
) AS t(size, code, flag, raised_at, price)
"""


def column(name: str, of: str = "a") -> SqlIdentifier:
    return SqlIdentifier([of, name])


def lit(value: Any, **more: Any) -> SqlLiteral:
    return SqlLiteral(value, **more)


def call(name: str, *args: Any, **more: Any) -> SqlCall:
    return SqlCall(name, list(args), **more)


def op(left: Any, sign: str, right: Any) -> SqlBinary:
    return SqlBinary(left, sign, right)


def bound(kind: Any) -> SqlParameter:
    return SqlParameter(ParameterSlot("who", kind))


def case(result: Any, other: Any = None, when: Any = None) -> SqlCase:
    return SqlCase([SqlCaseWhen(when or op(FLAG, "IS NOT", lit(None)), result)], other)


SIZE, CODE, FLAG, RAISED = column("size"), column("code"), column("flag"), column("raised_at")
DAY = lit("2026-01-31 00:00:00", temporal=True)
ROWS = call("COUNT", lit(1))
COUNTED = column("n", "counts")  # a count for each group of `things`
FLOAT = SqlCast(SIZE, "DOUBLE")
EVERY = SqlSelect([SqlField(lit(1), "one")], SqlTableRef("things", "b"))


def number(name: str) -> tuple[str, Any]:
    return "number", ("things", name)


def takes(name: str, *written: Any) -> set[Any]:
    """The type of the column holds each of ``written``."""
    return {("takes", ("things", name), each) for each in written}


FAR = lit("2300-01-01 00:00:00", temporal=True)
FLAGGED = ("flag", ("things", "flag"))
TEXT = ("text", ("things", "code"))
LISTED: dict[str, tuple[Any, set[Any]]] = {
    # tests
    "and": (op(op(SIZE, "IS", lit(None)), "AND", op(CODE, "IS NOT", lit(None))), set()),
    "or": (op(op(SIZE, "IS", lit(None)), "OR", op(CODE, "IS NOT", lit(None))), set()),
    "is": (op(SIZE, "IS", lit(None)), set()),
    "is_null": (SqlIsNull(SIZE), set()),
    "exists": (SqlExists(EVERY), set()),
    "like": (SqlLike(CODE, "n%"), set()),
    "like_of": (SqlLikeOf(CODE, lit("n%")), set()),
    # a column beside a value of its own type
    "text_and_a_text": (op(CODE, "=", lit("9")), takes("code", lit("9"))),
    "text_and_a_bound_text": (op(CODE, "=", bound("string")), takes("code", bound("string"))),
    "number_and_a_whole_number": (op(SIZE, ">", lit(5)), takes("size", lit(5))),
    "number_and_a_bound_number": (op(SIZE, "=", bound("integer")), takes("size", bound("integer"))),
    "flag_and_true": (op(FLAG, "=", lit(True)), {FLAGGED}),
    "flag_and_a_bound_true": (op(FLAG, "=", bound("boolean")), {FLAGGED}),
    "moment_and_a_moment": (op(RAISED, ">=", DAY), set()),
    "one_of_some_texts": (SqlIn(CODE, [lit("9"), lit("n/a")]), takes("code", lit("9"), lit("n/a"))),
    "one_of_some_numbers": (SqlIn(SIZE, [lit(5), lit(7)]), takes("size", lit(5), lit(7))),
    "the_letters_of_a_text": (op(call("LOWER", CODE), "=", lit("n/a")), set()),
    "the_greatest_and_a_number": (op(call("MAX", SIZE), ">", lit(5)), takes("size", lit(5))),
    "a_length_and_a_number": (op(call("LENGTH", CODE), ">", lit(5)), set()),
    "a_count_and_a_number": (op(COUNTED, ">", lit(5)), set()),
    # two values of one kind
    "a_column_and_itself": (op(SIZE, "=", column("size", "b")), set()),
    "two_moments": (op(RAISED, "<", column("raised_at", "b")), set()),
    "two_counts": (op(COUNTED, "<", COUNTED), set()),
    "a_column_and_its_greatest": (op(SIZE, "=", column("greatest", "counts")), set()),
    "in_a_query": (
        SqlInQuery(
            SIZE, SqlSelect([SqlField(column("size", "b"), "size")], SqlTableRef("things", "b"))
        ),
        set(),
    ),
    "a_text_made_of_one": (
        op(call("LOWER", CODE), "=", column("code", "b")),
        {TEXT},
    ),
    # texts and types
    "to_text": (SqlCast(SIZE, "VARCHAR"), set()),
    "try_cast": (SqlCast(CODE, "INTEGER", try_cast=True), set()),
    "lower": (call("LOWER", CODE), set()),
    "upper": (call("UPPER", CODE), set()),
    "trim": (call("TRIM", CODE), set()),
    "length": (call("LENGTH", CODE), set()),
    "from_a_place": (call("SUBSTR", CODE, lit(2)), set()),
    "from_a_place_so_long": (call("SUBSTRING", CODE, lit(1), lit(0)), set()),
    # counts, and what is made of them
    "count": (ROWS, set()),
    "count_distinct": (call("COUNT", SIZE, distinct=True), set()),
    "sum_of_counts": (call("SUM", COUNTED), set()),
    "average_of_counts": (call("AVG", COUNTED), set()),
    "counts_added": (op(COUNTED, "+", COUNTED), set()),
    "counts_subtracted": (op(COUNTED, "-", COUNTED), set()),
    "a_count_as_a_float": (SqlCast(COUNTED, "DOUBLE"), set()),
    "a_count_as_a_whole_number": (SqlCast(COUNTED, "BIGINT"), set()),
    "a_count_over_a_count": (
        op(SqlCast(COUNTED, "DOUBLE"), "/", call("NULLIF", COUNTED, lit(0))),
        set(),
    ),
    "blank_for_0": (call("NULLIF", COUNTED, lit(0)), set()),
    "0_for_blank": (call("COALESCE", COUNTED, lit(0)), set()),
    # a value as it is
    "least": (call("MIN", SIZE), set()),
    "greatest": (call("MAX", RAISED), set()),
    "value_of_the_latest": (call("ARG_MAX", SIZE, RAISED), set()),
    "value_of_the_earliest": (call("ARG_MIN", SIZE, RAISED), set()),
    "middle_of_floats": (call("MEDIAN", FLOAT), set()),
    "values_in_a_list": (SqlCallWithOrder(call("ARRAY_AGG", SIZE), [SqlOrderTerm(RAISED)]), set()),
    "aggregate_of_some_rows": (SqlAggregateFilter(ROWS, op(SIZE, "IS", lit(None))), set()),
    "row_number": (SqlWindow(call("ROW_NUMBER"), [CODE], [SqlOrderTerm(RAISED)]), set()),
    "greatest_beside_each_row": (SqlWindow(call("MAX", SIZE), [CODE]), set()),
    # a choice between values
    "a_value_or_blank": (case(SIZE), set()),
    "a_value_or_itself": (case(SIZE, column("size", "b")), set()),
    "a_number_or_0": (case(SIZE, lit(0)), {number("size")}),
    "a_text_or_a_text": (case(CODE, lit("none")), takes("code", lit("none"))),
    "a_number_or_5": (case(SIZE, lit(5)), takes("size", lit(5))),
    "a_moment_or_a_moment": (case(RAISED, DAY), set()),
    "a_text_or_a_part_of_it": (case(call("SUBSTR", CODE, lit(2)), CODE), {TEXT}),
}


@pytest.fixture(scope="module")
def ends():
    import duckdb

    connection = duckdb.connect()
    connection.execute(TABLE)
    return connection


def _names() -> tuple[SqlSelect, Names]:
    """`things` read twice beside a count of its rows, and what the names of that SELECT read."""
    counts = SqlSelect(
        [
            SqlField(ROWS, "n"),
            SqlField(call("MAX", column("size", "c")), "greatest"),
        ],
        SqlTableRef("things", "c"),
        group_by=[column("code", "c")],
    )
    select = SqlSelect(
        [],
        SqlTableRef("things", "a"),
        joins=[
            SqlJoin("CROSS", SqlTableRef("things", "b")),
            SqlJoin("CROSS", SqlTableRef("counts", "counts")),
        ],
        ctes=[SqlCte("counts", counts)],
    )
    model = Made(clocks=[Made(name="raised_at")], valid=None)
    ctx: Any = Made(
        aliases={alias: "things" for alias in "abc"},
        model=lambda name: model,
        package=Made(models={"things": model}),
        read_at={},
        view=None,
    )
    return select, Names(ctx, select, {"counts": select.ctes[0]})


@pytest.mark.parametrize("name", LISTED)
def test_an_operation_on_the_list_is_stopped_by_no_value(ends, name):
    expr, relied_on = LISTED[name]
    select, names = _names()
    assert needs(DUCKDB, expr, names) == relied_on
    made = render_statement(replace(select, select=[SqlField(expr, "v")]), "duckdb")
    values = {"string": "EU", "integer": 7, "boolean": True}
    ends.execute(made.sql, [values[slot.type] for slot in made.parameters]).fetchall()


NOT_LISTED = {
    "added": op(SIZE, "+", lit(1)),
    "multiplied": op(SIZE, "*", lit(2)),
    "divided": op(SIZE, "/", SIZE),
    "a_count_over_any_count": op(SqlCast(COUNTED, "DOUBLE"), "/", COUNTED),
    "counts_multiplied": op(COUNTED, "*", COUNTED),
    "cast": SqlCast(CODE, "INTEGER"),
    "cast_to_a_moment": SqlCast(CODE, "TIMESTAMP"),
    "a_count_as_a_narrow_decimal": SqlCast(COUNTED, "DECIMAL(10, 2)"),
    "sum": call("SUM", SIZE),
    "average": call("AVG", SIZE),
    "middle": call("MEDIAN", SIZE),
    "sum_beside_each_row": SqlWindow(call("SUM", SIZE), [CODE]),
    "sum_of_some_rows": SqlAggregateFilter(call("SUM", SIZE), op(SIZE, "IS", lit(None))),
    "logarithm": call("LN", SIZE),
    "texts_joined": call("CONCAT", CODE, CODE),
    "from_a_place_a_column_holds": call("SUBSTR", CODE, SIZE),
    "of_a_length_below_0": call("SUBSTR", CODE, lit(1), lit(-1)),
    "a_call_with_no_entry": call("ROUND", SIZE),
    "moved_by_an_interval": op(RAISED, "+", SqlInterval(lit(1), "month")),
    "start_of_a_month": call("DATE_TRUNC", lit("month"), RAISED),
    "a_place_in_a_list": SqlIndexAccess(call("ARRAY_AGG", SIZE), lit(1)),
    "two_columns": op(SIZE, "=", CODE),
    "a_number_and_a_fraction": op(SIZE, "=", lit(0.5)),
    "a_number_and_one_below_0": op(SIZE, "=", lit(-1)),
    "a_total_and_a_number": op(call("SUM", SIZE), ">", lit(5)),
    "a_number_and_one_past_64_bits": op(SIZE, "<", lit(2**63)),
    "a_moment_and_an_end_of_the_calendar": op(RAISED, "<", FAR),
    "a_moment_or_an_end_of_the_calendar": case(RAISED, FAR),
    "one_of_some_columns": SqlIn(SIZE, [CODE]),
    "a_choice_of_two_columns": case(SIZE, CODE),
    "the_first_of_two_columns": call("COALESCE", SIZE, CODE),
    "blank_for_another_column": call("NULLIF", SIZE, CODE),
    "a_column_and_a_moment": op(CODE, "=", DAY),
}


@pytest.mark.parametrize("name", NOT_LISTED)
def test_an_operation_a_value_can_stop_is_not_on_the_list(name):
    _, names = _names()
    assert needs(DUCKDB, NOT_LISTED[name], names) is None


KEY, OTHER = column("size"), column("code", "b")
DECIDING: dict[str, tuple[Any, set[Any] | None]] = {
    "one_key": (op(KEY, "=", column("size", "b")), set()),
    "two_keys": (op(KEY, "=", OTHER), {("one type", ("things", "code"), ("things", "size"))}),
    "a_bound_text": (op(CODE, "=", bound("string")), takes("code", bound("string"))),
    "a_bound_number": (op(SIZE, "=", bound("integer")), takes("size", bound("integer"))),
    "a_month_of_a_clock": (op(call("DATE_TRUNC", lit("month"), RAISED), "=", DAY), set()),
    "a_month_of_a_clock_at_an_end_of_the_calendar": (
        op(call("DATE_TRUNC", lit("month"), RAISED), "=", FAR),
        None,
    ),
    "a_month_of_a_clock_and_a_bound_text": (
        op(call("DATE_TRUNC", lit("month"), RAISED), "=", bound("string")),
        None,
    ),
    "a_key_cut_from_a_text": (
        op(
            case(call("SUBSTR", CODE, lit(5)), CODE, when=SqlLike(CODE, "ACC-%")),
            "=",
            column("code", "b"),
        ),
        {TEXT},
    ),
    "a_key_of_two_columns": (
        op(case(SIZE, CODE), "=", column("size", "b")),
        {("one type", ("things", "code"), ("things", "size"))},
    ),
    "the_first_key_there_is": (
        op(call("COALESCE", SIZE, CODE), "=", column("size", "b")),
        {("one type", ("things", "code"), ("things", "size"))},
    ),
    "a_key_or_a_number": (op(case(SIZE, lit(-1)), "=", column("size", "b")), None),
    "a_computed_key": (op(op(KEY, "+", lit(0)), "=", column("size", "b")), None),
    "a_converted_key": (op(SqlCast(CODE, "INTEGER"), "=", column("size", "b")), None),
    "a_key_and_a_computed_test": (
        op(op(KEY, "=", column("size", "b")), "AND", op(op(SIZE, "*", lit(2)), ">", lit(1))),
        None,
    ),
}


@pytest.mark.parametrize("name", DECIDING)
def test_a_test_that_decides_which_rows_there_are_computes_nothing(name):
    expr, relied_on = DECIDING[name]
    _, names = _names()
    assert decides(DUCKDB, expr, names) == relied_on


CUT = {"TEXT": "-0."}  # what PostgreSQL's texts are compared without, at their ends


def _as_text(
    value: Any, text: str, blank: str = "__sr_null__", cut: str | None = None, **cast: bool
) -> SqlCall:
    written: Any = SqlCast(value, text, **cast)
    if cut := CUT.get(text, "") if cut is None else cut:
        written = call("TRIM", written, lit(cut))
    return call("COALESCE", written, lit(blank))


def _null_safe(text: str, a: Any = KEY, b: Any = OTHER, **other: str) -> SqlBinary:
    """What PostgreSQL and BigQuery write to join two values, blank meeting blank."""
    texts = op(_as_text(a, text, **other), "=", _as_text(b, text, **other))
    return op(texts, "AND", op(a, "IS NOT DISTINCT FROM", b))


@pytest.fixture(params=[("postgres", "TEXT"), ("bigquery", "STRING")], ids=lambda each: each[0])
def as_texts(request):
    warehouse, text = request.param
    return dialect_for_warehouse(warehouse), text


def test_two_keys_compared_as_texts_first_rely_on_what_the_test_behind_relies_on(as_texts):
    dialect, text = as_texts
    _, names = _names()
    written = _null_safe(text)
    assert dialect.null_safe_eq(KEY, OTHER) == written
    one_type = {("one type", ("things", "code"), ("things", "size"))}
    assert decides(dialect, written, names) == decides(dialect, written.right, names) == one_type
    more = op(op(SIZE, "=", column("size", "b")), "AND", written)
    assert decides(dialect, more, names) == one_type


def _changed(text: str) -> dict[str, Any]:
    """The pair with one thing in it that no dialect writes."""
    written, moment = _null_safe(text), column("raised_at", "b")
    texts, test = written.left, written.right
    one, a, b = (case(column("flag", of), lit(v)) for of, v in (("a", 1), ("a", True), ("b", True)))
    return {
        "another_value_as_a_text": op(_null_safe(text, KEY, moment).left, "AND", test),
        "another_value_in_the_test": op(texts, "AND", op(KEY, "IS NOT DISTINCT FROM", KEY)),
        "another_literal_for_blank": _null_safe(text, blank="none"),
        "two_literals_for_blank": op(
            op(texts.left, "=", _null_safe(text, blank="none").left.right), "AND", test
        ),
        "another_type": _null_safe("VARCHAR", cut=CUT.get(text, "")),
        "another_type_on_one_side": op(
            op(texts.left, "=", _null_safe("VARCHAR", cut=CUT.get(text, "")).left.right),
            "AND",
            test,
        ),
        "a_cast_that_gives_blank": op(
            op(_as_text(KEY, text, try_cast=True), "=", texts.right), "AND", test
        ),
        "texts_cut_as_on_another_warehouse": _null_safe(text, cut="" if text in CUT else "-0."),
        "other_characters_cut": _null_safe(text, cut="0."),
        "the_texts_the_other_way_round": op(op(texts.right, "=", texts.left), "AND", test),
        "the_test_first": op(test, "AND", texts),
        "either_of_the_two": op(texts, "OR", test),
        "texts_that_differ": op(op(texts.left, "!=", texts.right), "AND", test),
        "a_test_that_drops_blank": op(texts, "AND", op(KEY, "=", OTHER)),
        "the_texts_alone": texts,
        "the_texts_beside_another_test": op(texts, "AND", op(SIZE, "IS NOT", lit(None))),
        "1_beside_true": op(_null_safe(text, one, b).left, "AND", _null_safe(text, a, b).right),
    }


@pytest.mark.parametrize("name", _changed("TEXT"))
def test_two_texts_are_compared_in_no_other_way(as_texts, name):
    dialect, text = as_texts
    _, names = _names()
    assert decides(dialect, _changed(text)[name], names) is None


def test_the_texts_of_another_dialect_are_not_passed():
    _, names = _names()
    assert decides(DUCKDB, _null_safe("TEXT"), names) is None
    assert decides(dialect_for_warehouse("postgres"), _null_safe("STRING"), names) is None
    assert decides(dialect_for_warehouse("bigquery"), _null_safe("TEXT"), names) is None


@pytest.mark.parametrize(
    "value",
    [op(SIZE, "+", lit(0)), SqlCast(CODE, "INTEGER"), call("ROUND", SIZE), case(SIZE, lit(-1))],
    ids=["added", "converted", "rounded", "a number below 0"],
)
def test_the_values_compared_as_texts_are_judged_like_every_other(as_texts, value):
    dialect, text = as_texts
    _, names = _names()
    written = dialect.null_safe_eq(value, column("size", "b"))
    assert written == _null_safe(text, value, column("size", "b"))
    assert decides(dialect, written, names) is None
