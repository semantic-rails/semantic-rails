"""A row condition two and three links away, whatever makes the keys on the way.

Orders name a customer and customers a region, or a branch that names a region. The caller may see
the regions of one zone. "A reply does not depend on the rows the conditions hide"
(docs/QUERY_CALL.md), so an order is counted exactly when following its keys leads to a region that
passes the condition, and a way that breaks (a blank key, a key with no row) shows nothing,
"even for `!=`" (docs/PACKAGE_AUTHORING.md).

Each table's own key, and the key it holds of the next table, is one of three forms: the stored
column; `upper(...)` of it, which is blank where the column is; `if(... is null, <word>, ...)`,
which is never blank. For every combination below, every answer is the one plain SQL gives when
it follows the same keys with inner joins, and a call is refused only where a table's own key is
never blank.
"""

from __future__ import annotations

import itertools
from typing import Any

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query

REGIONS = [("E", "north"), ("W", "south"), ("N", None), ("U", "south"), (None, "south")]
ORDERS = [
    (1, "A"),
    (2, "B"),
    (3, "C"),
    (4, "D"),
    (5, "F"),
    (6, "G"),
    (7, "NONE"),
    (8, "Z"),
    (9, None),
]
# The key each customer holds: of a region, or of a branch. Q and X name no row; D holds a blank.
CUSTOMERS = {
    2: [("A", "E"), ("B", "W"), ("C", "N"), ("D", None), ("F", "Q"), ("G", "NONE"), (None, "E")],
    3: [("A", "P"), ("B", "R"), ("C", "S"), ("D", None), ("F", "X"), ("G", "NONE"), (None, "P")],
}
BRANCHES = [("P", "E"), ("R", "W"), ("S", "N"), ("T", None), ("U", "W"), (None, "W"), ("V", "Q")]

STORED, BLANK_ON_BLANK, NEVER_BLANK = 0, 1, 2
# a table's own key puts this word for a blank, and a key it holds of the next table this one,
# which is the code of a row there: so a row that finds nobody must not go on to that row
OWN, HELD = "NONE", "U"

# the condition, its values, and the same test in plain SQL with the grammar's blanks written out
CONDITIONS: dict[str, tuple[dict[str, Any], str]] = {
    "zone = :z": ({"z": "north"}, "r.zone = 'north'"),
    "zone != :z": ({"z": "north"}, "(r.zone <> 'north' OR r.zone IS NULL)"),
    "zone in (:z)": ({"z": ["north"]}, "r.zone IN ('north')"),
    "zone not in (:z)": ({"z": ["north"]}, "(r.zone NOT IN ('north') OR r.zone IS NULL)"),
    "zone is null": ({}, "r.zone IS NULL"),
    "zone is not null": ({}, "r.zone IS NOT NULL"),
    "not zone = :z": ({"z": "north"}, "(r.zone <> 'north' OR r.zone IS NULL)"),
}
TWO = [
    *itertools.product((STORED, NEVER_BLANK), repeat=3),
    (BLANK_ON_BLANK, STORED, STORED),
    (STORED, BLANK_ON_BLANK, STORED),
    (STORED, STORED, BLANK_ON_BLANK),
    (BLANK_ON_BLANK, BLANK_ON_BLANK, BLANK_ON_BLANK),
]
THREE = list(itertools.product((STORED, NEVER_BLANK), repeat=5))


def _written(form: int, column: str, word: str) -> str:
    """A key as a package writes it under `derived:`."""
    return (column, f"upper({column})", f"if({column} is null, '{word}', {column})")[form]


def _in_sql(form: int, column: str, word: str) -> str:
    whole = f"CASE WHEN {column} IS NULL THEN '{word}' ELSE {column} END"
    return (column, f"upper({column})", whole)[form]


def _model(table: str, key: str, entity: str, form: int, held: tuple[str, str, int] | None) -> str:
    derived = {}
    if form != STORED:
        derived["k"], key = _written(form, key, OWN), "k"
    keys = f"{key}: primary {entity}"
    if held is not None:
        column, target, held_form = held
        if held_form != STORED:
            derived["fk"], column = _written(held_form, column, HELD), "fk"
        keys += f", {column}: foreign {target}"
    lines = "".join(f'  {name}: "{text}"\n' for name, text in derived.items())
    return f"table: {table}\n" + (f"derived:\n{lines}" if derived else "") + f"keys: {{{keys}}}\n"


def _built(root, duckdb_built, forms: tuple[int, ...]):
    """The package and its tables for one combination of forms: (customers' key, the key they hold,
    [branches' key, the key they hold,] regions' key)."""
    links = (len(forms) + 1) // 2
    models = {
        "regions": _model("regions", "rcode", "region", forms[-1], None) + "dimensions: [zone]\n",
        "orders": (
            "table: orders\nkeys: {order_no: primary order, customer: foreign customer}\n"
            "measures: {orders: count()}\n"
        ),
    }
    tables: dict[str, Any] = {
        "regions": ([("rcode", "text?"), ("zone", "text?")], REGIONS),
        "orders": ([("order_no", "int"), ("customer", "text?")], ORDERS),
        "customers": ([("code", "text?"), ("held", "text?")], CUSTOMERS[links]),
    }
    if links == 2:
        graph = "order ->? customer: orders\n  customer ->? region: customers\n"
        entities = "region, customer, order"
        models["customers"] = _model(
            "customers", "code", "customer", forms[0], ("held", "region", forms[1])
        )
    else:
        graph = (
            "order ->? customer: orders\n  customer ->? branch: customers\n"
            "  branch ->? region: branches\n"
        )
        entities = "region, branch, customer, order"
        models["customers"] = _model(
            "customers", "code", "customer", forms[0], ("held", "branch", forms[1])
        )
        models["branches"] = _model(
            "branches", "bcode", "branch", forms[2], ("held", "region", forms[3])
        )
        tables["branches"] = ([("bcode", "text?"), ("held", "text?")], BRANCHES)
    links_text = f"entities: [{entities}]\nlinks:\n  {graph}"
    return duckdb_built(root, graph=links_text, models=models, tables=tables, name="trade")


def _plain(built, forms: tuple[int, ...], test: str) -> list[int]:
    """The orders whose way leads to a region that passes, by inner joins over the same keys."""
    way = f"trade.customers c ON {_in_sql(forms[0], 'c.code', OWN)} = o.customer"
    held = _in_sql(forms[1], "c.held", HELD)
    if len(forms) == 5:
        way += f" JOIN trade.branches b ON {_in_sql(forms[2], 'b.bcode', OWN)} = {held}"
        held = _in_sql(forms[3], "b.held", HELD)
    way += f" JOIN trade.regions r ON {_in_sql(forms[-1], 'r.rcode', OWN)} = {held}"
    statement = f"SELECT DISTINCT o.order_no FROM trade.orders o JOIN {way} WHERE {test} ORDER BY 1"
    con = duckdb.connect(built.connection["path"], read_only=True)
    try:
        return [row[0] for row in con.execute(statement).fetchall()]
    finally:
        con.close()


def _replies(built, forms: tuple[int, ...], conditions: list[str]):
    """For each condition: the orders plain SQL finds, the listing's reply and the total's."""
    for where in conditions:
        params, test = CONDITIONS[where]
        view = CallerView(row_conditions={"region": RowCondition(where=where, params=params)})
        listing = query(
            built.package,
            {"metrics": ["orders"], "by": ["order"]},
            connection=built.connection,
            caller_view=view,
        )
        total = query(
            built.package, {"metrics": ["orders"]}, connection=built.connection, caller_view=view
        )
        yield where, _plain(built, forms, test), listing, total


def _agree(built, forms: tuple[int, ...], conditions: list[str]) -> None:
    own_keys = forms[0::2]
    for where, shown, listing, total in _replies(built, forms, conditions):
        for reply in (listing, total):
            if reply.rows is None:  # refused, never wrong: and only for a key that is never blank
                assert (reply.verdict, reply.reason) == ("not_available", "not_permitted"), where
                assert NEVER_BLANK in own_keys, (where, reply.message)
        if listing.rows is not None:
            assert [[int(order), int(n)] for order, n in listing.rows] == [
                [order, 1] for order in shown
            ], where
        if total.rows is not None:
            assert [[int(n)] for (n,) in total.rows] == [[len(shown)]], where


def _name(forms: tuple[int, ...]) -> str:
    return "".join(map(str, forms))


@pytest.mark.parametrize("forms", TWO, ids=_name)
def test_an_answer_two_links_away_is_what_plain_sql_finds(forms, tmp_path, duckdb_built):
    _agree(_built(tmp_path, duckdb_built, forms), forms, list(CONDITIONS))


@pytest.mark.parametrize("forms", THREE, ids=_name)
def test_an_answer_three_links_away_is_what_plain_sql_finds(forms, tmp_path, duckdb_built):
    _agree(_built(tmp_path, duckdb_built, forms), forms, ["zone = :z", "zone != :z"])


def test_a_row_that_finds_nobody_does_not_go_on_with_the_word_for_a_blank(tmp_path, duckdb_built):
    """The key customers hold of a region is `if(held is null, 'U', held)`, and region U passes.
    Order 8 names no customer and order 9 has a blank one: neither is a customer's order, so
    neither goes on to region U. Order 4's customer D holds a blank, which the package reads as
    U: that order is shown."""
    forms = (STORED, NEVER_BLANK, STORED)
    built = _built(tmp_path, duckdb_built, forms)
    view = CallerView(
        row_conditions={"region": RowCondition(where="zone = :z", params={"z": "south"})}
    )
    got = query(
        built.package,
        {"metrics": ["orders"], "by": ["order"]},
        connection=built.connection,
        caller_view=view,
    )
    assert got.rows is not None, got.message
    assert [int(order) for order, _ in got.rows] == [2, 4]
