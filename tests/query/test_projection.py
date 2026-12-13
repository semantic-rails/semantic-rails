"""Raw facts and a lookup may read the same physical table at different grains."""

import datetime as dt

import pytest

from semantic_rails import CallerView, RowCondition, check_package, query, values


def build(tmp_path, duckdb_built, extra=(), *, separate=False):
    return duckdb_built(
        tmp_path,
        graph="entities: [order, store]\nlinks:\n  order -> store:\n",
        models={
            "orders": (
                "table: sales\ndistinct: [id, store_id, fee, tag]\n"
                "keys:\n  id: primary order\n  store_id: unique store\n"
                "derived: {cost: 'fee * 2'}\ndimensions: [cost, tag]\n"
            ),
            "payments": (
                f"table: {'payments' if separate else 'sales'}\nkeys: {{id: foreign order}}\n"
                "measures: {paid: 'sum(amount)'}\n"
            ),
        },
        tables={
            "sales": (
                [
                    ("id", "int?"),
                    ("store_id", "int"),
                    ("fee", "int"),
                    ("tag", "text"),
                    ("amount", "int"),
                ],
                [(1, 11, 2, "open", 10), (1, 11, 2, "open", 10), (2, 12, 2, "open", 7), *extra],
            ),
            **(
                {"payments": ([("id", "int"), ("amount", "int")], [(1, 10), (2, 7)])}
                if separate
                else {}
            ),
        },
    )


def test_projected_lookup_preserves_facts_and_governs_listings_and_values(tmp_path, duckdb_built):
    built = build(tmp_path, duckdb_built)
    options = dict(connection=built.connection)
    call = {"metrics": ["paid"], "by": ["order.cost"]}
    result = query(built.package, call, **options)
    assert result.rows == [[4, 27]], result.message
    groups = query(built.package, {"metrics": ["paid"], "by": ["store"]}, **options)
    assert dict(groups.rows) == {11: 20, 12: 7}
    assert set(result.tables_read["shop.sales"]) == {"id", "store_id", "fee", "tag", "amount"}
    assert "tag" in result.physical_lineage["order.cost"]["shop.sales"]
    assert query(built.package, {"by": ["order", "order.cost"]}, **options).rows == [[1, 4], [2, 4]]
    page = values(built.package, "order.cost", **options)
    assert [(v.value, v.count) for v in page.values] == [(4, 2)]
    view = CallerView(hidden_names=frozenset(["tag"]))
    hidden = query(built.package, call, caller_view=view, **options)
    assert hidden.rows == result.rows
    assert hidden.sql is hidden.tables_read is hidden.physical_lineage is None
    assert "tag" not in hidden.model_dump_json()
    assert values(built.package, "order.tag", caller_view=view, **options).refusal is not None
    checks = check_package(built.package, only=["key_unique", "key_orphans"], **options)
    assert [(i.status, i.counts["rows"]) for i in checks.live.items] == [
        ("ok", 2),
        ("ok", 2),
        ("ok", 3),
    ]


@pytest.mark.parametrize(
    "extra,expected",
    [
        ((1, 13, 2, "open", 8), ("fail", "ok")),
        ((3, 11, 2, "open", 8), ("ok", "fail")),
        ((1, 11, 2, "closed", 8), ("fail", "fail")),
        ((None, 13, 2, "open", 8), ("warn", "ok")),
    ],
)
def test_conflicts_survive_in_either_direction(tmp_path, duckdb_built, extra, expected):
    built = build(tmp_path, duckdb_built, [extra])
    checks = check_package(built.package, only=["key_unique"], connection=built.connection)
    assert tuple(i.status for i in checks.live.items) == expected
    for item in checks.live.items:
        assert item.counts["rows"] == 3
        assert list(item.tables_read.values()) == [["fee", "id", "store_id", "tag"]]


def test_sibling_with_same_key_does_not_authorize_a_hidden_tuple(tmp_path, duckdb_built):
    built = build(tmp_path, duckdb_built, [(1, 11, 9, "closed", 8)], separate=True)
    view = CallerView(
        row_conditions={"order": RowCondition(where="tag = :t", params={"t": "open"})}
    )
    result = query(
        built.package,
        {"metrics": ["paid"], "by": ["order.cost"]},
        caller_view=view,
        connection=built.connection,
    )
    assert result.rows == [[4, 17]], result.message
    assert not any(u.rows for u in result.unmatched)
    page = values(built.package, "order.cost", caller_view=view, connection=built.connection)
    assert [(v.value, v.count) for v in page.values] == [(4, 2)]


SALES = (
    [
        ("account_id", "int"),
        ("fee", "int"),
        ("tag", "text"),
        ("team_id", "int"),
        ("paid_on", "date"),
        ("amount", "int"),
    ],
    [
        (1, 2, "open", 10, "2026-01-05", 5),
        (1, 2, "open", 10, "2026-02-03", 7),
        (2, 3, "open", 20, "2026-01-05", 5),
        (3, 1, "closed", 10, "2026-01-05", 9),
    ],
)
RESTRICTED = dict(
    graph="entities: [account, team]\nlinks:\n  account <-> team: memberships\n",
    models={
        "accounts": (
            "table: sales\ndistinct: [account_id, fee, tag]\n"
            "keys: {account_id: primary account}\ndimensions: [fee, tag]\n"
        ),
        "memberships": (
            "table: sales\ndistinct: [account_id, team_id]\n"
            "keys: {account_id: foreign account, team_id: foreign team}\n"
        ),
        "teams": "table: teams\nkeys: {team_id: primary team}\ndimensions: [team_name]\n",
        "payments": (
            "table: sales\nkeys: {account_id: foreign account}\nclocks: [paid_on]\n"
            "measures: {paid: 'sum(amount)', payments: 'count()'}\n"
        ),
        "refunds": (
            "table: refunds\nkeys: {account_id: foreign account}\nmeasures: {refunds: 'count()'}\n"
        ),
    },
    tables={
        "sales": SALES,
        "teams": ([("team_id", "int"), ("team_name", "text")], [(10, "ten"), (20, "twenty")]),
        "refunds": ([("account_id", "int")], [(1,), (3,)]),
    },
)
OPEN_ACCOUNTS = CallerView(
    row_conditions={"account": RowCondition(where="tag = :t", params={"t": "open"})}
)
# Each call reads the restricted lookup in more than one place of a statement.
SEVERAL_READS = {
    "two measures": (
        {"metrics": ["paid", "payments"], "by": ["account.fee"]},
        [[2, 12, 2], [3, 5, 1]],
    ),
    "a ratio": (
        {"metrics": [{"each": "paid / payments"}], "by": ["account.fee"]},
        [[2, 6], [3, 5]],
    ),
    "two models": (
        {"metrics": ["paid", "refunds"], "by": ["account.fee"]},
        [[2, 12, 1], [3, 5, 0]],
    ),
    "a filter": ({"metrics": ["paid", "payments"], "where": ["account.fee = 2"]}, [[12, 2]]),
    "members": (
        {"metrics": ["payments"], "by": ["any(team).team_name"]},
        [["ten", 2], ["twenty", 1]],
    ),
}


@pytest.fixture(scope="module")
def restricted(verifier_warehouse):
    package = verifier_warehouse.build(**RESTRICTED, name="restricted")
    return package, verifier_warehouse.connection


@pytest.mark.parametrize(("call", "rows"), SEVERAL_READS.values(), ids=SEVERAL_READS)
def test_a_row_condition_holds_wherever_a_statement_reads_the_lookup(restricted, plain, call, rows):
    package, connection = restricted
    result = query(package, call, caller_view=OPEN_ACCOUNTS, connection=connection)
    assert result.verdict in {"defined", "composed"}, result.message
    assert plain(result.rows) == plain(rows)
    assert not any(u.rows for u in result.unmatched)


def test_a_row_condition_holds_in_every_period(restricted, plain):
    package, connection = restricted
    call = {"metrics": ["payments"], "by": ["account.fee"], "time": {"grain": "month"}}
    result = query(package, call, caller_view=OPEN_ACCOUNTS, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain([row[1:] for row in result.rows]) == plain([[2, 1], [3, 1], [2, 1]])


def test_a_second_read_of_the_lookup_must_be_the_same_restricted_rows(restricted):
    """The second measure's lookup has a numbered name. It is accepted as built, and refused
    when its query is no longer the one the conditions make."""
    import dataclasses

    from semantic_rails.call import Call, parse_call
    from semantic_rails.compiler import build_statements
    from semantic_rails.routing import route_call
    from semantic_rails.seam import bind_view, verify_statement
    from semantic_rails.sql_ast import SqlCte, field_names

    loaded = restricted[0]._loaded
    call = {"metrics": ["paid", "payments"], "by": ["account.fee"]}
    routed = route_call(loaded, parse_call(Call.model_validate(call)))
    bound = bind_view(loaded, routed, OPEN_ACCOUNTS)
    built = build_statements(loaded, routed, now=dt.datetime(2026, 12, 1), view=bound)
    changed = []

    def rebuild(node):
        if isinstance(node, list | tuple):
            return type(node)(rebuild(n) for n in node)
        names = field_names(node)
        if names is None:
            return node
        node = dataclasses.replace(node, **{n: rebuild(getattr(node, n)) for n in names})
        if isinstance(node, SqlCte) and node.name == "visible_accounts_2":
            changed.append(node.name)
            return dataclasses.replace(node, query=dataclasses.replace(node.query, limit=1))
        return node

    for statement in built.statements:
        assert verify_statement(loaded, statement.tree, bound) is None
        before = len(changed)
        fault = verify_statement(loaded, rebuild(statement.tree), bound)
        assert (fault is not None) == (len(changed) > before)
    assert changed
