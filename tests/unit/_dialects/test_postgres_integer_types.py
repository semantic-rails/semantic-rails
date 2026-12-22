"""How a PostgreSQL statement is found to read a table with a type its driver returns as an
integer, and how such an integer is read: money by its currency's places, oid as never negative."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from semantic_rails.db_parts.adbc import _integer_value, _named_in

HOLDERS = '["fares", "Night Fares", "odd\\"name", "a.b", "pg_type"]'


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 AS a FROM shop.fares AS f",
        "SELECT 1 AS a FROM FARES",
        'SELECT 1 AS a FROM shop."Night Fares"',
        'SELECT 1 AS a FROM "odd""name"',
        'SELECT 1 AS a FROM "a.b"',
        "/* it's asked for */ SELECT 1 AS a FROM fares /* semantic-rails: answer */",
    ],
)
def test_a_statement_that_names_a_table_of_the_list_is_found(sql):
    assert _named_in(HOLDERS).search(sql)


@pytest.mark.parametrize(
    "sql", ["SELECT PG_TYPEOF(a) AS a FROM shop.rides", "SELECT 1 AS a FROM fares_2", "SELECT axb"]
)
def test_a_longer_or_another_name_is_not(sql):
    assert not _named_in(HOLDERS).search(sql)


def test_a_database_with_no_such_table_has_nothing_to_find():
    assert not _named_in(None).search("SELECT 1 AS a FROM fares")


@pytest.mark.parametrize(
    ("places", "text"),
    [(0, "123456"), (2, "1234.56"), (3, "123.456")],
    ids=["yen", "euro", "dinar"],
)
def test_money_has_the_places_of_its_currency(places, text):
    assert str(_integer_value(123456, SimpleNamespace(scale=places))) == text
    assert str(_integer_value(-123456, SimpleNamespace(scale=places))) == f"-{text}"


def test_every_digit_of_the_largest_money_is_kept():
    least = _integer_value(-(2**63), SimpleNamespace(scale=2))
    assert least == Decimal("-92233720368547758.08")
    assert _integer_value(None, SimpleNamespace(scale=2)) is None


def test_an_oid_is_never_negative():
    found = [_integer_value(value, object()) for value in (0, 2**31 - 1, -(2**31), -1, None)]
    assert found == [0, 2**31 - 1, 2**31, 2**32 - 1, None]
