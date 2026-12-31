"""BigQuery takes no line break between quotes, so a text that holds one is written with escapes."""

import pytest

from semantic_rails import values
from semantic_rails.loader import load_package_texts

PACKAGE = {
    "package.yml": "package: shop\nwarehouse: bigquery\nschema: shop\n",
    "graph.yml": "entities: [sale]\n",
    "models/sales.yml": (
        "table: sales\nkeys: {sale_id: primary sale}\n"
        "dimensions: [item]\nmeasures: {sales: count()}\n"
    ),
}


class Recorder:
    supports_parameters = True

    def __init__(self):
        self.sent = []

    def execute(self, sql, params=()):
        self.sent.append(sql)
        return []


@pytest.mark.parametrize(
    ("word", "written"),
    [
        ("Blue\nShirt", r"'%Blue\nShirt%'"),
        ("Blue\r\nShirt", r"'%Blue\r\nShirt%'"),
        (r"Blue\nShirt", r"'%Blue\\\\nShirt%'"),  # no line break: a backslash and an n
        ("Bob's", r"'%Bob\'s%'"),
    ],
    ids=["a_line_feed", "a_carriage_return_too", "a_backslash_and_an_n", "a_quote"],
)
def test_a_search_word_is_written_on_one_line(word, written):
    recorder = Recorder()
    values(load_package_texts(PACKAGE).package, "sale.item", search=word, connection=recorder)
    assert [written in sql for sql in recorder.sent] == [True]
