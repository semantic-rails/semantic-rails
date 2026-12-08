"""Owner metadata is available through the standard typed tools."""

from __future__ import annotations

import json
import shutil


def test_catalog_and_definitions_expose_owners_without_extending_tool_inputs(
    tmp_path, plain_pigeon, query_mcp_argv, architect_mcp_argv, mcp
):
    folder = tmp_path / "pigeon"
    shutil.copytree(plain_pigeon, folder)
    with (folder / "package.yml").open("a", encoding="utf-8") as manifest:
        manifest.write("\nbusiness_owner: marketing\ntechnical_owner: data-team\n")
    (folder / "metrics/emails.yml").write_text(
        "delivery_rate:\n  is: emails_delivered / emails_sent as percent\n"
        "  label: Email delivery rate\n  technical_owner: mail-team\n",
        encoding="utf-8",
    )
    server = mcp([*query_mcp_argv, "--path", str(folder), "--typed"])
    server.start()
    architect = mcp([*architect_mcp_argv, "--workspace-root", str(tmp_path)])
    architect.start()
    for tool in [*server.tools(), *architect.tools()]:
        assert len(json.dumps(tool["inputSchema"]).encode("utf-8")) < 5000, tool["name"]

    result = server.call("catalog", {"name": "delivery_rate"})["structuredContent"]
    (entry,) = result["entries"]
    assert (entry["business_owner"], entry["technical_owner"], entry["label"]) == (
        "marketing",
        "mail-team",
        "Email delivery rate",
    )
    answer = server.call("query", {"metrics": ["delivery_rate"], "dry_run": True})
    used = {d["name"]: d for d in answer["structuredContent"]["definitions_used"]}
    assert used["delivery_rate"]["technical_owner"] == "mail-team"
    assert used["emails_sent"]["business_owner"] == "marketing"
