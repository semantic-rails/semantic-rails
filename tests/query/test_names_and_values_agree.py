"""Two calls whose replies must agree, over names a caller may not use and values in a statement.

As in `test_two_calls_agree.py`, no expected answer is written down. Each relation asks one question
in two ways that the documents say come to the same: through a derived column or a stored one, under
a view that hides either, with a number or the text that writes it.
"""

from __future__ import annotations

import re

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails.loader import load_package_texts

# ------------------------------------------------------------------ derived or stored
TICKETS = """table: tickets
keys: {ticket_no: primary ticket}
derived:
  town_b: town_cd
  closed_b: closed_cd
clocks: [closed_a, closed_b]
dimensions: [kind]
measures:
  tickets: count() by closed_a
  rome_a: count() where town_a = 'Rome' by closed_a
  rome_b: count() where town_b = 'Rome' by closed_a
"""
TOWN = {
    "split": {"metrics": ["tickets"], "by": ["town_X"]},
    "filter": {"metrics": ["tickets"], "where": ["town_X = 'Rome'"]},
    "inside a formula": {"metrics": [{"x": "tickets where town_X = 'Rome'"}]},
    "distinct count": {"metrics": ["tickets", {"x": "count_distinct(town_X)"}]},
    "sort": {"by": ["kind"], "order": ["town_X"]},
    "through the entity": {"metrics": ["tickets"], "by": ["ticket.town_X"]},
}
CLOCK = {
    "split": {"metrics": ["tickets"], "by": ["closed_X"]},
    "sort": {"by": ["ticket"], "order": ["closed_X desc"]},
    "distinct count": {"metrics": ["tickets", {"x": "count_distinct(closed_X)"}]},
    "listing": {"by": ["closed_X"]},
}


@pytest.fixture(scope="module")
def tickets(duckdb_built, tmp_path_factory):
    """Two columns and two clocks of the same values, stored (a) and derived (b), none listed."""
    towns = ["Rome", "Oslo", "Rome"]
    closed = ["2026-01-31 12:00:00", "2026-03-01 00:00:00", "2026-03-31 23:00:00"]
    texts = [(name, "text") for name in ("kind", "town_a", "town_cd")]
    moments = [(name, "timestamp") for name in ("closed_a", "closed_cd")]
    rows = [
        (n, "ab"[n % 2], town, town, at, at)
        for n, (town, at) in enumerate(zip(towns, closed, strict=True))
    ]
    return duckdb_built(
        tmp_path_factory.mktemp("tickets"),
        graph="entities: [ticket]\n",
        models={"tickets": TICKETS},
        tables={"tickets": ([("ticket_no", "int"), *texts, *moments], rows)},
    )


def _told(tickets, call, letter):
    """The verdict and the rows of a call on the stored column or on the derived one."""

    def named(part):
        if isinstance(part, dict):
            return {key: named(value) for key, value in part.items()}
        if isinstance(part, list):
            return [named(value) for value in part]
        return part.replace("_X", f"_{letter}")

    reply = query(tickets.package, named(call), connection=tickets.connection)
    return reply.verdict, reply.reason, reply.rows


@pytest.mark.parametrize("place", TOWN)
def test_a_derived_column_is_answered_as_a_stored_one(tickets, place):
    assert _told(tickets, TOWN[place], "b") == _told(tickets, TOWN[place], "a")


@pytest.mark.parametrize("place", CLOCK)
def test_a_derived_clock_is_answered_as_a_stored_one(tickets, place):
    assert _told(tickets, CLOCK[place], "b") == _told(tickets, CLOCK[place], "a")


# ------------------------------------------------------------------ what a view withholds
LINES = """table: sales
keys: {{sale_id: primary sale}}
{derived}dimensions: [kind]
measures:
  sales_n: count()
  money: sum({amount})
  open_n: count() where kind = 'open'
"""


def _sales(duckdb_built, folder, *, derived="", kind="kind", amount="net_cents"):
    columns = [("sale_id", "int"), (kind, "text"), (amount, "int")]
    return duckdb_built(
        folder,
        graph="entities: [sale]\n",
        models={"sales": LINES.format(derived=derived, amount=amount)},
        tables={"sales": (columns, [(1, "open", 700), (2, "shut", 300), (3, "open", 50)])},
    )


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("metric", ["open_n", "sales_n"])
def test_a_hidden_column_withholds_the_same_derived_or_stored(
    duckdb_built, tmp_path, metric, dry_run
):
    view = CallerView(hidden_names=frozenset({"kind"}))

    def told(name, **made):
        built = _sales(duckdb_built, tmp_path / name, **made)
        call = {"metrics": [metric]}
        reply = query(
            built.package, call, connection=built.connection, caller_view=view, dry_run=dry_run
        )
        fields = ("sql", "sql_also", "tables_read", "physical_lineage")
        return reply.rows, {f: reply.null_reasons.get(f) for f in fields if not getattr(reply, f)}

    stored = told("stored")
    assert told("derived", derived="derived: {kind: kind_cd}\n", kind="kind_cd") == stored


@pytest.mark.parametrize("call", [{"metrics": ["money", "sales_n"]}, {"metrics": ["mony"]}])
def test_a_reply_without_sql_does_not_depend_on_a_columns_name(duckdb_built, tmp_path, call):
    """The name of a column that no call can write is the warehouse's own."""
    view = CallerView(sees_sql=False)
    replies = []
    for amount in ("net_cents", "gross_pence"):
        built = _sales(duckdb_built, tmp_path / amount, amount=amount)
        reply = query(built.package, call, connection=built.connection, caller_view=view)
        replies.append(reply.model_dump(mode="json", exclude={"revision", "time"}))
    assert replies[0] == replies[1]


# ------------------------------------------------------------------ values in a statement
DESK = {
    "package.yml": "package: desk\nwarehouse: {warehouse}\nschema: main\n",
    "graph.yml": "entities: [ticket]\n",
    "models/tickets.yml": "table: tickets\nkeys: {ticket_no: primary ticket}\n"
    "dimensions: [owner_no, topic]\nmeasures: {tickets: count()}\n",
}


def _desk(warehouse):
    texts = {name: text.replace("{warehouse}", warehouse) for name, text in DESK.items()}
    found = load_package_texts(texts)
    assert found.package is not None, found.findings
    return found.package


class Executor:
    """Runs each statement on an in-memory DuckDB, and keeps the values it was sent."""

    supports_parameters = True

    def __init__(self, rows):
        self.sent = []
        self.db = duckdb.connect()
        self.db.execute("CREATE TABLE tickets (ticket_no INT, owner_no DECIMAL(38, 0), topic TEXT)")
        self.db.executemany("INSERT INTO tickets VALUES (?, ?::DECIMAL(38, 0), ?)", rows)

    def execute(self, sql, params=()):
        if "operand_types" not in sql:  # that one reads no row
            self.sent += params
        found = self.db.execute(sql, list(params))
        names = [column[0] for column in found.description]
        return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


@pytest.mark.parametrize("number", [42, 2**53 + 1, 2**62 + 1])
def test_a_whole_number_is_sent_the_same_written_as_a_text(number):
    told = []
    for value in (number, str(number)):
        rows = [(1, str(number), "own"), (2, str(number - 1), "below"), (3, None, "none")]
        executor = Executor(rows)
        view = CallerView(
            row_conditions={"ticket": RowCondition(where="owner_no = :t", params={"t": value})}
        )
        call = {"metrics": ["tickets"], "by": ["topic"]}
        reply = query(_desk("duckdb"), call, connection=executor, caller_view=view)
        assert reply.rows is not None, f"not answered: {reply.message}"
        told.append((reply.rows, executor.sent))
        executor.db.close()
    assert told[0] == told[1]


@pytest.mark.parametrize("text", ["${env:HOME}", "a ${b} c", "$${x}", "plain", "$ {x}"])
def test_a_statement_for_databricks_is_the_same_after_its_variables_are_read(text):
    """Spark puts a value in the place of `${name}` anywhere in a statement, in quotes too."""
    call = {"metrics": ["tickets"], "where": [f"topic = '{text}'"]}
    sql = query(_desk("databricks"), call, dry_run=True).sql
    assert sql is not None, "not answered"
    assert re.sub(r"\$\{[^}]*\}", "", sql) == sql
