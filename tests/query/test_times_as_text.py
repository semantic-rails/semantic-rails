"""A time with a zone that the package writes as text, compared in a condition as a text.

DuckDB 1.5.6 compares it as a time: beside '2026-02', which is no time, no row passes. Each sale has
an amount of its own, so a sum says which sales passed.
"""

from __future__ import annotations

import pytest

from semantic_rails import query

GRAPH = "entities: [sale]\n"
MODELS = {
    "sales": """\
table: sales
keys: {id: primary sale}
derived:
  sold: cast(sold_at, 'varchar')
  paid: cast(paid_at, 'varchar')
  known: nullif(cast(sold_at, 'varchar'), 'none')
  february: "'2026-02'"
dimensions: [sold, paid, known, february]
measures:
  sales: count()
  amount: sum(amount)
  late_sales: count() where sold >= '2026-02'
  late_amount: "sum(if(sold >= '2026-02', amount, 0))"
""",
}
TABLES = {
    "sales": (
        [("id", "int"), ("amount", "int"), ("sold_at", "instant"), ("paid_at", "instant?")],
        [
            (1, 1, "2026-01-05 10:00:00+00", "2026-02-03 00:00:00+00"),
            (2, 10, "2026-02-03 00:00:00+00", "2026-02-03 00:00:00+00"),
            (3, 100, "2026-02-03 10:00:00+00", None),
        ],
    ),
}
PASSED = {
    "sold = '2026-02'": 0,
    "sold = '2026-02-03 00:00:00+00'": 10,
    "sold = '2026-02-03T00:00:00Z'": 0,  # the same time, and another text
    "sold != '2026-02'": 111,
    "sold < '2026-02'": 1,
    "sold <= '2026-02'": 1,
    "sold > '2026-02'": 110,
    "sold >= '2026-02'": 110,
    "sold >= '2026-02' and sold <= '2026-03'": 110,
    "not (sold < '2026-02')": 110,
    "sold in ('2026-02')": 0,
    "sold not in ('2026-02')": 111,
    "sold not in ('2026-02', '2026-02-03 00:00:00+00')": 101,
    "known >= '2026-02'": 110,
    "paid != '2026-02'": 111,  # a blank is not that text either
    "sold >= february": 110,
    "february <= sold": 110,
    "sold = paid": 10,
    "sold != paid": 101,
    "sold < paid": 1,
}


@pytest.fixture(scope="module")
def shop(tmp_path_factory, duckdb_built):
    return duckdb_built(
        tmp_path_factory.mktemp("times"),
        graph=GRAPH,
        models=MODELS,
        tables=TABLES,
        metrics="late_share: late_sales / sales\n",
    )


def answer(shop, **call):
    reply = query(shop.package, call, connection=shop.connection)
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error, reply.errors)
    return reply


@pytest.mark.parametrize("condition", PASSED)
def test_a_time_as_text_compares_as_a_text(shop, condition):
    assert answer(shop, metrics=["amount"], where=[condition]).rows == [[PASSED[condition]]]


def test_a_time_as_text_in_a_measure(shop):
    reply = answer(shop, metrics=["late_sales", "late_amount", "late_share"])
    assert reply.rows == [[2, 110, pytest.approx(2 / 3)]]


@pytest.mark.parametrize("name", ["sold", "known"])
def test_a_time_as_text_in_having(shop, name):
    reply = answer(shop, metrics=["amount"], by=[name], having=[f"{name} >= '2026-02'"])
    assert [row[1] for row in reply.rows] == [10, 100]


def test_a_cast_that_is_not_compared_is_written_plain(shop):
    reply = answer(shop, metrics=["amount"], by=["sold"])
    assert [row[1] for row in reply.rows] == [1, 10, 100]
    assert "CAST(sales_1.sold_at AS VARCHAR)" in reply.sql and "CASE" not in reply.sql
