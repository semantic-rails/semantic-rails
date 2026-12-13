"""semantic_rails._arguments: the checks on the arguments beside a call, private to the public boundary.

Implements the argument checks that need only the arguments' own types and the package's warehouse:
a malformed `connection=` (an unknown key, a value of the wrong type), a `timeout_s` not above zero,
a `query_tag` outside its length or characters. `query` turns each fault into an `errors[]` entry
of an `invalid_request` reply; the other functions raise `ArgumentInvalid`. No fault echoes a value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError

from semantic_rails.package_files import Connection

# Not connection keys, whatever the adapters' option lists hold.
_NOT_CONNECTION_KEYS = frozenset({"schema", "statement_timeout_seconds"})


@dataclass(frozen=True)
class ConnectionFault:
    """One fault of a `connection=` argument. Names the key, never a value."""

    key: str | None  # None when the argument as a whole is not a map
    code: Literal["unknown_key", "bad_value"]
    problem: str
    fix: str


def package_keys(warehouse: str) -> tuple[str, ...]:
    """The keys of the `connection:` map of `package.yml` for a warehouse."""
    if warehouse == "duckdb":
        return ("path", "path_env", "memory_limit")
    return tuple(key for key in adapter_keys(warehouse) if key not in _NOT_CONNECTION_KEYS)


def adapter_keys(warehouse: str) -> tuple[str, ...]:
    """The adapter's option list for a warehouse (`dialects.py`; for Snowflake the union of its
    three)."""
    from semantic_rails.dialects import warehouse_connector

    connector = warehouse_connector(warehouse)
    return connector.connection_options if connector is not None else ()


def argument_keys(warehouse: str) -> tuple[str, ...]:
    """The keys the argument takes: the map's, and a literal `<name>` beside each `<name>_env`."""
    keys = package_keys(warehouse)
    literals = [key.removesuffix("_env") for key in keys if key.endswith("_env")]
    return tuple(dict.fromkeys([*keys, *literals]))


def connection_faults(warehouse: str, connection: object) -> list[ConnectionFault]:
    """Every fault of a `connection=` argument: a key the warehouse does not take, or a value of a
    type the `Connection` model refuses; an argument that is neither a map nor an executor, an
    object with a callable `execute`. An
    executor has no fault of its own here. No fault echoes a value."""
    from semantic_rails._connection_executor import is_executor

    accepted = argument_keys(warehouse)
    accepted_text = ", ".join(accepted) or "none"
    if is_executor(connection):
        return []
    if not isinstance(connection, Mapping):
        return [
            ConnectionFault(
                None,
                "bad_value",
                "connection is neither a map of connection options nor an executor.",
                f"pass a map from option name to value ({warehouse} takes: {accepted_text}), "
                "or an object with a method execute(sql, params)",
            )
        ]
    wrong_type: set[object] = set()
    try:
        Connection.model_validate(dict(connection))
    except ValidationError as error:
        wrong_type = {
            detail["loc"][0] for detail in error.errors(include_url=False) if detail["loc"]
        }
    # each key takes one type: port: "abc" is found here, not by the driver
    wrong_type |= {key for key, value in connection.items() if not takes_value(key, value)}
    from semantic_rails._report_text import visible

    faults: list[ConnectionFault] = []
    for key in connection:
        shown = visible(str(key))  # a key's control characters are not printed raw
        if key not in accepted:
            faults.append(
                ConnectionFault(
                    str(key),
                    "unknown_key",
                    f"connection.{shown} is not a connection option of {warehouse}.",
                    f"use the options {warehouse} takes: {accepted_text}",
                )
            )
        elif key in wrong_type:
            faults.append(
                ConnectionFault(
                    str(key),
                    "bad_value",
                    f"connection.{shown} is not a value of the type it takes.",
                    f"give connection.{shown} as {type_words(key)}",
                )
            )
    return faults


# The type of each connection option of the adapters' lists: a whole number, true
# or false, or text for every other key (a host, a name, a path, an environment variable's name).
_WHOLE_NUMBER_KEYS = frozenset({"port", "connect_timeout_seconds", "read_timeout_seconds"})
_TRUE_FALSE_KEYS = frozenset({"secure", "use_high_precision"})


def takes_value(key: object, value: object) -> bool:
    """Whether a connection option's value is of the type its key takes. A key no warehouse knows
    is judged by the unknown-key rule instead."""
    if key in _WHOLE_NUMBER_KEYS:
        whole = isinstance(value, int) and not isinstance(value, bool)
        return whole and (key != "port" or 1 <= value <= 65535)  # type: ignore[operator]
    if key in _TRUE_FALSE_KEYS:
        return isinstance(value, bool)
    if key == "memory_limit" and isinstance(value, str):
        from semantic_rails._connection_deadline import memory_bytes

        try:
            memory_bytes(value)
        except ValueError:
            return False
    return isinstance(value, str)


def type_words(key: object) -> str:
    """The type a connection option takes, in the words of a fix."""
    if key == "memory_limit":
        return "a positive whole number with MB, GB, MiB or GiB, such as 512MB"
    if key == "port":
        return "a whole number from 1 to 65535"
    if key in _WHOLE_NUMBER_KEYS:
        return "a whole number"
    if key in _TRUE_FALSE_KEYS:
        return "true or false"
    return "text"


# ASCII letters, digits, space and _ - . : = , / ; at most 200.
_QUERY_TAG = re.compile(r"[A-Za-z0-9 _\-.:=,/]{0,200}")


def timeout_fault(timeout_s: object) -> str | None:
    """The problem with a `timeout_s` that is not a number of seconds above zero, or None."""
    if timeout_s is None:
        return None
    if isinstance(timeout_s, int | float) and not isinstance(timeout_s, bool) and timeout_s > 0:
        return None  # NaN is not above zero, so it falls through
    return "timeout_s is not a number of seconds above 0."


def query_tag_fault(query_tag: object) -> str | None:
    """The problem with a `query_tag` outside its length or characters, or None."""
    if query_tag is None or (isinstance(query_tag, str) and _QUERY_TAG.fullmatch(query_tag)):
        return None
    return "query_tag is longer than 200 characters or holds a character it may not."


TIMEOUT_FIX = "give a number of seconds above 0, or leave it out"
QUERY_TAG_FIX = "use at most 200 letters, digits, spaces and _ - . : = , /"
