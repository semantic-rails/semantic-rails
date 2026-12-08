"""result_fields: a path into a reply's JSON form, and the value or matcher it must meet."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any

from . import bank  # noqa: F401
from . import case_paths as case_model
from .values import deep_equal

MISSING = object()


@dataclass
class FieldDiff:
    path: str
    expected: str
    got: str


def resolve(reply: Any, path: str) -> Any:
    """The value at a path, or MISSING when the path leads nowhere."""
    try:
        return case_model.resolve_path(reply, path)
    except LookupError:
        return MISSING


def why_missing(reply: Any, path: str) -> str:
    try:
        case_model.resolve_path(reply, path)
    except LookupError as error:
        return str(error)
    return ""


def brief(value: Any, limit: int = 300) -> str:
    if value is MISSING:
        return "nothing at this path"
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def is_message_path(path: str) -> bool:
    """True when the path's last step is a key whose name ends in "message" (warehouse_error.message,
    errors[at=time.through].message). A case never compares a message's wording; a $holds on one
    ignores letter case. A quoted map key ("warehouse_error.message") is a key, not a message."""
    try:
        steps = case_model.parse_path(path)
    except ValueError:
        return False
    kind, name = steps[-1]
    return kind == "key" and str(name).endswith("message")


def _holds(field: Any, wanted: list[Any], fold_case: bool = False) -> list[Any]:
    """The entries of wanted the field does not hold. Text holds a piece of text; a list holds a value.
    With fold_case (a message), text is compared without regard to letter case."""
    if isinstance(field, str):
        if fold_case:
            return [w for w in wanted if str(w).casefold() not in field.casefold()]
        return [w for w in wanted if str(w) not in field]
    if isinstance(field, list):
        return [w for w in wanted if not any(deep_equal(w, item) for item in field)]
    return list(wanted)


def _parse_instant(text: Any) -> dt.datetime | None:
    if not isinstance(text, str):
        return None
    try:
        value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=dt.UTC)


def check_field(
    reply: Any, path: str, want: Any, clock: tuple[dt.datetime, dt.datetime] | None = None
) -> FieldDiff | None:
    """None when the field meets what the case asks; otherwise what was expected and what was got."""
    got = resolve(reply, path)
    matcher = None
    if isinstance(want, dict):
        marks = [key for key in want if isinstance(key, str) and key.startswith("$")]
        matcher = marks[0] if len(marks) == 1 else None

    if matcher is None:
        if got is MISSING:
            return FieldDiff(
                path, brief(want), "nothing at this path (" + why_missing(reply, path) + ")"
            )
        return None if deep_equal(want, got) else FieldDiff(path, brief(want), brief(got))

    arg = want[matcher]
    if matcher == "$absent":
        return None if got is MISSING else FieldDiff(path, "no such key in the reply", brief(got))
    if matcher == "$present":
        there = got is not MISSING and got is not None
        if there == bool(arg):
            return None
        return FieldDiff(
            path,
            "something that is not null" if arg else "null, or nothing at this path",
            brief(got),
        )
    if got is MISSING:
        return FieldDiff(
            path, brief(want), "nothing at this path (" + why_missing(reply, path) + ")"
        )
    if matcher == "$from_fact":
        if "value" not in want:
            return FieldDiff(
                path, f"the value of fact {arg!r}", "the case holds no frozen value for it"
            )
        return (
            None
            if deep_equal(want["value"], got)
            else FieldDiff(path, f"{brief(want['value'])} (fact {arg})", brief(got))
        )
    if matcher == "$holds":
        fold = is_message_path(path)
        lacking = _holds(got, list(arg), fold_case=fold)
        said = f"holds each of {brief(arg)}" + (" (letter case ignored: a message)" if fold else "")
        return (
            None if not lacking else FieldDiff(path, said, f"{brief(got)} (lacks {brief(lacking)})")
        )
    if matcher == "$holds_only":
        if not isinstance(got, list):
            return FieldDiff(path, f"a list with exactly {brief(arg)}, in any order", brief(got))
        lacking = _holds(got, list(arg))
        extra = [item for item in got if not any(deep_equal(w, item) for w in arg)]
        if lacking or extra or len(got) != len(arg):
            return FieldDiff(path, f"a list with exactly {brief(arg)}, in any order", brief(got))
        return None
    if matcher == "$count":
        if isinstance(got, list) and len(got) == arg:
            return None
        size = f"{len(got)} entries: " if isinstance(got, list) else ""
        return FieldDiff(path, f"a list with {arg} entries", size + brief(got))
    if matcher == "$one_of":
        return (
            None
            if any(deep_equal(option, got) for option in arg)
            else FieldDiff(path, f"one of {brief(arg)}", brief(got))
        )
    if matcher == "$same_as":
        other = resolve(reply, arg)
        if other is MISSING:
            return FieldDiff(path, f"the same as {arg}", f"nothing at {arg}")
        return (
            None
            if deep_equal(other, got)
            else FieldDiff(path, f"the same as {arg}: {brief(other)}", brief(got))
        )
    if matcher == "$holds_none":
        if not isinstance(got, (list, str)):
            return FieldDiff(path, f"a list holding none of {brief(arg)}", brief(got))
        found = [w for w in arg if w not in _holds(got, [w])]
        return (
            None
            if not found
            else FieldDiff(
                path, f"holds none of {brief(arg)}", f"{brief(got)} (holds {brief(found)})"
            )
        )
    if matcher == "$keys":
        if not isinstance(got, dict):
            return FieldDiff(path, f"a map with exactly the keys {brief(arg)}", brief(got))
        if set(got) == set(arg):
            return None
        return FieldDiff(
            path, f"a map with exactly the keys {brief(arg)}", f"keys {brief(sorted(got))}"
        )
    if matcher == "$revision_of":
        source = resolve(reply, arg)
        if not isinstance(source, str) or not source.startswith("sha256:"):
            return FieldDiff(
                path,
                f"the first 12 characters of the hash at {arg}",
                f"nothing usable at {arg}: {brief(source)}",
            )
        wanted = source[len("sha256:") :][:12]
        return (
            None
            if got == wanted
            else FieldDiff(path, f"{wanted!r} (the first 12 characters of {arg})", brief(got))
        )
    if matcher == "$between_runner_clock":
        moment = _parse_instant(got)
        if clock is None or moment is None:
            return FieldDiff(
                path, "a moment between the runner's clock before and after the call", brief(got)
            )
        before, after = clock
        inside = before <= moment <= after
        if inside == bool(arg):
            return None
        return FieldDiff(
            path,
            f"a moment between {before.isoformat()} and {after.isoformat()} (the runner's clock "
            "before and after the call)",
            brief(got),
        )
    return FieldDiff(path, f"a matcher the runner knows, not {matcher}", brief(got))


def without(reply: Any, paths: list[str]) -> Any:
    """A copy of a reply with some paths taken out. A path is dotted keys; "[]" after a key means
    every entry of that list (routing[].to_set_one)."""
    import copy

    out = copy.deepcopy(reply)
    for path in paths:
        _remove(out, path.split("."))
    return out


def _remove(node: Any, parts: list[str]) -> None:
    if node is None or not parts:
        return
    head, rest = parts[0], parts[1:]
    every = head.endswith("[]")
    key = head[:-2] if every else head
    if not isinstance(node, dict) or key not in node:
        return
    if every:
        for entry in node[key] or []:
            if rest:
                _remove(entry, rest)
        if not rest:
            node.pop(key, None)
        return
    if not rest:
        node.pop(key, None)
    else:
        _remove(node[key], rest)
