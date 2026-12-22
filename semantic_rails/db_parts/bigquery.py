"""BigQuery warehouse adapter (``bigquery_native``).

``google-cloud-bigquery`` is not a PEP 249 driver, so this adapter
implements :class:`WarehouseAdapter` directly while reusing the shared
helpers in :mod:`semantic_rails.db_parts.common` (option normalization,
env indirection, lazy driver import, bounded/redacted errors) and the
``limits`` helpers in :mod:`semantic_rails.db_parts.base`.

Connection contract:

- Credentials come from ``credentials_file`` / ``credentials_file_env``
  (service-account JSON) when given, otherwise Application Default
  Credentials (``GOOGLE_APPLICATION_CREDENTIALS`` / gcloud auth).
- The project comes from ``project`` / ``project_env`` (falling back to
  the ADC default project).
- Every query runs with ``QueryJobConfig(default_dataset=
  "<project>.<dataset>")`` so unqualified table names (``jaffle_order``)
  resolve inside the configured dataset.
- Every query runs with the connection property ``time_zone`` ``UTC``. The
  dialect writes the package's zone into the SQL and reads a ``DATETIME`` as
  UTC through ``CAST(x AS TIMESTAMP)``, which takes the job's default zone.
  That is UTC unless the project or the organization has another
  (docs.cloud.google.com/bigquery/docs/default-configuration). It is a
  property of the job and makes no session.
- ``limits.statement_timeout_ms`` maps to ``QueryJobConfig
  .job_timeout_ms`` — BigQuery's native job timeout: the service
  attempts to stop the job server-side once the timeout elapses.
"""

from __future__ import annotations

from contextlib import suppress
from itertools import islice
from typing import Any

from ..dialects import BIGQUERY_CONNECTION_OPTIONS, dialect_for_warehouse
from ..errors import SemanticLayerError, query_execution_error
from ..sql_preparation import PreparedQuery
from .base import (
    WarehouseAdapter,
    _clip_rows,
    _limit_timeout_seconds,
    reject_parameters,
    restore_column_names,
)
from .common import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    client_wait_timeout,
    import_driver,
    normalize_connection_options,
    option_or_env,
    redacted_error_details,
    require_missing_env,
    timeout_option,
)

_ENGINE = "bigquery"
_KIND = "bigquery_native"
_LABEL = "BigQuery"


def _export_type(field: Any, arrow: Any) -> Any:
    name = field.field_type.upper()
    if arrow is None:
        return name
    if name in {"NUMERIC", "BIGNUMERIC"}:
        wide = name == "BIGNUMERIC"
        decimal = arrow.decimal256 if wide else arrow.decimal128
        # NUMERIC(P) has scale zero; unparameterized types use their full scale.
        scale = (field.scale or 0) if field.precision is not None else (38 if wide else 9)
        typ = decimal(field.precision or (76 if wide else 38), scale)
    elif name == "TIMESTAMP":
        typ = arrow.timestamp("us", tz="UTC")
    else:
        aliases = {
            "INTEGER": "int64",
            "FLOAT": "float64",
            "DATE": "date32",
            "DATETIME": "timestamp[us]",
            "TIME": "time64[us]",
            "BYTES": "binary",
        }
        try:
            typ = arrow.type_for_alias(aliases.get(name, name.lower()))
        except ValueError:
            return name
    return arrow.list_(typ) if field.mode == "REPEATED" else typ


class BigQueryNativeAdapter(WarehouseAdapter):
    engine = _ENGINE
    connection_kind = _KIND
    # Honors limits.statement_timeout_ms via QueryJobConfig.job_timeout_ms,
    # BigQuery's server-side job timeout.
    supports_statement_timeout = True

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options = normalize_connection_options(
            _ENGINE, _KIND, options or {}, BIGQUERY_CONNECTION_OPTIONS, label=_LABEL
        )
        self._client: Any = None

    # -- connection -----------------------------------------------------
    def _bigquery(self) -> Any:
        return import_driver(
            "google.cloud.bigquery",
            extra="bigquery",
            engine=self.engine,
            connection_kind=self.connection_kind,
        )

    def _resolve_project(self, missing_env: list[str] | None = None) -> str:
        return option_or_env(self.options, "project", missing_env)

    def _resolve_credentials_file(self, missing_env: list[str] | None = None) -> str:
        return option_or_env(self.options, "credentials_file", missing_env)

    def client(self) -> Any:
        """The lazily created ``google.cloud.bigquery.Client``.

        Public so the integration fixture loader can reuse the same
        connection path for load jobs and dataset creation.
        """
        if self._client is None:
            bigquery = self._bigquery()
            missing_env: list[str] = []
            project = self._resolve_project(missing_env)
            credentials_path = self._resolve_credentials_file(missing_env)
            require_missing_env(
                missing_env,
                engine=self.engine,
                connection_kind=self.connection_kind,
                label=_LABEL,
            )
            kwargs: dict[str, Any] = {}
            if project:
                kwargs["project"] = project
            if self.options.get("location"):
                kwargs["location"] = self.options["location"]
            if credentials_path:
                service_account = import_driver(
                    "google.oauth2.service_account",
                    extra="bigquery",
                    engine=self.engine,
                    connection_kind=self.connection_kind,
                )
                kwargs["credentials"] = service_account.Credentials.from_service_account_file(
                    credentials_path
                )
            # No explicit credentials -> Application Default Credentials
            # (GOOGLE_APPLICATION_CREDENTIALS / gcloud auth).
            self._client = bigquery.Client(**kwargs)
        return self._client

    def default_dataset_id(self) -> str:
        """``project.dataset`` for ``QueryJobConfig.default_dataset``.

        Defaulting the namespace is what lets unqualified table names
        like ``jaffle_order`` resolve. Empty when no dataset option is
        configured.
        """
        dataset = self.options.get("dataset", "")
        if not dataset:
            return ""
        if "." in dataset:
            return dataset
        project = self._resolve_project() or str(getattr(self.client(), "project", "") or "")
        return f"{project}.{dataset}" if project else dataset

    # -- WarehouseAdapter contract ---------------------------------------
    def query(self, sql: str, *, limits: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self.query_prepared(
            dialect_for_warehouse(self.engine).prepare_query(sql), limits=limits
        )

    def query_prepared(
        self, prepared: PreparedQuery, *, limits: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        reject_parameters(prepared, self)
        timeout_s = _limit_timeout_seconds(limits)
        try:
            client = self.client()
            bigquery = self._bigquery()
            job_config = bigquery.QueryJobConfig()
            job_config.connection_properties = [bigquery.ConnectionProperty("time_zone", "UTC")]
            default_dataset = self.default_dataset_id()
            if default_dataset:
                job_config.default_dataset = default_dataset
            connect_timeout = timeout_option(
                self.options,
                "connect_timeout_seconds",
                DEFAULT_CONNECT_TIMEOUT_SECONDS,
                engine=self.engine,
                connection_kind=self.connection_kind,
                label=_LABEL,
            )
            read_timeout = timeout_option(
                self.options,
                "read_timeout_seconds",
                DEFAULT_READ_TIMEOUT_SECONDS,
                engine=self.engine,
                connection_kind=self.connection_kind,
                label=_LABEL,
            )
            read_timeout = client_wait_timeout(read_timeout, timeout_s)
            job_config.job_timeout_ms = (timeout_s or read_timeout) * 1000
            job = client.query(prepared.sql, job_config=job_config, timeout=connect_timeout)
            try:
                if sink := (limits or {}).get("export_sink"):
                    result = job.result(timeout=read_timeout, page_size=sink.chunk_size)
                    sink.describe((f.name, _export_type(f, sink.arrow)) for f in result.schema)
                    row_iter = (tuple(row.values()) for row in result)
                    while chunk := list(islice(row_iter, sink.chunk_size)):
                        sink.write(chunk)
                    return []
                rows = [dict(row.items()) for row in job.result(timeout=read_timeout)]
            except TimeoutError:
                with suppress(Exception):
                    job.cancel(timeout=connect_timeout)
                raise
            return restore_column_names(_clip_rows(rows, limits), prepared)
        except SemanticLayerError:
            raise
        except Exception as exc:
            raise query_execution_error(
                redacted_error_details(self.engine, self.connection_kind, self.options)
            ) from exc

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None


def create_adapter(package: Any, *, db_path: str = "") -> WarehouseAdapter:
    """Registry entry point for the bigquery warehouse (see dialects.py)."""
    kind = str(package.connection.kind or "").strip()
    if kind != _KIND:
        raise SemanticLayerError(
            "INVALID_CONFIG",
            f"Unsupported BigQuery connection kind '{kind}'",
            details={"engine": _ENGINE, "connection_kind": kind},
        )
    return BigQueryNativeAdapter(package.connection.options)
