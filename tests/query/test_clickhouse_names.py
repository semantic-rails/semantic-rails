"""ClickHouse treats a backslash inside a quoted identifier as an escape sequence.

Every statement the engine renders for ClickHouse doubles backslashes inside quoted identifiers so
schema, table, column, and catalog names containing backslashes, quotes, or backticks read back as
their exact names across query, caller views, values, export, check (including link suggestions),
profile, and Architect solve_links. Other ANSI-quoted warehouses leave backslashes untouched.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, check_package, export, profile, query, values
from semantic_rails._link_suggestions import suggest_links
from semantic_rails.architect_mcp._links import Coverage, _Batch
from semantic_rails.db_parts.base import WarehouseAdapter
from semantic_rails.loader import load_package_texts
from semantic_rails.reports import ColumnTypeOf, TableListing

PACKAGE, SENDS = "package.yml", "models/sends.yml"
TEXTS = {  # @ stands for the schema, table, and column name under test
    PACKAGE: "package: post\nwarehouse: clickhouse\nschema: '@'\n",
    "graph.yml": "entities: [send, box]\n",
    SENDS: """\
table: '@'
keys: {send_id: primary send, box_id: foreign box}
derived: {kind: '"@"'}
dimensions: [kind, region]
measures:
  cost: sum("@") as usd
  paid: count() where "@" = 'x'
""",
    "models/boxes.yml": """\
table: boxes
keys: {box_id: primary box}
derived: {size: '"@"'}
dimensions: [size]
""",
}
PLAIN = "a b"  # needs quotes, contains no backslash
NAMES = [
    "a\\",
    "\\",
    "a\\\\",
    "\\n",
    "\\x22b",
    "a`b\\",
]
CATALOG_NAMES = [
    *NAMES,
    'a\\"',
    'a"\\',
    'x\\"), (SELECT 1), --',
]
CALL = {"metrics": ["cost", "paid"], "by": ["kind", "box.size"], "where": ["kind != 'y'"]}


def loaded(name: str, **changed: str) -> Any:
    texts = {file: text.replace("@", name) for file, text in {**TEXTS, **changed}.items()}
    found = load_package_texts(texts)
    assert found.package is not None, found.findings
    return found.package


def limited(where: str, value: Any) -> CallerView:
    return CallerView(row_conditions={"send": RowCondition(where=where, params={"value": value})})


class Executor:
    """Records each statement sent and responds with catalog metadata holding ``name``."""

    supports_parameters = True

    def __init__(self, name: str, *, catalog_column: str | None = None) -> None:
        self.table = {"catalog": name, "schema": name, "name": name}
        self.catalog_column = catalog_column or name
        self.sent: list[str] = []

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.sent.append(sql)
        if "information_schema.tables" in sql:
            return [
                {**self.table, "kind": "BASE TABLE"},
                {
                    "catalog": self.table["catalog"],
                    "schema": self.table["schema"],
                    "name": "boxes",
                    "kind": "BASE TABLE",
                },
            ]
        if "information_schema.columns" in sql:
            if "'boxes'" in sql:
                cols = [self.table["name"], "box_id"]
                return [
                    {**self.table, "name": "boxes", "column": c, "type": "String"} for c in cols
                ]
            columns = [self.table["name"], "send_id", "box_id", "region"]
            if self.catalog_column not in columns:
                columns.append(self.catalog_column)
            return [{**self.table, "column": column, "type": "String"} for column in columns]
        if "COUNT(" in sql and "GROUP BY" not in sql:
            found = "String" if "toTypeName(MIN(" in sql else 1
            return [dict.fromkeys(re.findall(r'AS "([\w.]+)"', sql), found)]
        return []


class RecordingAdapter(WarehouseAdapter):
    """Adapter stand-in for testing internal catalog-driven ClickHouse paths."""

    engine = "clickhouse"
    supports_parameters = True

    def __init__(self, catalog_column: str, *, all_repeated: bool = False) -> None:
        self.catalog_column = catalog_column
        self.all_repeated = all_repeated
        self.sent: list[str] = []

    def query_prepared(
        self, prepared: Any, *, limits: Any = None, parameters: Any = ()
    ) -> list[dict[str, Any]]:
        sql = prepared.sql
        self.sent.append(sql)
        if "information_schema.tables" in sql:
            return [
                {"catalog": "post", "schema": "post", "name": "sends", "kind": "BASE TABLE"},
                {"catalog": "post", "schema": "post", "name": "boxes", "kind": "BASE TABLE"},
            ]
        if "information_schema.columns" in sql:
            if "'boxes'" in sql:
                return [
                    {
                        "catalog": "post",
                        "schema": "post",
                        "name": "boxes",
                        "column": "box_id",
                        "type": "String",
                    }
                ]
            return [
                {
                    "catalog": "post",
                    "schema": "post",
                    "name": "sends",
                    "column": "send_id",
                    "type": "String",
                },
                {
                    "catalog": "post",
                    "schema": "post",
                    "name": "sends",
                    "column": self.catalog_column,
                    "type": "String",
                },
            ]
        if "short_lists" in sql:
            return []
        if "COUNT(" in sql:
            names = re.findall(r'AS "([\w.]+)"', sql)
            if "blank_total" in names:
                if "boxes" in sql and not self.all_repeated:
                    return [
                        dict.fromkeys(names, 0) | {"row_total": 2, "key_total": 2, "one_match": 2}
                    ]
                return [
                    dict.fromkeys(names, 0)
                    | {
                        "row_total": 2,
                        "key_total": 1,
                        "repeated_total": 1,
                        "extra_total": 1,
                        "multiple_matches": 2,
                    }
                ]
            return [dict.fromkeys(names, 1)]
        return []

    def close(self) -> None:
        pass


def read(sql: str) -> list[tuple[str, str]]:
    """Split ``sql`` into quoted tokens and surrounding SQL using ClickHouse's escaping rules."""
    parts: list[tuple[str, str]] = []
    at = 0
    for found in re.finditer(r"""(["'`])((?:\\.|(?!\1)[^\\]|\1\1)*)\1""", sql, re.S):
        escape = rf"\\x([0-9a-f]{{2}})|\\(.)|{found[1]}({found[1]})"
        parts += [("", sql[at : found.start()]), (found[1], re.sub(escape, meant, found[2]))]
        at = found.end()
    return [*parts, ("", sql[at:])]


def meant(escape: re.Match[str]) -> str:
    if escape[1]:
        return chr(int(escape[1], 16))
    return {"n": "\n"}.get(escape[2], escape[2]) if escape[2] else escape[3]


ASKED = {
    "an_answer": lambda package, _, sent: query(package, CALL, connection=sent),
    "a_callers_answer": lambda package, _, sent: query(
        package, CALL, connection=sent, caller_view=limited("region = :value", "north")
    ),
    "a_listing": lambda package, _, sent: values(package, "send.kind", search="x", connection=sent),
    "check": lambda package, _, sent: check_package(package, connection=sent),
    "profile": lambda package, name, sent: profile(package, name, connection=sent),
}


@pytest.mark.parametrize("asked", ASKED)
@pytest.mark.parametrize("name", NAMES)
def test_every_statement_gives_the_name_as_it_is(asked, name):
    """Each statement matches the plain-name statement with only the identifier text exchanged."""

    def sent(name: str) -> list[list[tuple[str, str]]]:
        executor = Executor(name)
        ASKED[asked](loaded(name), name, executor)
        return [read(sql) for sql in executor.sent]

    plain = sent(PLAIN)
    assert any(('"', PLAIN) in parts for parts in plain)
    assert sent(name) == [[(q, name if t == PLAIN else t) for q, t in parts] for parts in plain]


@pytest.mark.parametrize("name", CATALOG_NAMES)
def test_catalog_names_stay_quoted_in_profile_link_suggestions_and_solve_links(name, tmp_path):
    """Catalog columns with backslashes and quotes stay inside quotes in profile, suggest_links,
    and Architect solve_links (including wide distinct projections)."""
    pkg = load_package_texts(
        {
            PACKAGE: "package: post\nwarehouse: clickhouse\nschema: post\n",
            "graph.yml": "entities: [box]\n",
            "models/sends.yml": "table: sends\nmeasures: {n: count()}\n",
            "models/boxes.yml": "table: boxes\nkeys: {box_id: primary box}\n",
        }
    ).package
    assert pkg is not None

    # 1. profile
    exec_profile = Executor("sends", catalog_column=name)
    profile(pkg, "sends", connection=exec_profile)
    profile_parts = [read(sql) for sql in exec_profile.sent]
    assert any(('"', name) in parts for parts in profile_parts)
    for parts in profile_parts:
        assert not [text for quote, text in parts if not quote and "SELECT 1" in text]

    # 2. suggest_links (check with link suggestions)
    adapter_links = RecordingAdapter(name)
    suggest_links(
        pkg._loaded,
        adapter_links,
        ["sends"],
        timeout_s=5.0,
        max_rows=100,
        full=True,
    )
    link_parts = [read(sql) for sql in adapter_links.sent]
    assert any(('"', name) in parts for parts in link_parts)
    for parts in link_parts:
        assert not [text for quote, text in parts if not quote and "SELECT 1" in text]

    # 3. Architect solve_links (direct key check + wide distinct projection)
    from semantic_rails import _profiler as profiler

    adapter_solve = RecordingAdapter(name, all_repeated=True)
    listing = profiler.Listing(
        status="ok",
        sql=(),
        seconds=0.0,
        warehouse_error=None,
        tables=(
            TableListing(
                name="sends",
                kind="table",
                row_estimate=None,
                declared_keys=[],
                columns=[
                    ColumnTypeOf(name="send_id", type="String"),
                    ColumnTypeOf(name=name, type="String"),
                ],
            ),
            TableListing(
                name="boxes",
                kind="table",
                row_estimate=None,
                declared_keys=[],
                columns=[ColumnTypeOf(name="box_id", type="String")],
            ),
        ),
        complete=True,
        relations={"sends": "post.sends", "boxes": "post.boxes"},
    )
    batch = _Batch(adapter_solve, "clickhouse", listing, deadline=1e12)
    activity = Coverage(facts=profiler.package_facts(pkg))
    batch.solve(
        tmp_path,
        {
            "entities": {"box": ["sends.send_id", "boxes.box_id"]},
            "candidates": [
                {"from": "sends", "from_cols": [name], "to": "boxes", "to_cols": ["box_id"]}
            ],
        },
        activity,
    )
    solve_parts = [read(sql) for sql in adapter_solve.sent]
    assert any(('"', name) in parts for parts in solve_parts)
    assert any("SELECT DISTINCT" in sql for sql in adapter_solve.sent)
    for parts in solve_parts:
        assert not [text for quote, text in parts if not quote and "SELECT 1" in text]


def test_a_name_ends_at_its_own_quote():
    first, second = "a\\", " + 1) UNION ALL SELECT 42 --"
    texts = {SENDS: TEXTS[SENDS].replace('sum("@")', f'sum("@" + "{second}")')}
    parts = read(query(loaded(first, **texts), {"metrics": ["cost"]}, dry_run=True).sql)
    assert {('"', first), ('"', second)} <= set(parts)
    assert not [text for quote, text in parts if not quote and "UNION" in text]


# Each of these warehouses escapes only its own quote inside quoted identifiers. BigQuery uses
# backticks with backslash escaping on table parts and is covered separately.
@pytest.mark.parametrize(
    "warehouse",
    ["duckdb", "motherduck", "ducklake", "postgres", "snowflake", "athena", "databricks"],
)
def test_another_warehouse_is_sent_the_name_as_it_is(warehouse):
    texts = {PACKAGE: TEXTS[PACKAGE].replace("clickhouse", warehouse)}
    sql = query(loaded("a\\", **texts), {"metrics": ["cost"]}, dry_run=True).sql
    name = "`a\\`" if warehouse == "databricks" else '"a\\"'
    assert f"SUM(sends_1.{name})" in sql and f"FROM {name}.{name} AS" in sql


NAMED_SO = """\
table: 'a\\'
keys: {send_id: primary send}
derived: {kind: '"\\n"'}
dimensions: [kind]
measures:
  cost: sum("a\\") as usd
"""


def _ddl_ident(warehouse_name: str, raw: str) -> str:
    text = raw.replace("\\", "\\\\") if warehouse_name == "clickhouse" else raw
    return '"' + text.replace('"', '""') + '"'


def test_a_warehouse_reads_the_columns_named_so(verifier_warehouse, plain, tmp_path):
    warehouse, connection = verifier_warehouse, verifier_warehouse.connection
    t_name = _ddl_ident(warehouse.name, "a\\")
    c_bs = _ddl_ident(warehouse.name, "a\\")
    c_nl = _ddl_ident(warehouse.name, "\\n")
    c_bs_q = _ddl_ident(warehouse.name, 'a\\"')
    c_bt_bs = _ddl_ident(warehouse.name, "a`b\\")
    engine = " ENGINE = MergeTree ORDER BY send_id" if warehouse.name == "clickhouse" else ""
    table = f"{warehouse.schema}.{t_name}"
    warehouse.run(
        f"CREATE TABLE {table} (send_id INTEGER, {c_bs} INTEGER, {c_nl} INTEGER, "
        f"{c_bs_q} INTEGER, {c_bt_bs} INTEGER){engine}"
    )
    warehouse.run(
        f"INSERT INTO {table} VALUES "
        "(1, 10, 7, 100, 1), (2, 5, 7, 200, 1), (3, 1, 8, 300, 2), (4, 2, 8, 400, 2)"
    )
    package = warehouse.build(
        graph="entities: [send, box]\n",
        models={
            "sends": NAMED_SO,
            "boxes": "table: boxes\nkeys: {box_id: primary box}\n",
        },
        tables={"boxes": ([("box_id", "int")], [(1,), (2,)])},
    )

    call = {"metrics": ["cost"], "by": ["kind"]}
    assert plain(query(package, call, connection=connection).rows) == [[7, 15], [8, 3]]
    caller = limited("send_id < :value", 4)
    reply = query(package, call, connection=connection, caller_view=caller)
    assert plain(reply.rows) == [[7, 15], [8, 1]]
    report = export(package, call, tmp_path / "out.csv", connection=connection)
    assert report.verdict == "defined", report
    assert (tmp_path / "out.csv").read_text().split() == ["kind,cost", "7,15", "8,3"]
    listed = values(package, "send.kind", connection=connection).values
    assert [(int(one.value), one.count) for one in listed] == [(7, 2), (8, 2)]
    live = check_package(package, suggest_links=True, connection=connection).live
    assert {item.check: item.status for item in live.items}["columns_exist"] == "ok"
    assert live.suggestions is not None
    suggested = {(c["source_column"], c["target_model"]) for c in live.suggestions["candidates"]}
    assert ("a`b\\", "boxes") in suggested
    seen = profile(package, "a\\", connection=connection)
    assert seen.status == "ok", seen.warehouse_error
    assert [(one.name, one.distinct) for one in seen.columns] == [
        ("send_id", 4),
        ("a\\", 4),
        ("\\n", 2),
        ('a\\"', 4),
        ("a`b\\", 2),
    ]
