"""Write the verified answer through the selected warehouse adapter, then publish the completed file."""

from __future__ import annotations

import csv
import hashlib
import os
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import Any, Literal

from semantic_rails._answer import _cell, _names, _type_word, bounds_of_any_type, no_bound
from semantic_rails._comparison_types import beside_numbers, probe_problem
from semantic_rails._connection import ConnectionFailed, StatementFailed, opened
from semantic_rails._literal_faults import LiteralFaults
from semantic_rails._view_slots import values_for, written_values
from semantic_rails.call import Call
from semantic_rails.caller_view import CallerView
from semantic_rails.dialects import DuckDbDialect
from semantic_rails.package_model import Package
from semantic_rails.refusal import Refusal
from semantic_rails.renderer import render_statement
from semantic_rails.reports import ExportColumn, ExportReport
from semantic_rails.result import Check, NotMeasured, NotMeasuredReason
from semantic_rails.sql_ast import RenderedStatement, Statement, StatementSet
from semantic_rails.sql_identifiers import quote_identifier

_TIMED_OUT = "The export timed out."


def export(
    package: Package,
    call: Mapping[str, Any] | str,
    to: str | Path,
    *,
    format: Literal["csv", "parquet"] | None = None,
    caller_view: CallerView | None = None,
    connection: Mapping[str, Any] | None = None,
    timeout_s: float | None = None,
    max_rows: int | None = None,
    row_chunk_size: int = 10_000,
) -> ExportReport:
    """Stream a governed answer to a local file. Only an explicit limit caps its rows."""
    from semantic_rails.api import _invalid_argument, _query

    path = Path(to)
    fmt = path.suffix[1:].lower() if format is None else format
    if fmt not in ("csv", "parquet"):
        raise _invalid_argument(
            "Export needs CSV or Parquet.", "pass format or use .csv or .parquet"
        )
    if path.is_dir() or not path.parent.is_dir():
        raise _invalid_argument(
            "Export writes a file in an existing folder.", "name a file in a folder that exists"
        )
    if type(row_chunk_size) is not int or row_chunk_size < 1:
        raise _invalid_argument("row_chunk_size must be positive.", "pass a positive integer")
    if max_rows is not None and (type(max_rows) is not int or max_rows < 0):
        raise _invalid_argument("max_rows must be nonnegative.", "pass a nonnegative integer")
    if connection is not None and not isinstance(connection, Mapping):
        raise _invalid_argument(
            "Export requires a streaming warehouse connection.", "pass connection options"
        )
    started = time.monotonic()
    statement: RenderedStatement | None = None
    type_check: RenderedStatement | None = None
    type_columns: tuple[str, ...] = ()
    typed: Statement | None = None
    computed: RenderedStatement | None = None
    dry_run = False
    faults: LiteralFaults | None = None

    missed: dict[Check, NotMeasuredReason] = {}

    def prepare(
        read: Call,
        built: StatementSet,
        literals: LiteralFaults,
        not_read: dict[Check, NotMeasuredReason],
    ) -> None:
        nonlocal statement, type_check, type_columns, typed, computed, dry_run, faults
        missed.update(not_read)
        dry_run = read.dry_run
        faults = literals
        limits = [read.limit] if "limit" in read.model_fields_set else []
        if max_rows is not None:
            limits.append(max_rows)
        tree = replace(built.answer, limit=min(limits, default=None), offset=read.offset)
        statement = render_statement(tree, package.warehouse)
        for check in built.statements:
            if "comparison_types" in check.purposes:
                type_check = render_statement(check.tree, package.warehouse)
                type_columns = _names(check.tree)
                typed = check
            if "computed_values" in check.purposes:
                computed = render_statement(check.tree, package.warehouse)

    result = _query(
        package,
        call,
        caller_view=caller_view,
        connection=connection,
        timeout_s=timeout_s,
        prepare_export=prepare,
    )
    report = ExportReport(
        verdict=result.verdict,
        reason=result.reason,
        errors=result.errors,
        message=result.message,
        package_revision=package.revision,
        format="csv" if fmt == "csv" else "parquet",
        dry_run=dry_run if statement is not None else result.dry_run,
        sql=statement.sql if statement is not None and result.sql is not None else None,
        columns=[ExportColumn(name=c.name, type=c.type) for c in result.columns],
        not_measured=[NotMeasured(check=check, reason=why) for check, why in missed.items()],
        seconds=time.monotonic() - started,
    )
    if statement is None or dry_run or result.verdict not in ("defined", "composed"):
        return report
    assert faults is not None  # given with the statement

    def refused(refusal: Refusal) -> ExportReport:
        return report.model_copy(
            update=dict(
                verdict=refusal.verdict,
                reason=refusal.reason,
                message=refusal.message,
                errors=list(refusal.errors),
                sql=None,
                seconds=time.monotonic() - started,
            )
        )

    def check_time() -> None:
        if timeout_s is not None and time.monotonic() - started >= timeout_s:
            raise TimeoutError

    left = timeout_s
    if timeout_s is not None and package._loaded.loads is not None:
        left = timeout_s - (time.monotonic() - started)  # reading the covered days took some
        if left <= 0:
            return report.model_copy(update={"verdict": "failed", "message": _TIMED_OUT})
    with ExitStack() as stack:
        sink = _Sink(path, report, row_chunk_size, stack, package.warehouse, check_time)
        try:
            with opened(
                package, connection, timeout_s=left, time_zone=package._loaded.timezone
            ) as conn:
                if conn is None:
                    raise ValueError("no warehouse connection")
                if refusal := faults.before(conn):
                    return refused(refusal)
                if type_check is not None and typed is not None:
                    params = values_for(caller_view, type_check.parameters) if caller_view else ()
                    types = conn.run(
                        type_check, params, purpose="comparison_types", columns=type_columns
                    ).rows
                    problem = probe_problem(types, type_columns, written_values(caller_view, typed))
                    if problem:
                        return refused(problem)
                    conn.numbers = beside_numbers(type_columns, types[0], typed.written)
                if computed is not None:
                    params = values_for(caller_view, computed.parameters) if caller_view else ()
                    conn.run(computed, params, purpose="computed_values")
                bound = values_for(caller_view, statement.parameters) if caller_view else ()
                try:
                    conn.run(statement, bound, purpose="export", export_sink=sink)
                except StatementFailed as failed:
                    if refusal := faults.of_error(conn, failed.error):
                        return refused(refusal)
                    raise
            sink.finish()
            with sink.temp.open("rb") as source:
                digest = hashlib.sha256()
                while block := source.read(1024 * 1024):
                    check_time()
                    digest.update(block)
                size = os.fstat(source.fileno()).st_size
            check_time()
            completed = report.model_copy(
                update=dict(
                    path=str(path),
                    rows=sink.count,
                    bytes=size,
                    seconds=time.monotonic() - started,
                    sha256=digest.hexdigest(),
                    columns=sink.columns,
                    preview=sink.preview,
                )
            )
            sink.temp.replace(path)
            return completed
        except (ConnectionFailed, StatementFailed, ValueError, TimeoutError) as fault:
            if isinstance(fault, StatementFailed) and no_bound(package._loaded, fault.error):
                # Nothing was written yet: the call is exported as a run would write it again.
                left = None if timeout_s is None else timeout_s - (time.monotonic() - started)
                if left is None or left > 0:
                    again = export(
                        bounds_of_any_type(package),
                        call,
                        to,
                        format=format,
                        caller_view=caller_view,
                        connection=connection,
                        timeout_s=left,
                        max_rows=max_rows,
                        row_chunk_size=row_chunk_size,
                    )
                    return again.model_copy(update={"seconds": time.monotonic() - started})
            message = "The dataset could not be exported."
            if isinstance(fault, TimeoutError) or (
                isinstance(fault, (StatementFailed, ConnectionFailed))
                and fault.error.kind == "timeout"
            ):
                message = _TIMED_OUT
            elif caller_view is None and isinstance(fault, (StatementFailed, ConnectionFailed)):
                message = fault.error.message or message
            return report.model_copy(
                update=dict(verdict="failed", message=message, seconds=time.monotonic() - started)
            )


class _Sink:
    def __init__(
        self,
        path: Path,
        report: ExportReport,
        chunk_size: int,
        stack: ExitStack,
        warehouse: str,
        check_time: Callable[[], None],
    ) -> None:
        self.chunk_size = chunk_size
        self.warehouse = warehouse
        self.check_time = check_time
        self.stack = stack
        self.row_groups: Any = None
        self.columns = report.columns
        self.count = 0
        self.preview: list[list[Any]] = []
        self.described = False
        self.names = [c.name for c in self.columns]
        self.writer: Any = None
        self.spool: Any = None
        self.schema: Any = None
        self.arrow: Any = None
        if report.format == "parquet" and warehouse != "duckdb":
            try:
                self.arrow = import_module("pyarrow")
                self.parquet = import_module("pyarrow.parquet")
            except ImportError:
                from semantic_rails.api import _invalid_argument

                raise _invalid_argument(
                    'Parquet on this warehouse needs pyarrow. Use format="csv" or install pyarrow.',
                    'pass format="csv" or install pyarrow',
                ) from None
        with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            self.temp = Path(tmp.name)
        stack.callback(self.temp.unlink, missing_ok=True)
        if report.format == "csv":
            self.text = stack.enter_context(self.temp.open("w", encoding="utf-8", newline=""))  # noqa: SIM115
            self.writer = csv.writer(self.text)
            self.writer.writerow(self.names)

    def describe(self, description: Iterable[Sequence[Any]]) -> None:
        fields = list(description)
        if len(set(c[0] for c in fields)) != len(self.names) or len(fields) != len(self.names):
            raise ValueError("warehouse columns differ from the governed answer")
        self.described = True
        if self.arrow is not None:
            pa = self.arrow
            # A native Arrow descriptor carries the exact type. Drivers reporting
            # SQL names still distinguish an empty date or number from empty text.
            defaults = {
                "integer": pa.int64(),
                "decimal": pa.decimal128(38, 0),
                "float": pa.float64(),
                "boolean": pa.bool_(),
                "date": pa.date32(),
                "timestamp": pa.timestamp("us"),
                "string": pa.string(),
            }
            self.known_types = [
                native
                if isinstance(native, pa.DataType)
                and not isinstance(native, pa.BaseExtensionType)
                and not pa.types.is_interval(native)
                else None
                for _, native, *_ in fields
            ]
            self.empty_types = [
                known
                if known is not None
                else defaults[_type_word(getattr(field[1], "type_name", str(field[1])))]
                for field, known in zip(fields, self.known_types, strict=True)
            ]
            if all(known is not None for known in self.known_types):
                self.schema = pa.schema(list(zip(self.names, self.empty_types, strict=True)))
                self.row_groups = self.stack.enter_context(
                    self.parquet.ParquetWriter(self.temp, self.schema)
                )
            else:
                self.spool = self.stack.enter_context(TemporaryFile(dir=self.temp.parent))  # noqa: SIM115
        self.columns = [
            ExportColumn(name=name, type=str(c[1]))
            for name, c in zip(self.names, fields, strict=True)
        ]

    def cursor(self, cursor: Any) -> None:
        fields = cursor.description
        if self.warehouse == "snowflake":
            names = import_module("snowflake.connector.constants").FIELD_ID_TO_NAME

            def snow_type(field: Sequence[Any]) -> Any:
                kind, pa = names[field[1]], self.arrow
                if kind == "FIXED":
                    p, s = field[4:6]
                    return pa.decimal128(p, s) if pa else f"NUMBER({p},{s})"
                if pa and kind.startswith("TIMESTAMP"):
                    tz = "UTC" if kind.endswith(("_LTZ", "_TZ")) else None
                    return pa.timestamp("ns", tz=tz)
                if pa and kind in {"TIME", "BINARY"}:
                    return pa.time64("ns") if kind == "TIME" else pa.binary()
                return kind

            fields = [(f[0], snow_type(f)) for f in fields]
        self.describe(fields)
        while rows := cursor.fetchmany(self.chunk_size):
            self.write(rows)

    def duckdb(self, cursor: Any, sql: str, values: Sequence[Any]) -> None:
        if self.writer:
            self.cursor(cursor.execute(sql, values))
            return
        # The path is this sink's own temporary file; row condition values stay bound.
        destination = DuckDbDialect().quote_string_literal(str(self.temp))
        # DuckDB writes a 128-bit integer to Parquet as a DOUBLE; a decimal keeps an integer sum.
        kinds = cursor.execute(f"DESCRIBE {sql}", values).fetchall()
        if wide := [quote_identifier(n) for n, kind, *_ in kinds if kind.endswith("HUGEINT")]:
            casts = ", ".join(f"CAST({c} AS DECIMAL(38,0)) AS {c}" for c in wide)
            sql = f"SELECT * REPLACE ({casts}) FROM ({sql})"
        copy = f"COPY ({sql}) TO {destination} (FORMAT PARQUET)"
        self.count = cursor.execute(copy, values).fetchone()[0]
        cursor.execute(
            "SELECT * FROM read_parquet(?, hive_partitioning=false) LIMIT 5", [str(self.temp)]
        )
        self.describe(cursor.description)
        self.preview = [[_cell(v) for v in row] for row in cursor.fetchmany(5)]

    def write(self, rows: Sequence[Sequence[Any]]) -> None:
        for start in range(0, len(rows), self.chunk_size):
            self.check_time()
            chunk = rows[start : start + self.chunk_size]
            self.preview.extend([_cell(v) for v in row] for row in chunk[: 5 - len(self.preview)])
            if self.writer:
                self.writer.writerows(chunk)
            else:
                # Stage bounded Arrow batches. An all-null first batch, or decimals of
                # different precision across batches, cannot fix the file's final schema.
                arrays = [
                    self.arrow.array(
                        [str(v) if isinstance(v, uuid.UUID) else v for v in col],
                        type=self.known_types[i],
                    )
                    for i, col in enumerate(zip(*chunk, strict=True))
                ]
                batch = self.arrow.record_batch(arrays, names=self.names)
                if self.row_groups is not None:
                    self.row_groups.write_batch(batch)
                    self.count += len(chunk)
                    continue
                with self.arrow.ipc.new_stream(self.spool, batch.schema) as stream:
                    stream.write_batch(batch)
                self.schema = (
                    batch.schema
                    if self.schema is None
                    else self.arrow.unify_schemas(
                        [self.schema, batch.schema], promote_options="permissive"
                    )
                )
            self.count += len(chunk)

    def finish(self) -> None:
        if not self.described:
            raise ValueError("the warehouse did not stream the governed answer")
        if self.writer:
            self.text.close()
        elif self.row_groups is not None:
            self.row_groups.close()
        elif self.spool is not None:
            types = (
                self.schema.types
                if self.schema is not None
                else [self.arrow.null()] * len(self.names)
            )
            schema = self.arrow.schema(
                [
                    (name, empty if self.arrow.types.is_null(typ) else typ)
                    for name, typ, empty in zip(self.names, types, self.empty_types, strict=True)
                ]
            )
            end = self.spool.tell()
            self.spool.seek(0)
            with self.parquet.ParquetWriter(self.temp, schema) as writer:
                while self.spool.tell() < end:
                    with self.arrow.ipc.open_stream(self.spool) as reader:
                        for batch in reader:
                            self.check_time()
                            writer.write_batch(batch.cast(schema))
