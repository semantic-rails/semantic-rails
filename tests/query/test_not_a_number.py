"""A stored value that is no number: what a division by zero leaves in a table (NaN, an infinity).

An answer names it. A blank says that the rows hold no value, so it would hide that their data is
wrong, and rows that hold none would read the same."""

from __future__ import annotations

import duckdb
import pytest

from semantic_rails import export, query, render_text, values

GRAPH = "entities: [record]\n"
MODELS = {
    "daily": """\
table: daily
keys: {row_id: primary record}
dimensions: [site, per_visit]
measures:
  records: count()
  mean: avg(per_visit)
""",
}
# The revenue and the visits of each site on two days: south's 0 / 0 is NaN, east's 5 / 0 an
# infinity, and west was not measured.
ROWS = """
CREATE TABLE shop.daily AS SELECT *, revenue / visits AS per_visit FROM (VALUES
  (1, 'north', 10.0::DOUBLE, 5), (2, 'north', 8.0, 4), (3, 'east', 5.0, 0), (4, 'east', 9.0, 3),
  (5, 'south', 0.0, 0), (6, 'south', 4.0, 2), (7, 'west', NULL, NULL), (8, 'west', NULL, NULL)
) AS t(row_id, site, revenue, visits)
"""
BY_SITE = {"metrics": ["mean"], "by": ["record.site"]}
MEANS = [["east", "Infinity"], ["north", 2.0], ["south", "NaN"], ["west", None]]


@pytest.fixture(scope="module")
def shop(tmp_path_factory, duckdb_built):
    built = duckdb_built(tmp_path_factory.mktemp("daily"), graph=GRAPH, models=MODELS, tables={})
    with duckdb.connect(built.connection["path"]) as db:
        db.execute(ROWS)
    return built


def test_an_answer_names_a_value_that_is_no_number(shop):
    result = query(shop.package, BY_SITE, connection=shop.connection)
    assert result.rows == MEANS
    assert [column.type for column in result.columns] == ["string", "float"]
    assert result.column_summaries["mean"].max == "NaN"
    text = [line.split() for line in render_text(result).splitlines()]
    for row in (["east", "Infinity"], ["north", "2.0"], ["south", "NaN"], ["west", "(blank)"]):
        assert row in text


def test_groups_of_such_values_are_told_from_the_blank_one(shop):
    call = {"metrics": ["records"], "by": ["record.per_visit"]}
    result = query(shop.package, call, connection=shop.connection)
    assert result.rows == [[2.0, 3], [3.0, 1], ["Infinity", 1], ["NaN", 1], [None, 2]]
    listed = values(shop.package, "record.per_visit", connection=shop.connection)
    assert [(value.value, value.count) for value in listed.values] == [
        (2.0, 3),
        (3.0, 1),
        ("Infinity", 1),
        ("NaN", 1),
    ]


def test_the_preview_of_an_export_names_them_as_its_file_does(shop, tmp_path):
    target = tmp_path / "means.csv"
    report = export(shop.package, BY_SITE, target, connection=shop.connection)
    assert report.preview == MEANS
    assert target.read_text().split() == [
        "record.site,mean",
        "east,inf",
        "north,2.0",
        "south,nan",
        "west,",
    ]
