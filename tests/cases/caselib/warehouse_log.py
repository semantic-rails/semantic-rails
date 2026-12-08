"""Reading a warehouse's own log, for the few cases that prove something no reply can show.

Once per warehouse (a case's setup.warehouse_log):

  no_statement             a dry run sends the warehouse nothing
  one_session              one call opens exactly one session, whatever the number of statements
  read_only_transaction    PostgreSQL: every statement of the call runs inside a read-only transaction
  tag_seen                 the query tag reaches the warehouse: ClickHouse's log_comment, or on
                           PostgreSQL the leading comment /* semantic-rails: <tag> */

These never run on DuckDB, which keeps no such log. Where the log is, the warehouse configuration
says (warehouses.py): for PostgreSQL "log_file", the server's log written with log_connections=on
and log_statement=all; for ClickHouse "http", the address of its HTTP interface, through which
system.query_log is read. The suite's warehouse is its own, but not every line written while a call
runs is the call's. One call of the engine through the ADBC driver shows two sessions in
PostgreSQL's log: the driver's own, which runs only SELECT version() and reads of pg_catalog, and
the call's. The container's health check adds a pg_isready session every few seconds, which runs no
statement. So the log is read by session (the process id in each line's prefix, "<time> [<pid>] "):
one_session counts the sessions that run a statement of the call, and the read-only check reads
those sessions only, each on its own. no_statement and tag_seen read every statement written,
whatever its session: a dry run opens nothing, the driver included.

ClickHouse is asked as the user the warehouse configuration names under "connection" (user, and
password or password_env), in the X-ClickHouse-User and X-ClickHouse-Key headers, and every request
is a POST with the statement as its body: a GET is read-only there, so SYSTEM FLUSH LOGS is refused
over it, and a server whose default user has a password refuses a request with no credentials. The
password is read from the environment, sent in a header, and is never in a URL, a message or a
report.

If the log cannot be read, the case fails and says so. It never passes unread.

Its line readers are tested on made-up log lines. The ClickHouse reader was run against a real
ClickHouse 24.8 server on December 6, 2026. The PostgreSQL reader was run the same day against the
log of a real PostgreSQL 16 server while a probe opened two sessions through the ADBC driver as an
engine's call does."""

from __future__ import annotations

import json
import os
import pathlib
import re
import time
import urllib.error
import urllib.request
from typing import Any

PG_SESSION = re.compile(r"connection authorized")
PG_STATEMENT = re.compile(r"\b(?:statement|execute [^:]*):\s+(.*)$", re.DOTALL)
PG_ENTRY = re.compile(r"^\d{4}-\d{2}-\d{2} [0-9:.]+ \S+ \[(\d+)\] ")  # log_line_prefix '%m [%p] '
PG_VERSION = re.compile(r"^\s*SELECT\s+version\s*\(\s*\)\s*;?\s*$", re.IGNORECASE)
PG_RELATION = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_\"][\w.\"]*)", re.IGNORECASE)
PG_READ_ONLY = re.compile(
    r"\bREAD\s+ONLY\b|default_transaction_read_only\s*(?:=|TO)\s*(?:on|true)", re.IGNORECASE
)
PG_TX_WORDS = re.compile(
    r"^\s*(BEGIN|START\s+TRANSACTION|SET\s|COMMIT|ROLLBACK|END|SHOW\s|DISCARD|RESET\s)",
    re.IGNORECASE,
)


def pg_entries(lines: list[str]) -> list[tuple[str | None, str]]:
    """The log's entries as (process id, text). A statement of several lines is one entry: a line that
    does not open with the prefix '<time> [<pid>] ' continues the entry before it."""
    entries: list[tuple[str | None, str]] = []
    for line in lines:
        match = PG_ENTRY.match(line)
        if match:
            entries.append((match.group(1), line))
        elif entries:
            pid, text = entries[-1]
            entries[-1] = (pid, text + "\n" + line)
        else:
            entries.append((None, line))  # a tail of an entry written before the mark
    return entries


def pg_drivers_own(statement: str) -> bool:
    """A statement the ADBC driver runs for itself when it opens: SELECT version(), or a read of
    pg_catalog and nothing else (its type and attribute lookups)."""
    if PG_VERSION.match(statement):
        return True
    relations = [name.strip('"').lower() for name in PG_RELATION.findall(statement)]
    return (
        bool(relations)
        and re.match(r"^\s*SELECT\b", statement, re.IGNORECASE) is not None
        and all(name.startswith("pg_catalog.") for name in relations)
    )


def pg_read(lines: list[str]) -> dict[str, Any]:
    """What a stretch of a PostgreSQL log shows, session by session.

    statements          every statement written, in order, whatever its session
    by_session          {process id: its statements, in order}
    call_sessions       the process ids of the sessions that run a statement of the call: at least one
                        statement that is not the driver's own (pg_drivers_own). A session with no
                        statement at all (pg_isready, the container's health check) is not one
    sessions            how many call_sessions there are
    connections         every "connection authorized" line, the driver's and the health check's among them
    """
    statements: list[str] = []
    by_session: dict[str, list[str]] = {}
    connections = 0
    for pid, text in pg_entries(lines):
        if PG_SESSION.search(text.split("\n", 1)[0]):
            connections += 1
        match = PG_STATEMENT.search(text)
        if not match:
            continue
        statement = match.group(1).strip()
        statements.append(statement)
        by_session.setdefault(pid or "?", []).append(statement)
    call_sessions = [
        pid for pid, own in by_session.items() if any(not pg_drivers_own(one) for one in own)
    ]
    return {
        "sessions": len(call_sessions),
        "statements": statements,
        "by_session": by_session,
        "call_sessions": call_sessions,
        "connections": connections,
    }


def pg_read_only_fault(statements: list[str]) -> str | None:
    """None when every statement that reads ran in a read-only transaction or a read-only session."""
    session = False  # SET SESSION CHARACTERISTICS ... READ ONLY, default_transaction_read_only
    transaction = False  # BEGIN ... READ ONLY, SET TRANSACTION READ ONLY
    for statement in statements:
        opens = re.match(r"^\s*(BEGIN|START\s+TRANSACTION)\b", statement, re.IGNORECASE)
        closes = re.match(r"^\s*(COMMIT|ROLLBACK|END)\b", statement, re.IGNORECASE)
        if PG_READ_ONLY.search(statement) and PG_TX_WORDS.match(statement):
            if re.match(r"^\s*SET\s+(?!TRANSACTION)", statement, re.IGNORECASE):
                session = True
            else:
                transaction = True
        elif opens or closes:
            transaction = False
        elif PG_TX_WORDS.match(statement):
            continue
        elif not (session or transaction):
            return f"a statement ran outside a read-only transaction: {statement[:120]}"
    return None


def clickhouse_request(config: dict[str, Any], sql: str) -> urllib.request.Request:
    """One statement for ClickHouse's HTTP interface: a POST with the statement as its body, as the
    user the warehouse configuration names. Raises OSError when the configuration cannot serve it."""
    address = config.get("http")
    if not address:
        raise OSError("the warehouse configuration gives no http address for clickhouse")
    connection = config.get("connection") or {}
    query = sql if sql.upper().startswith("SYSTEM") else sql + " FORMAT JSONCompact"
    request = urllib.request.Request(
        str(address).rstrip("/") + "/", data=query.encode("utf-8"), method="POST"
    )
    if connection.get("user"):
        request.add_header("X-ClickHouse-User", str(connection["user"]))
    password = connection.get("password")
    if password is None and connection.get("password_env"):
        password = os.environ.get(str(connection["password_env"]))
        if password is None:
            raise OSError(
                f"the environment variable {connection['password_env']} is not set (the warehouse "
                "configuration names it under password_env)"
            )
    if password is not None:
        request.add_header("X-ClickHouse-Key", str(password))
    return request


class LogWatch:
    """Marks the warehouse's log before a call, and reads what the call wrote."""

    def __init__(self, warehouse: Any) -> None:
        self.warehouse = warehouse
        self.name = warehouse.name
        self.config = warehouse.config
        self.fault: str | None = None
        self._mark: Any = None

    def start(self) -> None:
        try:
            if self.name == "postgres":
                path = self.config.get("log_file")
                if not path:
                    raise OSError("the warehouse configuration gives no log_file for postgres")
                self._mark = (pathlib.Path(path), pathlib.Path(path).stat().st_size)
            elif self.name == "clickhouse":
                self._mark = self._clickhouse("SELECT toString(now64(6))")[0][0]
            else:
                raise OSError(f"{self.name} keeps no log the suite reads")
        except Exception as error:  # noqa: BLE001
            self.fault = f"the warehouse's log could not be read: {error}"

    def stop(self) -> dict[str, Any]:
        if self.fault:
            return {}
        try:
            if self.name == "postgres":
                path, size = self._mark
                time.sleep(
                    float(self.config.get("log_wait_s", 0.5))
                )  # the server writes its log a moment later
                with path.open("rb") as handle:
                    handle.seek(size)
                    lines = handle.read().decode("utf-8", "replace").splitlines()
                return pg_read(lines)
            self._clickhouse("SYSTEM FLUSH LOGS")
            rows = self._clickhouse(
                "SELECT query, log_comment, toString(address), toString(port) FROM system.query_log "
                f"WHERE type = 'QueryStart' AND event_time_microseconds > toDateTime64('{self._mark}', 6) "
                "AND query NOT ILIKE '%system.query_log%' AND query NOT ILIKE 'SYSTEM FLUSH LOGS%' "
                "AND query NOT ILIKE 'SELECT toString(now64(6))%' ORDER BY event_time_microseconds"
            )
            return {
                "sessions": len({(row[2], row[3]) for row in rows}),
                "statements": [row[0] for row in rows],
                "comments": [row[1] for row in rows],
            }
        except Exception as error:  # noqa: BLE001
            self.fault = f"the warehouse's log could not be read: {error}"
            return {}

    def _clickhouse(self, sql: str) -> list[list[Any]]:
        request = clickhouse_request(self.config, sql)
        try:
            with urllib.request.urlopen(request, timeout=20) as reply:  # noqa: S310
                body = reply.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            # ClickHouse's own first line (its code and what it refused); it holds no credential.
            lines = error.read().decode("utf-8", "replace").strip().splitlines()
            raise OSError(
                f"ClickHouse refused the request ({error.code}): {lines[0][:300] if lines else ''}"
            ) from None
        return json.loads(body).get("data", []) if body.strip().startswith("{") else []

    def problems(self, checks: list[str], seen: dict[str, Any], tag: str | None) -> list[str]:
        if self.fault:
            return [self.fault + ". The case reads the warehouse's own log and cannot pass unread"]
        problems: list[str] = []
        statements = seen.get("statements", [])
        for check in checks:
            if check == "no_statement" and statements:
                problems.append(
                    f"the warehouse's log shows {len(statements)} statements from a call that must send none: "
                    + statements[0][:120]
                )
            elif check == "one_session" and seen.get("sessions") != 1:
                problems.append(
                    f"the warehouse's log shows {seen.get('sessions')} sessions that run a statement of "
                    "the call; expected exactly 1 (the driver's own session and the health check's "
                    "are not counted)"
                )
            elif check == "read_only_transaction":
                if self.name != "postgres":
                    fault = "this check is PostgreSQL's"
                else:
                    # Only the sessions that run a statement of the call, each on its own.
                    own = [
                        seen.get("by_session", {}).get(pid, [])
                        for pid in seen.get("call_sessions", [])
                    ]
                    faults = [fault for fault in map(pg_read_only_fault, own) if fault]
                    fault = faults[0] if faults else None
                    if not own:
                        fault = "the log shows no statement from the call"
                if fault:
                    problems.append(fault)
            elif check == "tag_seen":
                if self.name == "clickhouse":
                    found = tag in (seen.get("comments") or [])
                else:
                    found = any(
                        f"/* semantic-rails: {tag} */" in statement for statement in statements
                    )
                if not found:
                    problems.append(
                        f"the query tag {tag!r} is not in the warehouse's own record of the call's statements"
                    )
        return problems
