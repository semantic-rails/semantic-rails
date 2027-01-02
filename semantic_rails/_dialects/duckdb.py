"""SQL dialects for DuckDB, MotherDuck and DuckLake."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCast,
    SqlLiteral,
)
from .base import SqlDialect
from .expressions import PORTABLE_CALL_NAMES
from .mixins import _NestedTimezone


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
