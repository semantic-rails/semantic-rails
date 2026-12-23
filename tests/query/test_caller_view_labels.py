"""Under row conditions, a table read only for its attributes shows the rows that lead there.

The view is on `sale`. The tables of clients, groups, levels and contacts reach no `sale`, so none
has a condition of its own, and none is shared: the caller sees the clients of the sales shown, the
groups of those clients, their level at the sale's moment, and their contacts.

Each call is asked of two databases that hold the same rows of that kind. One also holds rows that
only hidden sales lead to, or none, or that lead there at another moment, with values that cannot
be computed. The two replies are the same, whatever the sizes of the tables.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = """\
entities: [client, sale, group, contact]
links:
  sale -> client: sales
  client -> group: clients
  contact -> client: contacts
"""
MODELS = {
    "clients": """\
table: clients
keys:
  client_id: primary client
  group_id: foreign group
derived:
  num: cast(code, 'integer')
  twice: size * 2
dimensions: [name, code, size, num, twice]
""",
    "groups": """\
table: groups
keys:
  group_id: primary group
derived:
  rank: cast(rank_text, 'integer')
dimensions: [rank]
""",
    "levels": """\
table: levels
keys:
  client_id: unique client
valid: [valid_from, valid_to]
derived:
  rate: cast(rate_text, 'integer')
dimensions: [rate]
""",
    "contacts": """\
table: contacts
keys:
  contact_id: primary contact
  client_id: foreign client
derived:
  age: cast(age_text, 'integer')
dimensions: [age, age_text]
""",
    "sales": """\
table: sales
keys:
  sale_id: primary sale
  client_id: foreign client
clocks: [sold_at]
dimensions: [kind]
measures:
  sales: count()
  amounts: sum(amount)
""",
}
COLUMNS = {
    "clients": [
        ("client_id", "int"),
        ("group_id", "int"),
        ("name", "text"),
        ("code", "text"),
        ("size", "bigint"),
    ],
    "groups": [("group_id", "int"), ("rank_text", "text")],
    "levels": [
        ("client_id", "int"),
        ("valid_from", "timestamp"),
        ("valid_to", "timestamp?"),
        ("rate_text", "text"),
    ],
    "contacts": [("contact_id", "int"), ("client_id", "int"), ("age_text", "text")],
    "sales": [
        ("sale_id", "int"),
        ("client_id", "int"),
        ("sold_at", "timestamp"),
        ("kind", "text"),
        ("amount", "int"),
    ],
}
GREATEST = 2**63 - 1
SIZES = [(40, 2000), (600, 40)]  # clients, sales
VIEW = CallerView(row_conditions={"sale": RowCondition(where="kind = :k", params={"k": "a"})})

TESTS = [
    "client.num > 3",
    "client.num != 0",
    "client.twice > 9",
    "client.group.rank = 2",
    "client.rate > 1",
]
FEW = ["", "client.name contains 'zz'"]
CALLS: list[dict[str, Any]] = [
    {"metrics": ["sales"], "where": [*filter(None, [few]), test]} for few in FEW for test in TESTS
]
CALLS += [{"metrics": [{"x": f"sales where {test}"}, "amounts"]} for test in TESTS]
CALLS += [
    {"metrics": ["sales"], "by": [f"client.{name}"], "having": ["sales > 1"]}
    for name in ("num", "twice", "group.rank", "rate", "any(contact).age_text")
]


def _rows(clients: int, sales: int) -> dict[str, list[tuple[Any, ...]]]:
    day = "2026-01-{:02d} 10:00:00".format
    ids = range(1, clients + 1)
    return {
        "clients": [(i, i % 5 + 1, f"c{i}", str(i % 9), i % 50) for i in ids],
        "groups": [(i, str(i)) for i in range(1, 6)],
        "levels": [(i, "2026-01-01 00:00:00", None, str(i % 4)) for i in ids],
        "contacts": [(10 * i + j, i, str(20 + j)) for i in ids for j in range(2)],
        "sales": [(i, i % clients + 1, day(i % 28 + 1), "a", i % 7) for i in range(sales)],
    }


def _hidden() -> dict[str, list[tuple[Any, ...]]]:
    """Rows no sale shown leads to; the last client is one no sale leads to at all."""
    ids = range(10_000, 10_020)
    past = ("2025-01-01 00:00:00", "2026-01-01 00:00:00")
    return {
        "clients": [(i, 900 + i % 3, "zz hidden", "n/a", GREATEST) for i in ids],
        "groups": [(900 + i, "none") for i in range(3)],
        "levels": [*((i, past[1], None, "n/a") for i in ids), (1, *past, "n/a"), (2, *past, "")],
        "contacts": [(200_000 + i, i, "unknown") for i in ids],
        "sales": [(90_000 + i, i, "2026-01-05 10:00:00", "b", 1) for i in ids[:-1]],
    }


@pytest.fixture(scope="module", params=SIZES, ids=str)
def built(request, tmp_path_factory, duckdb_built):
    shown, hidden = _rows(*request.param), _hidden()
    made = []
    for name in ("both", "seen"):
        more = hidden if name == "both" else {}
        tables = {t: (COLUMNS[t], [*shown[t], *more.get(t, [])]) for t in COLUMNS}
        folder = tmp_path_factory.mktemp("labels") / name
        made.append(duckdb_built(folder, graph=GRAPH, models=MODELS, tables=tables))
    return made


def _replies(built: Any, call: dict[str, Any]) -> list[Any]:
    asked = {**call, "time": {"now": "2026-03-01T00:00:00Z"}}
    return [query(m.package, asked, connection=m.connection, caller_view=VIEW) for m in built]


def _same(both: Any, seen: Any) -> None:
    given = [
        (r.verdict, r.reason, r.message, r.rows, r.unmatched, r.not_measured) for r in (both, seen)
    ]
    assert given[0] == given[1]


@pytest.mark.parametrize("call", CALLS, ids=str)
def test_a_reply_depends_only_on_the_rows_that_lead_there(built, call):
    both, seen = _replies(built, call)
    assert seen.verdict in {"defined", "composed"}, (seen.message, seen.errors)
    assert not seen.not_measured
    assert both.model_dump(exclude={"seconds"}) == seen.model_dump(exclude={"seconds"})


def test_a_computed_value_of_members_is_refused_whatever_they_hold(built):
    """The members are read by themselves, so no row shown says which of them to compute for."""
    both, seen = _replies(built, {"metrics": ["sales"], "by": ["client.any(contact).age"]})
    assert (both.verdict, both.reason) == ("not_available", "unsupported")
    assert both.model_dump(exclude={"seconds"}) == seen.model_dump(exclude={"seconds"})


@pytest.fixture(scope="module")
def live(live_warehouse):
    """The two packages on PostgreSQL or ClickHouse, each over tables of its own."""
    shown, hidden = _rows(40, 300), _hidden()
    made = []
    for name, more in (("both", hidden), ("seen", {})):
        tables = {f"{t}_{name}": (COLUMNS[t], [*shown[t], *more.get(t, [])]) for t in COLUMNS}
        models = {t: m.replace(f"table: {t}\n", f"table: {t}_{name}\n") for t, m in MODELS.items()}
        made.append(live_warehouse.build(graph=GRAPH, models=models, tables=tables, name="shop"))
    return made, live_warehouse.connection


@pytest.mark.parametrize("call", CALLS, ids=str)
def test_a_reply_depends_only_on_the_rows_that_lead_there_on_live_warehouses(live, call):
    packages, connection = live
    asked = {**call, "time": {"now": "2026-03-01T00:00:00Z"}}
    both, seen = (query(p, asked, connection=connection, caller_view=VIEW) for p in packages)
    assert seen.verdict in {"defined", "composed"}, (seen.message, seen.warehouse_error)
    _same(both, seen)
