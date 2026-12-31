"""What the two MCP servers log (stderr) about messages the MCP SDK cannot use.

Rule held: the log says that one came, and holds nothing of what the caller sent.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest
from mcp import types

from semantic_rails.query_mcp._serve import _without_values

pytestmark = pytest.mark.smoke

SENT = "Ada Example"
LOGGED = "the MCP SDK could not use a message: "
REQUEST = '{"jsonrpc": "2.0", "id": 7, "method": "%s", "params": %s}'
CALL = '{"name": "query", "arguments": %s}'


@pytest.mark.parametrize("server", ["query", "architect"])
def test_the_log_holds_nothing_a_caller_sent(
    server, query_mcp_argv, architect_mcp_argv, connected_pigeon, mcp
):
    argv = {
        "query": [*query_mcp_argv, "--path", str(connected_pigeon)],
        "architect": [*architect_mcp_argv, "--workspace-root", str(connected_pigeon.parent)],
    }[server]
    client = mcp(argv)
    client.start()
    for line in (
        REQUEST % ("tools/call", CALL % f'"{SENT}"'),
        REQUEST % ("tools/run", CALL % f'{{"where": ["{SENT}"]}}'),
        REQUEST % ("tools/call", f'{{"name": "{SENT}", "arguments": {{}}}}'),
        f'{{"jsonrpc": "2.0", "id": "{SENT}", "result": {{"x": "{SENT}"}}}}',
        f'{{"jsonrpc": "2.0", "method": "nope", "params": {{"x": "{SENT}"}}}}',
        "[" + REQUEST % ("tools/call", CALL % f'{{"where": ["{SENT}"]}}') + "]",
        f'{{"where": ["{SENT}"',
    ):
        client.send_raw(line)
    assert client.tools()
    client.close()
    log = client.proc.stderr.read()
    assert SENT not in log
    assert log.count(LOGGED) == len(log.splitlines()) == 8  # two for the answer nobody asked for


def test_an_exception_the_sdk_logs_keeps_its_frames_only():
    try:
        raise ValueError(SENT)
    except ValueError:
        logged = ("root", logging.ERROR, str(Path(types.__file__)), 1, "Unhandled: %s", (SENT,))
        line = logging.LogRecord(*logged, sys.exc_info())
    assert _without_values(line)
    said = logging.Formatter().format(line)
    assert said.startswith(LOGGED) and "test_an_exception" in said and SENT not in said
