"""Warehouse-adapter base class and limits contract.

Defines :class:`WarehouseAdapter` — the abstract interface every
warehouse adapter implements — and the helpers that translate the
``limits`` dict (``statement_timeout_ms``, ``max_rows``) into adapter
actions. Lives under :mod:`semantic_rails.db_parts` so both
:mod:`semantic_rails.db` (DuckDB) and
:mod:`semantic_rails.db_parts.snowflake` (Snowflake) can implement
the contract without a circular import. The public surface is
re-exported through :mod:`semantic_rails.db`.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from ..sql_preparation import PreparedQuery, parameters_denied


@runtime_checkable
class ConnectionCredentialProvider(Protocol):
    """Host-owned provider for in-memory warehouse credentials.

    Implementations are normally bound to one vault/repository lookup and
    return credentials only when an adapter first connects. Values never need
    to enter package YAML, process environment variables, or temporary files.
    Engines pass only non-secret connection identity metadata to the provider.
    """

    def credentials_for(
        self,
        *,
        warehouse: str,
        connection_kind: str,
        connection_name: str,
    ) -> Mapping[str, Any]: ...

    # Providers that retain revealed values may additionally implement
    # ``clear()``. Adapters call it best-effort from ``close()`` before
    # dropping their provider reference; it is intentionally optional so a
    # provider can fetch ephemeral credentials on every call without keeping
    # mutable secret state.


class QueryRows(list[dict[str, Any]]):
    """Result rows with an exact signal that the adapter stopped early."""

    def __init__(self, rows=(), *, truncated: bool = False):
        super().__init__(rows)
        self.truncated = bool(truncated)


class WarehouseAdapter(ABC):
    engine: str
    # Whether this adapter actually honors `limits.statement_timeout_ms`
    # at the database boundary. Adapters that can't enforce timeouts at
    # the warehouse level set this to False; the runtime surfaces a
    # `warnings` entry so the caller learns the limit was best-effort.
    # Defaults to False — adapters that can enforce timeouts must
    # explicitly opt in.
    supports_statement_timeout: bool = False
    # Whether ``query_prepared`` accepts ``parameters=`` and sends those values
    # to the driver separately from the SQL. Every other adapter denies a
    # statement with parameter slots before reaching its driver.
    supports_parameters: bool = False
    # The connection is one call's own and closes with the call, so a statement's time zone and
    # timeout may stay set: the next statement sends only what differs, and nothing is put back.
    # False for an adapter its maker may go on using: each statement leaves the session's
    # settings as it found them.
    one_call: bool = False

    @abstractmethod
    def query(self, sql: str, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Execute SQL and return rows.

        `limits` is an optional dict with these recognized keys:

        - `statement_timeout_ms` — abort the query after N ms (best-effort
          per adapter; check `supports_statement_timeout`)
        - `max_rows` — fetch at most N+1 rows where the driver supports
          bounded cursor reads, return N, and mark truncation

        Per-adapter enforcement is best-effort; backends that don't
        support a given knob ignore it.
        """
        raise NotImplementedError

    def query_prepared(
        self, prepared: PreparedQuery, *, limits: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Execute a compiled statement through `query`, which every adapter defines.

        Built-in adapters with SQL compatibility rules override this method to
        send the prepared SQL directly to their driver without rewriting it.
        """
        reject_parameters(prepared, self)
        rows = _clip_rows(query_with_limits(self, prepared.sql, limits=limits), limits)
        return restore_column_names(rows, prepared)

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


def reject_parameters(prepared: PreparedQuery, adapter: Any) -> None:
    """Deny a parameterized statement on a path that has no separate value binding."""
    if prepared.parameters:
        raise parameters_denied(
            "parameters_unsupported", engine=str(getattr(adapter, "engine", "") or "")
        )


def query_with_limits(
    adapter: Any, sql: str, *, limits: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Preserve query(sql) integrations while forwarding limits where supported."""
    parameters: Mapping[str, inspect.Parameter]
    try:
        parameters = inspect.signature(adapter.query).parameters
    except (TypeError, ValueError):
        parameters = {}
    accepts_limits = "limits" in parameters or any(
        item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters.values()
    )
    rows = adapter.query(sql, limits=limits) if accepts_limits else adapter.query(sql)
    return rows if isinstance(rows, list) else list(rows)


def _clip_rows(rows: list[dict[str, Any]], limits: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not limits:
        return rows
    cap = _limit_max_rows(limits)
    if cap is None:
        return rows
    if len(rows) <= cap:
        return rows
    return QueryRows(rows[:cap], truncated=True)


def _limit_max_rows(limits: dict[str, Any] | None) -> int | None:
    if not limits or not limits.get("max_rows"):
        return None
    try:
        cap = int(limits["max_rows"])
    except (TypeError, ValueError):
        return None
    return cap if cap >= 0 else None


def _limit_timeout_seconds(limits: dict[str, Any] | None) -> int:
    ms = _limit_timeout_milliseconds(limits)
    if ms <= 0:
        return 0
    return max(1, (ms + 999) // 1000)


def _limit_timeout_milliseconds(limits: dict[str, Any] | None) -> int:
    if not limits:
        return 0
    raw = limits.get("statement_timeout_ms")
    if raw is None:
        return 0
    try:
        ms = int(raw)
    except (TypeError, ValueError):
        return 0
    if ms <= 0:
        return 0
    return ms


def restore_column_names(
    rows: list[dict[str, Any]], prepared: PreparedQuery
) -> list[dict[str, Any]]:
    """Restore semantic aliases without losing a bounded fetch's truncation flag."""
    if not prepared.column_mapping:
        return rows
    names = dict(prepared.column_mapping)
    return QueryRows(
        [{names.get(key, key): value for key, value in row.items()} for row in rows],
        truncated=bool(getattr(rows, "truncated", False)),
    )
