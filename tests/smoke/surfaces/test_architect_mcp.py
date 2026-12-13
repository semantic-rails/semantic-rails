"""The smoke tests smoke tests of the Architect MCP server, over stdio.

Rules held:
- Eight tools: `guide`, `create_project`, `project_status`, `write_files`, `list_tables`,
  `profile_table`, `check`, `query`.
- Instructions at most 400 characters, each tool description at most 300, each parameter
  description at most 80.
- No tool takes `timeout_s` or `query_tag`: the operator sets them at start.
- `guide()` returns the start card, at most 1,500 characters, and is not a tool error.
- A `--query-tag` outside the rule stops the server at start; `--counts-only`, `--timeout-s` and a
  good tag start it.
- The page "is a topic card of the Architect MCP's `guide` tool ... Its topic is `keywords`, its
  first line is the title "Keywords and grammar", the start card lists it, and it keeps the
  topic-card budget of 4,000 characters. Every example is a whole line as it would be written in a
  package file or a call, inside a fenced block". So the page is asked for by its topic, and each
  keyword's example is looked for among the lines of the fenced blocks."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re

import pytest

pytestmark = pytest.mark.smoke

TOOLS = [
    "check",
    "create_project",
    "guide",
    "list_tables",
    "profile_table",
    "project_status",
    "query",
    "solve_links",
    "write_files",
]


@pytest.fixture(scope="module")
def architect(architect_mcp_argv, connected_pigeon, mcp):
    client = mcp([*architect_mcp_argv, "--workspace-root", str(connected_pigeon.parent)])
    init = client.start()
    return client, init


def test_the_server_lists_the_nine_tools(architect):
    client, _ = architect
    assert sorted(t["name"] for t in client.tools()) == TOOLS


def test_the_listing_keeps_within_its_budgets(architect, param_descriptions):
    client, init = architect
    assert len(init.get("instructions") or "") <= 400
    for tool in client.tools():
        assert len(tool.get("description") or "") <= 300, tool["name"]
        for text in param_descriptions(tool["inputSchema"]):
            assert len(text) <= 80, (tool["name"], text)


@pytest.mark.parametrize("operator_flag", ["timeout_s", "query_tag"])
def test_no_tool_lets_the_agent_set_the_operators_bounds(architect, operator_flag):
    client, _ = architect
    for tool in client.tools():
        assert operator_flag not in tool["inputSchema"].get("properties", {}), tool["name"]


def test_every_parameter_is_typed(architect):
    client, _ = architect
    for tool in client.tools():
        for name, schema in tool["inputSchema"].get("properties", {}).items():
            assert any(k in schema for k in ("type", "anyOf", "oneOf", "$ref", "enum", "const")), (
                tool["name"],
                name,
            )
            if schema.get("type") == "object":
                assert "properties" in schema or isinstance(
                    schema.get("additionalProperties"), dict
                ), (tool["name"], name)


def test_guide_with_no_topic_returns_the_start_card_within_its_size(architect):
    client, _ = architect
    result = client.call("guide", {})
    assert result.get("isError") is False
    text = "".join(c.get("text", "") for c in result["content"] if c["type"] == "text")
    assert text and len(text) <= 1500


# ---------------------------------------------------------------- "Keywords and grammar"
# Readings still taken.
# - The first line may carry a heading mark (`#`), as a card written in Markdown does; the title is the rest.
# - A whole line is read as the code it holds: a text in quotes, the value after a YAML key, a list item and
#   the inside of a flow list are read as code too, so an example may be a line of a call written as JSON or
#   of a package file written as YAML.
# - A span between backticks outside a fenced block is still code on the page: one that uses a keyword must be
#   taken by the grammar, or the page has drifted. A piece that shows a form with a placeholder (`<measure>`,
#   `...`) is a form, not an example.
PAGE_TITLE = "Keywords and grammar"
OPERATIONS = {
    "sum",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "previous",
    "ytd",
    "qtd",
    "mtd",
    "running",
    "rolling",
    "share",
    "conversion",
}
KEYWORD_WORDS = [
    "per",
    "previous",
    "rolling",
    "share",
    "running",
    "conversion",
    "for",
    "over",
    "allow",
]
PLACEHOLDER = re.compile(r"<[A-Za-z_ ]+>|\.\.\.|…")
FORMULA_FORMS = ("call_formula", "metric_line")


def _guide(client, arguments: dict) -> str | None:
    reply = client.request("tools/call", {"name": "guide", "arguments": arguments})
    if "result" not in reply or reply["result"].get("isError"):
        return None
    return "".join(
        c.get("text", "") for c in reply["result"].get("content", []) if c.get("type") == "text"
    )


def _enum_values(schema) -> list[str]:
    found = []
    if isinstance(schema, dict):
        found += [v for v in schema.get("enum", []) if isinstance(v, str)]
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(key, []):
                found += _enum_values(sub)
    return found


TOPIC = "keywords"


def _fenced_lines(page: str) -> list[str]:
    """Every line of every fenced block."""
    lines = []
    for block in re.findall(r"```[^\n]*\n(.*?)```", page, flags=re.S):
        lines += [line.strip() for line in block.splitlines() if line.strip()]
    return lines


def _pieces_of_code(page: str) -> list[str]:
    """Every line of a fenced block and every span between backticks outside one."""
    return _fenced_lines(page) + [
        s.strip() for s in re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", page, flags=re.S))
    ]


def _readings(piece: str) -> list[str]:
    """The piece, and the code that may stand inside it: a quoted text, a YAML value, a list item."""
    out = [piece]
    out += re.findall(r'"((?:[^"\\]|\\.)*)"', piece)
    for text in list(out):
        value = re.sub(r"^\s*-\s+", "", text)  # a list item
        value = re.sub(r"^[\w\"'. >\-]+:\s+", "", value)  # the value after a key
        value = value.strip().rstrip(",")
        if value.startswith("[") and value.endswith("]"):
            out += [v.strip() for v in value[1:-1].split(",")] + [value[1:-1].strip()]
        out.append(value.strip("\"'"))
    return [r for r in dict.fromkeys(r.strip() for r in out) if r]


def _nodes(tree):
    yield tree
    if dataclasses.is_dataclass(tree) and not isinstance(tree, type):
        for f in dataclasses.fields(tree):
            yield from _nodes(getattr(tree, f.name))
    elif isinstance(tree, (tuple, list)):
        for item in tree:
            yield from _nodes(item)


def _parsed(text: str, forms) -> list:
    from semantic_rails.grammar import GrammarError, parse

    trees = []
    for form in forms:
        with contextlib.suppress(GrammarError):
            trees.append(parse(text, form))
    return trees


def _is_example_of(keyword: str, text: str) -> bool:
    """The grammar takes `text`, and what it reads there is the keyword."""
    from semantic_rails.grammar import (
        ChainStep,
        Conversion,
        ForEntry,
        Share,
        Statistic,
        TimeFunction,
    )

    if keyword == "allow":
        found = re.search(r"\ballow:\s*\[([^\]]*)\]", text)
        entries = [e.strip() for e in found.group(1).split(",")] if found else []
        return bool(entries) and set(entries) <= OPERATIONS
    if keyword == "for over":
        return any(
            isinstance(t, ForEntry) and t.scope is not None for t in _parsed(text, ("for_entry",))
        )
    if keyword == "any":
        return any(
            isinstance(n, ChainStep) and n.any
            for t in _parsed(text, ("reference",))
            for n in _nodes(t)
        )
    for tree in _parsed(text, FORMULA_FORMS):
        for node in _nodes(tree):
            if keyword == "per" and (
                isinstance(node, Conversion)
                or (isinstance(node, Statistic) and node.per is not None)
            ):
                return True
            if keyword == "share" and isinstance(node, Share):
                return True
            if keyword == "conversion" and isinstance(node, Conversion):
                return True
            if isinstance(node, TimeFunction) and node.function == keyword:
                return True
    return False


USES = {
    "per": re.compile(r"\(.*\bper\s+\w"),
    "previous": re.compile(r"\bprevious\("),
    "rolling": re.compile(r"\brolling\("),
    "ytd": re.compile(r"\bytd\("),
    "qtd": re.compile(r"\bqtd\("),
    "mtd": re.compile(r"\bmtd\("),
    "share": re.compile(r"\bshare\("),
    "running": re.compile(r"\brunning\("),
    "conversion": re.compile(r"\bconversion\("),
    "for over": re.compile(r"\bwith\b.*\bover\b"),
    "any": re.compile(r"\bany\(\w+\)"),
    "allow": re.compile(r"\ballow:\s*\["),
}


@pytest.fixture(scope="module")
def keywords_page(architect):
    # "Its topic is `keywords`"; `guide(topic)`
    client, _ = architect
    page = _guide(client, {"topic": TOPIC})
    assert page, "guide(topic='keywords') gave no card"
    return page


def test_guide_holds_the_page_keywords_and_grammar_within_a_topic_cards_size(keywords_page):
    # "It keeps the topic-card budget of 4,000 characters"
    assert PAGE_TITLE.lower() in keywords_page.lower()
    assert len(keywords_page) <= 4000


def test_the_first_line_of_the_keywords_card_is_its_title(keywords_page):
    # "Its first line is the title "Keywords and grammar""
    first = keywords_page.strip().splitlines()[0]
    assert first.lstrip("#").strip() == PAGE_TITLE


def test_the_start_card_lists_the_topic_keywords(architect):
    # "The start card lists it"
    client, _ = architect
    start = _guide(client, {})
    assert start and re.search(rf"(?<![A-Za-z_]){TOPIC}(?![A-Za-z_])", start)


def test_the_guide_tool_takes_keywords_as_a_topic_and_it_is_not_the_start_card(
    architect, keywords_page
):
    client, _ = architect
    tool = {t["name"]: t for t in client.tools()}["guide"]
    assert "topic" in tool["inputSchema"].get("properties", {})
    listed = _enum_values(tool["inputSchema"]["properties"]["topic"])
    assert not listed or TOPIC in listed  # a schema that lists its topics lists this one
    assert keywords_page != _guide(client, {})


def test_the_page_names_every_keyword(keywords_page):
    # "one line and one example each for `per`, `previous`, `rolling`, `ytd` / `qtd` / `mtd`, `share`,
    # `running`, `conversion`, `for ... over ...`, `any()` and `allow:`"
    for word in KEYWORD_WORDS + ["ytd", "qtd", "mtd"]:
        assert re.search(rf"(?<![A-Za-z_]){word}(?![A-Za-z_])", keywords_page), word
    assert "any(" in keywords_page


@pytest.mark.parametrize(
    "keyword",
    [
        "per",
        "previous",
        "rolling",
        "ytd qtd mtd",
        "share",
        "running",
        "conversion",
        "for over",
        "any",
        "allow",
    ],
)
def test_the_page_holds_an_example_of_each_keyword_that_the_grammar_takes(keywords_page, keyword):
    # "One example each"; "Every example on the page is taken from a package or a call that a test
    # loads or parses".
    readings = [r for line in _fenced_lines(keywords_page) for r in _readings(line)]
    wanted = keyword.split() if keyword == "ytd qtd mtd" else [keyword]
    assert any(_is_example_of(k, r) for k in wanted for r in readings), (
        f"no code on the page is an example of {keyword} that the grammar takes"
    )


def test_every_piece_of_code_on_the_page_that_uses_a_keyword_is_taken_by_the_grammar(keywords_page):
    # "So the page cannot drift from the grammar": a spelling the grammar no longer takes (a `for`
    # entry with its `where` after the number, say) fails here
    stale = []
    for piece in _pieces_of_code(keywords_page):
        if PLACEHOLDER.search(piece):
            continue  # a form with a placeholder, not an example
        readings = _readings(piece)
        for keyword, shape in USES.items():
            if any(shape.search(r) for r in readings) and not any(
                _is_example_of(keyword, r) for r in readings
            ):
                stale.append((keyword, piece))
    assert not stale, stale


def test_an_example_that_uses_a_keyword_is_a_whole_line_of_a_package_file_or_of_a_call(
    keywords_page,
):
    # "Every example is a whole line as it would be written in a package file or a call". The
    # grammar tells: it takes such a line whole. The line that carries an expression is taken
    # however it is written (`busiest_day: max(emails_sent per day)`, `allow: [sum, avg]`, a list
    # item, a call as JSON on one line or over several, where one line may be a text in quotes or
    # open a bracket the next line closes)
    bare = []
    for line in _fenced_lines(keywords_page):
        if PLACEHOLDER.search(line) or not any(shape.search(line) for shape in USES.values()):
            continue
        text = line.rstrip(",").strip()
        if not text.startswith("-") and _parsed(text, (*FORMULA_FORMS, "for_entry", "reference")):
            bare.append(line)
    assert not bare, bare


# ---------------------------------------------------------------- create_project
# `create_project` "Writes a starter package (`package.yml` with the warehouse, empty `graph.yml`)
# ... With `from_dbt: <path to manifest.json>`, it ... replies with what it read from the dbt
# project: for each dbt model, its table name, its columns, and its uniqueness, not-null and
# relationship tests".
# - Each parameter the tool's schema requires is filled from the schema: a parameter with an `enum` takes
#   "duckdb" when the enum holds it and its first value otherwise; one whose name holds "warehouse" takes
#   "duckdb"; any other text parameter takes the name of a folder that does not exist yet under the
#   workspace root; a number takes 1 and a truth value false.
# - The manifest is written under the workspace root, in a dbt project's own place (`target/manifest.json`),
#   in the shape dbt writes (schema version 12): one node per model with its columns, and one test node per
#   `unique`, `not_null` and `relationships` test.
# - A model is "shown" when its table name is in the reply, and "whole" when every one of its columns is too.
BOUND = 4000
MODELS_IN_A_LARGE_PROJECT = 300


def _dbt_manifest(models: int) -> tuple[dict, list[tuple[str, list[str]]]]:
    """A dbt manifest of `models` models and what it holds, in the manifest's order: (table name, columns).
    The order is not the order of the names, so "the manifest's order" can be told from a sorted one."""
    order = [(i * 37) % models for i in range(models)] if models > 37 else list(range(models))[::-1]
    nodes, listed = {}, []
    for at, number in enumerate(order):
        name = f"stg_k{number:03d}"
        columns = [
            f"k{number:03d}_id",
            f"k{number:03d}_parent_id",
            f"k{number:03d}_label",
            f"k{number:03d}_at",
        ]
        uid = f"model.shop.{name}"
        nodes[uid] = {
            "unique_id": uid,
            "resource_type": "model",
            "package_name": "shop",
            "name": name,
            "alias": name,
            "database": "shop",
            "schema": "main",
            "relation_name": f'"shop"."main"."{name}"',
            "path": f"staging/{name}.sql",
            "original_file_path": f"models/staging/{name}.sql",
            "fqn": ["shop", "staging", name],
            "description": "",
            "tags": [],
            "meta": {},
            "config": {"enabled": True, "materialized": "table"},
            "columns": {
                c: {"name": c, "description": "", "meta": {}, "data_type": None, "tags": []}
                for c in columns
            },
            "depends_on": {"macros": [], "nodes": []},
            "refs": [],
            "sources": [],
        }
        listed.append((name, columns))
        key, parent = columns[0], columns[1]
        tests = [("unique", key, {}), ("not_null", key, {})]
        if at:  # every model but the first names the one before it
            before = listed[at - 1][0]
            tests.append(
                ("relationships", parent, {"to": f"ref('{before}')", "field": listed[at - 1][1][0]})
            )
        for kind, column, more in tests:
            test_name = f"{kind}_{name}_{column}"
            test_uid = f"test.shop.{test_name}.{at:010x}"
            # dbt lists the model a relationships test points `to` before the model the test is on, in
            # `refs` and in `depends_on.nodes`; `attached_node` is the model the test is on
            models_read = ([listed[at - 1][0]] if kind == "relationships" else []) + [name]
            nodes[test_uid] = {
                "unique_id": test_uid,
                "resource_type": "test",
                "package_name": "shop",
                "name": test_name,
                "alias": test_name,
                "database": "shop",
                "schema": "main_dbt_test__audit",
                "path": f"{test_name}.sql",
                "original_file_path": "models/staging/schema.yml",
                "fqn": ["shop", "staging", test_name],
                "column_name": column,
                "attached_node": uid,
                "file_key_name": f"models.{name}",
                "tags": [],
                "meta": {},
                "config": {"enabled": True, "materialized": "test", "severity": "ERROR"},
                "test_metadata": {
                    "name": kind,
                    "namespace": None,
                    "kwargs": {
                        "column_name": column,
                        "model": "{{ get_where_subquery(ref('" + name + "')) }}",
                        **more,
                    },
                },
                "depends_on": {
                    "macros": [f"macro.dbt.test_{kind}"],
                    "nodes": [f"model.shop.{m}" for m in models_read],
                },
                "refs": [{"name": m, "package": None, "version": None} for m in models_read],
                "sources": [],
                "columns": {},
            }
    manifest = {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/manifest/v12.json",
            "dbt_version": "1.8.7",
            "generated_at": "2026-12-01T00:00:00Z",
            "invocation_id": None,
            "env": {},
            "project_name": "shop",
            "project_id": None,
            "user_id": None,
            "send_anonymous_usage_stats": False,
            "adapter_type": "duckdb",
        },
        "nodes": nodes,
        "sources": {},
        "macros": {},
        "docs": {},
        "exposures": {},
        "metrics": {},
        "groups": {},
        "selectors": {},
        "disabled": {},
        "parent_map": {u: n["depends_on"]["nodes"] for u, n in nodes.items()},
        "child_map": {},
        "group_map": {},
        "saved_queries": {},
        "semantic_models": {},
        "unit_tests": {},
    }
    return manifest, listed


def _a_value(name: str, schema: dict, folder: str):
    values = _enum_values(schema)
    if values:
        return "duckdb" if "duckdb" in values else values[0]
    kinds = schema.get("type") or [sub.get("type") for sub in schema.get("anyOf", [])]
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if "string" in kinds or not any(kinds):
        return "duckdb" if "warehouse" in name else folder
    if "boolean" in kinds:
        return False
    if "integer" in kinds or "number" in kinds:
        return 1
    return [] if "array" in kinds else {}


def _create_project(client, folder: str, **given) -> str:
    """Call `create_project` with `given` and the other parameters its schema requires; return its text."""
    tool = {t["name"]: t for t in client.tools()}["create_project"]
    properties = tool["inputSchema"].get("properties", {})
    arguments = {
        name: _a_value(name, properties.get(name, {}), folder)
        for name in tool["inputSchema"].get("required", [])
        if name not in given
    }
    arguments.update(given)
    result = client.call("create_project", arguments)
    text = "".join(c.get("text", "") for c in result["content"] if c["type"] == "text")
    assert result.get("isError") is False, (arguments, text)
    return text


@pytest.fixture(scope="module")
def workspace(architect_mcp_argv, tmp_path_factory, mcp):
    """An Architect server on a workspace of its own, which create_project may write in."""
    root = tmp_path_factory.mktemp("architect_workspace")
    client = mcp([*architect_mcp_argv, "--workspace-root", str(root)])
    client.start()
    return client, root


def _manifest_at(root, folder: str, models: int):
    manifest, listed = _dbt_manifest(models)
    path = root / folder / "target" / "manifest.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path, listed


def test_create_project_takes_from_dbt(workspace):
    # "With `from_dbt: <path to manifest.json>`"
    client, _ = workspace
    tool = {t["name"]: t for t in client.tools()}["create_project"]
    assert "from_dbt" in tool["inputSchema"].get("properties", {})
    assert "from_dbt" not in tool["inputSchema"].get("required", [])


def test_the_plain_scaffold_reply_keeps_within_4000_characters(workspace):
    # "The plain scaffold reply is held to the same bound"
    client, _ = workspace
    text = _create_project(client, "plain_project")
    assert text and len(text) <= BOUND


def test_a_small_dbt_project_is_shown_whole(workspace):
    # "For each dbt model, its table name, its columns"
    client, root = workspace
    path, listed = _manifest_at(root, "dbt_small", 3)
    text = _create_project(client, "small_project", from_dbt=str(path))
    assert len(text) <= BOUND
    for name, columns in listed:
        assert name in text, name
        for column in columns:
            assert column in text, column
    positions = [text.index(name) for name, _ in listed]
    assert positions == sorted(positions)  # "in the manifest's order"


@pytest.fixture(scope="module")
def large_reply(workspace):
    client, root = workspace
    path, listed = _manifest_at(root, "dbt_large", MODELS_IN_A_LARGE_PROJECT)
    return _create_project(client, "large_project", from_dbt=str(path)), listed


def test_the_reply_to_a_dbt_project_of_several_hundred_models_keeps_within_4000_characters(
    large_reply,
):
    # "The replies of `create_project` are bounded at 4,000 characters, the size of a topic card"
    text, _ = large_reply
    assert text and len(text) <= BOUND


def test_the_models_shown_are_whole_and_are_the_first_of_the_manifest_in_its_order(large_reply):
    # "lists dbt models whole, in the manifest's order, while they fit"
    text, listed = large_reply
    shown = [name in text for name, _ in listed]
    count = sum(shown)
    assert 0 < count < len(listed)
    assert shown == [True] * count + [False] * (len(listed) - count)  # the first ones, none skipped
    for (name, columns), is_shown in zip(listed, shown, strict=False):
        assert [column in text for column in columns] == [is_shown] * len(columns), name
    positions = [text.index(name) for name, _ in listed[:count]]
    assert positions == sorted(positions)


def test_the_reply_says_how_many_models_are_not_shown_and_which_tools_read_the_rest(large_reply):
    # "then says how many are not shown and that the rest are read with `list_tables` and `profile_table` or
    # from the dbt project itself": the number, and the two tools by their names
    text, listed = large_reply
    not_shown = sum(name not in text for name, _ in listed)
    assert re.search(rf"(?<![\w.,]){not_shown}(?![\w]|[.,]\d)", text), not_shown
    assert "list_tables" in text and "profile_table" in text


def test_a_query_tag_outside_the_rule_stops_the_server_at_start(
    architect_mcp_argv, connected_pigeon, mcp
):
    code = mcp.exits_at_start(
        [
            *architect_mcp_argv,
            "--workspace-root",
            str(connected_pigeon.parent),
            "--query-tag",
            "a;b",
        ]
    )
    assert code is not None and code != 0


def test_the_operator_flags_start_the_server(architect_mcp_argv, connected_pigeon, mcp):
    client = mcp(
        [
            *architect_mcp_argv,
            "--workspace-root",
            str(connected_pigeon.parent),
            "--counts-only",
            "--timeout-s",
            "60",
            "--query-tag",
            "smoke:tests",
        ]
    )
    client.start()
    assert sorted(t["name"] for t in client.tools()) == TOOLS


# ---------------------------------------------------------------- 142 and 143
WIDE_TABLE = "wide_events"
WIDE_TYPES = ["INTEGER", "VARCHAR", "DOUBLE", "DATE", "BOOLEAN", "TIMESTAMP", "BIGINT", "SMALLINT"]
WIDE_COLUMNS = [
    (f"w{i:02d}", WIDE_TYPES[(i - 1) % len(WIDE_TYPES)]) for i in range(1, 41)
]  # 40 columns
WIDE_VALUES = {
    "INTEGER": "1",
    "VARCHAR": "'a'",
    "DOUBLE": "1.5",
    "DATE": "DATE '2026-01-01'",
    "BOOLEAN": "true",
    "TIMESTAMP": "TIMESTAMP '2026-01-01 00:00:00'",
    "BIGINT": "2",
    "SMALLINT": "3",
}


def _tool(client, tool_name: str, folder: str, **given) -> str:
    """Call a tool with `given` and the other parameters its schema requires; return its text, which must
    not be a tool error."""
    tool = {t["name"]: t for t in client.tools()}[tool_name]
    properties = tool["inputSchema"].get("properties", {})
    arguments = {
        name: _a_value(name, properties.get(name, {}), folder)
        for name in tool["inputSchema"].get("required", [])
        if name not in given
    }
    arguments.update(given)
    result = client.call(tool_name, arguments)
    text = "".join(c.get("text", "") for c in result["content"] if c["type"] == "text")
    assert result.get("isError") is False, (tool_name, arguments, text)
    return text


def _named(name: str, text: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(name)}(?![\w])", text) is not None


@pytest.fixture(scope="module")
def wide_root(tmp_path_factory, pigeon_db, plain_pigeon):
    """A workspace that holds a copy of Pigeon, `pigeon`, whose package.yml names a copy of Pigeon's
    DuckDB file in which a table of 40 columns, `pigeon.wide_events`, was built (the smoke tests may
    build a temporary DuckDB file)."""
    import shutil

    import duckdb

    root = tmp_path_factory.mktemp("wide_workspace")
    db = root / "pigeon_wide.duckdb"
    shutil.copyfile(pigeon_db.path, db)
    con = duckdb.connect(str(db))
    con.execute(
        f"create table pigeon.{WIDE_TABLE} (" + ", ".join(f"{n} {t}" for n, t in WIDE_COLUMNS) + ")"
    )
    for _ in range(3):
        con.execute(
            f"insert into pigeon.{WIDE_TABLE} values ("
            + ", ".join(WIDE_VALUES[t] for _, t in WIDE_COLUMNS)
            + ")"
        )
    con.close()
    package = root / "pigeon"
    shutil.copytree(plain_pigeon, package)
    yml = package / "package.yml"
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n") + f"\nconnection:\n  path: {db}\n",
        encoding="utf-8",
    )
    return root


@pytest.fixture(scope="module")
def wide(architect_mcp_argv, wide_root, mcp):
    client = mcp([*architect_mcp_argv, "--workspace-root", str(wide_root), "--timeout-s", "60"])
    client.start()
    return client


def test_list_tables_of_a_table_of_40_columns_names_every_column_with_its_type_within_4000_characters(
    wide,
):
    text = _tool(wide, "list_tables", "pigeon", table=WIDE_TABLE)
    assert len(text) <= 4000
    missing = [
        (n, t)
        for n, t in WIDE_COLUMNS
        if not re.search(rf"(?<![\w]){n}\s+{t}(?![\w])", text, flags=re.I)
    ]
    assert not missing, missing


def test_profile_table_takes_an_optional_list_of_columns(wide):
    tool = {t["name"]: t for t in wide.tools()}["profile_table"]
    schema = tool["inputSchema"]
    assert "columns" in schema.get("properties", {})
    assert "columns" not in schema.get("required", [])
    kinds = schema["properties"]["columns"].get("type") or [
        s.get("type") for s in schema["properties"]["columns"].get("anyOf", [])
    ]
    assert "array" in (kinds if isinstance(kinds, list) else [kinds])


def test_profile_table_with_columns_profiles_and_shows_those_columns_only(wide):
    asked = ["w03", "w17"]
    text = _tool(wide, "profile_table", "pigeon", table=WIDE_TABLE, columns=asked)
    assert len(text) <= 1000
    for name in asked:
        assert _named(name, text), name
    assert [n for n, _ in WIDE_COLUMNS if n not in asked and _named(n, text)] == []


def test_profile_table_without_columns_keeps_within_1000_characters_and_names_the_columns_not_shown(
    wide,
):
    # "covers as many columns as fit in 1,000 characters and ends by naming the columns not shown and "ask
    # again with columns: [...]"": forty columns do not fit, so every column is named, profiled or not shown,
    # and the reply shows how to ask for the rest
    text = _tool(wide, "profile_table", "pigeon", table=WIDE_TABLE)
    assert len(text) <= 1000
    assert [n for n, _ in WIDE_COLUMNS if not _named(n, text)] == []
    assert re.search(r"columns\s*:", text)


def test_with_timeout_s_the_profiling_tools_and_check_answer(wide):
    # The server was started with --timeout-s 60; its profiling tools and check take it and answer
    for tool, given in (("list_tables", {}), ("profile_table", {"table": "users"}), ("check", {})):
        assert _tool(wide, tool, "pigeon", **given)


def test_check_offers_concrete_advisory_links_only_when_requested(architect):
    client, _ = architect
    assert "Advisory links:" not in _tool(client, "check", "pigeon", only=[])
    text = _tool(client, "check", "pigeon", only=[], models=["sms_sends"], suggest_links=True)
    assert "Advisory links:" in text and "sms_sends.segments -> accounts.account_id" in text
    assert "entityless models" in text


def test_source_column_pages_retain_competing_entities_and_match_counts(
    tmp_path, architect_mcp_argv, mcp
):
    import duckdb

    db = tmp_path / "links.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute(
            "CREATE TABLE shipments AS SELECT * FROM (VALUES (1, 2), (9, 2), (NULL, 2)) v(pickup_depot_code, other_id)"
        )
        con.execute("CREATE TABLE members AS SELECT * FROM (VALUES (1), (2)) v(id)")
    (tmp_path / "package.yml").write_text(
        f"package: shipping\nwarehouse: duckdb\nschema: main\nconnection: {{path: '{db}'}}\n"
    )
    entities = [f"depot_{i}" for i in range(16)]
    (tmp_path / "graph.yml").write_text(f"entities: [{', '.join(entities)}]\n")
    models = tmp_path / "models"
    models.mkdir()
    (models / "shipments.yml").write_text("table: shipments\n")
    for entity in entities:
        (models / f"{entity}.yml").write_text(f"table: members\nkeys: {{id: primary {entity}}}\n")
    client = mcp([*architect_mcp_argv, "--workspace-root", str(tmp_path)])
    client.start()
    assert "Advisory links:" in _tool(client, "check", ".")
    off = _tool(client, "check", ".", suggest_links=False)
    assert "Advisory links:" not in off and len(off) <= 2000
    assert "solve_links" in off and "shipments" in off.split("Isolated or entityless: ")[1]
    args = dict(
        only=[], models=["shipments"], source_column="pickup_depot_code", suggest_links=True
    )
    for option in (
        {"source_column": "pickup_depot_code"},
        {"suggestion_pair_limit": 1},
        {"suggestion_offset": 1},
    ):
        result = client.call("check", {"project": ".", **option})
        assert result["isError"] and "suggest_links" in result["content"][0]["text"]
    limited = _tool(client, "check", ".", **args, suggestion_pair_limit=1)
    assert '"suggestion_pair_limit": 2' in limited and "unverified" in limited
    seen = []
    while len(seen) < len(entities):
        text = _tool(client, "check", ".", **args, suggestion_offset=len(seen))
        rows = [line for line in text.splitlines() if "advisory link:" in line]
        assert rows and len(text) <= 2000 and "Advisory links: 16 candidates, 16/16" in text
        assert all(
            "shipments.pickup_depot_code -> " in line and "ambiguous" in line for line in rows
        )
        assert all(
            "null_source=1, zero_matches=1, one_match=1, multiple_matches=0" in line
            for line in rows
        )
        seen.extend(re.search(r"entity=(\w+)", line).group(1) for line in rows)
        if len(seen) < len(entities):
            assert f'"suggestion_offset": {len(seen)}' in text
    assert sorted(seen) == sorted(entities)


def test_no_reply_of_the_architect_points_at_json(wide, keywords_page, large_reply):
    # "An Architect reply never points at `--json`, which an agent cannot ask for"
    replies = {
        "guide": _guide(wide, {}) or "",
        "guide keywords": keywords_page,
        "create_project from_dbt": large_reply[0],
        "project_status": _tool(wide, "project_status", "pigeon"),
        "list_tables": _tool(wide, "list_tables", "pigeon"),
        "list_tables table": _tool(wide, "list_tables", "pigeon", table=WIDE_TABLE),
        "profile_table": _tool(wide, "profile_table", "pigeon", table=WIDE_TABLE),
        "profile_table columns": _tool(
            wide, "profile_table", "pigeon", table="users", columns=["country"]
        ),
        "check": _tool(wide, "check", "pigeon"),
    }
    assert [name for name, text in replies.items() if "--json" in text] == []


@pytest.fixture(scope="module")
def many_findings(architect_mcp_argv, tmp_path_factory, plain_pigeon, mcp):
    """A workspace with two copies of Pigeon, `many` and `more`, whose users model carries 60 and 260
    keys a model file does not have (every finding in one reply), and an Architect server on it. The
    two names are as long as each other and so are the keys, `unknown_key_NNN`, so a reply bounded
    by its size shows the same findings of the one as of the other, and the number not shown is 200
    more in the second."""
    import shutil

    from semantic_rails import check_package

    root = tmp_path_factory.mktemp("many_findings")
    totals = {}
    for name, keys in (("many", 60), ("more", 260)):
        package = root / name
        shutil.copytree(plain_pigeon, package)
        model = package / "models" / "users.yml"
        model.write_text(
            model.read_text(encoding="utf-8").rstrip("\n")
            + "\n"
            + "".join(f"unknown_key_{i:03d}: 1\n" for i in range(keys)),
            encoding="utf-8",
        )
        try:
            report = check_package(package, live=False)
        except Exception as error:  # PackageInvalid carries the report
            report = getattr(error, "report", None)
            if report is None:
                raise
        totals[name] = len(report.static.findings)
    client = mcp([*architect_mcp_argv, "--workspace-root", str(root)])
    client.start()
    return client, totals


def _numbers(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"(?<![\w.])\d+(?![\w.])", text)}


@pytest.mark.parametrize("tool", ["check", "project_status"])
def test_a_reply_with_more_findings_than_fit_says_how_many_are_not_shown(many_findings, tool):
    # "Show the errors first, then say how many findings are not shown". Which findings are shown is
    # not read. Two hundred more findings of the same length leave the shown ones as they were, so
    # the number not shown is 200 more in the second reply than in the first; neither is the total
    # of its package (a reply that gives only the total does not say how many are not shown), and
    # the line numbers of the findings shown are the same in both and lie closer together than 200
    client, totals = many_findings
    assert totals["many"] >= 60 and totals["more"] - totals["many"] == 200
    first, second = _tool(client, tool, "many"), _tool(client, tool, "more")
    ones = {n for n in _numbers(first) if 0 < n < totals["many"]}
    twos = _numbers(second) - {totals["more"]}
    assert any(n + 200 in twos for n in ones), (totals, first, second)
    assert "--json" not in first + second


def test_null_for_the_guides_topic_is_the_topic_left_out(architect):
    # "A `null` given for an optional parameter is read as the parameter left out, on both servers"
    client, _ = architect
    assert _guide(client, {"topic": None}) == _guide(client, {})


@pytest.fixture()
def link_project(tmp_path):
    import duckdb

    db = tmp_path / "primary.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE shops (id INTEGER PRIMARY KEY, opened DATE)")
        con.execute("INSERT INTO shops VALUES (1,NULL),(2,NULL),(3,NULL)")
        con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (1,1),(1,2),(2,1)) v(shop_id,id)")
        con.execute(
            "CREATE TABLE lines AS SELECT * FROM (VALUES (1,1),(1,1),(2,1),(2,3),(NULL,1)) v(shop_id,order_id)"
        )
        con.execute("CREATE TABLE users AS SELECT * FROM (VALUES (1),(2)) v(id)")
        con.execute(
            "CREATE TABLE visits AS SELECT * FROM (VALUES (1,1),(1,1),(2,1),(2,2)) v(shop_id,user_id)"
        )
        con.execute("CREATE TABLE stray (notes TEXT)")
    (tmp_path / "package.yml").write_text(
        f"package: sales\nwarehouse: duckdb\nschema: main\nconnection: {{path: '{db}'}}\n"
    )
    return tmp_path


def test_inventory_and_candidate_links_are_advisory(link_project, architect_mcp_argv, mcp):
    client = mcp([*architect_mcp_argv, "--workspace-root", str(link_project)])
    client.start()
    info = _tool(client, "list_tables", ".", keys_only=True)
    assert "shops 3 int=id* datetime=opened" in info and "stray 0" in info
    entities = dict(
        shop=["shops.id", "orders.shop_id", "visits.shop_id"],
        user=["users.id", "visits.user_id"],
        order=["orders.(shop_id + id)", "lines.(shop_id + order_id)"],
    )
    text = _tool(
        client,
        "solve_links",
        ".",
        entities=entities,
        candidates=[{"from": "shops", "from_cols": ["id"], "to": "orders", "to_cols": ["shop_id"]}],
    )
    assert "orders.(shop_id + id) unique" in text
    assert "orders.shop_id -> shops.id [0,3,0,0] reverse=2/3 PARTIAL_UPSTREAM_OK" in text
    assert "[1,3,0,1] reverse=2/3 ORPHANS" in text
    assert "FANOUT_RISK" in text
    assert "distinct_pair_cardinality=M:N pairs=3/4" in text
    assert "distinct_pair_cardinality=1:N pairs=3/3" in text
    assert "Unprofiled (1): stray" in text
    partial = _tool(client, "solve_links", ".", entities={"user": ["users.id", "visits.user_id"]})
    assert "unverified" in partial and "shop_id in lines, orders, visits" in partial
    assert "5/6 tables compared" in partial and "Unprofiled (1): stray" in partial
    assert not (link_project / "graph.yml").exists()
    for refs in [
        ["orders.id", "shops.missing"],
        ["orders.id", "lines.(shop_id + order_id)"],
        ["orders.(id + id)"],
        ["x.id"],
    ]:
        assert client.call("solve_links", dict(project=".", entities={"example": refs}))["isError"]


@pytest.mark.parametrize("check", ["link_orphans", "key_orphans"])
def test_compact_check_shows_unmatched_keys_before_minor_warnings(link_project, check):
    import duckdb

    from semantic_rails import check_package, render_text
    from semantic_rails.architect_mcp._replies import check_reply

    with duckdb.connect(str(link_project / "primary.duckdb")) as db:
        db.execute(
            "CREATE TABLE sales AS SELECT * FROM (VALUES (1, NULL, 1, 99), (2, NULL, 98, NULL)) "
            "t(id, blank_id, partial_id, unmatched_id)"
        )
    models = link_project / "models"
    models.mkdir()
    (models / "shops.yml").write_text("table: shops\nkeys: {id: primary shop}\n")
    keys = ["blank_id"] + ["partial_id"] * 10 + ["unmatched_id"]
    names = [f"sale_{i:02}" for i in range(len(keys))]
    graph = f"entities: [shop, {', '.join(names)}]\n"
    if check == "link_orphans":
        graph += "links:\n" + "".join(f"  {name} -> shop: {name}\n" for name in names)
    (link_project / "graph.yml").write_text(graph)
    for name, key in zip(names, keys, strict=True):
        (models / f"{name}.yml").write_text(
            f"table: sales\nkeys: {{id: primary {name}, {key}: foreign shop}}\n"
        )

    report = check_package(link_project, only=[check], counts_only=True)
    full = render_text(report)
    compact = check_reply(report, again="call check again")
    assert "--json" in full and "not shown" in compact
    for text in (full, compact):
        assert text.index(names[-1]) < text.index(names[0]) < text.index(names[1])
    assert report.live.items[-1].counts["orphan_rows"] == 1
    assert report.live.items[-1].counts["matched"] == 0


def test_check_prioritizes_uncompared_tables_for_this_project(
    link_project, architect_mcp_argv, mcp
):
    models = link_project / "models"
    models.mkdir()
    (link_project / "graph.yml").write_text("entities: []\n")
    (models / "activity.yml").write_text("table: visits\n")
    (models / "sales.yml").write_text("table: orders\n")
    client = mcp([*architect_mcp_argv, "--workspace-root", str(link_project)])
    client.start()
    args = {"user": ["users.id", "visits.user_id"]}
    _tool(client, "solve_links", ".", entities=args)
    text = _tool(client, "check", ".", suggest_links=False)
    assert "2 isolated or entityless models" in text and "Inspect first: orders." in text
    assert len(text) <= 2000
    project = link_project / "package.yml"
    project.write_text(project.read_text().replace("package: sales", "package: retail"))
    text = _tool(client, "check", ".", suggest_links=False)
    assert "Inspect first:" not in text and "Isolated or entityless: activity, sales" in text


def test_duplicate_lookup_keeps_raw_fanout_and_rechecks_payload(link_project):
    import duckdb

    from semantic_rails.architect_mcp._links import inventory

    db = str(link_project / "primary.duckdb")
    with duckdb.connect(db) as con:
        con.execute(
            "CREATE TABLE labels AS SELECT * FROM (VALUES (1,'a'),(1,'a'),(2,'b')) v(id,label)"
        )
    history = {}
    args = dict(
        entities={"buyer": ["labels.id", "visits.user_id"]},
        candidates=[
            {"from": "visits", "from_cols": ["user_id"], "to": "labels", "to_cols": ["id"]}
        ],
    )

    def solve():
        return inventory(link_project, args, 10, solve=True, history=history).text

    text = solve()
    assert "labels.id lookup candidate" in text and "FANOUT_RISK" in text
    assert "visits.user_id -> labels.id [distinct lookup only] [0,4,0,0]" in text
    assert "visits.user_id lookup candidate" not in text
    args["max_rows"] = 5
    text = solve()
    assert "Wide projection untested" in text and "lookup candidate" not in text
    del args["max_rows"]
    with duckdb.connect(db) as con:
        con.execute("INSERT INTO labels VALUES (1,'other')")
    assert "lookup candidate" not in solve()
    args["max_rows"] = 2
    assert "lookup candidate" not in solve()


def test_profile_once_and_never_prove_from_partial_evidence(link_project, monkeypatch):
    from semantic_rails.architect_mcp import _links

    original = _links.sql.check_unique
    calls = []

    def count(*args, **kwargs):
        calls.append((kwargs["table"], repr(kwargs["key"])))
        return original(*args, **kwargs)

    monkeypatch.setattr(_links.sql, "check_unique", count)
    args = dict(
        entities=dict(left=["visits.shop_id", "shops.id"], other=["visits.shop_id", "shops.id"]),
        max_rows=2,
    )
    text = _links.inventory(link_project, args, 10, solve=True).text
    assert len(calls) == len(set(calls)) == 2
    assert "INCOMPLETE" in text and " COMPLETE" not in text and " unique " not in text


def test_alternate_routes_and_repeated_pairs(link_project):
    import duckdb

    from semantic_rails.architect_mcp._links import inventory

    with duckdb.connect(str(link_project / "primary.duckdb")) as con:
        for table in ("recent", "past", "history"):
            con.execute(f"CREATE TABLE {table} AS SELECT * FROM (VALUES (1,1),(2,1)) v(a_id,b_id)")
        con.execute("INSERT INTO history VALUES (1,1)")
    args = dict(
        entities={
            "a": ["recent.a_id", "past.a_id", "history.a_id"],
            "b": ["users.id", "recent.b_id", "past.b_id", "history.b_id"],
        }
    )
    text = inventory(link_project, args, 10, solve=True).text
    assert "distinct_pair_cardinality=N:1 pairs=2/3" in text
    assert "competing a -> b via recent" in text
    assert "competing a -> b via history" not in text


def test_pair_degree_uses_only_complete_tuples(link_project):
    import duckdb

    from semantic_rails.architect_mcp._links import inventory

    args = {
        "entities": {
            "order": ["orders.(shop_id + id)", "sales.(shop + order_id)"],
            "buyer": ["users.id", "sales.buyer"],
        }
    }
    with duckdb.connect(str(link_project / "primary.duckdb")) as con:
        con.execute("CREATE TABLE sales(shop INT, order_id INT, buyer INT)")
        con.execute("INSERT INTO sales VALUES (NULL,1,2),(1,NULL,2),(2,1,NULL),(NULL,NULL,NULL)")
    text = inventory(link_project, args, 10, solve=True).text
    assert "NO_PAIRS null_rows=4" in text
    assert "distinct_pair_cardinality" not in text
    with duckdb.connect(str(link_project / "primary.duckdb")) as con:
        con.execute("INSERT INTO sales VALUES (1,1,1),(1,1,1),(1,2,1)")
    text = inventory(link_project, args, 10, solve=True).text
    assert "distinct_pair_cardinality=N:1 pairs=2/3 null_rows=4" in text
    # Only three pairs are populated, but the budget applies to all seven rows.
    limited = inventory(link_project, dict(args, max_rows=4), 10, solve=True).text
    assert "INCOMPLETE" in limited and "distinct_pair_cardinality" not in limited


def test_wide_inventory_pages_are_complete(link_project):
    import duckdb

    from semantic_rails.architect_mcp._links import inventory

    with duckdb.connect(str(link_project / "primary.duckdb")) as con:
        for i in range(150):
            con.execute(
                f'CREATE TABLE store_{i}(user_id INT, paid_at DATE, "{"name" * 24}_key" TEXT)'
            )
    found = []
    while True:
        page = inventory(link_project, dict(offset=len(found)), 10, solve=False).text
        assert len(page.encode()) < 16384
        lines = page.splitlines()[1:]
        more = lines[-1].startswith("Continue ")
        found.extend(line.split()[0] for line in (lines[:-1] if more else lines))
        if not more:
            break
        assert f"offset={len(found)}" in lines[-1]
    assert len(set(found)) == len(found) == 156
