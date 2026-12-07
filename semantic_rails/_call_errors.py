"""semantic_rails._call_errors: the call's table of the translator, private to the public boundary.

Says what is refused in a call, and the fix each refusal names, for the faults Pydantic finds on
`Call`, by these rules for the translator: each error becomes one `CallError` by its type and its
place; a validator's own fault passes through with its `problem` and `fix`; one entry for a union
value of neither shape; Pydantic's sentence is never read; a type the table lacks raises
`UntranslatedError`. The table is private; it lets `query` answer a call that is not valid against
the `Call` model.
"""

from __future__ import annotations

import difflib
from typing import Any

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from semantic_rails.findings import UntranslatedError
from semantic_rails.refusal import CallError

CALL_KEYS = (
    "metrics",
    "by",
    "where",
    "for",
    "having",
    "time",
    "order",
    "limit",
    "offset",
    "dry_run",
)
TIME_KEYS = ("from", "to", "grain", "clock", "fill", "now")
GRAIN_WORDS = ("day", "week", "month", "quarter", "year")

# The arguments of query() a caller may send inside the call by mistake.
_ARGUMENTS = ("connection", "caller_view", "timeout_s", "query_tag")
# None of these is a key of the call, and an agent cannot pass an argument
# of query(), so the fix names none; whoever runs the engine, an operator or an embedder, sets
# them. One wording for all four.
_ARGUMENT_FIX = "leave it out of the call: it is set by whoever runs the engine, not by the call"
# 0.3.8's spellings of a key the call still has ("group_by -> by").
_OLD_KEYS = {
    "select": "metrics",
    "measures": "metrics",
    "group_by": "by",
    "dimensions": "by",
    "filters": "where",
    "filter": "where",
    "order_by": "order",
}
# The two shapes of one entry of metrics, as Pydantic labels the branches of the union.
_METRIC_SHAPES = ("str", "dict[str,str]")
_PERIOD_FORMS = "2026, 2026-Q1, 2026-06 or 2026-06-30; a week is written as its first day"

Place = tuple[str | int, ...]


def call_errors(error: ValidationError) -> list[CallError]:
    """Every fault of a call that failed `Call.model_validate`, one entry each, in Pydantic's order.

    Raises UntranslatedError for an error type the table lacks.
    """
    details = error.errors(include_url=False)
    inside = _metric_entries_with_inner_faults(details)
    seen_union: set[Place] = set()
    errors: list[CallError] = []
    for detail in details:
        loc = tuple(detail["loc"])
        if _is_metric_branch(loc):
            entry = loc[:2]
            if entry in inside:
                if len(loc) == 3:  # the other shape's error at the entry's own place is dropped
                    continue
                loc = entry + loc[3:]
            else:  # of neither shape: one entry for the place, naming both shapes
                if entry not in seen_union:
                    seen_union.add(entry)
                    errors.append(_metric_of_neither_shape(entry))
                continue
        errors.append(_translate(detail, _place(loc)))
    return errors


def _is_metric_branch(loc: Place) -> bool:
    return (
        len(loc) >= 3
        and loc[0] == "metrics"
        and isinstance(loc[1], int)
        and loc[2] in _METRIC_SHAPES
    )


def _metric_entries_with_inner_faults(details: list[ErrorDetails]) -> set[Place]:
    """The entries of metrics that are of one shape and have faults inside it."""
    return {
        tuple(d["loc"])[:2]
        for d in details
        if _is_metric_branch(tuple(d["loc"])) and len(d["loc"]) > 3
    }


def _place(loc: Place) -> Place:
    """The place in the call: Pydantic's `[key]` mark is not a key of the document."""
    return tuple(part for part in loc if part != "[key]")


def at_of(place: Place) -> str:
    """A path into the call, with dots and a zero-based index in brackets: time.through, where[0]."""
    text = ""
    for part in place:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


def _metric_of_neither_shape(entry: Place) -> CallError:
    return CallError(
        at=at_of(entry),
        problem=f"{at_of(entry)} is neither a defined name nor a composition.",
        fix='write a defined name, such as "emails_sent", or one {"<new name>": "<formula>"}',
    )


def _translate(detail: ErrorDetails, place: Place) -> CallError:
    context: dict[str, Any] = dict(detail.get("ctx") or {})
    if "problem" in context and "fix" in context:  # a validator's own fault passes through
        return CallError(at=at_of(place), problem=str(context["problem"]), fix=str(context["fix"]))
    kind = detail["type"]
    at = at_of(place)
    if kind == "invalid_key":  # a key that is not a string, in a mapping given from Python
        place = (*place[:-1], str(place[-1]))
        at = at_of(place)
    if kind in ("extra_forbidden", "invalid_key"):
        return CallError(
            at=at, problem=f"{at} is not a key of the call.", fix=_unknown_key_fix(place)
        )
    if kind == "literal_error":
        return CallError(
            at=at, problem=f"{at} is not one of its accepted words.", fix=_word_fix(place)
        )
    if kind == "greater_than_equal":
        least = 1 if place == ("limit",) else 0
        return CallError(
            at=at,
            problem=f"{at} is below {least}.",
            fix=f'send a whole number of {least} or more: "{at}": {50 if least else 0}',
        )
    if kind in _WRONG_TYPE:
        return CallError(at=at, problem=f"{at} {_WRONG_TYPE[kind]}.", fix=_type_fix(kind, place))
    raise _untranslated(kind, place)


def _untranslated(kind: str, place: Place) -> UntranslatedError:
    """The failure for a type the table lacks: its type and place, never Pydantic's sentence."""
    error = UntranslatedError(kind, place)
    error.type = kind
    error.loc = place
    return error


# A value of the wrong type, by Pydantic's error type: what the value is not.
_WRONG_TYPE = {
    "list_type": "takes a list",
    "string_type": "takes a string",
    "int_type": "takes a whole number",
    "bool_type": "takes true or false",
    "model_type": "takes an object",
    "dict_type": "takes an object",
}


def _unknown_key_fix(place: Place) -> str:
    key = str(place[-1])
    if len(place) == 2 and place[0] == "time":
        if key in ("through", "end"):
            return 'write "to"; both ends are included'
        if key == "start":
            return 'write "from"'
        near = _nearest(key, TIME_KEYS)
        return f'write "{near}"' if near else "the keys of time: " + ", ".join(TIME_KEYS)
    if key == "routes":
        return "write the prefix in by or where: campaign.account.plan"
    if key == "totals":
        return "leave it out: each value column of the reply carries its own total"
    if key in _ARGUMENTS:
        return _ARGUMENT_FIX
    near = _OLD_KEYS.get(key) or _nearest(key, CALL_KEYS)
    return f'write "{near}"' if near else "the keys of a call: " + ", ".join(CALL_KEYS)


def _nearest(key: str, keys: tuple[str, ...]) -> str | None:
    close = difflib.get_close_matches(key, keys, n=1, cutoff=0.75)
    return close[0] if close else None


def _word_fix(place: Place) -> str:
    if place == ("time", "fill"):
        return 'write "fill": "none" or "fill": "zero"'
    if place == ("time", "grain"):
        return "write one of the grain words: " + ", ".join(GRAIN_WORDS)
    raise _untranslated("literal_error", place)


def _type_fix(kind: str, place: Place) -> str:
    key = place[0]
    if kind == "list_type":
        return f'wrap it in a list: "{key}": [...]'
    if kind in ("model_type", "dict_type"):
        return 'write time as an object, such as {"from": "2026-01", "to": "2026-06"}'
    if kind == "int_type":
        return f'write a whole number, such as "{key}": {50 if key == "limit" else 0}'
    if kind == "bool_type":
        return f'write "{key}": true or "{key}": false'
    return _string_fix(place)


def _string_fix(place: Place) -> str:
    if place[:1] == ("metrics",) and len(place) == 3:  # the formula of a composition
        return 'write the formula as one string, such as "emails_sent / sending_accounts"'
    if place[:1] == ("time",) and len(place) == 2:
        field = place[1]
        if field in ("from", "to"):
            return "write a period literal: " + _PERIOD_FORMS
        if field == "now":
            return "write now as 2026-07-01T00:00:00Z or 2026-07-01"
        if field == "clock":
            return "write a clock by its own name, such as sent_at"
    examples = {
        "metrics": '"emails_sent"',
        "by": '"account.plan"',
        "where": "\"campaign.channel = 'newsletter'\"",
        "for": '"account with sms_sent > 1"',
        "having": '"emails_sent > 100"',
        "order": '"emails_sent desc"',
    }
    example = examples.get(str(place[0]))
    return (
        f"write each entry as one string, such as {example}" if example else "write it as a string"
    )
