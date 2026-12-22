"""Tool calls sent together to the MCP servers over stdio, on Pigeon and its DuckDB file.

Rules held:
- Calls of every kind sent in one write, the first calls of the process included, each get the reply
  the same call gets alone: whole, once, under its own id.
- The Query MCP runs `CALLS_AT_ONCE` calls together and never more; the Architect MCP runs one.
- A call cancelled while its statement runs in the warehouse, or while it waits for its turn, is
  answered as cancelled at once and disturbs no other; the one that waits sends no statement. Every
  other moment of a cancellation is in `test_mcp_cancel.py`. A call that times out disturbs no
  other.
"""

from __future__ import annotations

import json
import random
import sys
import time

import pytest

from semantic_rails.query_mcp._serve import CALLS_AT_ONCE

pytestmark = pytest.mark.smoke

NOW = "2026-07-01T00:00:00Z"
QUARTER = {"from": "2026-01", "to": "2026-03", "now": NOW}
PLANS = ("values", {"name": "account.plan"})
CALLS = [
    ("query", {"metrics": ["emails_sent"], "by": ["account.plan"], "time": QUARTER}),
    ("query", {"metrics": ["sms_sent"], "by": ["account"], "limit": 3, "time": QUARTER}),
    ("query", {"metrics": ["emails_sent", "sms_sent"], "time": {**QUARTER, "grain": "month"}}),
    ("query", {"metrics": [{"s": "share(emails_sent across account.plan)"}], "time": QUARTER}),
    ("query", {"metrics": ["emails_sent"], "dry_run": True, "time": QUARTER}),
    ("query", {"metrics": ["accounts"], "by": ["user.country"], "time": {"now": NOW}}),
    ("query", {"metrics": "emails_sent", "limit": 0, "nope": 1}),
    PLANS,
    ("values", {"name": "account.region", "search": "a"}),
    ("values", {"name": "account.nope"}),
    ("values", {}),
    ("catalog", {}),
    ("catalog", {"search": "email"}),
    ("catalog", {"name": "emails_sent"}),
    ("catalog", {"bad": 1}),
    # as sent: a key twice, and a number JSON cannot hold
    '{"name": "query", "arguments": {"metrics": ["emails_sent"], "limit": 5, "limit": 6}}',
    '{"name": "query", "arguments": {"metrics": ["emails_sent"], "limit": 1e400}}',
]


def _send(client, calls) -> list[int]:
    ids, lines = [], []
    for call in calls:
        client.next_id += 1
        ids.append(client.next_id)
        params = (
            call if isinstance(call, str) else json.dumps({"name": call[0], "arguments": call[1]})
        )
        lines.append(
            f'{{"jsonrpc": "2.0", "id": {client.next_id}, "method": "tools/call", '
            f'"params": {params}}}'
        )
    client.send_raw("\n".join(lines))
    return ids


def _replies(client, ids) -> dict[int, dict]:
    """The next replies, which are to `ids`, one each, in any order."""
    found: dict[int, dict] = {}
    while len(found) < len(ids):
        line = client.lines.get(timeout=120)
        assert line is not None, "the server closed its output"
        message = json.loads(line)
        assert message["id"] in ids and message["id"] not in found, message
        found[message["id"]] = _bare(message)
    return found


def _bare(value):
    """Without any `seconds`, a time taken."""
    if isinstance(value, dict):
        return {k: _bare(v) for k, v in value.items() if k != "seconds"}
    return [_bare(v) for v in value] if isinstance(value, list) else value


def _alone(client, call) -> dict:
    (sent,) = _send(client, [call])
    return {**_replies(client, [sent])[sent], "id": 0}


@pytest.mark.parametrize("flags", [["--typed"], []], ids=["typed", "text"])
def test_calls_sent_together_each_get_the_reply_they_get_alone(
    query_mcp_argv, connected_pigeon, mcp, flags
):
    argv = [*query_mcp_argv, "--path", str(connected_pigeon), *flags]
    first = mcp(argv)
    first.start()
    alone = [_alone(first, call) for call in CALLS]
    shuffled = random.Random(1)
    for _ in range(3):  # each time a new process, so its first calls are made together too
        client = mcp(argv)
        client.start()
        for _ in range(3):
            order = shuffled.sample(range(len(CALLS)), len(CALLS))
            ids = _send(client, [CALLS[i] for i in order])
            replies = _replies(client, ids)
            for sent, i in zip(ids, order, strict=True):
                assert {**replies[sent], "id": 0} == alone[i], CALLS[i]


# A Query MCP whose every warehouse statement first runs `held(sql)`.
PROGRAM = """
import pathlib, sys, threading, time
from semantic_rails import _connection, query_mcp
folder, lock = pathlib.Path(sys.argv[1]), threading.Lock()
send = _connection.WarehouseConnection._send
def wait():
    end = time.monotonic() + 60
    while not (folder / "go").exists() and time.monotonic() < end:
        time.sleep(0.01)
{held}
def held_send(conn, prepared, *args):
    held(prepared.sql)
    return send(conn, prepared, *args)
_connection.WarehouseConnection._send = held_send
query_mcp.main(sys.argv[2:])
"""


@pytest.fixture
def held_server(mcp, connected_pigeon, tmp_path):
    def start(held: str, *flags: str):
        program = PROGRAM.replace("{held}", held)
        argv = [sys.executable, "-c", program, str(tmp_path), "--path", str(connected_pigeon)]
        client = mcp([*argv, "--typed", *flags])
        client.start()
        return client

    return start


def test_the_query_server_runs_its_limit_of_calls_together_and_never_more(held_server):
    client = held_server(f"""
full, running = threading.Barrier({CALLS_AT_ONCE}), []
def held(sql):
    with lock:
        running.append(sql)
        assert len(running) <= {CALLS_AT_ONCE}
    try:
        full.wait(60)  # broken, and the call failed, unless the limit's calls are all here
    finally:
        with lock:
            running.remove(sql)
""")
    ids = _send(client, [PLANS] * (2 * CALLS_AT_ONCE))  # one statement each
    for reply in _replies(client, ids).values():
        page = reply["result"]["structuredContent"]
        assert page["warehouse_error"] is None and page["total"] > 0


def test_a_call_cancelled_as_it_runs_or_waits_disturbs_no_other(held_server, tmp_path):
    client = held_server("""
def held(sql):
    with lock, (folder / "ran").open("a") as log:
        log.write("x")
    wait()
""")
    running = _send(client, [PLANS] * CALLS_AT_ONCE)
    waiting = _send(client, [PLANS, ("catalog", {"name": "emails_sent"})])
    ran = tmp_path / "ran"
    while not ran.exists() or len(ran.read_text()) < CALLS_AT_ONCE:
        assert client.proc.poll() is None
        time.sleep(0.02)
    cancelled = [running[0], waiting[0]]
    for request in cancelled:
        client.notify("notifications/cancelled", {"requestId": request})
    for reply in _replies(client, cancelled).values():
        assert reply["error"]["message"] == "Request cancelled"
    (tmp_path / "go").touch()
    kept = [*running[1:], waiting[1]]
    replies = _replies(client, kept)
    assert all(not replies[i]["result"]["isError"] for i in kept)
    assert _alone(client, PLANS)["result"]["structuredContent"]["total"] > 0
    assert len(ran.read_text()) == CALLS_AT_ONCE + 1  # the one that waited never ran


@pytest.mark.alone
def test_a_call_that_times_out_disturbs_no_other(held_server, tmp_path):
    client = held_server(
        """
def held(sql):
    if "sms_sends" in sql:
        wait()
""",
        "--timeout-s",
        "3",
    )
    stalled = {"metrics": ["sms_sent"], "time": QUARTER}
    ids = _send(client, [("query", stalled), PLANS, PLANS, ("catalog", {}), PLANS])
    replies = _replies(client, ids)
    late, *others = (replies[i]["result"]["structuredContent"] for i in ids)
    assert late["warehouse_error"]["kind"] == "timeout"
    assert all(page["total"] and not page.get("warehouse_error") for page in others)
    (tmp_path / "go").touch()
    assert _alone(client, ("query", stalled))["result"]["structuredContent"]["rows"]


def test_the_architect_runs_one_call_at_a_time(mcp, tmp_path):
    program = """
import sys, threading, time
from semantic_rails import architect_mcp
from semantic_rails.query_mcp import _serve
answer, alone = _serve.answer, threading.Lock()
def checked(*args, **kwargs):
    assert alone.acquire(blocking=False), "two calls at once"
    try:
        time.sleep(0.05)
        return answer(*args, **kwargs)
    finally:
        alone.release()
_serve.answer = checked
architect_mcp.main(sys.argv[1:])
"""
    client = mcp([sys.executable, "-c", program, "--workspace-root", str(tmp_path)])
    client.start()
    ids = _send(client, [("no_such_tool", {})] + [("check", {"project": "none"})] * 6)
    texts = [json.dumps(reply) for reply in _replies(client, ids).values()]
    assert not any("two calls at once" in text for text in texts)
