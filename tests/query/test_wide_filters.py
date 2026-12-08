"""A long list of filters and its compound condition produce the same orders, and a list of
ordinary length is the plain AND it always was."""

import json
import subprocess
import sys

from semantic_rails import query


def test_two_thousand_filters_keep_the_same_rows_in_both_forms(shop):
    terms = [f"status != 'retired_{index}'" for index in range(1999)] + ["status != 'void'"]
    lists = [terms, [" and ".join(terms)]]
    calls = [{"metrics": ["orders"], "where": filters} for filters in lists]
    compiled = [query(shop.package, call, dry_run=True) for call in calls]
    assert compiled[0].sql and compiled[0].sql == compiled[1].sql
    assert "IS NOT TRUE THEN FALSE" in compiled[0].sql
    assert compiled[0].sql_also == compiled[1].sql_also

    # Run the native engine in a child so its exit status is checked as well as its rows.
    code = """
import json, sys
from semantic_rails import load_package, query

package = load_package(sys.argv[1])
connection, calls = json.load(sys.stdin)
for call in calls:
    answer = query(package, call, connection=connection)
    assert answer.verdict == "defined" and answer.rows == [[4]], (answer.verdict, answer.rows, answer.warehouse_error)
"""
    process = subprocess.run(
        [sys.executable, "-c", code, str(shop.folder)],
        input=json.dumps([shop.connection, calls]),
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert process.returncode == 0, process.stderr


def test_a_filter_list_of_ordinary_length_stays_a_plain_and(shop):
    terms = [f"status != 'retired_{index}'" for index in range(199)] + ["status != 'void'"]
    answer = query(
        shop.package, {"metrics": ["orders"], "where": terms}, connection=shop.connection
    )
    assert answer.verdict == "defined" and answer.rows == [[4]]
    assert "CASE" not in answer.sql and answer.sql.count("\n  AND ") == len(terms) - 1
