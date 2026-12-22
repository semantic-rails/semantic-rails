"""semantic_rails.refusal: what a refusal carries.

The eight small reply models, and `Refusal`, the one value every refused call is
returned as. Types only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from semantic_rails.shapes import Reason, Shape


class Option(Shape):  # one reading of an ambiguous call
    send: dict[str, Any]  # the part of the call to change, ready to send: {"by": ["owner.country"]}
    means: str  # plain words
    overlapping: bool  # true when a row may stand in more than one group under this reading


class Closest(Shape):
    name: str  # a defined name close to the one asked
    kind: Literal["measure", "metric", "dimension", "attribute", "entity", "role", "clock"]
    # the catalog's kinds
    expr: str | None  # the one-line definition for a measure or metric, else null


class Instead(Shape):
    send: dict[str, Any] | None  # a call fragment; null when the fix is not a change to the call
    means: str


class CallError(Shape):  # one problem in a call or in a caller's view
    at: str  # a path into the call (time.through, where[0]) or an argument's name
    problem: str
    fix: str


class NotPermitted(Shape):
    cause: Literal["hidden_name", "cannot_reach", "no_single_way", "unchecked_read"]
    entity: str | None  # the filtered entity; null for hidden_name and unchecked_read
    names: list[str]  # the names the call wrote that are concerned, in the call's order
    fix: str


class Way(Shape):  # one plain way, as a reply shows it
    send: str | None  # the reference to send for it; null on an "inside <measure>" entry
    chain: list[str]  # entities and roles passed, in order: ["user", "account"]
    steps: list[
        str
    ]  # one per chain entry: "own key", "many to one", "one to one", "role <name>", "any()"


class ByName(Shape):  # a suggested reading
    send: str  # "owner.country", "any(user).country"
    kind: Literal["role", "any"]
    overlapping: bool  # true for any, false for role


class RoutingEntry(Shape):
    measure: str
    entity: str
    asked_by: str  # a by or where reference as written, "for[i]", or "inside <measure>"
    used: str | None  # the way used, as a chain: "user.account"; null when nothing ran
    chosen_by: (
        Literal["own_key", "caller_chain", "package_route", "single_way", "measure_prefix"] | None
    )
    ways: list[Way]
    by_name: list[ByName]
    to_set_one: (
        str | None
    )  # the ready-made graph.yml line; the engine nulls it when sees_sql is false


@dataclass(frozen=True)
class Refusal:  # internal; never leaves the engine
    verdict: Literal["more_than_one_meaning", "not_available", "invalid_request"]
    reason: Reason | None  # with not_available only
    subject: str | None  # the name, reference or expression it is about, as written
    message: str  # one plain sentence; names no table, no hidden name, no value
    options: tuple[Option, ...] = ()
    closest: tuple[Closest, ...] = ()
    instead: tuple[Instead, ...] = ()
    errors: tuple[CallError, ...] = ()
    routing: tuple[RoutingEntry, ...] = ()
    not_permitted: NotPermitted | None = None
    statement_sent: bool = False  # decided only once the warehouse had been asked
