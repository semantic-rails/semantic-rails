"""What shows a row under a caller's row condition: a value of a looked-up row stands inside every
test it needs, and inside each of them once.

`orders` is the counted table, `a` and `b` are rows looked up from it, each with its own test. A
part that is written already is left as it is only when its CASE holds every test of what it reads
and nothing else: any other could give a value of a row that is not shown.
"""

import pytest

from semantic_rails._statements._shown import Shown
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.renderer import render_expr
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlIdentifier,
    SqlLiteral,
)


def col(alias, name):
    return SqlIdentifier([alias, name])


def equal(alias, name):
    return SqlBinary(col(alias, name), "=", SqlLiteral(1))


ORDER, A, B = equal("orders", "ok"), equal("a", "ok"), equal("b", "ok")
OTHER = equal("a", "kind")
BOTH = SqlCall("CONCAT", [col("a", "x"), col("b", "y")])


def case(tests, value, otherwise=None):
    held = tests[0]
    for test in tests[1:]:
        held = SqlBinary(held, "AND", test)
    return SqlCase([SqlCaseWhen(held, value)], otherwise)


def written(part):
    shown = Shown(dialect_for_warehouse("clickhouse"), "orders", (ORDER,), {"a": (A,), "b": (B,)})
    return render_expr(shown.only(SqlCast(part, "Int64")))


def test_a_value_inside_all_its_tests_is_tested_once():
    text = written(case([ORDER, A, B], BOTH))
    assert (text.count("a.ok = 1"), text.count("b.ok = 1")) == (1, 1)


@pytest.mark.parametrize(
    ("part", "test"),
    [
        (case([ORDER, A], BOTH), "b.ok = 1"),
        (case([ORDER, A], col("a", "x"), col("b", "y")), "b.ok = 1"),
    ],
    ids=["a test is missing", "an else"],
)
def test_a_value_outside_one_of_its_tests_is_tested(part, test):
    assert test in written(part)


def test_a_condition_that_is_no_test_is_read_for_shown_rows_only():
    text = written(case([ORDER, A, OTHER], col("a", "x")))
    assert text.count("a.ok = 1") > 1


def test_that_a_row_was_found_does_not_say_it_is_shown():
    """The counted table has no test of its own, so a looked-up row's tests stand alone."""
    found = SqlBinary(col("a", "id"), "IS NOT", SqlLiteral(None))
    shown = Shown(dialect_for_warehouse("clickhouse"), "orders", (), {"a": (A, found)})
    value = SqlCast(col("a", "x"), "Int64")
    assert "a.ok = 1" in render_expr(shown.value(case([found], value)))
    whole = case([A, found], value)
    assert shown.value(whole) == whole
