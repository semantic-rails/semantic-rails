"""A key column with the name of the entity or role it carries: a measure counts it, and its where
reads it. Each expected answer is plain SQL over the same rows."""

from __future__ import annotations

import pytest

from semantic_rails import query

GRAPH = "entities: [redemption, code, user, account]\n"
MODELS = {
    "redemptions": """\
table: redemptions
keys:
  redemption_id: primary redemption
  code: foreign code
  agent: foreign user as agent
  account_id: foreign account
clocks: [redeemed_on]
dimensions: [account]
measures:
  codes_used: count_distinct(code)
  agents: count_distinct(agent)
  with_code: count() where code is not null
  with_agent: count() where agent is not null
  with_account_text: count() where account is not null
""",
    "codes": "table: codes\nkeys:\n  code: primary code\ndimensions: [kind]\n",
    "users": "table: users\nkeys:\n  user_id: primary user\ndimensions: [name]\n",
}
TABLES = {
    "redemptions": (
        [
            ("redemption_id", "int"),
            ("code", "text?"),
            ("agent", "int?"),
            ("account_id", "int"),
            ("account", "text?"),
            ("redeemed_on", "date"),
        ],
        [
            (1, "a", 7, 1, None, "2026-01-01"),
            (2, "a", 8, 1, "north", "2026-01-02"),
            (3, "b", 7, 2, None, "2026-01-02"),
            (4, None, None, 2, None, "2026-01-03"),
            (5, "b", 9, 3, None, "2026-02-03"),
            (6, "c", 9, 3, None, "2026-02-04"),
        ],
    ),
    "codes": ([("code", "text"), ("kind", "text")], [("a", "gift"), ("b", "sale"), ("c", "sale")]),
    "users": ([("user_id", "int"), ("name", "text")], [(7, "u"), (8, "v"), (9, "w")]),
}
MEASURES = ["codes_used", "agents", "with_code", "with_agent", "with_account_text"]
PLAIN = (
    "count(distinct r.code), count(distinct r.agent), count(r.code), count(r.agent), "
    "count(r.account)"
)


@pytest.fixture(scope="module")
def shop(tmp_path_factory, duckdb_built):
    root = tmp_path_factory.mktemp("same_names")
    return duckdb_built(root, graph=GRAPH, models=MODELS, tables=TABLES)


@pytest.fixture(scope="module")
def plain_sql(shop):
    import duckdb

    def run(sql: str) -> list[list]:
        with duckdb.connect(shop.connection["path"], read_only=True) as connection:
            return [list(row) for row in connection.execute(sql).fetchall()]

    return run


def test_measures_over_keys_named_like_what_they_carry(shop, plain_sql):
    reply = query(shop.package, {"metrics": MEASURES}, connection=shop.connection)
    assert reply.verdict == "defined", reply.message
    assert [list(row) for row in reply.rows] == plain_sql(f"select {PLAIN} from shop.redemptions r")


def test_the_same_measures_by_an_attribute_of_the_entity(shop, plain_sql):
    call = {"metrics": MEASURES, "by": ["code.kind"]}
    reply = query(shop.package, call, connection=shop.connection)
    assert reply.verdict == "defined", reply.message
    expected = plain_sql(
        f"select c.kind, {PLAIN} from shop.redemptions r left join shop.codes c on c.code = r.code group by 1"
    )
    assert sorted(map(list, reply.rows), key=str) == sorted(expected, key=str)


# A table whose key is derived from the column `account`, and one whose key has two columns.
BALANCES = {
    "derived": """\
table: balances
derived:
  account_id: account
keys:
  account_id: foreign account
measures:
  kept: sum(balance) where account is not null
""",
    "several": """\
table: balances
keys:
  site_no + account_no: foreign account
measures:
  kept: sum(balance) where (site_no is not null and account_no is not null)
  left: sum(balance) where (site_no is null or account_no is null)
""",
}
BALANCE_ROWS = (
    [("account", "text?"), ("site_no", "int?"), ("account_no", "int?"), ("balance", "int")],
    [
        ("a", 1, 1, 2),
        ("b", 1, None, 3),
        (None, 2, 1, 7),
        (None, None, 4, 11),
        (None, None, None, 13),
    ],
)


@pytest.mark.parametrize(
    "model, call, plain",
    [
        ("derived", ["kept"], "select sum(balance) from shop.balances where account is not null"),
        (
            "several",
            ["kept", "left"],
            "select sum(case when site_no is not null and account_no is not null then balance end), "
            "sum(case when site_no is null or account_no is null then balance end) "
            "from shop.balances",
        ),
    ],
    ids=["the column a derived key reads", "a key of several columns"],
)
def test_a_where_beside_an_entity_reads_the_columns(tmp_path, duckdb_built, model, call, plain):
    import duckdb

    built = duckdb_built(
        tmp_path,
        graph="entities: [account]\n",
        models={"balances": BALANCES[model]},
        tables={"balances": BALANCE_ROWS},
    )
    reply = query(built.package, {"metrics": call}, connection=built.connection)
    assert reply.verdict == "defined", reply.message
    with duckdb.connect(built.connection["path"], read_only=True) as connection:
        expected = connection.execute(plain).fetchall()
    assert [list(row) for row in reply.rows] == [list(row) for row in expected]
