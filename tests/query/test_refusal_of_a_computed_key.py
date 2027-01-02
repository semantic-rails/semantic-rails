"""What a caller with row conditions reads when a call cannot be checked for a computed key.

The refusal is true and has a next step: the package author links the tables by a stored column,
and the same call is answered. A statement that lacks a condition is an engine fault and says so,
in the same package too.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query, render_text, values
from semantic_rails.call import Call, parse_call
from semantic_rails.compiler import build_statements
from semantic_rails.loader import load_package_texts
from semantic_rails.routing import RoutedCall, route_call
from semantic_rails.seam import bind_view, not_permitted_message, verify_statement

TABLES = """
CREATE TABLE readers AS SELECT * FROM (VALUES ('a', 'north'), ('b', 'south')) AS r(code, area);
CREATE TABLE loans AS
    SELECT * FROM (VALUES ('l1', 'a', 5), ('l2', 'a', 7), ('l3', 'b', 11)) AS l(loan_no, code, fee);
CREATE TABLE fines AS
    SELECT * FROM (VALUES (1, 'l1', 'late'), (2, 'l3', 'lost')) AS f(fine_no, loan_no, reason);
"""
STORED = {"reader": "code", "loan": "loan_no"}


def _key(kind: str, entity: str) -> tuple[str, str]:
    """The column that is an entity's key, and the line under ``derived:`` that computes it."""
    column = STORED[entity]
    if kind == "stored":
        return column, ""
    return f"{entity}_key", f"  {entity}_key: \"if({column} is null, 'none', {column})\"\n"


VIEW = CallerView(row_conditions={"reader": RowCondition(where="area = :a", params={"a": "north"})})
SAID = "This call cannot be checked against your row conditions, so nothing ran."
FIX = (
    "Ask the package author to link these tables by a stored column. A key computed under derived: "
    "cannot be checked in this call."
)
FAULT = "A statement would have read rows outside your row conditions, so nothing ran."


class Executor:
    supports_parameters = True

    def __init__(self) -> None:
        self.db = duckdb.connect(config={"threads": 1})
        self.db.execute(TABLES)

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        found = self.db.execute(sql, list(params))
        names = [column[0] for column in found.description]
        return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


@pytest.fixture(scope="module")
def connection():
    made = Executor()
    yield made
    made.db.close()


def _package(kind: str) -> Any:
    (reader, its_line), (loan, loan_line) = _key(kind, "reader"), _key(kind, "loan")
    derived = "derived:\n" if its_line else ""
    found = load_package_texts(
        {
            "package.yml": "package: library\nwarehouse: duckdb\nschema: main\n",
            "graph.yml": "entities: [reader, loan, fine]\n"
            "links:\n  loan -> reader: loans\n  fine -> loan: fines\n",
            "models/readers.yml": f"table: readers\nkeys: {{{reader}: primary reader}}\n"
            f"{derived}{its_line}dimensions: [area]\n",
            "models/loans.yml": "table: loans\n"
            f"keys: {{{loan}: primary loan, {reader}: foreign reader}}\n"
            f"{derived}{its_line}{loan_line}"
            "measures:\n  loans: count()\n  fees: sum(fee)\n",
            "models/fines.yml": "table: fines\n"
            f"keys: {{fine_no: primary fine, {loan}: foreign loan}}\n"
            f"{derived}{loan_line}dimensions: [reason]\n",
        }
    )
    assert found.package is not None, found.findings
    return found.package


def test_a_call_says_what_to_ask_for(connection):
    got = query(
        _package("computed"), {"metrics": ["fees"]}, connection=connection, caller_view=VIEW
    )
    assert (got.verdict, got.reason, got.message) == ("not_available", "not_permitted", SAID)
    found = got.not_permitted
    assert (found.cause, found.entity, found.names, found.fix) == ("unchecked_read", None, [], FIX)
    assert got.rows is None and "engine fault" not in render_text(got)


def test_a_list_of_values_says_the_same(connection):
    page = values(_package("computed"), "reason", connection=connection, caller_view=VIEW)
    assert page.refusal is not None
    assert (page.refusal.code, page.refusal.message, page.refusal.fix) == (
        "not_permitted",
        SAID,
        FIX,
    )


def test_what_it_asks_for_is_answered(connection):
    package = _package("stored")
    got = query(package, {"metrics": ["fees"]}, connection=connection, caller_view=VIEW)
    assert got.rows is not None and [float(c) for c in got.rows[0]] == [12]
    page = values(package, "reason", connection=connection, caller_view=VIEW)
    assert [entry.value for entry in page.values] == ["late"]


@pytest.mark.parametrize("kind", ["stored", "computed"])
def test_a_statement_without_its_condition_is_an_engine_fault(kind):
    package = _package(kind)._loaded
    call = route_call(package, parse_call(Call.model_validate({"metrics": ["fees"]})))
    assert isinstance(call, RoutedCall)
    built = build_statements(package, call, now=dt.datetime(2026, 1, 1), view=None)
    found = verify_statement(package, built.answer, bind_view(package, call, VIEW))
    assert found is not None
    assert found.fix == "This is an engine fault. Report the call."
    assert not_permitted_message(found) == FAULT
