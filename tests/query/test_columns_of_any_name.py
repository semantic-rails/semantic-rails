"""`profile` and the live checks read a column as itself, whatever its name. They put the table before
each column, as a call does: a bare `user` is the login on PostgreSQL and `current_date` is today, a bare
`nan` or `inf` is a number on ClickHouse, and there a name that the statement gives one of its own values
(`list`, `row_count`) stands for that value and hides the column. On BigQuery a bare column named like its
table is the whole row."""

from __future__ import annotations

import re

import pytest

from semantic_rails import check_package, load_package, profile
from semantic_rails._connection import opened_connection
from semantic_rails.architect_mcp import _links
from semantic_rails.dialects import supported_warehouses

WORDS = ["current_date", "desc", "end", "false", "inf", "nan", "user"]
GIVEN = ["frequency", "k1", "list", "m0", "populated", "row_count", "value"]  # by the statements
TABLES = ["logins", "odd", "people", "prices"]  # a column named like its table
NAMES = WORDS + GIVEN + TABLES

GRAPH = "entities: [login, person, sku]\n"
MODELS = {
    "people": "table: people\nkeys: {user: primary person}\nmeasures: {people: count()}\n",
    "logins": (
        "table: logins\nkeys: {id: primary login, user: foreign person}\n"
        "measures: {logins: count()}\n"
    ),
    "prices": "table: prices\nkeys: {list: unique sku}\nvalid: [start, end]\ndimensions: [value]\n",
}


@pytest.fixture(scope="module")
def shop(verifier_warehouse):
    """Two people; of three logins one is Ann's, one is of somebody unknown and one of nobody; two
    prices of one thing, whose periods overlap; a table with a column of each name; and two that
    repeat whole rows."""
    return verifier_warehouse.build(
        graph=GRAPH,
        models=MODELS,
        tables={
            "people": ([('"user"', "text")], [("ann",), ("bob",)]),
            "logins": (
                [("id", "int"), ('"user"', "text?")],
                [(1, "ann"), (2, "zed"), (3, None)],
            ),
            "prices": (
                [('"list"', "text"), ('"value"', "int"), ("start", "date"), ('"end"', "date?")],
                [("pen", 1, "2026-01-01", "2026-02-01"), ("pen", 2, "2026-01-15", None)],
            ),
            "odd": (
                [(f'"{name}"', "int?") for name in NAMES],
                [[7] * len(NAMES), [None] * len(NAMES)],
            ),
            "spans": ([('"end"', "int"), ('"desc"', "text")], [(1, "a"), (1, "a"), (2, "b")]),
            "visits": ([('"end"', "int")], [(1,), (1,), (2,)]),
        },
    )


def test_profile_reads_a_column_of_any_name(verifier_warehouse, shop):
    seen = profile(shop, "odd", connection=verifier_warehouse.connection)
    assert seen.status == "ok", seen.warehouse_error
    read = {c.name: (c.blank, [(v.value, v.count) for v in c.values]) for c in seen.columns}
    assert read == dict.fromkeys(NAMES, (1, [(7, 1)]))
    sample = profile(shop, "odd", max_rows=1, connection=verifier_warehouse.connection)
    assert sample.status == "ok", sample.warehouse_error
    assert sample.read.sampled_rows == 1
    assert len({c.blank for c in sample.columns}) == 1  # one row: all 7, or all blank


def test_the_live_checks_read_a_column_of_any_name(verifier_warehouse, shop):
    items = check_package(shop, connection=verifier_warehouse.connection).live.items
    found = {(item.check, item.subject.file): item for item in items}
    people = found["key_unique", "models/people.yml"]
    assert (people.status, people.counts["distinct_keys"]) == ("ok", 2), people.message
    logins = found["key_orphans", "models/logins.yml"].counts
    assert (logins["matched"], logins["orphan_rows"], logins["blank"]) == (1, 1, 1)
    prices = found["valid_overlaps", "models/prices.yml"]
    assert prices.status == "fail", prices.warehouse_error
    assert prices.counts["overlapping_pairs"] == 1


def test_solve_links_reads_a_column_of_any_name(verifier_warehouse, shop, tmp_path, monkeypatch):
    schema = verifier_warehouse.schema
    head = f"package: shop\nwarehouse: {verifier_warehouse.name}\nschema: {schema}\n"
    (tmp_path / "package.yml").write_text(head, encoding="utf-8")
    connection = verifier_warehouse.connection  # in place of a `connection:` in the file
    monkeypatch.setattr(_links, "opened_connection", lambda f, _: opened_connection(f, connection))
    entities = {
        "odd": [f"odd.{name}" for name in NAMES],
        "person": ["people.user", "logins.user"],
        "span": ["spans.end", "visits.end"],  # no side is unique, so whole rows are made distinct
    }
    solved = _links.inventory(tmp_path, {"entities": entities}, 60, solve=True)
    assert not solved.is_error, solved.text
    lines = solved.text.splitlines()
    for name in NAMES:  # 7 and a blank
        assert f"odd.{name} foreign rows=2 null=1 (50.00%) distinct=1" in lines
    assert "people.user unique rows=2 null=0 (0.00%) distinct=2" in lines
    assert "logins.user -> people.user [1,1,0,1] reverse=1/2 ORPHANS" in lines
    distinct = "[distinct lookup only] [0,3,0,0] reverse=2/2 COMPLETE"
    assert f"visits.end -> spans.end {distinct}" in lines


class Listed:
    """An executor whose tables hold a column of each name, and which gives 1 for every value."""

    def __init__(self):
        self.sent = []

    def execute(self, sql, params=()):
        if "information_schema" not in sql.lower():
            self.sent.append(sql)
            return [dict.fromkeys(re.findall(r'\bAS ["`]?(\w+)', sql), 1)]
        if "constraint" in sql.lower():
            return []
        tables = [{"name": name, "kind": "BASE TABLE"} for name in TABLES]
        if "column" in sql.lower():
            columns = ["id", "start", *NAMES]
            tables = [{**t, "column": c, "type": "BIGINT"} for t in tables for c in columns]
        return [{"catalog": "shop", "schema": "shop", **table} for table in tables]


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_each_statement_names_the_table_before_a_column(warehouse, tmp_path):
    files = {"package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop\n"}
    files |= {"graph.yml": GRAPH, **{f"models/{name}.yml": text for name, text in MODELS.items()}}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    package, listed = load_package(tmp_path), Listed()
    assert profile(package, "logins", connection=listed).status == "ok"
    check_package(package, suggest_links=True, connection=listed)
    read = re.compile(rf"""(?<![\w."`])["`]?({"|".join(NAMES)})["`]?(?![\w."`])""")
    for sql in listed.sent:
        rest = re.sub(r' AS ["`]?\w+["`]?', "", sql)  # what the statement calls its own values
        assert not read.findall(rest), sql
    assert {name for sql in listed.sent for name in re.findall(r"this_table\.\W?(\w+)", sql)} >= {
        *NAMES
    }
