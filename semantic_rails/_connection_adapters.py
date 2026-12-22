"""semantic_rails._connection_adapters: the warehouse adapters, opened as a call opens them.

Implements how the connection module opens a warehouse, on the adapters in `db.py` and
`db_parts/`, which it calls and extends by subclassing and never edits:

- read-only where the adapter can: a DuckDB database file with `read_only=True` (an in-memory
  database cannot be, and opens as it is); PostgreSQL with every transaction of the session
  read-only, and the call's statements inside one read-only transaction; ClickHouse with the
  session setting `readonly = 2`, which refuses every write and still lets a statement carry
  its own settings (`max_execution_time`, `join_use_nulls`); every other adapter as its
  module in `db_parts/` opens it;
- the map, and nothing else (there is no other local profile in 0.4.0):
  PostgreSQL's driver, libpq, would fill a host, user, database or password the map does not
  name from its own `PG*` variables and password file, so the map must name the host and the
  user, and the rest is pinned to the map's own values;
- a secret written as a value in the `connection=` argument (`password`, `token`, ...), handed
  to the driver in memory, never through the environment, a file or the SQL, on every adapter
  that takes a secret;
- the call's `query_tag` as the warehouse's own tag where it has one: ClickHouse's `log_comment`
  and Snowflake's `QUERY_TAG`. Elsewhere the connection module writes it as a leading comment
  when it sends a statement;
- one connection per call: an adapter that would dial a second time, after its first
  connection was dropped, refuses instead;
- a DuckDB `path` names a regular file that exists, or nothing is handed to DuckDB (a folder, a
  missing file, `:memory:` and a text DuckDB would read as another kind of database, `md:`,
  `sqlite:` or `postgres:`, are a connection that could not be opened); the file is attached
  under the catalog a dotted `schema:` names.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import weakref
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from semantic_rails.errors import SemanticLayerError

if TYPE_CHECKING:
    from semantic_rails.db_parts.base import WarehouseAdapter

# Keys only Snowflake's ADBC path takes (from `dialects.SNOWFLAKE_ADBC_CONNECTION_OPTIONS`).
_SNOWFLAKE_ADBC_ONLY = frozenset(
    {"account", "user", "password_file", "private_key_passphrase_file", "use_high_precision"}
)


def connection_kind(warehouse: str, options: Mapping[str, object]) -> str:
    """The adapter's connection kind: the warehouse's one kind, or for Snowflake the ADBC path
    when the map uses a key only that path takes, and the native connector otherwise. A literal
    `token`, which only the native connector takes, picks the native connector."""
    if warehouse == "snowflake":
        keys = set(options)
        if "token" not in keys and _SNOWFLAKE_ADBC_ONLY & keys:
            return "snowflake_adbc"
        return "snowflake_native"
    if warehouse == "duckdb":
        return "duckdb"
    from semantic_rails.dialects import warehouse_connector

    connector = warehouse_connector(warehouse)
    return connector.connection_kinds[0] if connector and connector.connection_kinds else ""


def binds_parameters(warehouse: str, options: Mapping[str, object] | None = None) -> bool:
    """Whether the native connection kind binds values separately from its SQL."""
    kind = connection_kind(warehouse, options or {})
    return kind in ("duckdb", "postgres_native", "snowflake_adbc", "clickhouse_native")


def open_adapter(
    warehouse: str,
    options: Mapping[str, str],
    secrets: Mapping[str, str],
    *,
    base: Path | None,
    query_tag: str | None,
    catalog: str | None = None,
    time_zone: str | None = None,
    files: SharedFiles | None = None,
) -> WarehouseAdapter:
    """The adapter for one call, connected. `options` are the map's options as text, without
    the literal secrets, which are in `secrets`. `catalog` is the one a dotted `schema:` names,
    which a DuckDB file is attached under. `time_zone` is the zone the call's statements name:
    Snowflake's native session opens in it, so no statement has to set it; the other adapters
    read it from each statement. With `files`, a DuckDB file is read together with the calls that
    overlap. Raises what the adapter or its driver raises."""
    if warehouse == "duckdb":
        return _duckdb(options, base, catalog, files)
    kind = connection_kind(warehouse, {**options, **secrets})
    if warehouse == "postgres":
        adapter: WarehouseAdapter = _postgres(dict(options), secrets.get("password"))
    elif warehouse == "clickhouse":
        adapter = _clickhouse(dict(options), secrets.get("password"), query_tag)
    elif warehouse == "snowflake":
        adapter = _snowflake(dict(options), secrets, kind, query_tag)
        from semantic_rails.db_parts.snowflake import SnowflakeNativeAdapter

        if isinstance(adapter, SnowflakeNativeAdapter):
            adapter.time_zone = time_zone or ""
    elif warehouse == "databricks" and secrets:
        adapter = _databricks(dict(options), secrets)
    elif warehouse == "motherduck" and secrets:
        adapter = _motherduck(dict(options), secrets)
    else:
        if secrets:  # the argument check lets through no literal secret another adapter has
            raise _no_literal_secret(warehouse, secrets)
        adapter = _from_registry(warehouse, kind, options)
    adapter.one_call = True
    try:
        _connect_now(adapter)
    except BaseException:
        with suppress(Exception):
            adapter.close()
        raise
    return adapter


# ---------------------------------------------------------------- DuckDB


def _duckdb(
    options: Mapping[str, str], base: Path | None, catalog: str | None, files: SharedFiles | None
) -> WarehouseAdapter:
    """A DuckDB database file, read-only. `path_env` can override `path`. The variable is read
    here, when the call connects. A relative path in `package.yml` is relative to the package
    folder; one in the argument, to the working folder. Only a regular file that exists is
    handed to DuckDB; the message names no path."""
    from semantic_rails.db_parts.common import option_or_env

    unset: list[str] = []
    path = option_or_env(dict(options), "path", unset)
    if unset:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"The DuckDB connection.path_env names {unset[0]}, an environment variable that is "
            "unset or blank: set it to the path of the .duckdb file.",
        )
    if not path:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            "The DuckDB connection names no database file: give connection.path (or path_env).",
        )
    if "\0" in path:  # the file system would read the name only up to it
        raise SemanticLayerError(
            "INVALID_CONFIG", "The DuckDB connection.path holds a NUL character."
        )
    file = Path(path).expanduser()
    if base is not None and not file.is_absolute():
        file = base / file
    try:
        regular = file.is_file()
    except OSError:  # a name too long, or a folder that cannot be read
        regular = False
    if not regular:
        option = "path_env" if options.get("path_env") and path != options.get("path") else "path"
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"The DuckDB connection.{option} names no "
            "database file that exists: give the path of the .duckdb file.",
        )
    attach = _attached_duckdb if files is None else files.join
    return attach(str(file.absolute()), catalog, options.get("memory_limit"))


# The catalog name a DuckDB file is attached under when its own name cannot be used. Attached
# with no name, as opened directly, a file's catalog takes the file's stem, which a dotted
# `schema:` may name (it may be dotted, as catalog.schema: `shop.main` for
# shop.duckdb). When the stem is also the name of a schema the file holds (pigeon.duckdb,
# schema pigeon), DuckDB refuses every schema-qualified table name (`pigeon.email_sends`) as
# ambiguous, and a statement names a table qualified by its schema: only
# then, or when the stem is taken (`memory`), is the file attached under this name of the
# engine's own. Every cursor of the call uses the catalog the file is attached under.
_DUCKDB_CATALOG = "semantic_rails_warehouse"


class _UsingCatalog:
    """A DuckDB connection whose every cursor reads the attached file's catalog first: a
    cursor of DuckDB is a connection of its own and does not carry `USE` over."""

    def __init__(self, connection: Any, catalog: str) -> None:
        self._connection = connection
        self._catalog = catalog

    def cursor(self) -> Any:
        cursor = self._connection.cursor()
        cursor.execute(f"USE {_quoted(self._catalog)}")
        return cursor

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        # The connection itself already uses the catalog (set once when it was attached), so
        # a statement run on it opens no cursor.
        return self._connection.execute(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def _attached_duckdb(
    path: str, named: str | None, memory_limit: str | None = None
) -> WarehouseAdapter:
    """The DuckDB adapter of `db.py` on a database file attached read-only under the catalog a
    dotted `schema:` names, else under its own catalog name, or under the engine's when its own
    cannot be used (above)."""
    from semantic_rails.db import Database, DuckDBAdapter
    from semantic_rails.db_parts.duckdb_setup import configure_duckdb_connection, connect_duckdb

    class AttachedDuckDB(DuckDBAdapter):
        def __init__(self, db_path: str) -> None:
            # Under a limit DuckDB moves larger work to disk. An in-memory database would write
            # it to `.tmp` in the working folder, so the call gets a folder of its own instead.
            config = None
            self._remove_spill: Callable[[], object] = lambda: None
            if memory_limit:
                spill = tempfile.mkdtemp(prefix="semantic-rails-duckdb-")
                # Also when the adapter is dropped unclosed, or the interpreter exits.
                self._remove_spill = weakref.finalize(self, shutil.rmtree, spill, True)
                config = {"memory_limit": memory_limit, "temp_directory": spill}
            try:
                connection = connect_duckdb(":memory:", config=config)
                try:
                    catalog = _attach_file(connection, db_path, named)
                    # The settings again, now that the file is attached: a macro of the file
                    # named like a built-in function is refused, as `DuckDBAdapter` refuses it.
                    configure_duckdb_connection(connection)
                    connection.execute(f"USE {_quoted(catalog)}")
                except BaseException:
                    with suppress(Exception):
                        connection.close()
                    raise
            except BaseException:
                self._remove_spill()
                raise
            self._db = Database(conn=_UsingCatalog(connection, catalog))

        def close(self) -> None:
            try:
                super().close()
            finally:
                self._remove_spill()

    return AttachedDuckDB(path)


@dataclass
class _SharedFile:
    """One DuckDB file open for the calls that read it now."""

    file: tuple[int, int]  # the file itself: its device and inode
    key: tuple[Any, ...]  # what a call must have in common with the others to read it with them
    adapter: Any
    readers: int = 0
    most: int = 1  # the most readers at once so far


class SharedFiles:
    """The DuckDB files a server's calls read, each opened once for the calls that overlap.

    Closing any handle of a file drops every lock this process holds on it (POSIX `fcntl`). With
    a handle a call, the first call to end would let another process write the file while the
    others still read it, and DuckDB then returns wrong rows, not an error. So calls that overlap
    read through one database instance, each on cursors of its own (a DuckDB cursor is a
    connection: its time zone, catalog and interrupt are its own), and no handle of a file is
    closed while a call reads it. The last call to end closes the file, so a writer waits for the
    running calls only, and the next call reads what it wrote."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # held while a file is opened or closed
        self._open: list[_SharedFile] = []

    def join(self, path: str, named: str | None, memory_limit: str | None) -> WarehouseAdapter:
        """An adapter over the file for one call; its `close` leaves the file to the others."""
        from semantic_rails.db import DuckDBAdapter

        with self._lock:
            found = os.stat(path)
            file = (found.st_dev, found.st_ino)
            # A file replaced or copied over is not the one the running calls read.
            key = (*file, found.st_mtime_ns, found.st_size, named, memory_limit)
            held = [one for one in self._open if one.key == key]
            if not held:
                held = [_SharedFile(file, key, _attached_duckdb(path, named, memory_limit))]
                self._open += held
            shared = held[0]
            if memory_limit and shared.readers == shared.most:
                # The limit is the instance's: raised, so each call has what it would have alone.
                raised = (shared.most + 1) * int(memory_limit.removesuffix("B"))
                shared.adapter._db.conn.execute(f"SET memory_limit = '{raised}B'")
                shared.most += 1
            shared.readers += 1
        leave = self._leave

        class Reader(DuckDBAdapter):
            def __init__(self) -> None:
                self._db = shared.adapter._db

            def close(self) -> None:
                leave(shared)

        return Reader()

    def _leave(self, shared: _SharedFile) -> None:
        with self._lock:
            shared.readers -= 1
            same = [one for one in self._open if one.file == shared.file]
            if any(one.readers for one in same):
                return
            self._open = [one for one in self._open if one.file != shared.file]
            for one in same:
                with suppress(Exception):
                    one.adapter.close()


def _attach_file(connection: Any, path: str, named: str | None) -> str:
    """Attach the file read-only and return its catalog name: the one a dotted `schema:` names,
    since the statements name the catalog; else the file's own, unless
    that name is taken or names a schema of the file too, and then the engine's."""
    quoted = path.replace("'", "''")
    if named:
        connection.execute(f"ATTACH '{quoted}' AS {_quoted(named)} (TYPE DUCKDB, READ_ONLY)")
        return named
    try:
        connection.execute(f"ATTACH '{quoted}' (TYPE DUCKDB, READ_ONLY)")
    except Exception:
        # The file's own name is taken (`memory`); a file that cannot be opened raises below.
        connection.execute(f"ATTACH '{quoted}' AS \"{_DUCKDB_CATALOG}\" (TYPE DUCKDB, READ_ONLY)")
        return _DUCKDB_CATALOG
    (catalog,) = connection.execute(
        "SELECT database_name FROM duckdb_databases() "
        "WHERE NOT internal AND database_name <> current_database()"
    ).fetchone()
    clash = connection.execute(
        "SELECT count(*) FROM information_schema.schemata "
        "WHERE catalog_name = ? AND lower(schema_name) = lower(?)",
        [catalog, catalog],
    ).fetchone()
    if clash is None or clash[0] == 0:
        return str(catalog)
    connection.execute(f"DETACH {_quoted(catalog)}")
    connection.execute(f"ATTACH '{quoted}' AS \"{_DUCKDB_CATALOG}\" (TYPE DUCKDB, READ_ONLY)")
    return _DUCKDB_CATALOG


def _quoted(name: str) -> str:
    """A DuckDB name in double quotes, a double quote in it doubled."""
    return '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------- PostgreSQL


def _postgres(options: dict[str, str], password: str | None) -> WarehouseAdapter:
    """PostgreSQL through the ADBC adapter (`db_parts/adbc.py`). The call's statements run in
    one read-only transaction of a session whose every transaction is read-only, at
    repeatable read so every statement of the call reads the same snapshot, and with
    `standard_conforming_strings` on, set before anything else is sent. The search path
    `schema` names is set inside that transaction, so no statement of the call runs
    before it.

    A statement the server refuses is undone to a savepoint at the transaction's start, so the
    call's later statements run, on the same snapshot. After any other error (a timeout, a
    cancel, a lost connection, one with no SQLSTATE) the connection is closed.

    The connection is the map's alone: the map names its host and its user, and every other
    value libpq would take from its own `PG*` variables or password file (host address,
    database, password) is pinned before the map's own values, which libpq reads last and so
    keeps. A map that names no password connects with none."""
    from semantic_rails.db_parts.adbc import POSTGRES_PROFILE, AdbcAdapter

    if _socket_folder(options) and not (options.get("user") or options.get("user_env")):
        # Peer authentication over a Unix socket: the server takes the account the process
        # runs as, and libpq is told that name itself, so it reads no PGUSER. The name
        # comes from the system's account table, never from the environment.
        options["user"] = _account_name()
    unnamed = [
        words
        for words, keys in (
            ("connection.host (or host_env, or hostaddr)", ("host", "host_env", "hostaddr")),
            ("connection.user (or user_env)", ("user", "user_env")),
        )
        if not any(options.get(key) for key in keys)
    ]
    if unnamed:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            "The PostgreSQL connection names no "
            + " and no ".join(unnamed)
            + "; 0.4.0 takes nothing from the PG* environment variables.",
        )
    schema = options.pop("schema", "")

    class ReadOnlyPostgres(AdbcAdapter):
        one_call = True  # and never dialed again
        _dialed = False

        def _connect_uri(self) -> str:
            # libpq keyword values, escaped as `AdbcAdapter` escapes every value; libpq keeps a
            # keyword's last value, so the pins come first and the map's values after them.
            uri = _LIBPQ_PINS + " " + super()._connect_uri()
            if password is None:
                return uri
            return uri + " password='" + password.replace("\\", "\\\\").replace("'", "\\'") + "'"

        def _connection(self) -> Any:
            if self._conn is not None:
                return self._conn
            if self._dialed:
                raise _second_connection("postgres")
            self._dialed = True
            conn = super()._connection()
            try:
                with conn.cursor() as cursor:
                    # A call's text values are written into the statement with the quote
                    # doubled, which is safe only while backslashes in a literal are plain
                    # characters; the server, a role or PGOPTIONS may have turned that off.
                    # Set in the session, outside any transaction, it holds for the session.
                    # A script is one round trip, where `execute` takes three.
                    cursor.executescript(
                        "SET standard_conforming_strings = on; "
                        "SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"
                    )
                    cursor.executescript(
                        "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; "
                        "SAVEPOINT call_start"
                    )
                if schema:  # sent with the first statement's time zone and timeout
                    self._always["search_path"] = '"' + schema.replace('"', '""') + '"'
            except BaseException:
                self.close()
                raise
            return conn

        def _recovered(self, fault: Exception) -> bool:
            code = getattr(fault, "sqlstate", None)
            if self._conn is None or str(code or "")[:2] not in _REFUSED_STATEMENT:
                return False
            try:
                with self._conn.cursor() as cursor:
                    cursor.executescript("ROLLBACK TO SAVEPOINT call_start")
            except Exception:  # noqa: BLE001 - the server does not say the session is sound
                return False
            self._sent = {}  # the rollback took back what `_settle` had set
            return True

    return ReadOnlyPostgres(options, profile=POSTGRES_PROFILE)


# The SQLSTATE classes that are about the statement alone: not supported, cardinality, data, the
# syntax and names of the statement, a program limit, an error a function raised.
_REFUSED_STATEMENT = frozenset({"0A", "21", "22", "42", "54", "P0"})


def _socket_folder(options: Mapping[str, str]) -> bool:
    """Whether the map's host is a Unix socket folder (it starts with `/`) and no network
    address is named beside it."""
    from semantic_rails.db_parts.common import option_or_env

    host = option_or_env(dict(options), "host", [])
    return bool(host) and host.startswith("/") and not options.get("hostaddr")


def _account_name() -> str:
    """The operating-system account the process runs as, from the account table (`pwd`), which
    reads no environment variable, as `getpass.getuser` would (`LOGNAME`, `USER`)."""
    import os
    import pwd

    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:  # a process whose user id has no entry in the account table
        raise SemanticLayerError(
            "INVALID_CONFIG",
            "The PostgreSQL connection names no connection.user, and the process's user id has "
            "no account name to connect as: give connection.user (or user_env).",
        ) from None


# Empty, each of these is "not given" to libpq and keeps it from reading PGHOSTADDR,
# PGDATABASE (the database then defaults to the user's name) and PGPASSWORD; the password file
# is a path that cannot exist, so neither PGPASSFILE nor ~/.pgpass is read.
# The largest statement a ClickHouse session parses (its max_query_size; 256 KiB by default).
_CLICKHOUSE_MOST_QUERY_BYTES = 64 * 1024 * 1024
_LIBPQ_PINS = "hostaddr='' dbname='' password='' passfile='/dev/null/semantic-rails-no-passfile'"


# ---------------------------------------------------------------- ClickHouse


def _clickhouse(
    options: dict[str, str], password: str | None, query_tag: str | None
) -> WarehouseAdapter:
    """ClickHouse through `ClickHouseAdapter`: one client, so one session, for the call, with
    `readonly = 2` and the call's tag as `log_comment` on every statement of it. A map that
    names no host is refused, as PostgreSQL's is: it never dials localhost by default."""
    from semantic_rails.db_parts.clickhouse import ClickHouseAdapter

    if not (options.get("host") or options.get("host_env")):
        raise SemanticLayerError(
            "INVALID_CONFIG",
            "The ClickHouse connection names no connection.host (or host_env); 0.4.0 does not "
            "dial localhost by default.",
        )

    class ReadOnlyClickHouse(ClickHouseAdapter):
        _dialed = False

        def _connect_kwargs(self) -> dict[str, Any]:
            kwargs = super()._connect_kwargs()
            if password is not None:
                kwargs["password"] = password
            settings = dict(kwargs.get("settings") or {})
            settings["readonly"] = 2
            # A statement the client stops waiting for stops on the server too, so it cannot
            # hold the call's session (ClickHouse runs one statement per session at a time).
            settings["cancel_http_readonly_queries_on_client_close"] = 1
            # A statement is parsed whole up to this size (256 KiB by default): a call's long
            # list of values, or a long text, is sent as DuckDB and PostgreSQL take it.
            settings["max_query_size"] = _CLICKHOUSE_MOST_QUERY_BYTES
            if query_tag:
                settings["log_comment"] = query_tag
            kwargs["settings"] = settings
            return kwargs

        def _client_handle(self) -> Any:
            if self._client is None and self._dialed:
                raise _second_connection("clickhouse")
            self._dialed = True
            return super()._client_handle()

    return ReadOnlyClickHouse(options)


# ---------------------------------------------------------------- Snowflake


def _snowflake(
    options: dict[str, str], secrets: Mapping[str, str], kind: str, query_tag: str | None
) -> WarehouseAdapter:
    """Snowflake opens as its adapters open it; the call's tag takes the map's `query_tag` place.
    A literal secret reaches the native connector through the adapter's in-memory credential
    provider, with the map's literal `account` and `user`, and the ADBC path through its own
    connect options."""
    if query_tag:
        options["query_tag"] = query_tag
    if not secrets:
        return _from_registry("snowflake", kind, options)
    if kind == "snowflake_adbc":
        return _snowflake_adbc(options, secrets)
    from semantic_rails.db_parts.common import option_or_env
    from semantic_rails.db_parts.snowflake import SnowflakeNativeAdapter

    credentials = {**secrets}
    for key in ("account", "user"):  # literal names, which only the credentials carry
        if options.get(key):
            credentials[key] = option_or_env(options, key)
            del options[key]

    class LiteralSecrets:
        """A `ConnectionCredentialProvider` (`db_parts/base.py`) over the argument's own values."""

        def credentials_for(
            self, *, warehouse: str, connection_kind: str, connection_name: str
        ) -> Mapping[str, Any]:
            return dict(credentials)

    return SnowflakeNativeAdapter("", options=options, credential_provider=LiteralSecrets())


def _snowflake_adbc(options: dict[str, str], secrets: Mapping[str, str]) -> WarehouseAdapter:
    """Snowflake's ADBC path with the argument's literal password, key or passphrase in the
    driver's connect options, in place of the variable or file the adapter reads them from."""
    from semantic_rails.db_parts.adbc import SNOWFLAKE_PROFILE, AdbcAdapter
    from semantic_rails.db_parts.common import option_or_env, require_missing_env, secret_value
    from semantic_rails.dialects import snowflake_adbc_connect_errors

    unused = sorted(set(secrets) - set(_SNOWFLAKE_ADBC_SECRETS))
    if unused:
        raise _no_literal_secret("snowflake", dict.fromkeys(unused, ""), path="its ADBC path")

    class LiteralSnowflakeAdbc(AdbcAdapter):
        def _snowflake_connect_options(self) -> dict[str, str]:
            """`AdbcAdapter._snowflake_connect_options` again, a literal secret standing
            where its variable or file would; every check of the adapter's kept, on the map with
            each literal counted as the `_env` key it stands beside."""
            shape = {**self.options, **{f"{name}_env": "x" for name in secrets}}
            errors = snowflake_adbc_connect_errors(shape)
            if errors:
                raise SemanticLayerError("INVALID_CONFIG", "; ".join(errors))
            missing: list[str] = []
            connect = {
                "adbc.snowflake.sql.account": option_or_env(self.options, "account", missing),
                "username": option_or_env(self.options, "user", missing),
            }
            for name, key in _SNOWFLAKE_ADBC_SECRETS.items():
                value = secrets.get(name) or secret_value(
                    name,
                    self.options.get(f"{name}_env", ""),
                    self.options.get(f"{name}_file", ""),
                    missing,
                    engine=self.engine,
                    connection_kind=self.connection_kind,
                    strip_file_whitespace=name != "private_key_passphrase",
                )
                if value:
                    connect[key] = value
            require_missing_env(missing, engine=self.engine, connection_kind=self.connection_kind)
            key_option = _SNOWFLAKE_ADBC_SECRETS["private_key"]
            has_key = key_option in connect
            if (
                not connect["adbc.snowflake.sql.account"]
                or not connect["username"]
                or has_key == (_SNOWFLAKE_ADBC_SECRETS["password"] in connect)
                or (
                    (
                        self.options.get("private_key_passphrase_env")
                        or "private_key_passphrase" in secrets
                    )
                    and not has_key
                )
            ):
                raise SemanticLayerError(
                    "INVALID_CONFIG",
                    "Snowflake ADBC requires account, user and exactly one password or PKCS #8 key",
                )
            connect["adbc.snowflake.sql.auth_type"] = "auth_jwt" if has_key else "auth_snowflake"
            for name, key in (
                ("database", "db"),
                ("schema", "schema"),
                ("warehouse", "warehouse"),
                ("role", "role"),
            ):
                if self.options.get(name):
                    connect[f"adbc.snowflake.sql.{key}"] = self.options[name]
            precision = self.options.get("use_high_precision", "true").lower()
            if precision not in ("true", "false"):
                raise SemanticLayerError(
                    "INVALID_CONFIG", "use_high_precision must be true or false"
                )
            connect["adbc.snowflake.sql.client_option.use_high_precision"] = precision
            connect["adbc.snowflake.sql.client_option.max_timestamp_precision"] = (
                "nanoseconds_error_on_overflow"
            )
            return connect

    return LiteralSnowflakeAdbc(options, profile=SNOWFLAKE_PROFILE)


# The secrets Snowflake's ADBC path takes, and the driver's option for each.
_SNOWFLAKE_ADBC_SECRETS = {
    "password": "password",
    "private_key": "adbc.snowflake.sql.client_option.jwt_private_key_pkcs8_value",
    "private_key_passphrase": "adbc.snowflake.sql.client_option.jwt_private_key_pkcs8_password",
}


# ---------------------------------------------------------------- Databricks and MotherDuck


def _databricks(options: dict[str, str], secrets: Mapping[str, str]) -> WarehouseAdapter:
    """Databricks through its adapter, the argument's literal `token` handed to the driver
    as its access token, in place of the variable or file the adapter reads it from."""
    from semantic_rails.db_parts.common import option_or_env, require_missing_env
    from semantic_rails.db_parts.databricks import DatabricksNativeAdapter, _server_hostname

    token = secrets.get("token", "")

    class LiteralTokenDatabricks(DatabricksNativeAdapter):
        def _connect_kwargs(self) -> dict[str, Any]:
            """The adapter's `_connect_kwargs`, the literal token in place of `token_env`."""
            missing: list[str] = []
            host = option_or_env(self.options, "host", missing)
            http_path = option_or_env(self.options, "http_path", missing)
            require_missing_env(
                missing,
                engine=self.engine,
                connection_kind=self.connection_kind,
                label="Databricks",
            )
            unnamed = [
                name
                for name, value in (
                    ("host (or host_env)", host),
                    ("http_path (or http_path_env)", http_path),
                )
                if not value
            ]
            if unnamed:
                raise SemanticLayerError(
                    "INVALID_CONFIG",
                    "Databricks connection is missing required options: " + ", ".join(unnamed),
                )
            kwargs: dict[str, Any] = {
                "server_hostname": _server_hostname(host),
                "http_path": http_path,
                "access_token": token,
            }
            for key in ("catalog", "schema"):
                if self.options.get(key):
                    kwargs[key] = self.options[key]
            return kwargs

    return LiteralTokenDatabricks(options)


def _motherduck(options: dict[str, str], secrets: Mapping[str, str]) -> WarehouseAdapter:
    """MotherDuck through its adapter, the argument's literal `token` handed to DuckDB's `md:`
    connection as its config, in place of the variable or file the adapter reads it from."""
    from semantic_rails.db_parts.motherduck import MotherDuckAdapter

    token = secrets.get("token", "")

    class LiteralTokenMotherDuck(MotherDuckAdapter):
        def __init__(self, map_options: dict[str, Any]) -> None:
            # The adapter's constructor asks for token_env or token_file; the literal stands for it
            # there, and is read below, never from the environment.
            super().__init__({**map_options, "token_env": "SEMANTIC_RAILS_LITERAL_TOKEN"})
            self.options.pop("token_env")

        def _create_connection(self) -> Any:
            if not token:
                raise SemanticLayerError(
                    "INVALID_CONFIG", "MotherDuck connection token is empty: give connection.token."
                )
            return _motherduck_connection(self.options, token)

    return LiteralTokenMotherDuck(options)


def _motherduck_connection(options: Mapping[str, str], token: str) -> Any:
    """What `MotherDuckAdapter._create_connection` does after the token is found: the `md:`
    workspace, then the map's database (and schema) made and used."""
    from semantic_rails.db_parts.duckdb_setup import connect_duckdb
    from semantic_rails.db_parts.motherduck import _require_identifier

    database = _require_identifier("database", options.get("database", ""))
    schema = options.get("schema", "")
    if schema:
        _require_identifier("schema", schema)
    conn = connect_duckdb("md:", config={"motherduck_token": token})
    try:
        conn.execute(f'CREATE DATABASE IF NOT EXISTS "{database}"')
        conn.execute(f'USE "{database}"')
        if schema:
            conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            conn.execute(f'USE "{database}"."{schema}"')
    except Exception:
        with suppress(Exception):
            conn.close()
        raise
    return conn


# ---------------------------------------------------------------- the rest


@dataclass(frozen=True)
class ConnectionSpec:
    """The connection an adapter factory of `db_parts` reads: its kind, its name and its
    options."""

    kind: str = ""
    name: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AdapterTarget:
    """What `db.create_warehouse_adapter` and the adapter factories read: the warehouse and
    its connection."""

    warehouse: str
    connection: ConnectionSpec


def _from_registry(warehouse: str, kind: str, options: Mapping[str, str]) -> WarehouseAdapter:
    from semantic_rails.db import create_warehouse_adapter

    target = AdapterTarget(warehouse, ConnectionSpec(kind=kind, options=dict(options)))
    return create_warehouse_adapter(target)


def _connect_now(adapter: WarehouseAdapter) -> None:
    """The adapters dial on their first statement; the call dials when it opens, so a
    connection that cannot be opened fails as that (`connection_failed`).
    BigQuery's client is made here, with its credentials; its driver dials on a statement."""
    for name in ("_connection", "_client_handle", "client"):
        dial = getattr(adapter, name, None)
        if callable(dial):
            dial()
            return


def holds_connection(adapter: WarehouseAdapter) -> bool:
    """Whether the adapter still holds the connection the call opened. PostgreSQL's drops its own
    unless the server only refused the statement, Snowflake's through ADBC after any error, and
    Snowflake's own driver a session it could not reset; a call never opens a second."""
    return getattr(adapter, "_conn", adapter) is not None


def _second_connection(warehouse: str) -> SemanticLayerError:
    return SemanticLayerError(
        "QUERY_EXECUTION_ERROR",
        f"The call's {warehouse} connection was closed after an error; a call opens one "
        "connection and never a second.",
    )


def _no_literal_secret(
    warehouse: str, secrets: Mapping[str, str], *, path: str = "its adapter"
) -> SemanticLayerError:
    keys = ", ".join(sorted(secrets))
    names = ", ".join(f"{key}_env" for key in sorted(secrets))
    return SemanticLayerError(
        "INVALID_CONFIG",
        f"{warehouse} takes no secret written as a value through {path} in 0.4.0 "
        f"(connection.{keys}): name an environment variable in {names} instead.",
    )
