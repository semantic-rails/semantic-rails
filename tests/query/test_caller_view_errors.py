"""Under row conditions, a value is computed for the rows shown, and before the answer.

That a reply does not depend on the rows the view hides is asked at random in
`test_caller_view_replies.py`. Held here, on one desk:

- A value that cannot be computed for a shown row fails every call that reads it, whatever its other
  conditions and its window.
- A literal is written as its column's own type: that is settled before a row is read.
- On every warehouse, a value the package computes is worked out for the rows shown, and computed
  before the answer for every row the caller may see.
- With no row condition, the SQL is what it is with no view.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query, values
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCast,
    SqlIdentifier,
    SqlLiteral,
    SqlParameter,
    SqlSelect,
    SqlTableRef,
    sql_nodes,
)

GRAPH = """\
entities: [account, ticket, office]
links:
  ticket -> account: tickets
"""
MODELS = {
    "accounts": """\
table: accounts
derived:
  code_number: cast(code, 'integer')
  size_twice: size * 2
  renewed: date_add('month', 1, joined)
  sized: if(size > 10, 'big', 'small')
keys:
  account_id: primary account
clocks: [joined]
dimensions: [company, region, code, size, active, code_number, size_twice, renewed, sized]
measures:
  accounts: count()
  sizes: sum(size)
  codes: sum(cast(code, 'integer'))
  coded: count() where code_number > 3
  large: count() where size_twice > 10
  widest: max(size_twice)
""",
    "account_plans": """\
table: account_plans
derived:
  plan_number: cast(plan, 'integer')
keys:
  account_id: unique account
valid: [valid_from, valid_to]
dimensions: [plan, plan_number]
""",
    "tickets": """\
table: tickets
derived:
  note_number: cast(note, 'integer')
  note_or_none: if(subject != 'rare', cast(note, 'integer'), null)
keys:
  ticket_id: primary ticket
  account_id: foreign account
clocks: [raised_at]
dimensions: [subject, note, minutes, note_number, note_or_none]
measures:
  tickets: count()
  time_spent: sum(minutes)
  noted: count() where note_number > 1
  holders: count_distinct(account)
""",
    "offices": """\
table: offices
shared: true
keys:
  office_id: primary office
  owner_id: foreign account as owner
dimensions: [city]
measures:
  offices: count()
""",
    "balances": """\
table: balances
keys:
  account_id: foreign account
clocks: [balance_day]
snapshot: {of: account, every: balance_day}
dimensions: [book]
measures:
  balance: last(amount) as usd
""",
}
METRICS = """\
per_account: tickets / holders
usual: avg(tickets per account)
"""
LONG = "2100-01-01 00:00:00"

# (account_id, company, region, code, size, active, joined)
SEEN_ACCOUNTS = [
    (1, "Alfa", "EU", "1", 4, True, "2026-01-02"),
    (2, "Beta", "EU", "7", 12, False, "2026-01-20"),
    (3, "Gamma", "EU", "7", None, True, "2026-02-03"),
]
HIDDEN_ACCOUNTS = [
    (8, "Omega", "US", "n/a", 9223372036854775807, True, "2026-01-02"),
    (9, "Sigma", "US", "9", 12, False, "2026-01-20"),
]
COLUMNS = {
    "accounts": [
        ("account_id", "int"),
        ("company", "text"),
        ("region", "text"),
        ("code", "text"),
        ("size", "bigint?"),
        ("active", "bool"),
        ("joined", "date"),
    ],
    "account_plans": [
        ("account_id", "int"),
        ("valid_from", "timestamp"),
        ("valid_to", "timestamp?"),
        ("plan", "text"),
    ],
    "tickets": [
        ("ticket_id", "int"),
        ("account_id", "int"),
        ("raised_at", "timestamp"),
        ("subject", "text"),
        ("note", "text"),
        ("minutes", "bigint"),
    ],
    "offices": [("office_id", "int"), ("owner_id", "int"), ("city", "text")],
    "balances": [
        ("account_id", "int"),
        ("balance_day", "date"),
        ("book", "text"),
        ("amount", "money"),
    ],
}
SEEN = {
    "accounts": SEEN_ACCOUNTS,
    "account_plans": [
        (1, "2025-01-01 00:00:00", "2026-02-01 00:00:00", "1"),
        (1, "2026-02-01 00:00:00", None, "2"),
        (2, "2025-01-01 00:00:00", LONG, "2"),
        (3, "2025-01-01 00:00:00", None, "3"),
    ],
    "tickets": [
        (1, 1, "2026-01-05 10:00:00", "login", "1", 5),
        (2, 1, "2026-02-06 23:30:00", "bill", "2", 10),
        (3, 2, "2026-01-07 10:00:00", "bill", "3", 20),
        (4, 3, "2026-02-08 10:00:00", "login", "4", 30),
    ],
    "offices": [(1, 1, "Oslo"), (2, 2, "Lima"), (3, 8, "Oslo"), (4, 9, "Rome")],
    "balances": [
        (1, "2026-01-31", "a", "10.00"),
        (2, "2026-01-31", "a", "20.00"),
        (1, "2026-02-28", "b", "11.00"),
        (2, "2026-02-28", "a", "22.00"),
    ],
}
HIDDEN = {
    "accounts": HIDDEN_ACCOUNTS,
    "account_plans": [
        (8, "2025-01-01 00:00:00", None, "none"),
        (9, "2025-01-01 00:00:00", None, "2"),
    ],
    "tickets": [
        (8, 8, "2026-01-05 10:00:00", "move", "n/a", 9223372036854775807),
        (9, 9, "2026-01-06 10:00:00", "login", "2", 40),
    ],
    "offices": [],
    "balances": [(8, "2026-01-31", "move", "99.00"), (9, "2026-02-28", "a", "9.00")],
}


def view(regions: Any = "EU", **more: Any) -> CallerView:
    test = "region = :region" if isinstance(regions, str) else "region in (:region)"
    condition = RowCondition(where=test, params={"region": regions})
    return CallerView(row_conditions={"account": condition}, **more)


@pytest.fixture(scope="module")
def desk(tmp_path_factory, duckdb_built):
    """The package and a database, where one row the caller may see holds a note the package
    cannot compute."""
    unread = {"tickets": [(6, 3, "2026-02-09 10:00:00", "rare", "x", 30)]}
    built = duckdb_built(
        tmp_path_factory.mktemp("desk"),
        graph=GRAPH,
        models=MODELS,
        tables={
            name: (columns, [*SEEN[name], *HIDDEN[name], *unread.get(name, [])])
            for name, columns in COLUMNS.items()
        },
        metrics=METRICS,
        name="desk",
    )
    return built.package, built.connection


def test_a_value_that_cannot_be_computed_fails_every_call_that_reads_it(desk):
    package, connection = desk

    def asked(*where: str) -> Any:
        call = {"metrics": ["tickets"], "where": list(where)}
        return query(package, call, connection=connection, caller_view=view())

    assert asked("subject = 'bill'").rows == [[2]]
    assert asked("subject = 'bill'", "note_number > 1").verdict == "failed"
    # but one the package gives a value on every row
    assert asked("subject = 'bill'", "note_or_none > 1").rows == [[2]]


def test_a_value_is_computed_for_every_row_whatever_the_calls_window(desk):
    package, connection = desk
    for month in ("2026-01", "2026-02"):  # the ticket is raised in February
        call = {
            "metrics": ["tickets"],
            "where": ["note_number > 1"],
            "time": {"from": month, "to": month},
        }
        result = query(package, call, connection=connection, caller_view=view())
        assert (result.verdict, result.rows) == ("failed", None)
        plain = {**call, "where": ["note != '1'"]}
        assert query(package, plain, connection=connection, caller_view=view()).rows


# ---------------------------------------------------------------- literals
@pytest.mark.parametrize(
    ("condition", "problem"),
    [
        ("code = 7", "code is a text column, and 7 is not text."),
        ("size = '7'", "size is a number column, and '7' is not a number."),
        ("renewed > '2024-02-30'", "renewed is a date or time column, and '2024-02-30' is not a date."),
        ("active = 'yes'", "active is a true or false column, and 'yes' is not true or false."),
        ("size > 0.1234567891", "size is compared with a number of at most 19 digits before the point and 9 after it."),
    ],
)  # fmt: skip
def test_under_a_row_condition_a_literal_is_of_its_columns_own_type(desk, condition, problem):
    package, connection = desk
    call = {"metrics": ["accounts"], "where": [condition]}
    result = query(package, call, connection=connection, caller_view=view())
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem) for e in result.errors] == [("where[0]", problem)]
    assert result.rows is None


def test_a_literal_of_the_columns_own_type_is_compared(desk):
    package, connection = desk
    tests = ["code = '7'", "size > 7.5", "renewed > '2026-01-31'", "active = false"]
    call = {"metrics": ["accounts"], "where": tests}
    result = query(package, call, connection=connection, caller_view=view())
    assert (result.verdict, result.rows) == ("defined", [[1]])


# ---------------------------------------------------------------- the SQL
WAREHOUSES = ("duckdb", "postgres", "snowflake", "clickhouse", "bigquery", "databricks", "athena")
COMPUTED = {"code", "note", "plan", "size"}  # the columns the package computes a value from


def _on_every_row(node: Any, computed: bool = False) -> list[SqlIdentifier]:
    """The columns under `node` a value is computed from outside every test of the caller's rows."""
    if isinstance(node, SqlIdentifier):
        return [node] if computed and node.parts[-1] in COMPUTED else []
    if isinstance(node, SqlCase) and any(
        isinstance(part, SqlParameter) for when in node.whens for part in sql_nodes(when.condition)
    ):
        return []
    if isinstance(node, SqlCast) or (isinstance(node, SqlBinary) and node.op == "*"):
        computed = True
    parts = node if isinstance(node, list | tuple) else getattr(node, "__dict__", {}).values()
    return [found for part in parts for found in _on_every_row(part, computed)]


class Binds:
    """A connection that binds values, which no dry run sends anything to."""

    supports_parameters = True

    def execute(self, sql: str, params: Any = ()) -> Any:
        raise AssertionError("a dry run sends nothing")


@pytest.fixture(scope="module", params=WAREHOUSES)
def written(request, tmp_path_factory, package_writer):
    """The package, written for one warehouse."""
    folder = tmp_path_factory.mktemp("written") / request.param
    return package_writer(
        folder, request.param, "desk", graph=GRAPH, models=MODELS, metrics=METRICS, name="desk"
    )


CALLS = [
    {"metrics": ["accounts", "codes", "coded", "large", "widest"], "by": ["sized"], "where": ["code_number > 1"]},
    {"metrics": ["tickets", "noted"], "by": ["account.code_number"], "where": ["account.size_twice > 1"]},
    {"metrics": ["usual"], "where": ["note_number in (1, 2) or account.sized = 'big'"]},
    {"metrics": ["offices"], "by": ["owner.code_number"], "where": ["owner.size_twice > 1"]},
    {"metrics": ["tickets"], "by": ["account.plan_number"], "having": ["account.plan_number > 1"]},
    {"metrics": ["balance"], "by": ["account.code_number"], "where": ["account.size_twice > 1"]},
    {"by": ["code_number", "size_twice"], "where": ["code_number > 1"]},
]  # fmt: skip


@pytest.mark.parametrize("call", CALLS, ids=str)
def test_on_every_warehouse_a_computed_value_is_the_shown_rows(written, call, monkeypatch):
    from semantic_rails import _answer

    built = []
    real = _answer.build_statements

    def spy(*args, **kwargs):
        built.append(real(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(_answer, "build_statements", spy)
    result = query(written, {**call, "dry_run": True}, connection=Binds(), caller_view=view())
    assert result.verdict in ("defined", "composed"), result.message
    (statements,) = built
    for tree in (statements.answer, *(s.tree for s in statements.statements)):
        assert _on_every_row(tree) == []
        if written.warehouse == "clickhouse":  # where a CASE alone does not say so
            assert _tested_beside_the_view(tree) == set()


def _tested_beside_the_view(tree: Any) -> set[str]:
    """The columns a value is computed from in a WHERE that reads the rows of a table, hidden ones
    too. Every row of the offices, a shared table, is shown."""
    found: set[str] = set()
    for select in sql_nodes(tree):
        if isinstance(select, SqlSelect) and isinstance(select.from_table, SqlTableRef):
            name = select.from_table.name
            if "." in name and not name.endswith(".offices"):
                found |= _computed_columns(select.where)
    return found


# A value a call tests, and lists, counts by or adds up too: a warehouse may compute it once for both.
TWICE = [
    {"metrics": ["tickets", "noted"], "by": ["note_number"], "where": ["note_number > 1"]},
    {"metrics": ["codes"], "by": ["code_number"], "where": ["code_number > 1"]},
    {"metrics": [{"both": "noted where note_number > 2"}], "time": {"grain": "month"}},
    {"by": ["note_number"], "where": ["note_number > 1"]},
    {"metrics": ["tickets"], "for": ["account with (noted where note_number > 2) > 0"]},
    {"metrics": ["offices"], "by": ["owner.code_number"], "where": ["owner.code_number > 0"]},
    {"metrics": ["tickets"], "by": ["account.plan_number"], "where": ["account.plan_number > 1"]},
]


@pytest.fixture(scope="module")
def live(live_warehouse):
    """The desk on PostgreSQL or ClickHouse, with the rows the view hides and without."""
    packages = []
    for name, more in (("both", HIDDEN), ("seen", dict.fromkeys(HIDDEN, []))):
        tables = {f"{t}_{name}": (COLUMNS[t], [*SEEN[t], *more[t]]) for t in COLUMNS}
        models = {t: m.replace(f"table: {t}\n", f"table: {t}_{name}\n") for t, m in MODELS.items()}
        packages.append(
            live_warehouse.build(
                graph=GRAPH, models=models, tables=tables, metrics=METRICS, name="desk"
            )
        )
    return packages, live_warehouse.connection


@pytest.mark.parametrize("call", CALLS + TWICE, ids=str)
def test_a_hidden_row_that_cannot_be_computed_changes_no_reply_on_live_warehouses(live, call):
    packages, connection = live
    both, seen = (query(p, call, connection=connection, caller_view=view()) for p in packages)
    assert seen.verdict in ("defined", "composed"), (seen.message, seen.warehouse_error)
    assert seen.rows
    for name in ("verdict", "rows", "unmatched", "column_summaries", "not_measured"):
        assert getattr(both, name) == getattr(seen, name)


def test_a_listed_value_is_that_of_the_shown_rows_on_live_warehouses(live):
    packages, connection = live
    both, seen = (
        values(p, "note_number", connection=connection, caller_view=view(), search="3")
        for p in packages
    )
    assert [entry.value for entry in seen.values] == [3]
    assert both.values == seen.values


def test_a_call_whose_sql_is_long_runs_on_live_warehouses(live):
    (_, package), connection = live
    call = {"metrics": ["tickets"], "where": [f"subject != '{'x' * 140_000}'"]}
    assert query(package, call, connection=connection, caller_view=view()).rows == [[4]]


def _computed_columns(tree: Any) -> set[str]:
    """The columns the package computes a value from that ``tree`` computes one from."""
    found: set[str] = set()
    for node in sql_nodes(tree):
        if isinstance(node, SqlCast) or (isinstance(node, SqlBinary) and node.op == "*"):
            read = {n.parts[-1] for n in sql_nodes(node) if isinstance(n, SqlIdentifier)}
            found |= read & COMPUTED
    return found


def _of_rows(select: SqlSelect) -> bool:
    """Whether ``select`` lists the greatest of values computed from each row of a table."""
    calls = [n for n in sql_nodes(select.select) if isinstance(n, SqlCall)]
    greatest = [n for n in calls if n.name == "MAX" and _computed_columns(n.args)]
    return bool(greatest) and {"SUM", "AVG", "MIN"}.isdisjoint(n.name for n in calls)


@pytest.mark.parametrize("call", CALLS, ids=str)
def test_on_every_warehouse_the_values_are_computed_before_the_answer(written, call, monkeypatch):
    from semantic_rails import _answer

    built = []
    real = _answer.build_statements

    def spy(*args, **kwargs):
        built.append(real(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(_answer, "build_statements", spy)
    query(written, {**call, "dry_run": True}, connection=Binds(), caller_view=view())
    first, page, *checks = [
        s for made in built for s in made.statements if s.purposes != {"comparison_types"}
    ]
    assert first.purposes == {"computed_values"} and "page" in page.purposes
    # each column a value is computed from, by the page or a check, has one of its own there
    read = [_computed_columns(tree) for tree in (first.tree, page.tree, *(c.tree for c in checks))]
    assert read[0] == set().union(*read[1:]) != set()
    # and those of a row are computed with none of the call's conditions
    alone = [s for s in sql_nodes(first.tree) if isinstance(s, SqlSelect) and _of_rows(s)]
    assert alone
    for select in alone:
        held = [n.value for n in sql_nodes(select.where) if isinstance(n, SqlLiteral)]
        assert {1, 2, "big"}.isdisjoint(held)


@pytest.mark.parametrize("call", CALLS, ids=str)
def test_with_no_row_condition_the_sql_is_what_it_is_with_no_view(written, call):
    plain = query(written, {**call, "dry_run": True})
    viewed = query(written, {**call, "dry_run": True}, caller_view=CallerView(sees_sql=True))
    assert plain.sql is not None
    assert (viewed.sql, viewed.sql_also) == (plain.sql, plain.sql_also)
