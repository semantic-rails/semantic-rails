"""semantic_rails.caller_view: the caller's view, CallerView and RowCondition.

A caller's view says which names are hidden from the caller, the row condition applied to each
entity, whether shared models are accepted, whether the caller sees SQL, and whether a hidden
name is answered as not permitted or as a name the package does not define.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Literal

from pydantic import (
    Field,
    field_serializer,
)

from semantic_rails.shapes import Shape

Scalar = str | int | float | bool | dt.date | dt.datetime | Decimal | uuid.UUID

Value = Scalar | list[Scalar]  # a list is matched with "in"


class RowCondition(Shape):
    where: str  # a condition over the entity's key and declared attributes,
    # every value written as a named parameter (:region)
    params: dict[str, Value]  # parameter name, without the colon -> value


class CallerView(Shape):
    hidden_names: frozenset[str] = frozenset()  # names as a call writes them
    row_conditions: dict[str, RowCondition] = {}  # entity name -> its condition
    shared: Literal["accept", "none"] = "accept"  # "none": no model counts as shared
    sees_sql: bool = True  # False: the six table-naming fields are withheld
    # the reason a hidden name is refused for: "not_defined" answers it as a name the package
    # does not define. Any other word is refused; written in a dump only when it is not the default
    hidden_as: Literal["not_permitted", "not_defined"] = Field(
        default="not_permitted", exclude_if=lambda value: value == "not_permitted"
    )

    @field_serializer("hidden_names")  # sorted, so the dump
    def _hidden_names_sorted(self, names: frozenset[str]) -> list[str]:  # is deterministic
        return sorted(names)
