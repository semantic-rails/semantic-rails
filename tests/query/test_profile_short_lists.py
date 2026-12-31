"""The short list of a profile: every value of a column that has at most eight."""

from __future__ import annotations

import math

import duckdb
import pytest

from semantic_rails import profile
from semantic_rails._profiler import _Column, _order


@pytest.fixture(scope="module")
def shop(tmp_path_factory, duckdb_built):
    folder = tmp_path_factory.mktemp("short-lists")
    built = duckdb_built(folder, graph="entities: []\n", models={}, tables={})
    with duckdb.connect(built.connection["path"]) as db:
        # 0 / 0 is NaN in DuckDB, and 5 / 0 an infinity
        db.execute(
            "CREATE TABLE shop.daily AS SELECT site, revenue / visits AS per_visit FROM (VALUES "
            "('south', 0.0::DOUBLE, 0), ('east', 5.0, 0), ('north', 10.0, 5), ('west', NULL, 3)"
            ") AS t(site, revenue, visits)"
        )
    return built


def test_a_value_that_is_no_number_is_listed_after_the_numbers(shop):
    report = profile(shop.package, "daily", connection=shop.connection)
    assert report.status == "ok", report.warehouse_error
    column = next(column for column in report.columns if column.name == "per_visit")
    assert (column.blank, column.distinct) == (1, 3)
    assert [(str(value.value), value.count) for value in column.values] == [
        ("2.0", 1),
        ("inf", 1),
        ("nan", 1),
    ]


@pytest.mark.parametrize(
    ("type_", "values"),
    [("DOUBLE", [3.0, 7, math.inf, math.nan]), ("NUMERIC", ["3", "12.50", "NaN"])],
)
def test_a_nan_comes_after_the_numbers(type_, values):
    column = _Column(name="x", type=type_, family="number")
    found = sorted(reversed(values), key=lambda value: _order(column, value))
    assert [str(value) for value in found] == [str(value) for value in values]
