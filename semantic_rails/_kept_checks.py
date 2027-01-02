"""semantic_rails._kept_checks: the rows of the `unmatched` statements, kept while a DuckDB file is
unchanged.

Experimental, and off unless `SEMANTIC_RAILS_READ_ONCE` is `checks`, read on every call. A
statement is not sent when its rows are held from an earlier call that sent the same text with the
same values to the same state of the same file; the reply then lists it in `sql_remembered`, never
in `sql_also`, which holds only what the call sent. What can't be shown to be safe is sent, and its
rows are not kept:

- The key holds the statement's whole text and each bound value with its type, so a caller never
  gets a count made under another caller's row conditions.
- A file's state is its path and, for the file and the logs beside it, device, inode, size and
  times. The time of change can't be set back by hand, as the time of modification can. A state
  younger than two seconds is not kept: a second write could still leave the same times.
- The state is read before DuckDB opens the file. If that is another file by then, because a link
  or a folder was moved, the call keeps nothing and uses nothing that is held.
- Only a statement whose every table is a plain table of this file, every column one that the table
  stores, and every other part on the lists below, gives the same rows again. A view may read other
  files or the clock, and a name that is no column may be one: DuckDB reads "localtimestamp" so.
- Which columns a table stores is read from the file once for each state of it, a view's answer
  ("none") too, so a package of views pays for finding that out once and not on every call.
- Rows are kept once the reply has read them, never for a statement that failed or ran out of time.

For `_answer.py` and `_connection_adapters.py` only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from semantic_rails.lineage import physical_lineage
from semantic_rails.sql_ast import (
    RenderedStatement,
    SqlAggregateFilter,
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlCte,
    SqlDatePart,
    SqlExists,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlInQuery,
    SqlInterval,
    SqlIsNull,
    SqlJoin,
    SqlLike,
    SqlLikeOf,
    SqlLiteral,
    SqlOrder,
    SqlOrderTerm,
    SqlParameter,
    SqlSelect,
    SqlSetQuery,
    SqlTableRef,
    SqlWindow,
    sql_nodes,
)
from semantic_rails.sql_preparation import ParameterSlot

if TYPE_CHECKING:
    from semantic_rails._connection import WarehouseConnection

SWITCH = "SEMANTIC_RAILS_READ_ONCE"
_POSIX = os.name == "posix"  # elsewhere `st_ctime` is the time of creation
_LOGS = (".wal", ".wal.checkpoint", ".wal.recovery")
_SETTLED_NS = 2_000_000_000  # the coarsest file times are two seconds apart
_MOST = 256  # results held, and the most each may take
_MOST_ROWS = 400
_MOST_TEXT = 64_000
_MOST_TABLES = 1024  # tables whose stored columns are held, over every state of every file
_PLAIN = frozenset({type(None), bool, int, str, Decimal, dt.date, dt.datetime})  # none can change
# The parts of a statement that give the same value for the same input in one time zone, which the
# key holds. `SqlCall` is the only one that names a function, and it names one of these.
_STEADY_PARTS = (
    *(SqlAggregateFilter, SqlBinary, SqlCall, SqlCase, SqlCaseWhen, SqlCast, SqlCte, SqlDatePart),
    *(SqlExists, SqlField, SqlIdentifier, SqlIn, SqlInQuery, SqlInterval, SqlIsNull, SqlJoin),
    *(SqlLike, SqlLikeOf, SqlLiteral, SqlOrder, SqlOrderTerm, SqlParameter, ParameterSlot),
    *(SqlSelect, SqlSetQuery, SqlTableRef, SqlWindow),
)
_STEADY_CALLS = frozenset(
    (
        *("ABS", "AVG", "CEIL", "COALESCE", "CONCAT", "COUNT", "DATE_DIFF", "DATE_PART"),
        *("DATE_TRUNC", "DENSE_RANK", "FLOOR", "LEFT", "LENGTH", "LOWER", "MAX", "MIN", "NULLIF"),
        *("PG_TYPEOF", "REPLACE", "RIGHT", "ROUND", "SUBSTR", "SUBSTRING", "SUM", "TIMEZONE"),
        *("TRIM", "UPPER"),
    )
)
# The columns of the file's plain tables; a table that computes one of its columns is left out. Its
# definition says so on every DuckDB version, `duckdb_columns()` only on the later ones.
_COLUMNS = r"""
SELECT t.schema_name, t.table_name, c.column_name, current_database() AS catalog
FROM duckdb_tables() t
JOIN duckdb_columns() c ON c.database_oid = t.database_oid AND c.table_oid = t.table_oid
WHERE t.database_name = current_database() AND NOT t.internal
  AND list_contains(?, lower(t.table_name))
  AND regexp_matches(t.sql, 'generated\s+always', 'i') IS NOT DISTINCT FROM false"""

FileState = tuple[Any, ...]
Rows = tuple[tuple[Any, ...], ...]
Key = TypeVar("Key")
Value = TypeVar("Value")


def wanted() -> bool:
    return os.environ.get(SWITCH) == "checks"


# ---------------------------------------------------------------- the file
def file_state(path: str) -> FileState | None:
    """What tells one state of a DuckDB file from another, or None when nothing does: a second
    hard link has logs of its own name, which can't be found from this one."""
    if not _POSIX:
        return None
    try:
        real = os.path.realpath(path)
        file = os.stat(path)
        if file.st_nlink != 1 or not file.st_ino:
            return None
        logs = [_stamp(name + end) for name in dict.fromkeys((path, real)) for end in _LOGS]
        return (path, real, _stamp(path), *logs)
    except (OSError, AttributeError):
        return None


def is_open(connection: Any, catalog: str, state: FileState) -> bool:
    """Whether DuckDB has the file open whose state was read. A link or a folder on the way to it
    may be moved between the two, and back before the state is read again. A moved link shows in
    the path that DuckDB names, a moved folder only in the files that this process has open."""
    found = connection.execute(
        "SELECT path FROM duckdb_databases() WHERE database_name = ?", [catalog]
    ).fetchone()
    return found is not None and found[0] == state[1] and (state[2] or ())[:2] in _open_files()


def _open_files() -> set[tuple[int, int]]:
    """Device and inode of each file that this process has open, none where no list says so."""
    files = set()
    with suppress(OSError):
        for number in os.listdir("/dev/fd"):
            with suppress(OSError):  # closed since the list was read
                found = os.fstat(int(number))
                files.add((found.st_dev, found.st_ino))
    return files


def _stamp(path: str) -> tuple[int, ...] | None:
    try:
        found = os.stat(path)
    except FileNotFoundError:
        return None
    return (found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns)


def _settled(state: FileState) -> bool:
    newest = max(max(stamp[3:]) for stamp in state[2:] if stamp is not None)
    return bool(time.time_ns() - newest >= _SETTLED_NS)


# ---------------------------------------------------------------- one statement
@dataclass(frozen=True)
class Check:
    """An `unmatched` statement that may be answered from held rows."""

    state: FileState
    key: bytes
    rows: Rows | None  # the rows held, None when the statement has to run

    def same_file(self) -> bool:
        return file_state(self.state[0]) == self.state


def look_up(
    conn: WarehouseConnection, rendered: RenderedStatement, values: Sequence[Any], zone: str
) -> Check | None:
    """The statement's held rows, if any; None when it is sent and nothing of it is kept."""
    state = conn.file_state if wanted() else None
    if state is None:
        return None
    check = Check(state, _key(state, rendered.sql, values, zone), None)
    if not check.same_file():
        return None
    return Check(state, check.key, _held.get(check.key))


def _key(state: FileState, sql: str, values: Sequence[Any], zone: str) -> bytes:
    typed = [(type(value).__module__, type(value).__qualname__, repr(value)) for value in values]
    return hashlib.sha256(repr((state, zone, sql, typed)).encode()).digest()


def steady(conn: WarehouseConnection, check: Check, tree: Any) -> bool:
    """Whether the statement gives the same rows for as long as the file keeps its state."""
    if not _settled(check.state):
        return False
    for node in sql_nodes(tree):
        if not isinstance(node, _STEADY_PARTS):
            return False
        if isinstance(node, SqlCall) and node.name.upper() not in _STEADY_CALLS:
            return False
        if isinstance(node, SqlSelect) and (node.limit, node.offset) != (None, None):
            return False
    try:
        read = {table.lower(): columns for table, columns in physical_lineage(tree).items()}
        stored = _stored_columns(conn, check, read)
    except Exception:  # noqa: BLE001 - in doubt, nothing is kept
        return False
    return bool(read) and all(
        stored[table] and {column.lower() for column in columns} <= stored[table]
        for table, columns in read.items()
    )


def _stored_columns(
    conn: WarehouseConnection, check: Check, tables: Iterable[str]
) -> Mapping[str, frozenset[str]]:
    """The columns each table stores, none for what is no plain table of the file. They are read
    from the file's catalog once for each state of the file, and for each name it is attached
    under, which the tables' own names are read by."""
    adapter: Any = conn.adapter
    under = (check.state, adapter.catalog)
    held = {table: _tables.get((under, table)) for table in tables}
    missing = [table for table, columns in held.items() if columns is None]
    if missing:
        found: dict[str, set[str]] = {table: set() for table in missing}
        names = [table.rsplit(".", 1)[-1] for table in missing]
        for row in adapter.query(_COLUMNS, parameters=[names]):
            schema, table, column, catalog = (str(name).lower() for name in row.values())
            for name in (f"{schema}.{table}", f"{catalog}.{schema}.{table}"):
                if name in found:
                    found[name].add(column)
        same = check.same_file()  # else what was read may be another state's
        for table in missing:
            held[table] = stored = frozenset(found[table])
            if same:
                _tables.put((under, table), stored, _MOST_TABLES)
    return {table: columns or frozenset() for table, columns in held.items()}


def keep(check: Check, rows: Rows) -> None:
    """Hold a statement's rows, once the reply has read them."""
    if (
        len(rows) <= _MOST_ROWS
        and all(type(value) in _PLAIN for row in rows for value in row)
        and len(repr(rows)) <= _MOST_TEXT
        and check.same_file()
    ):
        _held.put(check.key, rows, _MOST)


# ---------------------------------------------------------------- what is held
class _Held(Generic[Key, Value]):
    """Values by key, in this process only, the least recently used going first."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self._lock = threading.Lock()
        self._rows: OrderedDict[Key, Value] = OrderedDict()

    def get(self, key: Key) -> Value | None:
        with self._lock:
            if key in self._rows:
                self._rows.move_to_end(key)
            return self._rows.get(key)

    def put(self, key: Key, value: Value, most: int) -> None:
        with self._lock:
            self._rows[key] = value
            self._rows.move_to_end(key)
            while len(self._rows) > most:
                self._rows.popitem(last=False)


_held: _Held[bytes, Rows] = _Held()
_tables: _Held[tuple[tuple[FileState, str], str], frozenset[str]] = _Held()
if hasattr(os, "register_at_fork"):  # another thread may have held a lock at the fork
    os.register_at_fork(after_in_child=_held.clear)
    os.register_at_fork(after_in_child=_tables.clear)
