"""How a case names a field of a reply, and the options of an executor a case may ask for."""

from __future__ import annotations

import re
from typing import Any

EXECUTOR_MARK = "$executor"
EXECUTOR_OPTIONS: dict[str, Any] = {
    "supports_parameters": bool,  # the executor's attribute; left out, the attribute is absent
    "raises": (
        "error",
        "timeout",
    ),  # execute raises RuntimeError / TimeoutError and answers nothing
    "returns": (
        "not_rows",
        "rows_without_columns",
        "null_counts",
    ),  # execute returns a number / one row that is an
    # Empty mapping / its rows with every whole number made
    # None
    "message": str,  # the text of the exception that raises: gives
}

# The facts the runner checks on a case of its own accord: a case may say one is not checked on it,
# with the reason.


_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_NAME_RE = re.compile(_NAME)


def _bracket(path: str, pos: int) -> tuple[str, list[tuple[bool, str]], int]:
    """Read one [...] that starts at path[pos] == "[". A double-quoted stretch inside it may hold any
    character but a double quote, brackets, dots, commas and "=" included. Returns the raw inside (for
    messages), the inside as pieces (quoted, text), and the position after the closing bracket."""
    pieces: list[tuple[bool, str]] = []
    i = pos + 1
    plain = ""
    while True:
        if i >= len(path):
            raise ValueError(f"result_fields path {path!r}: a [ at {path[pos:]!r} is never closed")
        ch = path[i]
        if ch == '"':
            close = path.find('"', i + 1)
            if close < 0:
                raise ValueError(
                    f"result_fields path {path!r}: a quote at {path[i:]!r} is never closed"
                )
            if plain:
                pieces.append((False, plain))
                plain = ""
            pieces.append((True, path[i + 1 : close]))
            i = close + 1
        elif ch == "]":
            if plain:
                pieces.append((False, plain))
            return path[pos + 1 : i], pieces, i + 1
        elif ch == "[":
            raise ValueError(
                f"result_fields path {path!r}: a [ inside [...] must be inside double quotes"
            )
        else:
            plain += ch
            i += 1


def _select(path: str, inner: str, pieces: list[tuple[bool, str]]) -> dict[str, str]:
    """[key=value,key=value]: a value may be double-quoted, and then holds commas, brackets and "="."""
    chosen: dict[str, str] = {}
    entries: list[list[tuple[bool, str]]] = [[]]
    for quoted, text in pieces:
        if quoted:
            entries[-1].append((True, text))
            continue
        parts = text.split(",")
        for n, part in enumerate(parts):
            if n:
                entries.append([])
            if part:
                entries[-1].append((False, part))
    for entry in entries:
        if not entry or entry[0][0] or "=" not in entry[0][1]:
            raise ValueError(
                f"result_fields path {path!r}: [{inner}] is not an index, a key=value, or "
                'a "quoted key"'
            )
        key, _, rest = entry[0][1].partition("=")
        key = key.strip()
        if not key:
            raise ValueError(f"result_fields path {path!r}: empty key in [{inner}]")
        tail = entry[1:]
        if rest.strip() and tail:
            raise ValueError(
                f"result_fields path {path!r}: [{inner}]: a value is quoted whole or not at all"
            )
        if tail:
            if len(tail) != 1 or not tail[0][0]:
                raise ValueError(
                    f"result_fields path {path!r}: [{inner}]: a value is quoted whole or not at all"
                )
            value = tail[0][1]
        else:
            value = rest.strip()
        if key in chosen:
            raise ValueError(f"result_fields path {path!r}: key {key!r} twice in [{inner}]")
        chosen[key] = value
    return chosen


def parse_path(path: str) -> list[tuple[str, Any]]:
    """A result_fields path, as steps.

      time.first_day                     a key inside a key
      unmatched[0].rows                  an index into a list
      columns[name=emails_sent].total    the one entry of a list whose key has that value
      unmatched[measure=sms_sent,step=account,case=no_member].rows      several keys
      live.items[check=key_unique,subject.file=models/accounts.yml].status   a key inside the entry
      tables_read["pigeon.accounts"]     a key of a map that holds dots or brackets, in double quotes
      null_reasons["routing[].to_set_one"]   the quoted key may hold brackets and dots too
      items[file="a,b"].status           a [key=value] value may be quoted, to hold commas or brackets

    Returns [("key", name) | ("index", n) | ("select", {key: value}) | ("item", key)]."""
    steps: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(path):
        match = _NAME_RE.match(path, pos)
        if not match:
            raise ValueError(f"result_fields path {path!r}: cannot read it at {path[pos:]!r}")
        steps.append(("key", match.group(0)))
        pos = match.end()
        while pos < len(path) and path[pos] == "[":
            inner, pieces, pos = _bracket(path, pos)
            if len(pieces) == 1 and pieces[0][0]:
                steps.append(("item", pieces[0][1]))
            elif len(pieces) == 1 and re.fullmatch(r"\s*\d+\s*", pieces[0][1]):
                steps.append(("index", int(pieces[0][1])))
            elif any((not quoted) and "=" in text for quoted, text in pieces):
                steps.append(("select", _select(path, inner, pieces)))
            else:
                raise ValueError(
                    f"result_fields path {path!r}: [{inner}] is not an index, a key=value, or "
                    'a "quoted key"'
                )
        if pos < len(path):
            if path[pos] != ".":
                raise ValueError(f"result_fields path {path!r}: expected a dot at {path[pos:]!r}")
            pos += 1
            if pos == len(path):
                raise ValueError(f"result_fields path {path!r}: ends with a dot")
    if not steps:
        raise ValueError("result_fields: an empty path")
    return steps


def _text(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def resolve_path(obj: Any, path: str) -> Any:
    """The value at a path inside a reply's JSON form (model_dump(mode="json")). Raises LookupError when
    the path leads nowhere, or when a [key=value] choice fits no entry or more than one."""
    current = obj
    for kind, what in parse_path(path):
        if kind == "key" or kind == "item":
            if not isinstance(current, dict) or what not in current:
                raise LookupError(f"{path}: no key {what!r}")
            current = current[what]
        elif kind == "index":
            if not isinstance(current, list) or what >= len(current):
                raise LookupError(f"{path}: no entry [{what}]")
            current = current[what]
        else:
            if not isinstance(current, list):
                raise LookupError(f"{path}: {what} is asked of something that is not a list")
            hits = []
            for entry in current:
                ok = True
                for key, value in what.items():
                    inner = entry
                    for part in key.split("."):
                        inner = inner.get(part) if isinstance(inner, dict) else None
                    if _text(inner) != value:
                        ok = False
                        break
                if ok:
                    hits.append(entry)
            if len(hits) != 1:
                raise LookupError(f"{path}: {what} fits {len(hits)} entries, not one")
            current = hits[0]
    return current


def executor_option_problems(options: Any) -> list[str]:
    """What is wrong with the options of connection: {$executor: {...}}, one plain line each."""
    if options is None:
        return []
    if not isinstance(options, dict):
        return [f"{EXECUTOR_MARK} takes a map of options ({{}} for none), not {options!r}"]
    problems: list[str] = []
    for name, value in options.items():
        if name not in EXECUTOR_OPTIONS:
            problems.append(
                f"{EXECUTOR_MARK} has no option {name!r}; it takes {', '.join(sorted(EXECUTOR_OPTIONS))}"
            )
        elif isinstance(EXECUTOR_OPTIONS[name], tuple):
            if value not in EXECUTOR_OPTIONS[name]:
                problems.append(
                    f"{EXECUTOR_MARK} {name}: {value!r} is not one of {', '.join(EXECUTOR_OPTIONS[name])}"
                )
        elif not isinstance(value, EXECUTOR_OPTIONS[name]):
            problems.append(
                f"{EXECUTOR_MARK} {name}: takes a {EXECUTOR_OPTIONS[name].__name__}, not {value!r}"
            )
    if "raises" in options and "returns" in options:
        problems.append(f"{EXECUTOR_MARK}: give raises or returns, not both")
    if "message" in options and "raises" not in options:
        problems.append(
            f"{EXECUTOR_MARK} message: the text of the exception, so it goes with raises"
        )
    return problems
