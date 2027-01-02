"""Keys whose equal values have several texts.

A NUMERIC with no scale of its own keeps the zeros it was written with: 1, 1.0 and 1.00 are one key
with three texts, and a float keeps the sign of its zero. PostgreSQL is given the texts of two keys
to compare before the keys themselves, so that it can hash them, and these texts must not tell a key
from itself. What each answer should hold is worked out by hand from the rows below. Each test that
only PostgreSQL runs has "postgres" in its name, since CI allows a skip only by that name."""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails._dialects.registry import dialect_for_warehouse
from semantic_rails.renderer import render_expr
from semantic_rails.sql_ast import SqlLiteral

GRAPH = "entities: [sale, parcel, size, shop]\n"
SALES = """\
table: sales
keys: {sale_id: primary sale, size: foreign size, shop_id: foreign shop}
clocks: [sold_on]
dimensions: [tilt]
measures: {sold: sum(amount)}
"""
PARCELS = """\
table: parcels
keys: {parcel_id: primary parcel, size: foreign size, shop_id: foreign shop}
clocks: [sent_on]
measures: {sent: sum(pieces)}
"""
ROWS = [
    "CREATE TABLE {schema}.sales (sale_id int, size numeric, tilt double precision, shop_id int, "
    "sold_on date, amount int)",
    "INSERT INTO {schema}.sales VALUES (1, 1.0, '0', 1, '2026-01-05', 10), "
    "(2, 1.00, '-0', 1, '2026-02-06', 20), (3, 10, 1.5, 1, '2026-01-06', 30), "
    "(4, 10.0, 1.5, 1, '2026-02-07', 40), (5, NULL, NULL, 1, '2026-02-08', 5), "
    "(6, 1, '0', 2, '2026-02-09', 100)",
    "CREATE TABLE {schema}.parcels (parcel_id int, size numeric, shop_id int, sent_on date, "
    "pieces int)",
    "INSERT INTO {schema}.parcels VALUES (1, 1.000, 1, '2026-02-09', 2), "
    "(2, 10.00, 1, '2026-01-09', 3), (3, 10, 2, '2026-02-10', 200)",
]
FILLED = {"from": "2026-01", "to": "2026-02", "grain": "month", "fill": "zero"}
FEBRUARY = {"from": "2026-02", "to": "2026-02", "grain": "month"}
JAN, FEB = "2026-01-01", "2026-02-01"
SHOP_ONE = CallerView(row_conditions={"shop": RowCondition(where="shop = :s", params={"s": 1})})
# What was asked, and its rows for every caller and for one who sees shop 1 alone.
ANSWERS = {
    "two tables in each month": (
        {"metrics": ["sold", "sent"], "by": ["size"], "time": FILLED},
        [
            [JAN, 1, 10, 0],
            [JAN, 10, 30, 3],
            [JAN, None, 0, 0],
            [FEB, 1, 120, 2],
            [FEB, 10, 40, 200],
            [FEB, None, 5, 0],
        ],
        [
            [JAN, 1, 10, 0],
            [JAN, 10, 30, 3],
            [JAN, None, 0, 0],
            [FEB, 1, 20, 2],
            [FEB, 10, 40, 0],
            [FEB, None, 5, 0],
        ],
    ),
    "the month before": (
        {"metrics": ["sold", {"before": "previous(sold)"}], "by": ["size"], "time": FEBRUARY},
        [[FEB, 1, 120, 10], [FEB, 10, 40, 30], [FEB, None, 5, None]],
        [[FEB, 1, 20, 10], [FEB, 10, 40, 30], [FEB, None, 5, None]],
    ),
    "over two months": (
        {"metrics": [{"both": "rolling(sold, 2 months)"}], "by": ["size"], "time": FEBRUARY},
        [[FEB, 1, 130], [FEB, 10, 70], [FEB, None, 5]],
        [[FEB, 1, 30], [FEB, 10, 70], [FEB, None, 5]],
    ),
    "by a float": (
        {"metrics": ["sold"], "by": ["sale.tilt"], "time": FILLED},
        [
            [JAN, 0, 10],
            [JAN, 1.5, 30],
            [JAN, None, 0],
            [FEB, 0, 120],
            [FEB, 1.5, 40],
            [FEB, None, 5],
        ],
        [
            [JAN, 0, 10],
            [JAN, 1.5, 30],
            [JAN, None, 0],
            [FEB, 0, 20],
            [FEB, 1.5, 40],
            [FEB, None, 5],
        ],
    ),
}


@pytest.fixture(scope="module")
def shops(live_warehouse):
    for statement in ROWS:
        live_warehouse.run(statement.format(schema=live_warehouse.schema))
    return live_warehouse.build(graph=GRAPH, models={"sales": SALES, "parcels": PARCELS}, tables={})


@pytest.mark.parametrize("live_warehouse", ["postgres"], indirect=True)
@pytest.mark.parametrize("asked", ANSWERS)
@pytest.mark.parametrize("view", [None, SHOP_ONE], ids=["every row", "the rows of one shop"])
def test_postgres_reads_one_key_however_it_was_written(shops, live_warehouse, asked, view):
    call, everyone, one_shop = ANSWERS[asked]
    reply = query(shops, call, connection=live_warehouse.connection, caller_view=view)
    assert reply.verdict in ("defined", "composed"), reply.warehouse_error or reply.message
    rows = [
        [
            str(month)[:10],
            None if key is None else float(key),
            *(None if v is None else int(v) for v in row),
        ]
        for month, key, *row in reply.rows
    ]
    assert rows == (everyone if view is None else one_shop)
    assert reply.not_measured == []


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("1", "1.0"),
        ("1.0", "1.00"),
        ("10", "10.000"),
        ("0.5", "0.50"),
        ("-2.5", "-2.500"),
        ("0", "0.00"),
        ("0", "-0"),
    ],
)
def test_the_texts_postgresql_compares_are_alike_for_one_key(one, other):
    # DuckDB works out what is written for PostgreSQL: it cuts and compares a text alike.
    pair = dialect_for_warehouse("postgres").null_safe_eq(SqlLiteral(one), SqlLiteral(other))
    assert duckdb.sql(f"SELECT {render_expr(pair.left)}").fetchall() == [(True,)]
    # Two keys whose texts are alike, such as 1 and 10, are told apart by the keys themselves.
    assert pair.op == "AND"
    assert render_expr(pair.right) == f"'{one}' IS NOT DISTINCT FROM '{other}'"
