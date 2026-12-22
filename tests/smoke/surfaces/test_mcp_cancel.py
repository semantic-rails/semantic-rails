"""A tool call cancelled at each moment of its life, over the stdio both MCP servers share.

Rules held, at the Query MCP's limit of calls at once and at the Architect MCP's:
- A call that waits for its turn, or runs, is answered as cancelled; the one that waits never runs.
- A call the server has only read, and one that has its reply, is answered as if nobody had
  cancelled it: whole and once, whether the reply waits, is being written or has been read.
- Every other call keeps its reply, and the server goes on until its client closes the stream.

The server runs in a thread of the test, but for the last test, which starts each real one. Each
moment is held open until the cancellation has been handled, so no case depends on how fast
anything is.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import threading
import time
from itertools import count
from types import SimpleNamespace

import anyio
import pytest
from mcp.server.lowlevel import Server
from mcp.shared.session import RequestResponder

from semantic_rails.query_mcp._serve import CALLS_AT_ONCE, Reply, Tool, serve

pytestmark = pytest.mark.smoke

CANCELLED = {"code": 0, "message": "Request cancelled"}
WAIT_S = 20


class Moments:
    """What has happened to each request, and the moments the test holds: a request that comes to
    a held moment stays there until the test lets it go."""

    def __init__(self):
        self.seen: set = set()
        self.held: set = set()
        self.changed = threading.Condition()

    def note(self, moment, request):
        with self.changed:
            self.seen.add((moment, request))
            self.changed.notify_all()

    def reach(self, moment, request):
        self.note(moment, request)
        with self.changed:
            free = self.changed.wait_for(lambda: (moment, request) not in self.held, WAIT_S)
        assert free, f"{request} was never let go at {moment}"

    def until(self, moment, *requests):
        wanted = {(moment, request) for request in requests}
        with self.changed:
            came = self.changed.wait_for(lambda: wanted <= self.seen, WAIT_S)
        assert came, f"never came: {wanted - self.seen}"

    def let_go(self, moment, *requests):
        with self.changed:
            self.held.difference_update((moment, request) for request in requests)
            self.changed.notify_all()


class Client(io.BufferedIOBase):
    """The client of a server that runs in a thread, and the server's stdout."""

    def __init__(self, at, at_once, monkeypatch):
        self.at, self.at_once, self.replies, self.ended = at, at_once, [], []
        self.pings = count()
        read_end, self.stdin = os.pipe()
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=os.fdopen(read_end, "rb")))
        monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=self))
        self.server = threading.Thread(target=self.serve, daemon=True)
        self.server.start()
        params = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "smoke", "version": "0"},
        }
        self.send({"id": "start", "method": "initialize", "params": params})
        at.until("written", "start")
        self.send({"method": "notifications/initialized"})

    def serve(self):
        def work(arguments, repeats):
            self.at.reach("running", arguments["n"])
            return Reply(f"answer {arguments['n']}")

        tool = Tool("work", "", {"type": "object"}, work)
        serve("smoke", "0", "", [tool], at_once=self.at_once)
        self.ended.append("well")

    def writable(self):
        return True

    def write(self, data):
        reply = json.loads(data)
        self.at.reach("writing", reply["id"])
        self.replies.append(reply)
        self.at.note("written", reply["id"])
        return len(data)

    def send(self, *messages):
        lines = [json.dumps({"jsonrpc": "2.0", **message}) + "\n" for message in messages]
        os.write(self.stdin, "".join(lines).encode())

    def call(self, *requests):
        self.send(
            *(
                {"id": n, "method": "tools/call", "params": {"name": "work", "arguments": {"n": n}}}
                for n in requests
            )
        )

    def cancel(self, request):
        """Cancel, and return once the server has handled it: it takes messages in order, and has
        gone past this one when it answers the ping behind it."""
        ping = f"ping {next(self.pings)}"
        self.send({"method": "notifications/cancelled", "params": {"requestId": request}})
        self.send({"id": ping, "method": "ping"})
        self.at.until("answered", ping)

    def leave(self):
        os.close(self.stdin)

    def end(self):
        """The one reply to each call, once the server has ended."""
        self.server.join(WAIT_S)
        assert self.ended == ["well"]
        calls = [reply for reply in self.replies if isinstance(reply["id"], int)]
        found = {
            reply["id"]: reply.get("error") or reply["result"]["content"][0]["text"]
            for reply in calls
        }
        assert len(found) == len(calls), calls
        return found


@pytest.fixture(params=[CALLS_AT_ONCE, 1], ids=["query limit", "architect limit"])
def client(request, monkeypatch):
    at = Moments()
    handle, respond = Server._handle_message, RequestResponder.respond

    async def handled(self, message, *args):
        n = getattr(message, "request_id", None)
        at.note("read", n)
        while ("read", n) in at.held:
            await anyio.sleep(0.001)
        await handle(self, message, *args)

    async def responded(self, response):
        at.note("answered", self.request_id)
        await respond(self, response)

    monkeypatch.setattr(Server, "_handle_message", handled)
    monkeypatch.setattr(RequestResponder, "respond", responded)
    return Client(at, request.param, monkeypatch)


def test_a_call_the_server_has_only_read_runs(client):
    client.at.held.add(("read", 1))
    client.call(1, 2)
    client.at.until("read", 1)
    client.cancel(1)
    client.at.let_go("read", 1)
    client.at.until("written", 1, 2)
    client.leave()
    assert client.end() == {1: "answer 1", 2: "answer 2"}


def test_a_call_that_waits_for_its_turn_never_runs(client):
    running = range(1, client.at_once + 1)
    waiting, other = client.at_once + 1, client.at_once + 2
    client.at.held.update(("running", n) for n in running)
    client.call(*running, waiting, other)
    client.at.until("running", *running)
    client.at.until("read", other)
    client.cancel(waiting)
    client.at.until("written", waiting)  # answered while the others still run
    client.at.let_go("running", *running)
    client.at.until("written", *running, other)
    client.leave()
    answers = {n: f"answer {n}" for n in (*running, other)}
    assert client.end() == {**answers, waiting: CANCELLED}
    assert ("running", waiting) not in client.at.seen


def test_a_running_call_ends_without_its_reply(client):
    client.at.held.add(("running", 1))
    client.call(1)
    client.at.until("running", 1)
    client.cancel(1)
    client.at.until("written", 1)  # answered while it still runs
    client.at.let_go("running", 1)
    client.call(2)
    client.at.until("written", 2)
    client.leave()
    assert client.end() == {1: CANCELLED, 2: "answer 2"}


def test_a_call_that_hands_over_its_reply_keeps_it(client, monkeypatch):
    """The cancellation is handled the first time the call waits for anything after it finished:
    a server that waits there loses this call and every other."""
    respond, handled = RequestResponder.respond, []

    async def responded(self, response):
        async def cancel():  # as the SDK's session handles the client's notification
            if self.request_id in self._session._in_flight:
                await self._session._in_flight[self.request_id].cancel()

        if self.request_id == 1:
            handled.append(asyncio.ensure_future(cancel()))
        await respond(self, response)

    monkeypatch.setattr(RequestResponder, "respond", responded)
    client.call(1, 2)
    client.at.until("written", 1, 2)
    client.leave()
    assert client.end() == {1: "answer 1", 2: "answer 2"} and len(handled) == 1


def test_a_reply_that_waits_to_be_written_is_written(client):
    client.at.held.add(("writing", 1))  # the client stops reading
    client.call(1)
    client.at.until("writing", 1)
    client.call(2, 3, 4)
    client.at.until("answered", 2, 3, 4)
    client.cancel(4)
    client.cancel(2)
    client.at.let_go("writing", 1)
    client.at.until("written", 2, 3, 4)
    client.leave()
    assert client.end() == {n: f"answer {n}" for n in (1, 2, 3, 4)}


def test_a_reply_that_is_being_written_or_was_read_stays(client):
    client.at.held.add(("writing", 1))
    client.call(1)
    client.at.until("writing", 1)
    client.cancel(1)
    client.at.let_go("writing", 1)
    client.at.until("written", 1)
    client.cancel(1)
    client.call(2)
    client.at.until("written", 2)
    client.leave()
    assert client.end() == {1: "answer 1", 2: "answer 2"}


def test_a_client_that_leaves_ends_the_server_whatever_it_cancelled(client):
    client.at.held.update({("writing", 1), ("running", 3)})
    client.call(1)
    client.at.until("writing", 1)
    client.call(2)
    client.at.until("answered", 2)
    client.call(3)
    client.at.until("running", 3)
    client.cancel(2)
    client.cancel(3)
    client.leave()
    client.at.let_go("running", 3)
    client.at.let_go("writing", 1)
    assert client.end() == {1: "answer 1", 2: "answer 2", 3: CANCELLED}


# A server whose client reads nothing while the file `unread` is there, and which leaves a file for
# each request it has the reply to.
PROGRAM = """
import io, pathlib, sys, time
from types import SimpleNamespace
from mcp.shared.session import RequestResponder
from semantic_rails import {module}
folder, out, respond = pathlib.Path(sys.argv[1]), sys.stdout.buffer, RequestResponder.respond
class Output(io.BufferedIOBase):
    def writable(self):
        return True
    def write(self, data):
        while (folder / "unread").exists():
            time.sleep(0.01)
        out.write(data)
        out.flush()
        return len(data)
async def responded(self, response):
    (folder / f"answered-{self.request_id}").touch()
    await respond(self, response)
RequestResponder.respond = responded
sys.stdout = SimpleNamespace(buffer=Output(), flush=out.flush)
{module}.main(sys.argv[2:])
"""


@pytest.mark.parametrize("module", ["query_mcp", "architect_mcp"])
def test_each_server_writes_the_replies_it_has_whatever_is_cancelled(
    module, mcp, connected_pigeon, tmp_path
):
    flags, name, arguments = {
        "query_mcp": (["--path", str(connected_pigeon)], "catalog", {}),
        "architect_mcp": (["--workspace-root", str(tmp_path)], "guide", {}),
    }[module]
    program = PROGRAM.replace("{module}", module)
    server = mcp([sys.executable, "-c", program, str(tmp_path), *flags])
    server.start()
    alone = server.call(name, arguments)
    (tmp_path / "unread").touch()
    calls = range(101, 107)
    for n in calls:
        call = {"name": name, "arguments": arguments}
        server.send_raw(
            json.dumps({"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": call})
        )
    _until_there(server, *(tmp_path / f"answered-{n}" for n in calls))
    for n in calls:
        server.notify("notifications/cancelled", {"requestId": n})
    server.send_raw('{"jsonrpc": "2.0", "id": 107, "method": "ping"}')
    _until_there(server, tmp_path / "answered-107")  # the cancellations are handled
    (tmp_path / "unread").unlink()
    replies = [json.loads(server.lines.get(timeout=WAIT_S)) for _ in range(7)]
    assert sorted(reply["id"] for reply in replies) == [*calls, 107]
    assert all(reply["result"] == alone for reply in replies if reply["id"] != 107)
    assert server.call(name, arguments) == alone
    server.proc.stdin.close()
    assert server.proc.wait(WAIT_S) == 0


def _until_there(server, *files):
    end = time.monotonic() + WAIT_S
    while not all(file.exists() for file in files):
        assert server.proc.poll() is None and time.monotonic() < end
        time.sleep(0.01)
