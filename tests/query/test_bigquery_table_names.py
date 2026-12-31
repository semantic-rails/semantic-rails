"""On BigQuery a table's name changes nothing else in a statement, whatever characters it holds.

The parts of a table's path are written in backticks (`BigQueryDialect.quote_table_part`), every
other name in double quotes, which `prepare_query` then turns into backticks: a double quote opens a
text in BigQuery (docs.cloud.google.com/bigquery/docs/reference/standard-sql/lexical). BigQuery has no
table named so; the statement holds together all the same."""

from __future__ import annotations

import json

import pytest

from semantic_rails import load_package, query
from semantic_rails.dialects import BigQueryDialect

PLAIN = "plain-name"  # in backticks too, for its dash
ORDERS = {
    "table": "orders",
    "keys": {"customer_id": "foreign customer"},
    "measures": {"orders": "count()"},
}
LABELLED = {  # the model whose table has the name under test
    "dimensions": ["label"],
    "derived": {"label": "if(city = '5 \"', \"home town\", 'none')"},
    "keys": {"customer_id": "primary customer"},
}
CALL = {"metrics": ["orders"], "by": ["customer.label"], "where": ["customer.label != 'none'"]}


def statements(root, table):
    files = {
        "package.yml": "package: shop\nwarehouse: bigquery\nschema: acct-1.shop\n",
        "graph.yml": "entities: [customer]\n",
        "models/orders.yml": json.dumps(ORDERS),
        "models/customers.yml": json.dumps({"table": table, **LABELLED}),
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    reply = query(load_package(root), CALL, dry_run=True)
    return [reply.sql, *(statement.sql for statement in reply.sql_also)]


@pytest.mark.parametrize("table", ["it's", "'", "a''b'", "a`'b", "a\\", "a\\'b", "a\\`'"])
def test_a_table_of_any_name_leaves_the_other_names_as_they_are(tmp_path, table):
    plain = statements(tmp_path / "plain", PLAIN)
    written = BigQueryDialect().quote_table_part(table)
    assert len(plain) > 1
    assert statements(tmp_path / "odd", table) == [
        sql.replace(f"`{PLAIN}`", written) for sql in plain
    ]
