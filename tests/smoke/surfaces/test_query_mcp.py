"""The smoke tests smoke tests of the Query MCP server, over stdio, on Pigeon and its read-only DuckDB
file.

Rules held:
- The `catalog` tool's typed reply carries a measure's `dimensions` and a metric's `dimensions` and
  `clocks`. In the default mode an exact lookup has one `Group by:` line and one `Clocks:` line for a
  measure's entry and for a metric's.
- The text of an invalid request ends with the package line too.
- Every parameter is typed in the input schema; no parameter is an untyped object.
- Instructions are at most 400 characters, each tool description at most 300, each parameter
  description at most 80.
- With `--typed`, a tool result is one text block of one line, beginning with the verdict, and the
  typed result as `structuredContent`; `isError` is false for `defined`, `not_available` and
  `invalid_request` alike.
- In the default mode a result is one text block and no `structuredContent`.
- A key sent twice in the tool call's JSON is `invalid_request` at that key.
- A `--query-tag` outside the rule stops the server at start; a good one and a `--timeout-s` start it.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.smoke

CALL_KEYS = {
    "metrics",
    "by",
    "where",
    "for",
    "having",
    "time",
    "order",
    "limit",
    "offset",
    "dry_run",
    "show",
    "distinct",
    "include_empty",
}
INCLUDE_WORDS = ["definitions", "lineage", "sql"]
DEFINITIONS, READ, SQL_ = "Definitions used", "Read from the warehouse:", "SQL:"
NOW = "2026-07-01T00:00:00Z"
CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03"},
}
CALL_64 = {"metrics": ["accounts"], "by": ["user.country"]}
CALL_65 = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "through": "2026-06", "grain": "month"},
}
CALL_67 = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    "dry_run": True,
}
TABLE_ONLY_NAMES = ("email_sends", "sms_sends", "credit_balances_daily", "campaigns")


@pytest.fixture(scope="module")
def typed(query_mcp_argv, connected_pigeon, mcp):
    client = mcp([*query_mcp_argv, "--path", str(connected_pigeon), "--typed"])
    init = client.start()
    return client, init


@pytest.fixture(scope="module")
def text_mode(query_mcp_argv, connected_pigeon, mcp):
    client = mcp([*query_mcp_argv, "--path", str(connected_pigeon)])
    client.start()
    return client


def _one_line(result: dict) -> str:
    assert [c["type"] for c in result["content"]] == ["text"]
    line = result["content"][0]["text"]
    assert "\n" not in line.strip()
    return line


# ---------------------------------------------------------------- the listing
def test_the_server_lists_three_tools(typed):
    client, _ = typed
    assert [t["name"] for t in client.tools()] == ["catalog", "values", "query"]


def test_query_takes_the_call_keys_and_include_and_nothing_else(typed):
    # "The call, key for key"; "the Query MCP's `query` tool takes an optional `include` list with
    # the same three words"
    client, _ = typed
    tool = {t["name"]: t for t in client.tools()}["query"]
    assert set(tool["inputSchema"]["properties"]) == CALL_KEYS | {"include"}


def test_include_is_optional(typed):
    client, _ = typed
    tool = {t["name"]: t for t in client.tools()}["query"]
    assert "include" not in tool["inputSchema"].get("required", [])


def test_catalog_and_values_take_the_parameters_the_reference_lists(typed):
    client, _ = typed
    tools = {t["name"]: t["inputSchema"] for t in client.tools()}
    assert (
        {"search", "kind", "name"}
        <= set(tools["catalog"]["properties"])
        <= {"search", "kind", "name", "tag"}
    )
    assert set(tools["values"]["properties"]) == {"name", "search", "limit", "offset"}
    assert tools["values"].get("required") == ["name"]


@pytest.mark.parametrize("operator_flag", ["timeout_s", "query_tag", "connection", "caller_view"])
def test_no_tool_lets_the_agent_set_what_the_operator_or_the_embedder_sets(typed, operator_flag):
    client, _ = typed
    for tool in client.tools():
        assert operator_flag not in tool["inputSchema"].get("properties", {}), tool["name"]


def test_every_parameter_is_typed(typed):
    client, _ = typed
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


def test_the_listing_keeps_within_its_budgets(typed, param_descriptions):
    client, init = typed
    assert len(init.get("instructions") or "") <= 400
    for tool in client.tools():
        assert len(tool.get("description") or "") <= 300, tool["name"]
        for text in param_descriptions(tool["inputSchema"]):
            assert len(text) <= 80, (tool["name"], text)


# ---------------------------------------------------------------- typed results
def test_a_defined_answer_carries_its_verdict_and_routing(typed):
    client, _ = typed
    result = client.call("query", CALL_61)
    assert result.get("isError") is False
    typed_result = result["structuredContent"]
    assert (typed_result["verdict"], typed_result["reason"]) == ("defined", None)
    assert [(r["entity"], r["used"], r["chosen_by"]) for r in typed_result["routing"]] == [
        ("account", "user.account", "package_route")
    ]
    assert _one_line(result).split(":")[0].strip().lower() == "defined"


def test_a_refusal_is_a_typed_verdict_and_not_a_tool_error(typed):
    client, _ = typed
    result = client.call("query", CALL_64)
    assert result.get("isError") is False
    typed_result = result["structuredContent"]
    assert (typed_result["verdict"], typed_result["reason"]) == ("not_available", "no_route")
    assert [b["send"] for b in typed_result["routing"][0]["by_name"]] == [
        "owner.country",
        "billing.country",
        "any(user).country",
    ]
    line = _one_line(result)
    for table in TABLE_ONLY_NAMES:
        assert table not in line


def test_an_invalid_request_is_a_typed_verdict_and_not_a_tool_error(typed):
    client, _ = typed
    result = client.call("query", CALL_65)
    assert result.get("isError") is False
    assert result["structuredContent"]["verdict"] == "invalid_request"
    assert [e["at"] for e in result["structuredContent"]["errors"]] == ["time.through"]


def test_a_dry_run_is_spelled_inside_the_call(typed):
    client, _ = typed
    result = client.call("query", CALL_67)
    assert result.get("isError") is False
    typed_result = result["structuredContent"]
    assert (typed_result["verdict"], typed_result["dry_run"], typed_result["rows"]) == (
        "defined",
        True,
        None,
    )


def test_a_key_sent_twice_in_the_tool_call_is_invalid_request_at_that_key(typed):
    client, _ = typed
    client.next_id += 1
    rid = client.next_id
    client.send_raw(
        '{"jsonrpc": "2.0", "id": %d, "method": "tools/call", "params": {"name": "query", '
        '"arguments": {"metrics": ["emails_sent"], "metrics": ["sms_sent"], "dry_run": true}}}'
        % rid
    )
    reply = client.wait_for(rid)
    result = reply["result"]
    assert result.get("isError") is False
    assert result["structuredContent"]["verdict"] == "invalid_request"
    assert "metrics" in [e["at"] for e in result["structuredContent"]["errors"]]


def test_catalog_returns_the_typed_catalog_naming_no_table(typed):
    client, _ = typed
    result = client.call("catalog", {"name": "emails_sent"})
    assert result.get("isError") is False
    cat = result["structuredContent"]
    assert [(e["name"], e["kind"]) for e in cat["entries"]] == [("emails_sent", "measure")]
    for table in TABLE_ONLY_NAMES:
        assert table not in str(cat)


def test_the_catalog_tool_shows_what_a_measure_and_a_metric_can_be_grouped_by_and_dated_by(typed):
    # Which names each list holds is held in tests/unit/api/test_catalog.py; here, that the server
    # hands the two new keys on
    client, _ = typed
    measure = client.call("catalog", {"name": "emails_sent"})["structuredContent"]["entries"][0]
    assert {"status", "user.country", "campaign.channel", "account.plan"} <= set(
        measure["dimensions"]
    )
    metric = client.call("catalog", {"name": "delivery_rate"})["structuredContent"]["entries"][0]
    assert {"status", "user.country", "campaign.channel", "account.plan"} <= set(
        metric["dimensions"]
    )
    assert metric["clocks"] == ["sent_at"]


def test_values_returns_a_page_of_an_attributes_values(typed):
    client, _ = typed
    result = client.call("values", {"name": "account.plan"})
    assert result.get("isError") is False
    page = result["structuredContent"]
    assert (page["name"], page["count_of"], page["refusal"], page["warehouse_error"]) == (
        "account.plan",
        "account",
        None,
        None,
    )


def test_values_accepts_an_entity_name(typed):
    client, _ = typed
    result = client.call("values", {"name": "account"})
    assert result.get("isError") is False
    page = result["structuredContent"]
    assert (page["name"], page["count_of"], page["refusal"], page["warehouse_error"]) == (
        "account",
        "account",
        None,
        None,
    )
    assert page["total"] > 0 and page["values"]


# ---------------------------------------------------------------- What is a tool error
FAULTS_OF_SECTION_1_10 = [
    ("a_limit_as_text", {"limit": "50"}, "limit"),
    ("a_limit_below_1", {"limit": 0}, "limit"),
    ("a_negative_offset", {"offset": -1}, "offset"),
    ("a_limit_beyond_64_bits", {"limit": 2**63}, "limit"),
    ("a_bare_string_in_metrics", {"metrics": "emails_sent"}, "metrics"),
    ("a_bare_string_in_by", {"by": "account.plan"}, "by"),
    ("a_dry_run_that_is_no_truth_value", {"dry_run": "yes"}, "dry_run"),
    (
        "a_grain_outside_the_list",
        {"time": {"from": "2026-01", "to": "2026-03", "grain": "fortnight"}},
        "time.grain",
    ),
    (
        "a_fill_outside_the_list",
        {"time": {"from": "2026-01", "to": "2026-03", "grain": "month", "fill": "zeros"}},
        "time.fill",
    ),
    ("an_unknown_key", {"group_by": ["account.plan"]}, "group_by"),
    ("an_unknown_key_inside_time", {"time": {"from": "2026-01", "start": "2026-01"}}, "time.start"),
]


def _is_tool_error(reply: dict) -> bool:
    return "error" in reply or reply["result"].get("isError") is True


@pytest.mark.parametrize(
    "change, at",
    [(c, a) for _, c, a in FAULTS_OF_SECTION_1_10],
    ids=[i for i, _, _ in FAULTS_OF_SECTION_1_10],
)
def test_each_fault_of_a_call_reaches_query_and_is_invalid_request_with_its_fix_not_a_tool_error(
    typed, change, at
):
    client, _ = typed
    reply = client.request(
        "tools/call", {"name": "query", "arguments": {"metrics": ["emails_sent"], **change}}
    )
    assert not _is_tool_error(reply), reply
    result = reply["result"]
    assert result["structuredContent"]["verdict"] == "invalid_request"
    errors = result["structuredContent"]["errors"]
    assert at in [e["at"] for e in errors], errors
    assert all(e["fix"] for e in errors)
    assert _one_line(result).split(":")[0].strip().lower() == "invalid_request"


def test_catalog_kind_measures_is_the_refusal_unknown_kind_and_not_a_tool_error(typed):
    client, _ = typed
    reply = client.request("tools/call", {"name": "catalog", "arguments": {"kind": "measures"}})
    assert not _is_tool_error(reply), reply
    assert reply["result"]["structuredContent"]["refusal"]["code"] == "unknown_kind"


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("values", {"name": "account.plan", "colour": "blue"}),
        ("catalog", {"name": "emails_sent", "colour": "blue"}),
    ],
    ids=["values", "catalog"],
)
def test_a_parameter_the_tool_does_not_have_is_a_tool_error(typed, tool, arguments, request):
    # "A tool error is only for what the engine never sees: ... a parameter the tool does not have".
    client, _ = typed
    assert _is_tool_error(client.request("tools/call", {"name": tool, "arguments": arguments}))


@pytest.mark.parametrize("tool", ["query", "values", "catalog"])
def test_arguments_that_are_no_json_object_are_a_tool_error(typed, tool, request):
    # "an argument that is no JSON object"
    client, _ = typed
    assert _is_tool_error(
        client.request("tools/call", {"name": tool, "arguments": ["emails_sent"]})
    )


def test_null_for_an_optional_key_of_the_call_is_the_key_left_out(typed):
    client, _ = typed
    call = {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "to": "2026-03", "now": NOW},
        "dry_run": True,
    }
    plain = client.call("query", call)
    nulls = client.call(
        "query",
        {
            **call,
            "by": None,
            "where": None,
            "for": None,
            "having": None,
            "order": None,
            "limit": None,
            "offset": None,
            "include": None,
        },
    )
    assert nulls.get("isError") is False
    assert nulls["structuredContent"] == plain["structuredContent"]


def test_null_for_an_optional_parameter_of_catalog_is_the_parameter_left_out(typed):
    client, _ = typed
    plain = client.call("catalog", {"name": "emails_sent"})
    nulls = client.call("catalog", {"name": "emails_sent", "search": None, "kind": None})
    assert nulls.get("isError") is False
    assert nulls["structuredContent"] == plain["structuredContent"]


def test_null_for_an_optional_parameter_of_values_is_the_parameter_left_out(typed):
    client, _ = typed
    plain = client.call("values", {"name": "account.plan"})
    nulls = client.call(
        "values", {"name": "account.plan", "search": None, "limit": None, "offset": None}
    )
    assert nulls.get("isError") is False
    assert nulls["structuredContent"] == plain["structuredContent"]


def test_include_changes_nothing_of_a_typed_reply(typed):
    # The `include` list is one "which only the text reply reads"; "The typed `QueryResult` does not
    # change"
    client, _ = typed
    call = {**CALL_61, "time": {**CALL_61["time"], "now": NOW}}
    plain = client.call("query", call)
    asked = client.call("query", {**call, "include": INCLUDE_WORDS})
    assert asked.get("isError") is False
    assert asked["structuredContent"] == plain["structuredContent"]
    assert _one_line(asked) == _one_line(plain)


# ---------------------------------------------------------------- the default mode
def test_by_default_a_result_is_one_text_block_and_no_structured_half(text_mode):
    result = text_mode.call("query", CALL_64)
    assert [c["type"] for c in result["content"]] == ["text"]
    assert result.get("structuredContent") is None
    assert result.get("isError") is False


def _text(result: dict) -> str:
    assert [c["type"] for c in result["content"]] == ["text"]
    assert result.get("structuredContent") is None and result.get("isError") is False
    return result["content"][0]["text"]


def test_catalog_source_match(text_mode):
    hit = _text(text_mode.call("catalog", {"search": "cost_usd"}))
    assert "sms_cost" in hit and "from cost_usd" in hit


def test_large_catalog_listings_keep_names_and_offer_exact_detail(query_mcp_argv, mcp, tmp_path):
    from semantic_rails import CallerView, catalog, load_package, render_text
    from semantic_rails.query_mcp._tools import _catalog_overview

    names = [f"line_item_attribute_{i:04d}" for i in range(800)]
    (tmp_path / "package.yml").write_text("package: shop\nwarehouse: duckdb\nschema: main\n")
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "items.yml").write_text(
        "table: items\ndimensions: [" + ", ".join(names) + "]\n"
        "measures:\n  revenue: sum(list_price)\n  highest: max(list_price)\n"
        "  private_total: {is: sum(list_price), internal: true}\n"
    )
    pkg = load_package(tmp_path)
    argv = [*query_mcp_argv, "--path", str(tmp_path)]
    client = mcp(argv)
    client.start()
    for request in ({}, {"kind": "dimension"}, {"search": "line_item_attribute"}):
        overview = _text(client.call("catalog", request))
        assert len(overview.encode()) <= 16 * 1024
        assert "catalog(name=...)" in overview and "catalog(search=...)" in overview
        shown = sum(line in names for line in overview.splitlines())
        assert 0 < shown < len(names)
        assert f"dimension ({shown} shown, {len(names) - shown} omitted)" in overview
        if not request:
            assert "measure (2 shown, 0 omitted)" in overview and "private_total" not in overview
            assert overview == _text(client.call("catalog", request))

    search = {"search": "list_price"}
    brief = _text(client.call("catalog", search))
    assert "Group by:" not in brief and "measure (2 shown, 0 omitted)" in brief
    assert brief.count("from list_price") == 2 and "private_total" not in brief
    view = CallerView(hidden_names=frozenset({"highest"}), sees_sql=False)
    scoped = _catalog_overview(catalog(pkg, caller_view=view))
    assert "highest" not in scoped and "measure (1 shown, 0 omitted)" in scoped

    for request in ({"name": "highest"}, {"name": "missing"}, {"search": names[-1]}):
        assert _text(client.call("catalog", request)) == render_text(catalog(pkg, **request))
    complete = mcp([*argv, "--typed"])
    complete.start()
    result = complete.call("catalog", search)["structuredContent"]
    assert result == catalog(pkg, **search).model_dump(mode="json")
    assert all(e["dimensions"] == names for e in result["entries"])


def test_catalog_overview_escapes_text_and_withholds_restricted_details(connected_pigeon):
    from semantic_rails import catalog, load_package, render_text
    from semantic_rails.query_mcp._tools import _catalog_overview

    found = catalog(load_package(connected_pigeon), name="sms_cost")
    entry = found.entries[0].model_copy(
        update={"name": "cost\n\t\x1b", "details": ["from price\r\x85\u2028\u2029"]}
    )
    visible = found.model_copy(update={"entries": [entry]})
    for text in (render_text(visible), _catalog_overview(visible)):
        assert r"cost\n\t\x1b" in text and r"from price\r\x85\u2028\u2029" in text
    restricted = entry.model_copy(update={"cannot_reach": ["private_entity"]})
    text = _catalog_overview(found.model_copy(update={"entries": [restricted]}))
    assert "[restricted]" in text and "private_entity" not in text and "price" not in text


def test_the_text_of_an_answer_is_compact_by_default(text_mode):
    # 14 and 15 do not print, and the text ends with the package
    text = _text(text_mode.call("query", CALL_61))
    assert text.startswith("DEFINED")
    for absent in (DEFINITIONS, READ, SQL_):
        assert absent not in text
    assert text.strip().splitlines()[-1].startswith("Package pigeon, revision ")


def test_the_text_of_an_invalid_request_ends_with_the_package_line(text_mode):
    # "Every text of a `QueryResult` names the package and its revision once ... That holds for an
    # invalid request too"
    text = _text(text_mode.call("query", CALL_65))
    assert text.startswith("INVALID REQUEST")
    lines = [line for line in text.strip().splitlines() if line.strip()]
    assert lines[-1].startswith("Package pigeon, revision ")
    assert sum(line.startswith("Package pigeon, revision ") for line in lines) == 1


@pytest.mark.parametrize(
    "name, names, clock",
    [
        ("emails_sent", ["account.plan", "campaign.channel", "status", "user.country"], "sent_at"),
        (
            "delivery_rate",
            ["account.plan", "campaign.channel", "status", "user.country"],
            "sent_at",
        ),
    ],
    ids=["a measure", "a metric"],
)
def test_the_text_of_the_catalog_shows_what_an_entry_can_be_grouped_by_and_dated_by(
    text_mode, name, names, clock
):
    text = _text(text_mode.call("catalog", {"name": name}))
    (group_by,) = [line for line in text.splitlines() if line.strip().startswith("Group by:")]
    (clocks,) = [line for line in text.splitlines() if line.strip().startswith("Clocks:")]
    for dimension in names:
        assert dimension in group_by, dimension
    assert clock in clocks


@pytest.mark.parametrize(
    "word, opener", [("definitions", DEFINITIONS), ("lineage", READ), ("sql", SQL_)]
)
def test_each_include_word_adds_its_one_section_to_the_text(text_mode, word, opener):
    # "`include` adds back one section each"
    text = _text(text_mode.call("query", {**CALL_61, "include": [word]}))
    for section in (DEFINITIONS, READ, SQL_):
        assert (section in text) == (section == opener), section


def test_all_three_words_add_the_three_sections_in_the_references_order(text_mode):
    text = _text(text_mode.call("query", {**CALL_61, "include": INCLUDE_WORDS}))
    positions = [text.index(s) for s in (DEFINITIONS, READ, SQL_)]
    assert positions == sorted(positions)


def test_a_dry_run_prints_its_sql_without_being_asked(text_mode):
    text = _text(text_mode.call("query", CALL_67))
    assert SQL_ in text
    assert DEFINITIONS not in text and READ not in text


# ---------------------------------------------------------------- the operator's start flags
def test_a_query_tag_outside_the_rule_stops_the_server_at_start(query_mcp_argv, plain_pigeon, mcp):
    code = mcp.exits_at_start([*query_mcp_argv, "--path", str(plain_pigeon), "--query-tag", "a;b"])
    assert code is not None and code != 0


def test_a_good_tag_and_a_timeout_start_the_server_and_it_answers(
    query_mcp_argv, connected_pigeon, mcp
):
    client = mcp(
        [
            *query_mcp_argv,
            "--path",
            str(connected_pigeon),
            "--typed",
            "--timeout-s",
            "60",
            "--query-tag",
            "smoke:tests",
        ]
    )
    client.start()
    result = client.call("query", CALL_61)
    assert result["structuredContent"]["verdict"] == "defined"
