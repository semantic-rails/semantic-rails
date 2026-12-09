"""Warehouse adapters.

Exposes :class:`WarehouseAdapter` (the warehouse contract an adapter meets),
:func:`create_warehouse_adapter` (the adapter a package's warehouse names) and
:class:`Database` (the local DuckDB wrapper). Adapters are the only place that
touches a real warehouse driver; the rest of the engine talks to the abstract
interface.

The Snowflake adapters and their connection-option helpers live in
:mod:`semantic_rails.db_parts.snowflake`.
"""

from __future__ import annotations

import importlib
import inspect
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .db_parts.base import (
    ConnectionCredentialProvider,
    QueryRows,
    WarehouseAdapter,
    _clip_rows,
    _limit_max_rows,
    _limit_timeout_milliseconds,
    restore_column_names,
)
from .db_parts.common import materialized_duckdb_result, session_time_zone, set_duckdb_time_zone
from .db_parts.duckdb_confinement import confine_duckdb, confinement_directory, require_inside
from .db_parts.duckdb_setup import connect_duckdb
from .db_parts.snowflake import (
    SnowflakeCliAdapter,
    SnowflakeNativeAdapter,
    build_snowflake_cli_command,
)
from .dialects import (
    supported_warehouses,
    warehouse_connector,
)
from .errors import SemanticLayerError, query_execution_error
from .sql_preparation import (
    ParameterValue,
    PreparedQuery,
    checked_bound_values,
)

if TYPE_CHECKING:
    from ._connection_adapters import AdapterTarget

__all__ = [
    "Database",
    "PreparedQuery",
    "DuckDBAdapter",
    "ConnectionCredentialProvider",
    "SnowflakeCliAdapter",
    "SnowflakeNativeAdapter",
    "WarehouseAdapter",
    "build_snowflake_cli_command",
    "create_duckdb_adapter",
    "create_warehouse_adapter",
]


def _row_to_dict(description: Any, row: Any) -> dict[str, Any]:
    return {col[0]: row[idx] for idx, col in enumerate(description)}


@dataclass
class Database:
    conn: Any
    engine: str

    @classmethod
    def connect(cls, db_path: str, *, engine: str = "duckdb", read_only: bool = False) -> Database:
        if engine == "duckdb":
            return cls(
                conn=connect_duckdb(db_path, read_only=read_only),
                engine=engine,
            )
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return cls(conn=conn, engine="sqlite")

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> None:
        cur = self.conn.cursor()
        cur.execute(sql, list(params or []))
        if hasattr(self.conn, "commit"):
            self.conn.commit()

    def query(
        self,
        sql: str,
        params: Iterable[Any] | None = None,
        *,
        max_rows: int | None = None,
        time_zone: str = "",
        on_cursor: Callable[[Any], None] | None = None,
    ) -> list[dict[str, Any]]:
        cur = self.conn.cursor()
        if on_cursor is not None:
            on_cursor(cur)  # e.g. a statement timeout must interrupt this cursor, not self.conn
        if self.engine == "duckdb":
            set_duckdb_time_zone(cur, time_zone)
            description, fetched = materialized_duckdb_result(cur, sql, params, max_rows=max_rows)
        else:
            cur.execute(sql, list(params or []))
            description = cur.description
            fetched = cur.fetchmany(max_rows + 1) if max_rows is not None else cur.fetchall()
        truncated = max_rows is not None and len(fetched) > max_rows
        if truncated:
            fetched = fetched[:max_rows]
        return QueryRows(
            [_row_to_dict(description, row) for row in fetched],
            truncated=truncated,
        )

    def close(self) -> None:
        self.conn.close()


def _takes_time_zone(query: Any) -> bool:
    """Whether a ``Database.query`` takes ``time_zone=`` (one swapped in may predate it)."""
    try:
        return "time_zone" in inspect.signature(query).parameters
    except (TypeError, ValueError):
        return False


_INTERRUPT_RETRY_SECONDS = 0.05


class DuckDBAdapter(WarehouseAdapter):
    engine = "duckdb"
    supports_statement_timeout = True
    supports_parameters = True

    def __init__(self, db_path: str, *, confine_to: str | os.PathLike[str] = ""):
        """Open ``db_path`` read-only; ``confine_to`` limits file access to that directory.

        See :mod:`semantic_rails.db_parts.duckdb_confinement`. A database file
        outside the directory, or a setting DuckDB does not apply, refuses.
        """
        directory = confinement_directory(confine_to) if confine_to else ""
        if directory:
            db_path = require_inside(directory, db_path, option="database path")
        self._db = Database.connect(db_path, read_only=True)
        if directory:
            try:
                confine_duckdb(self._db.conn, directory)
            except BaseException:
                self._db.close()
                raise

    def query_prepared(
        self,
        prepared: PreparedQuery,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[Any] = (),
    ) -> list[dict[str, Any]]:
        """Send slot values through DuckDB's parameter binding, never the SQL text."""
        values = checked_bound_values(prepared, parameters)
        if not values:
            return super().query_prepared(prepared, limits=limits)
        rows = self.query(prepared.sql, limits=limits, parameters=values)
        return restore_column_names(rows, prepared)

    def query(
        self,
        sql: str,
        *,
        limits: dict[str, Any] | None = None,
        parameters: Sequence[ParameterValue] = (),
    ) -> list[dict[str, Any]]:
        timeout_ms = _limit_timeout_milliseconds(limits)
        finished = threading.Event()
        watchdog: threading.Timer | None = None
        extra: dict[str, Any] = {}
        if timeout_ms > 0:
            # DuckDB runs each statement on a cursor of its own, and interrupting
            # the parent connection does not stop it, so the watchdog interrupts
            # this call's cursor and nothing else.
            cursors: list[Any] = []
            extra["on_cursor"] = cursors.append

            def interrupt_until_finished() -> None:
                # An interrupt that lands before the statement starts is lost, so
                # repeat it until the call ends (also covers a cursor made late).
                while not finished.is_set():
                    for cursor in cursors:
                        cursor.interrupt()
                    finished.wait(_INTERRUPT_RETRY_SECONDS)

            watchdog = threading.Timer(timeout_ms / 1_000.0, interrupt_until_finished)
            watchdog.daemon = True
            watchdog.start()
        try:
            zone = session_time_zone(limits)
            if zone and _takes_time_zone(self._db.query):
                extra["time_zone"] = zone
            if sink := (limits or {}).get("export_sink"):
                cursor = self._db.conn.cursor()
                try:
                    if timeout_ms > 0:
                        cursors.append(cursor)
                    set_duckdb_time_zone(cursor, zone)
                    sink.duckdb(cursor, sql, parameters)
                    return []
                finally:
                    cursor.close()
            rows = self._db.query(sql, parameters, max_rows=_limit_max_rows(limits), **extra)
            return _clip_rows(rows, limits)
        except SemanticLayerError:
            raise
        except Exception as exc:
            raise query_execution_error({"engine": self.engine, "sql_redacted": True}) from exc
        finally:
            finished.set()
            if watchdog is not None:
                watchdog.cancel()
                # Ensure a callback that won the cancellation race has
                # finished before this call returns.
                watchdog.join()

    def close(self) -> None:
        self._db.close()


def create_duckdb_adapter(
    package: AdapterTarget, *, db_path: str = "", confine_to: str | os.PathLike[str] = ""
) -> WarehouseAdapter:
    """Registry entry point for the duckdb warehouse (see dialects.py)."""
    if not db_path:
        raise SemanticLayerError("INVALID_CONFIG", "DuckDB adapter requires a database path")
    return DuckDBAdapter(db_path, confine_to=confine_to)


def create_warehouse_adapter(
    package: AdapterTarget, *, db_path: str = "", confine_to: str | os.PathLike[str] = ""
) -> WarehouseAdapter:
    """Build the execution adapter for a package's warehouse.

    Fully registry-driven: each :class:`~semantic_rails.dialects.WarehouseConnectorSpec`
    names its adapter factory as a ``"module:callable"`` entry point,
    resolved lazily here so optional drivers are only imported for the
    warehouse actually in use. Adding a new warehouse requires no edit
    to this function.

    ``confine_to`` reaches only a factory that takes it (DuckDB and DuckLake);
    for any other warehouse it refuses rather than build an unconfined adapter.
    """
    warehouse = str(package.warehouse or "duckdb").strip().lower() or "duckdb"
    connector = warehouse_connector(warehouse)
    if connector is None:
        supported = ", ".join(supported_warehouses())
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"Unsupported package warehouse '{warehouse}' (supported: {supported})",
        )
    if not connector.adapter:
        raise SemanticLayerError(
            "INVALID_CONFIG", f"Warehouse '{warehouse}' does not have an execution adapter"
        )
    module_name, _, attr = connector.adapter.partition(":")
    try:
        factory = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"Warehouse '{warehouse}' adapter entry point '{connector.adapter}' could not be resolved: {exc}",
        ) from exc
    if confine_to:
        if "confine_to" not in inspect.signature(factory).parameters:
            raise SemanticLayerError(
                "INVALID_CONFIG",
                f"Warehouse '{warehouse}' does not support confining DuckDB file access",
                details={"reason": "duckdb_confinement_unsupported", "warehouse": warehouse},
            )
        return factory(package, db_path=db_path, confine_to=confine_to)
    return factory(package, db_path=db_path)
