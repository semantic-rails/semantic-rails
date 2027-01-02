"""How a caller's row-condition parameters are named as placeholders, both ways.

``slots_for(view)`` gives the slots of every entity and parameter of a view; the seam's
``bind_view`` puts them on each ``TableCondition``, and the statement builder lowers ``:name`` only
from them. ``values_for(view, parameters)`` gives the values to bind for one rendered statement, in
the order of its placeholders, each checked by ``sql_preparation.checked_slot_value``.

A slot's attribute is ``rc<i>_<j>``: ``i`` is the entity's place among the view's
``row_conditions`` keys in sorted order, ``j`` the parameter's place among that condition's
``params`` keys in sorted order. Its type is the value's own Python type: ``bool`` is ``boolean``
(tested before ``int``), ``int`` is ``integer``, ``uuid.UUID`` is ``uuid`` and ``str`` is
``string``. A list has one slot per item, ``index`` 0, 1, ...; a single value one slot with no
index. A value 0.4.0 cannot bind (a float, a ``Decimal``, a date or time, a ``str`` with half of a
surrogate pair, a list of ``bool``, a list of mixed types, an empty list) has no slots:
``check_view`` reports it as a fault of the view, and the builder refuses a parameter it finds no
slots for. Neither function puts a value in a message, a log or an error.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, Literal

from semantic_rails.caller_view import CallerView, Value
from semantic_rails.sql_preparation import (
    ParameterSlot,
    ParameterValue,
    checked_slot_value,
    parameters_denied,
)

SlotType = Literal["string", "integer", "boolean", "uuid"]

# Half of a surrogate pair is not UTF-8. A driver refuses it, or sends it as it is, and the
# warehouse then compares with another text.
_NOT_TEXT = re.compile("[\ud800-\udfff]")


def _slot_type(value: object) -> SlotType | None:
    """The slot type of one value, by its own Python type; None for a type 0.4.0 cannot bind."""
    if type(value) is bool:
        return "boolean"
    if type(value) is int:
        return "integer"
    if isinstance(value, uuid.UUID):
        return "uuid"
    if type(value) is str and not _NOT_TEXT.search(value):
        return "string"
    return None


def _attribute(entity_place: int, parameter_place: int) -> str:
    return f"rc{entity_place}_{parameter_place}"


def _slots(attribute: str, value: Value) -> tuple[ParameterSlot, ...]:
    """The slots of one parameter value; empty when 0.4.0 cannot bind it."""
    if isinstance(value, list):
        types = {_slot_type(item) for item in value}
        if len(types) != 1 or None in types or "boolean" in types:
            return ()
        (kind,) = types
        assert kind is not None
        return tuple(ParameterSlot(attribute, kind, index) for index in range(len(value)))
    kind = _slot_type(value)
    return () if kind is None else (ParameterSlot(attribute, kind),)


def slots_for(view: CallerView) -> dict[str, dict[str, tuple[ParameterSlot, ...]]]:
    """Every entity's parameters and their slots: entity -> parameter name -> slots, in
    placeholder order. A parameter 0.4.0 cannot bind maps to an empty tuple."""
    out: dict[str, dict[str, tuple[ParameterSlot, ...]]] = {}
    for i, entity in enumerate(sorted(view.row_conditions)):
        params = view.row_conditions[entity].params
        out[entity] = {
            name: _slots(_attribute(i, j), params[name]) for j, name in enumerate(sorted(params))
        }
    return out


def placed(slots: tuple[ParameterSlot, ...], place: str) -> tuple[ParameterSlot, ...]:
    """The slots of one parameter in one place of a condition: a text may stand beside a column of
    numbers there and beside a column of texts elsewhere (``_comparison_types.beside_numbers``)."""
    if not slots or slots[0].type != "string":
        return slots
    return tuple(replace(slot, place=place) for slot in slots)


def _by_attribute(view: CallerView) -> Mapping[str, Value]:
    found: dict[str, Value] = {}
    for i, entity in enumerate(sorted(view.row_conditions)):
        params = view.row_conditions[entity].params
        for j, name in enumerate(sorted(params)):
            found[_attribute(i, j)] = params[name]
    return found


def _bound_form(value: Any) -> Any:
    """A value as ``checked_slot_value`` takes it: a list as a tuple, a UUID as its text."""
    if isinstance(value, list):
        return tuple(_bound_form(item) for item in value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def written_values(view: CallerView | None, statement: Any) -> dict[str, list[Any]]:
    """The values a type statement's ``written`` stands for, by the result column they are for."""
    slots = list(
        dict.fromkeys(
            value.slot for _, each in statement.written for value in each if hasattr(value, "slot")
        )
    )
    values = {} if view is None else dict(zip(slots, values_for(view, slots), strict=True))
    return {
        name: [values[value.slot] if hasattr(value, "slot") else value.value for value in each]
        for name, each in statement.written
    }


def values_for(view: CallerView, parameters: Sequence[Any]) -> list[ParameterValue]:
    """The values to bind for one rendered statement, one per placeholder, in the order of
    ``parameters`` (its ``ParameterSlot`` list). A slot the view has no value for, or whose type
    the value does not fit, is denied naming the slot's attribute only, never a value."""
    by_attribute = _by_attribute(view)
    # Once for each parameter, not for each slot: a list has a slot for every item.
    bound = {attribute: _bound_form(value) for attribute, value in by_attribute.items()}
    values: list[ParameterValue] = []
    indexes: dict[str, set[int]] = {}
    for slot in parameters:
        if not isinstance(slot, ParameterSlot):
            raise parameters_denied("missing_attribute")
        values.append(checked_slot_value(slot, bound.get(slot.attribute)))
        if slot.index is not None:
            indexes.setdefault(slot.attribute, set()).add(slot.index)
    # A list binds only through slots that cover every item, so no item is dropped (a `not in`
    # list that lost an item would widen what the caller sees). Each index was checked to lie
    # inside its list above, so the indexes cover the list exactly when there are as many.
    for attribute, seen in indexes.items():
        listed = by_attribute[attribute]
        if not isinstance(listed, list) or len(seen) != len(listed):
            raise parameters_denied("parameter_count_mismatch", attribute=attribute)
    return values
