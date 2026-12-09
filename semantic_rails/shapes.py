"""semantic_rails.shapes: the two base classes of every public type, and the names several modules
share.

`ColumnName` is a warehouse column, which keeps its own spelling. Types only.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    SerializerFunctionWrapHandler,
    StringConstraints,
    model_serializer,
)


class Shape(BaseModel):
    """A value accepted or returned by the public API."""

    model_config = ConfigDict(extra="forbid", frozen=True, serialize_by_alias=True)


class DeclaredMetadata(Shape):
    """A reply's record that carries what a package may declare about a definition: its owners
    and its display label. A key is written only when it has a value, so a reply for a package
    that declares none is, key for key, the reply it was before these keys existed. Read back,
    a key left out is null."""

    _DECLARED: ClassVar[tuple[str, ...]] = ("business_owner", "technical_owner", "label")

    @model_serializer(mode="wrap")
    def _written_when_set(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for key in self._DECLARED:
            if key in data and data[key] is None:
                del data[key]
        return data


class StrictShape(Shape):
    """A package file, and the call: also strict, so a value of the wrong type is refused."""

    model_config = ConfigDict(strict=True)


Verdict = Literal[
    "defined", "composed", "more_than_one_meaning", "not_available", "invalid_request", "failed"
]
Reason = Literal[
    "not_defined", "raw_column", "forbidden_by_rule", "unsupported", "no_route", "not_permitted"
]
Grain = Literal["day", "week", "month", "quarter", "year"]
Gaps = Literal["none", "carry_forward"]
Empty = Literal["blank", "zero"]  # what a measure reads where no row of its matched
Warehouse = Literal[
    "duckdb",
    "snowflake",
    "postgres",
    "bigquery",
    "databricks",
    "motherduck",
    "ducklake",
    "athena",
    "clickhouse",
]
Name = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
ColumnName = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
]  # a warehouse column
OneLine = Annotated[str, StringConstraints(max_length=500)]
Cell = str | int | float | bool | None  # one value in rows
MeasureClass = Literal[
    "event_count", "additive_flow", "snapshot", "intensive", "distinct", "non_additive"
]
Operation = Literal[
    "sum",
    "avg",
    "min",
    "max",
    "median",
    "percentile",
    "previous",
    "ytd",
    "qtd",
    "mtd",
    "running",
    "rolling",
    "share",
    "conversion",
]
