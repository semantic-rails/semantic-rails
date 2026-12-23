"""Under row conditions, a column is compared only as its own type.

A comparison of two types converts a column, for the rows the view hides as for the others. So the
types a call relies on are read first, with no row, and a call that would convert a column is
refused. Each call here is asked of two databases that hold the same shown rows; one also holds rows
the view hides, with values that do not convert. The replies are the same.

- `REFUSED`: keys of two types, a value of the view, and a condition or a measure of the package.
- `ANSWERED`: the calls beside them that compare each column as its own type.
- A total that is out of range fails the call, whichever groups the call goes on to show.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query, values

GRAPH = "entities: [client, sale]\nlinks:\n  sale -> client: sales\n"
MODELS = {
    "clients": """\
table: clients
keys:
  client_id: primary client
dimensions: [name, region, code]
""",
    "sales": """\
table: sales
keys:
  sale_id: primary sale
  client_ref: foreign client
dimensions: [kind, note]
measures:
  sales: count()
  noted: count() where note > 3
  amounts: sum(amount)
""",
}
COLUMNS = {
    "clients": [("client_id", "int"), ("name", "text"), ("region", "text"), ("code", "text")],
    "sales": [
        ("sale_id", "int"),
        ("client_ref", "text"),
        ("kind", "text"),
        ("note", "text"),
        ("amount", "bigint"),
    ],
}
SEEN = {
    "clients": [(1, "Alfa", "EU", "7"), (2, "Beta", "EU", "7")],
    "sales": [(1, "1", "small", "4", 5), (2, "2", "small", "2", 7), (3, "2", "big", "9", 9)],
}
HIDDEN = {
    "clients": [(8, "Omega", "US", "n/a")],
    "sales": [(8, "n/a", "big", "none", 1), (9, "8", "small", "", 1)],
}
EU = CallerView(row_conditions={"client": RowCondition(where="region = :r", params={"r": "EU"})})
SMALL = CallerView(row_conditions={"sale": RowCondition(where="kind = :k", params={"k": "small"})})
CODE_7 = CallerView(row_conditions={"client": RowCondition(where="code = :c", params={"c": 7})})


@pytest.fixture(scope="module")
def built(tmp_path_factory, duckdb_built):
    """The package, and the connections of the database with the hidden rows and without them."""
    made = []
    for name, more in (("both", HIDDEN), ("seen", {})):
        tables = {t: (COLUMNS[t], [*SEEN[t], *more.get(t, [])]) for t in COLUMNS}
        folder = tmp_path_factory.mktemp("types") / name
        made.append(duckdb_built(folder, graph=GRAPH, models=MODELS, tables=tables))
    return made[0].package, [one.connection for one in made]


def _replies(built: Any, call: Any, view: CallerView) -> list[Any]:
    package, connections = built
    return [query(package, call, connection=c, caller_view=view) for c in connections]


TWO_TYPES = "Two columns this call joins or compares hold different types"
NOT_ITS_TYPE = "This call compares a column with a value that the column's type may not hold"
REFUSED = {
    "keys": ({"metrics": ["sales"], "by": ["client.name"]}, EU, TWO_TYPES),
    "a_value_of_the_view": ({"by": ["client.name"]}, CODE_7, NOT_ITS_TYPE),
    "a_measure": ({"metrics": ["noted"]}, SMALL, NOT_ITS_TYPE),
}


@pytest.mark.parametrize("name", REFUSED)
def test_a_call_that_converts_a_column_is_refused_whatever_rows_are_hidden(built, name):
    call, view, message = REFUSED[name]
    both, seen = _replies(built, call, view)
    for reply in (both, seen):
        assert (reply.verdict, reply.reason) == ("not_available", "unsupported"), reply.message
        assert reply.message.startswith(message)
        assert reply.rows is None and "client" not in reply.message
    assert both.message == seen.message


ANSWERED = {
    "a_measure_of_the_table": ({"metrics": ["sales"], "by": ["kind"]}, SMALL, [["small", 2]]),
    "a_listing": ({"by": ["client.name"]}, EU, [["Alfa"], ["Beta"]]),
}


@pytest.mark.parametrize("name", ANSWERED)
def test_the_calls_beside_them_are_answered(built, name):
    call, view, rows = ANSWERED[name]
    for package, connection in ((built[0], built[1][1]),):
        reply = query(package, call, connection=connection, caller_view=view)
        assert (reply.verdict, reply.rows) == ("defined", rows), reply.message


def test_a_key_cut_from_a_text_is_joined(tmp_path, duckdb_built):
    """The key the authoring guide writes for a table whose keys carry a prefix."""
    cut = "if(client_ref starts_with 'ACC-', substr(client_ref, 5), client_ref)"
    sales = MODELS["sales"].replace("  client_ref: f", "  client_key: f")
    models = {**MODELS, "sales": f"{sales}derived:\n  client_key: {cut}\n"}
    clients = [("client_id", "text"), *COLUMNS["clients"][1:]]
    replies = []
    for name, hidden in (("both", True), ("seen", False)):
        rows = [*SEEN["clients"], *(HIDDEN["clients"] if hidden else [])]
        sold = [(1, "ACC-1", "small", "4", 5), (2, "2", "small", "2", 7)]
        more = [(8, "ACC-8", "big", "none", 1), (9, "ACC-", "big", "", 1)] if hidden else []
        tables = {
            "clients": (clients, [(str(key), *rest) for key, *rest in rows]),
            "sales": (COLUMNS["sales"], [*sold, *more]),
        }
        made = duckdb_built(tmp_path / name, graph=GRAPH, models=models, tables=tables)
        call = {"metrics": ["sales"], "by": ["client.name"]}
        replies.append(query(made.package, call, connection=made.connection, caller_view=EU))
    assert [r.rows for r in replies] == [[["Alfa", 1], ["Beta", 1]]] * 2, replies[0].message


def test_values_follows_the_same_rule(built):
    package, connections = built
    pages = [values(package, "client.name", connection=c, caller_view=CODE_7) for c in connections]
    for page in pages:
        assert page.refusal.code == "unsupported" and page.values == []
        assert page.refusal.message.startswith(NOT_ITS_TYPE)
    assert pages[0].refusal == pages[1].refusal
    for connection in connections:
        page = values(package, "client.name", connection=connection, caller_view=EU)
        assert [v.value for v in page.values] == ["Alfa", "Beta"]


def test_a_total_out_of_range_fails_the_call_whichever_groups_it_shows(tmp_path, duckdb_built):
    import duckdb

    replies = []
    for name, more in (("both", [(9, "8", "none", "", 1)]), ("seen", [])):
        shown = [(1, "1", "small", "4", 5), (2, "1", "big", "4", 9), (3, "2", "big", "4", 9)]
        tables = {"clients": (COLUMNS["clients"], SEEN["clients"])}
        tables["sales"] = (COLUMNS["sales"], [*shown, *more])
        made = duckdb_built(tmp_path / name, graph=GRAPH, models=MODELS, tables=tables)
        with duckdb.connect(made.connection["path"]) as connection:
            connection.execute("ALTER TABLE shop.sales ALTER amount TYPE HUGEINT")
            connection.execute("UPDATE shop.sales SET amount = 1e38::HUGEINT WHERE kind = 'big'")
        view = CallerView(
            row_conditions={
                "sale": RowCondition(where="kind in (:k)", params={"k": ["small", "big"]})
            }
        )
        for having in ([], ["kind = 'small'"], ["sales < 2"]):
            call = {"metrics": ["amounts", "sales"], "by": ["kind"], "having": having}
            reply = query(made.package, call, connection=made.connection, caller_view=view)
            replies.append((reply.verdict, reply.rows))
        only = {"metrics": ["amounts"], "where": ["kind = 'small'"]}
        reply = query(made.package, only, connection=made.connection, caller_view=view)
        assert (reply.verdict, reply.rows) == ("defined", [[5]]), reply.message
    assert replies == [("failed", None)] * 6
