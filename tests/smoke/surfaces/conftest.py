"""Fixtures for the smoke tests smoke tests of the command line and the two MCP servers."""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import queue
import shutil
import subprocess
import threading
import types

import pytest

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON = DATA / "pigeon"
PIGEON_DB = DATA / "pigeon.duckdb"
WAIT_S = 120


def _missing(program: str):
    pytest.fail(
        f"{program} is not on PATH: run the tests in the project's environment (uv run pytest)"
    )


# ---------------------------------------------------------------- the programs
@pytest.fixture(scope="session")
def cli() -> str:
    found = shutil.which("semantic-rails")
    if found is None:
        _missing("semantic-rails")
    return found


@pytest.fixture(scope="session")
def query_mcp_argv() -> list[str]:
    found = shutil.which("semantic-rails-query-mcp")
    if found is not None:
        return [found]
    cli = shutil.which("semantic-rails")
    if cli is not None:
        return [cli, "mcp", "stdio"]
    _missing("semantic-rails mcp stdio")


@pytest.fixture(scope="session")
def architect_mcp_argv() -> list[str]:
    found = shutil.which("semantic-rails-architect-mcp")
    if found is None:
        _missing("semantic-rails-architect-mcp")
    return [found]


# ---------------------------------------------------------------- the warehouse and the packages
@pytest.fixture(scope="session")
def pigeon_db():
    """One read-only connection for the session, and the row count of every table when it opened."""
    try:
        import duckdb
    except ImportError:
        pytest.fail("the smoke tests need duckdb")
    con = duckdb.connect(str(PIGEON_DB), read_only=True)
    tables = [
        '"%s"."%s"."%s"' % r
        for r in con.execute(
            "select table_catalog, table_schema, table_name from information_schema.tables order by 1, 2, 3"
        ).fetchall()
    ]
    counts = {t: con.execute(f"select count(*) from {t}").fetchone()[0] for t in tables}
    yield types.SimpleNamespace(con=con, path=PIGEON_DB, counts=counts)
    con.close()


@pytest.fixture(scope="session")
def plain_pigeon() -> pathlib.Path:
    return PIGEON


@pytest.fixture(scope="session")
def connected_pigeon(tmp_path_factory, pigeon_db) -> pathlib.Path:
    root = tmp_path_factory.mktemp("workspace") / "pigeon"
    shutil.copytree(PIGEON, root)
    yml = root / "package.yml"
    yml.write_text(
        yml.read_text(encoding="utf-8").rstrip("\n") + f"\nconnection:\n  path: {pigeon_db.path}\n",
        encoding="utf-8",
    )
    return root


@pytest.fixture(scope="session")
def neutral_cwd(tmp_path_factory) -> pathlib.Path:
    """A folder that holds no package, so a command reads only the package --path names."""
    return tmp_path_factory.mktemp("cwd")


# ---------------------------------------------------------------- the command line
@pytest.fixture(scope="session")
def run_cli(cli, neutral_cwd):
    def run(*args: str) -> types.SimpleNamespace:
        done = subprocess.run(
            [cli, *args],
            capture_output=True,
            text=True,
            timeout=WAIT_S,
            cwd=neutral_cwd,
            env=dict(os.environ),
        )
        out = None
        if "--json" in args or args[:1] == ("export-contract",):
            try:
                out = json.loads(done.stdout)
            except json.JSONDecodeError:
                out = None
        return types.SimpleNamespace(
            code=done.returncode, stdout=done.stdout, stderr=done.stderr, json=out
        )

    return run


# ---------------------------------------------------------------- an MCP client over stdio
class McpClient:
    """Newline-delimited JSON-RPC 2.0 over the server's stdin and stdout (MCP's stdio transport)."""

    def __init__(self, argv: list[str], cwd: pathlib.Path):
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=cwd,
            env=dict(os.environ),
            bufsize=1,
        )
        self.lines: queue.Queue = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send_raw(self, text: str) -> None:
        self.proc.stdin.write(text + "\n")
        self.proc.stdin.flush()

    def wait_for(self, request_id: int) -> dict:
        while True:
            line = self.lines.get(timeout=WAIT_S)
            if line is None:
                raise AssertionError(f"the server closed its output (exit {self.proc.poll()})")
            if not line.strip():
                continue
            message = json.loads(line)
            if message.get("id") == request_id and ("result" in message or "error" in message):
                return message

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self.send_raw(
            json.dumps(
                {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}
            )
        )
        return self.wait_for(self.next_id)

    def notify(self, method: str, params: dict | None = None) -> None:
        self.send_raw(json.dumps({"jsonrpc": "2.0", "method": method, "params": params or {}}))

    def start(self) -> dict:
        reply = self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "smoke", "version": "0"},
            },
        )
        assert "result" in reply, reply
        self.notify("notifications/initialized")
        return reply["result"]

    def tools(self) -> list[dict]:
        reply = self.request("tools/list")
        assert "result" in reply, reply
        return reply["result"]["tools"]

    def call(self, name: str, arguments: dict) -> dict:
        reply = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "result" in reply, reply
        return reply["result"]

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def exits_at_start(argv: list[str], cwd: pathlib.Path) -> int | None:
    """Start a server, offer it an initialize, and return its exit code if it stops by itself."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=cwd,
        env=dict(os.environ),
    )
    try:
        proc.communicate(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "smoke", "version": "0"},
                    },
                }
            )
            + "\n",
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return None
    return proc.returncode


@pytest.fixture(scope="session")
def mcp(neutral_cwd):
    """Start a server by its argv; every server started is stopped at the end of the session."""
    started: list[McpClient] = []

    def start(argv: list[str]) -> McpClient:
        client = McpClient(argv, neutral_cwd)
        started.append(client)
        return client

    start.exits_at_start = lambda argv: exits_at_start(argv, neutral_cwd)
    yield start
    for client in started:
        client.close()


def descriptions(schema) -> list[str]:
    """Every parameter description inside a tool's input schema."""
    found = []
    if isinstance(schema, dict):
        for key, value in schema.get("properties", {}).items():
            if isinstance(value, dict) and isinstance(value.get("description"), str):
                found.append(value["description"])
            found.extend(descriptions(value))
        for key in ("items", "additionalProperties"):
            found.extend(descriptions(schema.get(key)))
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(key, []):
                found.extend(descriptions(sub))
        for sub in schema.get("$defs", {}).values():
            found.extend(descriptions(sub))
    return found


@pytest.fixture(scope="session")
def param_descriptions():
    return descriptions
