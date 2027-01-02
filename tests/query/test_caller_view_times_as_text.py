"""Row conditions on a time with a zone that the package writes as text.

A caller sees every row whose text passes and no other, whether the condition is on the counted
table or on one that is looked up, and whether the call has a filter of its own. Each sale has an
amount of its own, so a sum says which sales were seen.
"""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, RowCondition, query

MODELS = {
    "sales": """\
table: sales
keys: {id: primary sale, client_id: foreign client}
derived: {sold: "cast(sold_at, 'varchar')"}
dimensions: [channel, sold]
measures: {amount: sum(amount)}
""",
    "clients": """\
table: clients
keys: {id: primary client}
derived: {since: "cast(joined_at, 'varchar')"}
dimensions: [since]
""",
}
JANUARY, MIDNIGHT, MORNING = (
    "2026-01-05 10:00:00+00",
    "2026-02-03 00:00:00+00",
    "2026-02-03 10:00:00+00",
)
TABLES = {
    "sales": (
        [
            ("id", "int"),
            ("client_id", "int?"),
            ("channel", "int"),
            ("amount", "int"),
            ("sold_at", "instant?"),
        ],
        [
            (1, 1, 1, 1, JANUARY),
            (2, 2, 1, 10, MIDNIGHT),
            (3, 3, 1, 100, MORNING),
            (4, 4, 1, 1000, None),
            (5, None, 1, 10000, MORNING),
        ],
    ),
    "clients": (
        [("id", "int"), ("joined_at", "instant?")],
        [(1, JANUARY), (2, MIDNIGHT), (3, MORNING), (4, None)],
    ),
}
# A sale with no client is seen under no condition on the client.
SEEN = [
    ("client", "since = :v", MIDNIGHT, 10),
    ("client", "since != :v", "2026-02", 1111),
    ("client", "since < :v", "2026-02", 1),
    ("client", "since <= :v", "2026-02", 1),
    ("client", "since > :v", "2026-02", 110),
    ("client", "since >= :v", "2026-02", 110),
    ("client", "not (since >= :v)", "2026-02", 1001),
    ("client", "since = :v", [MIDNIGHT, "2026-02"], 10),
    ("sale", "sold != :v", "2026-02", 11111),
    ("sale", "sold < :v", "2026-02", 1),
    ("sale", "sold >= :v", "2026-02", 10110),
    ("sale", "not (sold >= :v)", "2026-02", 1001),
]


@pytest.fixture(scope="module")
def shop(tmp_path_factory, duckdb_built):
    return duckdb_built(
        tmp_path_factory.mktemp("view"),
        graph="entities: [sale, client]\nlinks: {sale -> client: sales}\n",
        models=MODELS,
        tables=TABLES,
    )


def rows(shop, entity, condition, value, **call):
    view = CallerView(row_conditions={entity: RowCondition(where=condition, params={"v": value})})
    reply = query(shop.package, call, caller_view=view, connection=shop.connection)
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error, reply.errors)
    return reply.rows


@pytest.mark.parametrize("where", [[], ["channel = 1"]], ids=["no filter", "a filter"])
@pytest.mark.parametrize(("entity", "condition", "value", "seen"), SEEN)
def test_a_caller_sees_every_row_whose_text_passes(shop, entity, condition, value, seen, where):
    assert rows(shop, entity, condition, value, metrics=["amount"], where=where) == [[seen]]


def test_the_rows_seen_keep_their_group(shop):
    found = rows(shop, "client", "since >= :v", "2026-02", metrics=["amount"], by=["client.since"])
    assert found == [[MIDNIGHT, 10], [MORNING, 100]]
