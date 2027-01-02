"""A row condition's value that writes a whole number as text, beside a column of numbers.

An id often reaches the caller's view as text. Beside a column of numbers it is bound as the number
it writes, and beside a column of texts it stays the text it is:

- the statement that asks for the columns' types is sent before they are known, and carries `0` in
  place of the value; each statement that reads rows carries the number;
- one parameter beside a column of each kind is bound both ways in one statement;
- an id of 19 to 38 digits finds its own row, and not the one beside it;
- a text that writes no whole number is refused before any row is read.

The answers are worked out by hand from the rows below. An executor over DuckDB runs each statement
and keeps what it was sent.
"""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, export, query, values
from semantic_rails._connection import WarehouseConnection
from semantic_rails.loader import load_package_texts

TEXTS = {
    "package.yml": "package: desk\nwarehouse: duckdb\nschema: main\n",
    "graph.yml": "entities: [ticket]\n",
    "models/tickets.yml": """\
table: tickets
keys: {ticket_no: primary ticket}
dimensions: [tenant_no, code, topic]
measures:
  tickets: count()
""",
}
CALL = {"metrics": ["tickets"], "by": ["topic"]}
WIDE = [
    2**53 + 1,  # 16 digits, the first that a float does not hold
    10**18 + 1,  # 19
    2**63 - 1,
    2**63,  # 19, past a BIGINT
    10**19 + 1,  # 20
    10**37 + 1,  # 38
    10**38 - 1,
    -(10**38) + 1,
]


class Executor:
    """Runs each statement on an in-memory DuckDB, and keeps it with the values it was sent."""

    supports_parameters = True

    def __init__(self, column_type: str, rows: list[tuple[Any, ...]]) -> None:
        self.db = duckdb.connect(config={"threads": 1})
        self.db.execute(
            f"CREATE TABLE tickets (ticket_no INT, tenant_no {column_type}, code TEXT, topic TEXT)"
        )
        self.db.executemany(f"INSERT INTO tickets VALUES (?, ?::{column_type}, ?, ?)", rows)
        self.sent: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.sent.append((sql, tuple(params)))
        found = self.db.execute(sql, list(params))
        names = [column[0] for column in found.description]
        return [dict(zip(names, row, strict=True)) for row in found.fetchall()]

    def carried(self) -> tuple[list[Any], list[Any]]:
        """The values sent to ask for types, and those sent to read rows."""
        types = [v for sql, sent in self.sent if "operand_types" in sql for v in sent]
        rows = [v for sql, sent in self.sent if "operand_types" not in sql for v in sent]
        return types, rows


@pytest.fixture(scope="module")
def package():
    found = load_package_texts(TEXTS)
    assert found.package is not None, found.findings
    return found.package


@pytest.fixture
def opened():
    made: list[Executor] = []

    def build(column_type: str, rows: list[tuple[Any, ...]]) -> Executor:
        made.append(Executor(column_type, rows))
        return made[-1]

    yield build
    for one in made:
        one.db.close()


def only(where: str, **params: Any) -> CallerView:
    return CallerView(row_conditions={"ticket": RowCondition(where=where, params=params)})


ROWS = [
    (1, "42", "0042", "sale"),
    (2, "42", "7", "loan"),
    (3, "7", "0042", "gift"),
    (4, "7", "42", "hidden"),
    (5, None, None, "blank"),
]


@pytest.mark.parametrize("column_type", ["BIGINT", "HUGEINT", "DECIMAL(38,0)", "DECIMAL(20,2)"])
def test_the_value_is_sent_as_a_number_once_the_type_is_known(package, opened, column_type):
    connection = opened(column_type, ROWS)
    view = only("tenant_no = :tenant", tenant="42")
    reply = query(package, CALL, connection=connection, caller_view=view)
    assert reply.rows == [["loan", 1], ["sale", 1]], reply.message
    before, after = connection.carried()
    assert before and set(before) == {"0"}
    assert after and all(type(value) is int and value == 42 for value in after)
    first = next(i for i, (_, sent) in enumerate(connection.sent) if 42 in sent)
    assert any("operand_types" in sql for sql, _ in connection.sent[:first])


def test_one_value_beside_a_number_and_a_text(package, opened):
    """`0042` is 42 beside the number, and itself beside the text: row 4 holds the text `42`."""
    connection = opened("BIGINT", ROWS)
    view = only("tenant_no = :id or code = :id", id="0042")
    reply = query(package, CALL, connection=connection, caller_view=view)
    assert reply.rows == [["gift", 1], ["loan", 1], ["sale", 1]], reply.message
    before, after = connection.carried()
    assert before and set(before) == {"0"}
    assert {(type(value), value) for value in after} == {(int, 42), (str, "0042")}


def test_a_value_beside_a_text_stays_a_text(package, opened):
    connection = opened("BIGINT", ROWS)
    view = only("code = :code", code="0042")
    reply = query(package, CALL, connection=connection, caller_view=view)
    assert reply.rows == [["gift", 1], ["sale", 1]], reply.message
    assert set(connection.carried()[1]) == {"0042"}


def test_values_reads_rows_with_the_number(package, opened):
    connection = opened("BIGINT", ROWS)
    view = only("tenant_no = :tenant", tenant="42")
    found = values(package, "topic", connection=connection, caller_view=view)
    assert sorted(entry.value for entry in found.values) == ["loan", "sale"], found.refusal
    before, after = connection.carried()
    assert before and set(before) == {"0"}
    assert after and all(type(value) is int and value == 42 for value in after)


def test_an_export_reads_rows_with_the_number(package, tmp_path, monkeypatch):
    """An export takes no executor, so its statements are kept where the engine sends them."""
    file = tmp_path / "desk.duckdb"
    with duckdb.connect(str(file)) as db:
        db.execute("CREATE TABLE tickets (ticket_no INT, tenant_no BIGINT, code TEXT, topic TEXT)")
        db.executemany("INSERT INTO tickets VALUES (?, ?, ?, ?)", ROWS)
    sent: list[tuple[str, tuple[Any, ...]]] = []
    send = WarehouseConnection._send

    def kept(self, prepared, bound, limits):
        sent.append((prepared.sql, tuple(bound)))
        return send(self, prepared, bound, limits)

    monkeypatch.setattr(WarehouseConnection, "_send", kept)
    view = only("tenant_no = :tenant", tenant="42")
    target = tmp_path / "out.csv"
    report = export(package, CALL, target, connection={"path": str(file)}, caller_view=view)
    assert target.exists(), report
    assert sorted(target.read_text().split()[1:]) == ["loan,1", "sale,1"]
    before = [v for sql, bound in sent if "operand_types" in sql for v in bound]
    after = [v for sql, bound in sent if "operand_types" not in sql for v in bound]
    assert before and set(before) == {"0"}
    assert after and all(type(value) is int and value == 42 for value in after)


@pytest.mark.parametrize("number", WIDE)
def test_a_wide_id_finds_its_own_row(package, opened, number):
    beside = number - 1 if number > 0 else number + 1
    rows = [(1, str(number), "a", "own"), (2, str(beside), "b", "beside")]
    connection = opened("DECIMAL(38,0)", rows)
    view = only("tenant_no = :tenant", tenant=str(number))
    reply = query(package, CALL, connection=connection, caller_view=view)
    assert reply.rows == [["own", 1]], reply.message
    assert set(connection.carried()[1]) == {number}


NOT_A_NUMBER = ["", "-", "+42", " 42", "4_2", "4.0", "4e1", "\u0664\u0662", "9" * 39]


@pytest.mark.parametrize("text", NOT_A_NUMBER)
def test_a_text_that_writes_no_whole_number_is_refused(package, opened, text):
    connection = opened("DECIMAL(38,0)", ROWS)
    view = only("tenant_no = :tenant", tenant=text)
    reply = query(package, CALL, connection=connection, caller_view=view)
    assert (reply.verdict, reply.reason, reply.rows) == ("not_available", "unsupported", None)
    assert connection.carried()[1] == []
