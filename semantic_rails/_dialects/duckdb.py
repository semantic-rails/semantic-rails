"""SQL dialects for DuckDB, MotherDuck and DuckLake."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from ..sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCase,
    SqlCaseWhen,
    SqlCast,
    SqlIsNull,
    SqlLiteral,
)
from .base import SqlDialect
from .expressions import PORTABLE_CALL_NAMES
from .mixins import _NestedTimezone


def _text_in_a_case(value: Any) -> Any:
    if isinstance(value, SqlCall) and value.name == "NULLIF":
        return replace(value, args=[_text_in_a_case(value.args[0]), *value.args[1:]])
    if not isinstance(value, SqlCast) or value.type_name != "VARCHAR":
        return value
    return SqlCase([SqlCaseWhen(SqlIsNull(value.expr), SqlLiteral(None))], value)


@dataclass(frozen=True)
class DuckDbDialect(_NestedTimezone, SqlDialect):
    name: str = "duckdb"
    quoted_identifiers_case_sensitive = False
    concat_skips_blank = True
    call_names = PORTABLE_CALL_NAMES | {
        "DATE_PART",
        "DATE_TRUNC",
        "LEFT",
        "RIGHT",
        "JSON_EXTRACT",
        "JSON_EXTRACT_STRING",
        "SPLIT",
        "STRING_SPLIT",
        "STR_SPLIT",
    }

    def row_test(self, test: Any) -> Any:
        # DuckDB 1.5.6 compares the text of a TIMESTAMP WITH TIME ZONE as a time: beside '2026-02',
        # which is no time, no row passes. It leaves a cast in a CASE alone. The type of a column is
        # not known here, so every cast to text that is compared is written so.
        # Remove this method once a fixed DuckDB version is the dependency floor.
        if not isinstance(test, SqlBinary):
            return test
        if test.op in {"AND", "OR"}:
            return replace(test, left=self.row_test(test.left), right=self.row_test(test.right))
        if test.op in {"=", "<>", "<", "<=", ">", ">="}:
            return replace(test, left=_text_in_a_case(test.left), right=_text_in_a_case(test.right))
        return test

    def moves_as_wall_time(self, start: Any) -> Any:
        kind = SqlCast(SqlCall("PG_TYPEOF", [start]), "VARCHAR")
        return SqlBinary(kind, "=", SqlLiteral("date"))


@dataclass(frozen=True)
class MotherDuckDialect(DuckDbDialect):
    """MotherDuck — DuckDB SQL over the ``md:`` cloud transport."""

    name: str = "motherduck"


@dataclass(frozen=True)
class DuckLakeDialect(DuckDbDialect):
    """DuckLake — DuckDB SQL over an attached lakehouse catalog."""

    name: str = "ducklake"
