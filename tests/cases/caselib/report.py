""" "What a failure prints": the case, the tests it holds, the question, the call verbatim, expected
against got, the first difference, a near miss by its label, each differing field by its path, the
case's plain SQL, and the engine's SQL, printed for reading and never compared."""

from __future__ import annotations

import json
import textwrap
from typing import Any

from . import bank
from .calls import Outcome
from .score import Problem, describe_rows, got_verdict

LABEL = 13


def _line(label: str, text: str) -> str:
    if len(label) >= LABEL:
        return f"  {label}   {text}"
    return f"  {label:<{LABEL}}{text}"


def _block(label: str, text: str, limit: int = 60) -> list[str]:
    """A label and a text of several lines, the later lines set under the first."""
    lines = [line.rstrip() for line in str(text).strip("\n").split("\n")]
    if len(lines) > limit:
        lines = lines[:limit] + [f"... {len(lines) - limit} more lines"]
    out = [_line(label, lines[0] if lines else "")]
    out += [" " * (LABEL + 2) + line for line in lines[1:]]
    return out


def _wrapped(label: str, text: str) -> list[str]:
    pieces = textwrap.wrap(" ".join(str(text).split()), width=104) or [""]
    return [_line(label, pieces[0])] + [" " * (LABEL + 2) + piece for piece in pieces[1:]]


def call_text(case: dict, out: Outcome | None) -> list[str]:
    """The call exactly as the runner sent it. No value of a connection is ever printed."""
    kind = case["kind"]
    arguments = dict(out.arguments) if out is not None else {}
    package = (
        out.package_path.rsplit("/", 1)[-1]
        if out is not None and out.package_path
        else case["package"]
    )
    extras = ", ".join(
        f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
        if key != "connection"
        else f"connection: {value}"
        for key, value in arguments.items()
        if key not in ("path", "working folder")
    )
    if kind == "query":
        call = case.get("call")
        sent = call if isinstance(call, str) else json.dumps(call, ensure_ascii=False, default=str)
        lines = _wrapped("call", sent)
        lines += _wrapped(
            "", f"query(<package {package}>, <the call>" + (", " + extras if extras else "") + ")"
        )
        return lines
    # A path the case chose itself is printed as the runner gave it, in words: never the package
    # folder, which was not given.
    given = arguments.get("path")
    if kind == "load":
        shown = (
            given
            if isinstance(given, str) and (case.get("setup") or {}).get("load_path")
            else f"packages/{package}"
        )
        where = f", from {arguments['working folder']}" if "working folder" in arguments else ""
        return [
            _line("call", f"load_package({json.dumps(shown) if shown == '' else shown}){where}")
        ]
    function = {
        "check": "check_package",
        "catalog": "catalog",
        "values": "values",
        "contract": "export_contract",
        "profile": "profile",
    }[kind]
    first = (
        f"packages/{package}"
        if kind in ("check", "contract", "profile")
        else f"<package {package}>"
    )
    if (
        kind in ("check", "contract", "profile")
        and (case.get("setup") or {}).get("load_path")
        and isinstance(given, str)
    ):
        first = json.dumps(given) if given == "" else given
    where = f", from {arguments['working folder']}" if "working folder" in arguments else ""
    return _wrapped("call", f"{function}({first}" + (", " + extras if extras else "") + ")" + where)


def expected_text(case: dict, expect: dict) -> str:
    kind = case["kind"]
    if kind == "query":
        text = str(expect.get("verdict")) + (
            ", " + expect["reason"] if expect.get("reason") else ""
        )
        if expect.get("verdict") in bank.ANSWERED:
            if bank.is_dry(case):
                text += "; no rows (a dry run)"
            elif expect.get("rows") is not None:
                text += "; " + describe_rows(expect["rows"])
        else:
            text += "; no rows"
        return text
    if expect.get("raises"):
        count = len(expect.get("findings") or [])
        return f"raises {expect['raises']}" + (
            f"; {count} finding" + ("" if count == 1 else "s") + " listed"
            if expect.get("findings") is not None
            else ""
        )
    if kind == "load":
        count = len(expect.get("findings") or [])
        return "the package loads; " + (
            "no finding" if not count else f"{count} finding" + ("s" if count > 1 else "")
        )
    parts = []
    if expect.get("rows") is not None:
        parts.append(describe_rows(expect["rows"]))
    if expect.get("findings") is not None:
        parts.append(f"{len(expect['findings'])} findings listed")
    if expect.get("names"):
        parts.append("names listed")
    if expect.get("result_fields"):
        parts.append(f"{len(expect['result_fields'])} result fields")
    return "; ".join(parts) or "a reply"


def got_text(case: dict, out: Outcome) -> str:
    if out.blocked:
        return "the call was not made: " + out.blocked
    if case["kind"] == "query":
        if out.raised is not None:
            return out.raised_line()
        reply = out.reply if isinstance(out.reply, dict) else {}
        return got_verdict(out) + "; " + describe_rows(reply.get("rows"))
    if out.raised is not None:
        name = type(out.raised).__name__
        if out.findings is not None:
            count = len(out.findings)
            return f"raised {name}; {count} finding" + ("" if count == 1 else "s")
        return out.raised_line()
    if case["kind"] == "load":
        count = len(out.findings or [])
        return "the package loaded; " + (
            "no finding" if not count else f"{count} finding" + ("s" if count > 1 else "")
        )
    return f"{out.function}() returned"


def header(status: str, case: dict, warehouse: str, suffix: str = "") -> list[str]:
    lines = [
        f"{status}  {case['id']}{suffix}   group {case['group']}   warehouse {warehouse}   band {case['band']}"
    ]
    lines += _wrapped(
        "tests",
        "; ".join(map(str, case.get("tests") or []))
        + "  ("
        + str(case.get("decided_by", ""))
        + ")",
    )
    lines += _wrapped("question", case.get("question", ""))
    for line in case.get("assumes") or []:
        lines += _wrapped("assumes", line)
    return lines


def sql_lines(case: dict, out: Outcome | None, warehouse: str) -> list[str]:
    lines: list[str] = []
    plain = bank.plain_sql_on(case, warehouse)
    source = str(case.get("source", ""))
    if plain:
        lines += _block("plain SQL", f"-- {source}\n{plain}")
    else:
        lines.append(_line("plain SQL", f"none for this case (its source: {source})"))
        for name, label in (
            ("must_not_return", "must not return"),
            ("near_misses", "near miss"),
            ("options", "reading"),
        ):
            for block in (case.get("expect") or {}).get(name) or []:
                if block.get("sql"):
                    lines += _block(
                        "", f'-- {label}: "{block.get("meaning")}"\n{block["sql"]}', limit=25
                    )
    reply = out.reply if out is not None and isinstance(out.reply, dict) else {}
    engine_sql = reply.get("sql")
    if isinstance(engine_sql, list):
        engine_sql = ";\n".join(map(str, engine_sql))
    if engine_sql:
        lines += _block("engine SQL", "-- printed for reading; never compared\n" + str(engine_sql))
        also = (
            [entry for entry in reply.get("sql_also") or [] if isinstance(entry, dict)]
            if isinstance(reply.get("sql_also"), list)
            else []
        )
        if also:
            lines.append(
                _line("", "also ran: " + ", ".join(str(entry.get("for")) for entry in also))
            )
    elif out is not None and case["kind"] == "query":
        reasons = reply.get("null_reasons") or {}
        why = f" ({reasons['sql']})" if isinstance(reasons, dict) and reasons.get("sql") else ""
        lines.append(_line("engine SQL", "none in the reply" + why))
    return lines


def case_report(
    case: dict, expect: dict, out: Outcome, problems: list[Problem], warehouse: str
) -> str:
    lines = header("FAIL", case, warehouse)
    lines += call_text(case, out)
    lines += _wrapped("expected", expected_text(case, expect))
    lines += _wrapped("got", got_text(case, out))
    said = got_text(case, out)
    for problem in problems:
        if problem.what == "verdict" or (
            problem.what in ("call", "load", "raises") and problem.got in said
        ):
            pass  # the expected and got lines above say it
        elif problem.what in ("near miss", "must not return"):
            lines += _wrapped(problem.what, problem.got)
        elif problem.what == "field" and problem.path:
            lines += _wrapped(
                "field", f"{problem.path}: expected {problem.expected}; got {problem.got}"
            )
        else:
            lines += _wrapped(problem.what, f"expected {problem.expected}; got {problem.got}")
        if problem.note.startswith("first difference"):
            lines += _wrapped("first difference", problem.note[len("first difference") :].strip())
        elif problem.note:
            lines += _wrapped("", problem.note)
    if case["kind"] in ("load", "check") or out.findings:
        for finding in (out.findings or [])[:12]:
            where = (
                f"{finding.get('file')}:{finding.get('line')}"
                if finding.get("line") is not None
                else str(finding.get("file"))
            )
            lines += _wrapped(
                "it found",
                f"{finding.get('code')} ({finding.get('severity')}) at {where}; fix: {finding.get('fix')}",
            )
    lines += sql_lines(case, out, warehouse)
    if case.get("notes"):
        lines += _wrapped("notes", str(case["notes"])[:700])
    return "\n".join(lines)


def fact_report(
    case: dict,
    name: str,
    what: str,
    problems: list[str],
    out: Outcome | None,
    warehouse: str,
    twin: bool = False,
) -> str:
    lines = header("FAIL", case, warehouse, suffix=f"::{name}")
    lines += _wrapped("twin" if twin else "fact", what)
    lines += call_text(case, out)
    for problem in problems:
        lines += _wrapped("found", problem)
    lines += sql_lines(case, out, warehouse)
    return "\n".join(lines)


def one_line(status: str, case: dict, warehouse: str, note: str = "") -> str:
    text = f"{status:<9}{case['id']:<58} group {case['group']:<17} {warehouse}"
    return text + (f"   {note}" if note else "")


def tally_lines(counts: dict[str, int]) -> list[str]:
    order = ["ok", "FAIL", "not here", "part run"]
    shown = [f"{counts[name]} {name}" for name in order if counts.get(name)]
    shown += [f"{value} {name}" for name, value in counts.items() if name not in order and value]
    return ["tally: " + (", ".join(shown) or "no case ran")]


def as_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
