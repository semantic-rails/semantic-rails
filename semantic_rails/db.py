"""The adapter of a DuckDB file, and :class:`Database`, the connection it reads through.

The other warehouses' adapters and the interface they all meet are in `db_parts/`;
`_connection_adapters.py` opens each.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from .db_parts.base import (
    QueryRows,
    WarehouseAdapter,
    _clip_rows,
    _limit_max_rows,
    _limit_timeout_milliseconds,
    restore_column_names,
)
from .db_parts.common import materialized_duckdb_result, session_time_zone, set_duckdb_time_zone
from .errors import SemanticLayerError, query_execution_error
from .sql_preparation import (
    ParameterValue,
    PreparedQuery,
    checked_bound_values,
)

__all__ = ["Database", "DuckDBAdapter"]


def _row_to_dict(description: Any, row: Any) -> dict[str, Any]:
    return {col[0]: row[idx] for idx, col in enumerate(description)}


@dataclass
class Database:
    conn: Any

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
        set_duckdb_time_zone(cur, time_zone)
        description, fetched = materialized_duckdb_result(cur, sql, params, max_rows=max_rows)
        truncated = max_rows is not None and len(fetched) > max_rows
        if truncated:
            fetched = fetched[:max_rows]
        return QueryRows(
            [_row_to_dict(description, row) for row in fetched],
            truncated=truncated,
        )

    def close(self) -> None:
        self.conn.close()


_INTERRUPT_RETRY_SECONDS = 0.05


class DuckDBAdapter(WarehouseAdapter):
    engine = "duckdb"
    supports_statement_timeout = True
    supports_parameters = True
    _db: Database  # set by the class of `_connection_adapters.py` that opens the file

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
            rows = self._db.query(
                sql, parameters, max_rows=_limit_max_rows(limits), time_zone=zone, **extra
            )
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
