"""No statement of a call names two CTEs alike, which a warehouse refuses: the SQL a reply gives,
on a run and on a dry run, each statement of `sql_also`, and an export's SQL. Every statement is
run as it is given, and the reply's SQL has the reply's rows.

The calls are drawn from every combination of `CHOICES`. `badges` are listed by a model named
`tags_2`, the name the builder gives a second read of `tags`."""

import datetime as dt
import itertools
import random
import re

import duckdb
import pytest

from semantic_rails import export, query

WAREHOUSES = ("postgres", "clickhouse", "snowflake", "bigquery", "databricks", "athena")
GRAPH = """\
entities: [shop, tag, badge]
links:
  tag -> shop: tags
  badge -> shop: tags_2
"""
MODELS = {
    "sales": """\
table: sales
keys: {shop_id: foreign shop}
clocks: [sold_on]
dimensions: [channel]
measures: {amount: sum(amount), sales: count()}
""",
    "visits": """\
table: visits
keys: {shop_id: foreign shop}
clocks: [seen_on]
measures: {visits: count()}
""",
    "shops": "table: shops\nkeys: {shop_id: primary shop}\ndimensions: [city]\n",
    "tags": (
        "table: tags\nkeys: {tag_id: primary tag, shop_id: foreign shop}\ndimensions: [label]\n"
    ),
    "tags_2": (
        "table: badges\nkeys: {badge_id: primary badge, shop_id: foreign shop}\n"
        "dimensions: [colour]\n"
    ),
}
TABLES = {
    "sales": (
        [("shop_id", "int?"), ("sold_on", "date"), ("channel", "text"), ("amount", "int?")],
        [
            (1, "2026-01-02", "web", 5),
            (2, "2026-01-03", "desk", 7),
            (2, "2026-02-03", "web", 9),
            (3, "2026-02-04", "desk", 1),
            (3, "2026-04-04", "web", None),
            (9, "2026-04-05", "web", 4),
        ],
    ),
    "visits": (
        [("shop_id", "int?"), ("seen_on", "date")],
        [(1, "2026-01-01"), (1, "2026-02-01"), (2, "2026-02-02"), (None, "2026-04-06")],
    ),
    "shops": (
        [("shop_id", "int"), ("city", "text?")],
        [(1, "Oslo"), (2, "Lima"), (3, "Bern"), (4, None)],
    ),
    "tags": (
        [("tag_id", "int"), ("shop_id", "int"), ("label", "text")],
        [(1, 1, "big"), (2, 1, "new"), (3, 2, "big"), (4, 3, "old")],
    ),
    "badges": (
        [("badge_id", "int"), ("shop_id", "int"), ("colour", "text")],
        [(1, 1, "red"), (2, 1, "blue"), (3, 3, "red")],
    ),
}

GRAINED = {"grain": "month", "from": "2026-01", "to": "2026-04", "now": "2026-04-30"}
CHOICES = {
    "by": (
        ["shop.city"],
        ["shop.any(tag).label"],
        ["shop.any(tag).label", "shop.any(badge).colour"],
    ),
    "time": (None, GRAINED, {**GRAINED, "fill": "zero"}),
    "beside": (None, "previous(amount, 1 month)", "rolling(amount, 2 months)", "at(visits)"),
    "ranked": (None, "rank(amount desc)", "dense_rank(amount desc)"),
    "having": ((), ("before",), ("after",), ("before", "after")),
    "show": (False, True),
    "order": (None, "amount desc", "sales desc"),  # `sales` is no column of the answer
    "page": ({}, {"limit": 2}, {"limit": 3, "offset": 1}),
    "for": (None, "shop with sales > 0 over all time"),
}


def written(choice):
    """The call of one choice, or None when its parts do not go together."""
    ranked, beside, time = choice["ranked"], choice["beside"], choice["time"]
    if ("after" in choice["having"] and not ranked) or (beside and "month" in beside and not time):
        return None
    formulas = {"placed": ranked, "beside": beside, "per_visit": "amount / visits"}
    composed = [{name: formula} for name, formula in formulas.items() if formula]
    tests = {"before": "amount >= 1", "after": "placed <= 2"}
    call = {
        "by": choice["by"],
        "metrics": ["amount", "visits", *composed],
        "having": [tests[stage] for stage in choice["having"]],
        **choice["page"],
    }
    if time:
        call["time"] = time
    if choice["show"]:
        call["show"] = ["per_visit", choice["by"][-1], "amount"]
    for key in ("order", "for"):
        if choice[key]:
            call[key] = [choice[key]]
    return call


def calls(count):
    every = (
        dict(zip(CHOICES, picks, strict=True)) for picks in itertools.product(*CHOICES.values())
    )
    return random.Random(1).sample([call for call in map(written, every) if call], count)


def repeated(sql):
    """The CTE names a statement gives more than once, whatever their letter case."""
    names = [name.lower() for name in re.findall(r'^(?:WITH )?["`]?(\w+)["`]? AS \($', sql, re.M)]
    assert len(names) == sql.count(" AS (\n")
    return {name for name in names if names.count(name) > 1}


def statements(reply):
    assert reply.verdict == "composed", (reply.message, reply.errors)
    return [reply.sql, *(also.sql for also in reply.sql_also)]


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    root = tmp_path_factory.mktemp("one_name")
    return duckdb_built(root, graph=GRAPH, models=MODELS, tables=TABLES)


@pytest.fixture(scope="module")
def run(built, plain):
    """The rows of a statement, as a reply writes them: a date as text."""
    with duckdb.connect(built.connection["path"], read_only=True) as connection:

        def rows(sql):
            found = connection.execute(sql).fetchall()
            return plain(
                [
                    [v.date().isoformat() if isinstance(v, dt.datetime) else v for v in row]
                    for row in found
                ]
            )

        yield rows


def test_the_sql_of_a_filter_on_a_rank_beside_show(built, run, tmp_path):
    call = {
        "metrics": ["amount", {"placed": "rank(amount desc)"}],
        "by": ["shop.city"],
        "having": ["placed <= 3"],
        "show": ["shop.city", "amount"],
    }
    result = query(built.package, call, connection=built.connection)
    assert result.rows == [["Lima", 16], ["Oslo", 5], [None, 4]]
    assert run(result.sql) == result.rows
    assert query(built.package, call, dry_run=True).sql == result.sql
    report = export(built.package, call, tmp_path / "placed.csv", connection=built.connection)
    assert report.preview == result.rows
    assert run(report.sql) == result.rows


def test_every_statement_runs_as_it_is_given(built, run, tmp_path, plain):
    for call in calls(60):
        result = query(built.package, call, connection=built.connection)
        dry = query(built.package, call, dry_run=True)
        for sql in {*statements(result), *statements(dry)}:
            assert not repeated(sql), call
            run(sql)
        start = call.get("offset", 0)
        rows = plain(result.rows)
        assert run(result.sql)[start : start + result.limit] == rows, call
        report = export(built.package, {**call, "dry_run": True}, tmp_path / "rows.csv")
        assert run(report.sql) == rows, call


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_no_statement_names_two_ctes_alike(package_writer, tmp_path, warehouse):
    package = package_writer(tmp_path, warehouse, "shop", graph=GRAPH, models=MODELS)
    for call in calls(40):
        for sql in statements(query(package, call, dry_run=True)):
            assert not repeated(sql), call
