"""A small SqlExecutor over a dataset's DuckDB file, for the cases.

connection= takes a map of options or an executor: an object with execute(sql, params=()) that returns
a sequence of row mappings, and an optional attribute supports_parameters, read as false when absent.
Given one, the engine opens nothing of its own, runs every statement of the call through execute, in
order, and closes nothing; values go in params and are never in the SQL text.

A case asks for one in place of its connection map:

    args: {connection: {$executor: {supports_parameters: true}}}     it binds
    args: {connection: {$executor: {}}}                              the attribute is absent: it binds nothing

The executor here is what an embedder's pooled connection would be: the dataset's file opened
read-only, in UTC, with the dataset's schema as the search path, which is the session the suite's
own plain SQL runs in. It records every statement it was sent, with its parameters, so the scorer
can hold what a reply cannot show: a dry run calls it never; with supports_parameters not true no
statement that has parameters is sent; and no value of a row condition is in a statement's text. It
wraps a DuckDB file, so such a case is asked on DuckDB only.

    {$executor: {raises: error, message: <text>}}       execute raises RuntimeError(<text>)
    {$executor: {raises: timeout, message: <text>}}     execute raises TimeoutError(<text>)
    {$executor: {returns: not_rows}}                    execute returns a number, not a sequence
    {$executor: {returns: rows_without_columns}}        execute returns one row that is an empty mapping
    {$executor: {returns: null_counts}}                 execute runs the statement and returns its rows with every
                                                        whole number made None: a count that is None, a value the
"""

from __future__ import annotations

import pathlib
from collections.abc import Mapping, Sequence
from typing import Any

from . import bank  # noqa: F401
from . import case_paths as case_model

MARK = case_model.EXECUTOR_MARK
OPTIONS = (
    case_model.EXECUTOR_OPTIONS
)  # every option and the values it takes: one table, the case model's
DEFAULT_MESSAGE = "the suite's executor does not answer"


def asked(spec: Any) -> dict | None:
    """The options of the executor a case's connection asks for, or None when it asks for none."""
    if isinstance(spec, dict) and set(spec) == {MARK}:
        return dict(spec[MARK] or {})
    return None


def option_problems(options: Mapping[str, Any]) -> list[str]:
    """What is wrong with the options of {$executor: {...}}, one plain line each; [] when nothing is."""
    return case_model.executor_option_problems(dict(options))


class DuckDBExecutor:
    """execute(sql, params=()) over one DuckDB file. Not an engine adapter: it knows no dialect."""

    def __init__(self, path: pathlib.Path, schema: str | None, options: Mapping[str, Any]) -> None:
        self._path = str(path)
        self._schema = schema
        self.calls: list[tuple[str, tuple]] = []  # every (sql, params) it was sent, in order
        self.errors: list[str] = []
        faults = option_problems(options)
        if faults:
            raise ValueError("; ".join(faults))
        if "supports_parameters" in options:  # absent: the attribute is not there at all
            self.supports_parameters = bool(options["supports_parameters"])
        self._raises = options.get("raises")  # error | timeout: execute raises, and answers nothing
        self._returns = options.get(
            "returns"
        )  # not_rows | rows_without_columns: what execute returns
        self._message = str(options.get("message") or DEFAULT_MESSAGE)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Sequence[Mapping[str, Any]]:
        import duckdb

        self.calls.append((str(sql), tuple(params)))
        if self._raises == "timeout":
            raise TimeoutError(self._message)
        if self._raises == "error":
            raise RuntimeError(self._message)
        if self._returns == "not_rows":
            return 7  # type: ignore[return-value]  (no sequence of row mappings)
        if self._returns == "rows_without_columns":
            return [{}]  # one row, and it lacks every column the statement names
        con = duckdb.connect(self._path, read_only=True)
        try:
            con.execute("SET TimeZone = 'UTC'")
            if self._schema:
                con.execute(f"SET search_path = '{self._schema}'")
            cursor = con.execute(sql, list(params)) if params else con.execute(sql)
            names = [column[0] for column in cursor.description or []]
            rows = [dict(zip(names, row, strict=False)) for row in cursor.fetchall()]
            if (
                self._returns == "null_counts"
            ):  # every whole number None (a bool is no whole number here)
                rows = [
                    {
                        name: (
                            None
                            if isinstance(value, int) and not isinstance(value, bool)
                            else value
                        )
                        for name, value in row.items()
                    }
                    for row in rows
                ]
            return rows
        except Exception as error:
            self.errors.append(f"{type(error).__name__}: {' '.join(str(error).split())[:300]}")
            raise
        finally:
            con.close()

    def __deepcopy__(self, memo: dict) -> DuckDBExecutor:
        return self  # one recorder, however the runner copies its arguments

    def binds(self) -> bool:
        return getattr(self, "supports_parameters", False) is True
