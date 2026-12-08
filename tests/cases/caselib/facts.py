"""The facts every case is also checked for, without the case saying so."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from typing import Any

from . import bank, lineage
from .calls import Outcome
from .paths import brief
from .score import REFUSALS, Scorer
from .values import as_number, deep_equal


class NotChecked(Exception):
    """This fact cannot be read off this reply. The test is skipped with the reason."""


PROSE_MARKERS = (
    "validation error for",
    "input should be",
    "extra inputs are not permitted",
    "field required",
    "type=",
    "for further information visit",
    "pydantic",
)
NEEDS_A_GRAIN = ("previous(", "rolling(", "ytd(", "qtd(", "mtd(", "running(", "share(")
TABLE_FIELDS = [
    "sql",
    "sql_also",
    "tables_read",
    "physical_lineage",
    "routing[].to_set_one",
    "warehouse_error.message",
]


# ---------------------------------------------------------------- which facts a case has
def facts_of(case: dict, warehouse: str) -> list[str]:
    """The facts checked for a case on a warehouse, by what the case expects there."""
    expect = bank.expect_on(case, warehouse)
    kind, verdict = case["kind"], expect.get("verdict")
    names: list[str] = []
    if kind == "query":
        if verdict in bank.ANSWERED:
            if warehouse == "duckdb":
                names.append("lineage")
            names += ["lineage_union", "totals", "moments", "value_forms"]
        names.append("states")
        if verdict in REFUSALS:
            names.append("refusal_options")
        if verdict == "invalid_request":
            names.append("prose")
    elif kind in ("load", "check") or expect.get("raises") == "ArgumentInvalid":
        names.append("prose")
    return names


def twins_of(case: dict, warehouse: str, loaded: set[str] | None) -> list[str]:
    if case["kind"] != "query" or case.get("setup"):
        return []
    expect = bank.expect_on(case, warehouse)
    names: list[str] = []
    if (
        case["group"] in bank.TWIN_GROUPS
        and not bank.is_dry(case)
        and expect.get("verdict") != "failed"
    ):
        names.append("dry_run")
    if (
        case["group"] in bank.RENAMED_GROUPS
        and case["package"] == "pigeon"
        and case.get("dataset") in bank.RENAMED
    ):
        renamed = bank.RENAMED[case["dataset"]][1]
        if loaded is None or renamed in loaded:
            names.append("renamed")
    return names


# ---------------------------------------------------------------- helpers
def _answer(out: Outcome) -> dict:
    if out.blocked or out.raised is not None or not isinstance(out.reply, dict):
        raise NotChecked("there is no reply to read it from: " + out.raised_line())
    if out.reply.get("verdict") not in bank.ANSWERED:
        raise NotChecked(f"the reply is not an answer ({out.reply.get('verdict')})")
    return out.reply


def _reply(out: Outcome) -> dict:
    if out.blocked or out.raised is not None or not isinstance(out.reply, dict):
        raise NotChecked("there is no reply to read it from: " + out.raised_line())
    return out.reply


def _value_columns(reply: dict) -> list[tuple[int, dict]]:
    return [
        (index, column)
        for index, column in enumerate(reply.get("columns") or [])
        if isinstance(column, dict) and column.get("kind") == "value"
    ]


# ---------------------------------------------------------------- the facts
def fact_lineage(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _answer(out)
    if suite.warehouse.name != "duckdb":
        raise NotChecked("only DuckDB's binder is asked")
    reasons = reply.get("null_reasons") or {}
    if reply.get("sql") is None or reply.get("tables_read") is None:
        if "withheld_from_caller" in (reasons.get("sql"), reasons.get("tables_read")):
            raise NotChecked("sql and tables_read are withheld from this caller (sees_sql: false)")
        return [
            f"an answer carries sql and tables_read; got sql {brief(reply.get('sql'), 60)}, "
            f"tables_read {brief(reply.get('tables_read'), 60)}"
        ]
    package, dataset = suite.caller._target(case, out.variant)  # noqa: SLF001
    entry = suite.datasets[dataset]
    conditions = ((case.get("caller_view") or {}).get("row_conditions") or {}).items()
    params = {
        entity: bank.common.unmark(
            (condition or {}).get("params") or {}
        )  # {$uuid: ...} -> uuid.UUID
        for entity, condition in conditions
    }
    wheres = {entity: str((condition or {}).get("where") or "") for entity, condition in conditions}
    also = [entry_.get("sql") for entry_ in reply.get("sql_also") or [] if isinstance(entry_, dict)]
    dry = bool(reply.get("dry_run"))
    prove = (
        not dry and out.seconds < 1.5
    )  # a statement that took the engine long is not run twice more
    timezone = suite.package_timezone(package)
    return lineage.check(
        suite.warehouse.dataset_path(dataset),
        entry.get("schema"),
        timezone,
        reply["sql"],
        [text for text in also if text],
        reply["tables_read"],
        params or None,
        prove,
        wheres,
    )


def fact_lineage_union(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _answer(out)
    reasons = reply.get("null_reasons") or {}
    tables, per_column = reply.get("tables_read"), reply.get("physical_lineage")
    if (
        tables is None
        and per_column is None
        and "withheld_from_caller" in (reasons.get("tables_read"), reasons.get("physical_lineage"))
    ):
        raise NotChecked(
            "tables_read and physical_lineage are withheld from this caller (sees_sql: false)"
        )
    if not isinstance(tables, dict) or not isinstance(per_column, dict):
        return [
            f"an answer carries tables_read and physical_lineage; got {brief(tables, 80)} and {brief(per_column, 80)}"
        ]
    names = [
        column.get("name") for column in reply.get("columns") or [] if isinstance(column, dict)
    ]
    return lineage.union_problems(names, tables, per_column)


def fact_totals(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _answer(out)
    expect = bank.expect_on(case, suite.warehouse.name)
    reasons = reply.get("null_reasons") or {}
    dry = bool(reply.get("dry_run"))
    problems: list[str] = []
    composed = {
        entry.get("name"): entry.get("expr") or ""
        for entry in reply.get("composed_columns") or []
        if isinstance(entry, dict)
    }
    defined = {
        entry.get("name"): entry.get("expr") or ""
        for entry in reply.get("definitions_used") or []
        if isinstance(entry, dict)
    }
    written = {}
    for metric in bank.call_map(case).get("metrics") or []:
        if isinstance(metric, dict):
            written.update({name: str(formula) for name, formula in metric.items()})
    for _index, column in _value_columns(reply):
        name = column.get("name")
        if "total" not in column:
            problems.append(f"column {name} has no total key (every value column carries total)")
            continue
        total = column["total"]
        if dry:
            if total is not None:
                problems.append(
                    f"column {name}: total is {brief(total)} on a dry run; it is null there"
                )
            continue
        if total is not None:
            continue
        said = (expect.get("result_fields") or {}).get(f"columns[name={name}].total", "unsaid")
        says_null = said is None or said == {"$present": False}
        formula = " ".join(
            [
                composed.get(name, ""),
                written.get(name, ""),
                defined.get(column.get("definition") or name, ""),
            ]
        )
        by_rule = any(word in formula.replace(" ", "") for word in NEEDS_A_GRAIN)
        if not (
            says_null or by_rule or _is_non_additive(suite, case, out, column.get("definition"))
        ):
            problems.append(
                f"column {name}: total is null. It is null only on a dry run, on failed, on a column that "
                "needs a grain (previous, rolling, ytd, qtd, mtd, running), on a share, and on a "
                "non-additive sum(col), which the catalog shows as class non_additive"
            )
        elif "columns[].total" in reasons and all(
            c.get("total") is None for _i, c in _value_columns(reply)
        ):
            problems.append(
                f"column {name}: total is null by rule, yet null_reasons lists columns[].total as "
                f"{reasons['columns[].total']} (null, and not listed)"
            )
    return problems


def _is_non_additive(suite: Any, case: dict, out: Outcome, definition: str | None) -> bool:
    """Whether the catalog gives a column's definition the class non_additive: the one class whose
    ungrouped total is the rollup its rule refuses. Asked through catalog()."""
    if not definition:
        return False
    try:
        package, dataset = suite.caller._target(case, out.variant)  # noqa: SLF001
        loaded = suite.caller.load(suite.warehouse.package_path(package, dataset))
        listing = suite.caller.engine().catalog(loaded, name=definition)
        entries = (
            listing.model_dump(mode="json") if hasattr(listing, "model_dump") else listing
        ).get("entries") or []
    except Exception:  # noqa: BLE001  (no catalog to ask: the null total stays unexplained)
        return False
    return any(
        entry.get("name") == definition and entry.get("class") == "non_additive"
        for entry in entries
    )


def fact_moments(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _answer(out)
    time = reply.get("time")
    if not isinstance(time, dict):
        return ["an answer carries time; got " + brief(time, 60)]
    problems: list[str] = []
    said: list[str] = []
    for entry in time.get("measures") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("moments"), list):
            problems.append(f"time.measures entry {brief(entry, 80)} has no moments list")
            continue
        for moment in entry["moments"]:
            text = (moment or {}).get("text")
            if not text:
                problems.append(
                    f"time.measures[measure={entry.get('measure')}]: a moment with no text: {brief(moment, 120)}"
                )
            elif (moment or {}).get("moment") in ("row_time", "now"):
                said.append(text)
    if said:
        rendered = suite.caller.render(out)
        if rendered is None:
            problems.append(
                "the rendered text could not be made, so the moments could not be read in it: "
                + str(out.text_error)
            )
        else:
            for text in said:
                if text not in rendered:
                    problems.append(
                        f'the typed result states the moment "{text}"; the rendered text does not'
                    )
    return problems


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


def _form_fault(kind: str | None, value: Any) -> str | None:
    """Why a value is not in the JSON form its column's type fixes, or None."""
    if value is None or kind is None:
        return None
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "integer":
        return (
            None
            if isinstance(value, int) and not isinstance(value, bool)
            else "a JSON whole number"
        )
    if kind == "float":
        return None if number else "a JSON number"
    if kind == "decimal":
        return (
            None
            if isinstance(value, str) and as_number(value) is not None
            else "a decimal as text, digit for digit"
        )
    if kind == "string":
        return None if isinstance(value, str) else "text"
    if kind == "boolean":
        return None if isinstance(value, bool) else "true or false"
    if kind == "date":
        return (
            None
            if isinstance(value, str) and _DATE.match(value)
            else "a date as ISO text (2026-01-01)"
        )
    if kind == "timestamp":
        return None if isinstance(value, str) and _STAMP.match(value) else "a timestamp as ISO text"
    return f"one of the seven types, not {kind!r}"


def fact_value_forms(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _answer(out)
    problems: list[str] = []
    columns = [column for column in reply.get("columns") or [] if isinstance(column, dict)]
    for index, column in enumerate(columns):
        kind, name = column.get("type"), column.get("name")
        for row_number, row in enumerate(reply.get("rows") or [], start=1):
            if not isinstance(row, list) or index >= len(row):
                problems.append(
                    f"row {row_number} has {len(row) if isinstance(row, list) else 'no'} values; "
                    f"the reply has {len(columns)} columns"
                )
                break
            fault = _form_fault(kind, row[index])
            if fault:
                problems.append(
                    f"column {name} is {kind}: row {row_number} holds {json.dumps(row[index])}, expected {fault}"
                )
                break
        if column.get("kind") == "value" and column.get("total") is not None:
            fault = _form_fault(kind, column["total"])
            if fault:
                problems.append(
                    f"column {name} is {kind}: total is {json.dumps(column['total'])}, expected {fault}"
                )
    return problems


def fact_states(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _reply(out)
    problems: list[str] = []
    if "fix" in reply:
        problems.append(
            "the reply has a top-level fix. Every fix sits in errors[].fix, options[].send, instead, or "
            "inside not_permitted"
        )
    time = reply.get("time")
    if time is None:
        if reply.get("verdict") != "invalid_request":
            problems.append(
                "time is null. time.now and the package's time zone are stated in every reply; time may "
                "be null only when the call could not be read"
            )
        return problems
    now = time.get("now") if isinstance(time, dict) else None
    try:
        ok = (
            isinstance(now, str)
            and now.endswith("Z")
            and dt.datetime.fromisoformat(now.replace("Z", "+00:00"))
        )
    except ValueError:
        ok = False
    if not ok:
        problems.append(f"time.now is {brief(now)}; expected a moment in UTC with a trailing Z")
    zone = time.get("timezone") if isinstance(time, dict) else None
    package, _dataset = suite.caller._target(case, out.variant)  # noqa: SLF001
    want = suite.package_timezone(package)
    if zone != want:
        problems.append(f"time.timezone is {brief(zone)}; the package's time zone is {want}")
    return problems


def fact_refusal_options(suite: Any, case: dict, out: Outcome) -> list[str]:
    reply = _reply(out)
    verdict, reason = reply.get("verdict"), reply.get("reason")
    if verdict not in REFUSALS:
        raise NotChecked(f"the reply is not a refusal ({verdict})")
    problems: list[str] = []
    routing = [entry for entry in reply.get("routing") or [] if isinstance(entry, dict)]
    if verdict == "more_than_one_meaning":
        if not reply.get("options") and not any(
            len(entry.get("ways") or []) >= 2 for entry in routing
        ):
            problems.append(
                "more_than_one_meaning with no options and no routing entry with two or more ways: "
                "the readings must be offered"
            )
    elif verdict == "invalid_request":
        errors = reply.get("errors") or []
        if not errors:
            problems.append("invalid_request with no errors[] entry")
        for error in errors:
            if not (isinstance(error, dict) and error.get("at") and error.get("fix")):
                problems.append(f"an errors[] entry lacks at or fix: {brief(error, 160)}")
    elif reason == "no_route":
        if not routing:
            problems.append(
                "no_route with no routing entry: the reply says what was tried and what can be named"
            )
    elif reason == "forbidden_by_rule":
        if not reply.get("instead"):
            problems.append(
                "forbidden_by_rule with an empty instead: the allowed forms must be listed"
            )
    elif reason == "not_permitted":
        block = reply.get("not_permitted")
        if not (isinstance(block, dict) and block.get("fix") and block.get("cause")):
            problems.append(
                f"not_permitted without its object (cause, entity, names, fix): {brief(block, 160)}"
            )
    if reply.get("rows") is not None:
        problems.append("a refusal carries no rows")
    return problems


def fact_prose(suite: Any, case: dict, out: Outcome) -> list[str]:
    if out.blocked:
        raise NotChecked(out.blocked)
    texts: list[tuple[str, str]] = []

    def add(where: str, value: Any) -> None:
        if isinstance(value, str) and value:
            texts.append((where, value))

    for index, finding in enumerate(out.findings or []):
        add(f"findings[{index}].problem", finding.get("problem"))
        add(f"findings[{index}].fix", finding.get("fix"))
    reply = out.reply if isinstance(out.reply, dict) else {}
    for index, finding in enumerate(
        (reply.get("static") or {}).get("findings") or []
        if isinstance(reply.get("static"), dict)
        else []
    ):
        add(f"static.findings[{index}].problem", finding.get("problem"))
        add(f"static.findings[{index}].fix", finding.get("fix"))
    for index, item in enumerate(
        (reply.get("live") or {}).get("items") or [] if isinstance(reply.get("live"), dict) else []
    ):
        add(f"live.items[{index}].message", item.get("message"))
        add(f"live.items[{index}].fix", item.get("fix"))
    for index, error in enumerate(
        reply.get("errors") or [] if isinstance(reply.get("errors"), list) else []
    ):
        if isinstance(error, dict):
            add(f"errors[{index}].problem", error.get("problem"))
            add(f"errors[{index}].fix", error.get("fix"))
    if case["kind"] == "query":
        if reply.get("verdict") != "invalid_request":
            raise NotChecked(f"the reply is not invalid_request ({reply.get('verdict')})")
        add("message", reply.get("message"))
    if out.raised is not None:
        add("the exception's text", str(out.raised))
    if out.raised is None or hasattr(out.raised, "report"):
        if not (case["kind"] == "load" and out.raised is None):
            rendered = suite.caller.render(out)
            if rendered is not None:
                add("the rendered text", rendered)
            else:
                return [
                    f"the rendered text could not be made, so it could not be scanned: {out.text_error}"
                ]
    problems = []
    seen: set[str] = set()
    for where, text in texts:
        if text in seen:
            continue  # one finding, reached by two paths
        seen.add(text)
        low = text.lower()
        for marker in PROSE_MARKERS:
            if marker in low:
                at = low.index(marker)
                problems.append(
                    f'{where} holds the Pydantic marker "{marker}": ...{text[max(0, at - 40) : at + 60]}...'
                )
                break
    return problems


FACTS: dict[str, Callable[[Any, dict, Outcome], list[str]]] = {
    "lineage": fact_lineage,
    "lineage_union": fact_lineage_union,
    "totals": fact_totals,
    "moments": fact_moments,
    "value_forms": fact_value_forms,
    "states": fact_states,
    "refusal_options": fact_refusal_options,
    "prose": fact_prose,
}
WHAT = {
    "lineage": "the reply's lineage equals what the warehouse's binder says the SQL reads",
    "lineage_union": "tables_read equals the union of physical_lineage",
    "totals": "every value column carries total, null only where a total has no meaning",
    "moments": "each moment is stated in the typed result and in the rendered text",
    "value_forms": "each value's JSON form is the one its column's type fixes (hole 4)",
    "states": "no top-level fix; time.now and the package's time zone are stated",
    "refusal_options": "a refusal carries its options",
    "prose": "no finding, error or rendered text holds a raw Pydantic sentence",
    "dry_run": "asked again as a dry run, the reply equals the run on every field but those a dry run makes null",
    "renamed": "asked again on the renamed copy of Pigeon: the same rows, and no table or model name outside the "
    "six fields that may hold one",
}


# ---------------------------------------------------------------- the dry-run twin
NULL_ON_DRY = {
    "rows",
    "rows_total",
    "next_offset",
    "column_summaries",
    "columns[].total",
    "columns[].per.members",
    "columns[].type",
    "time.data_through",
    "time.partial_periods",
    "time.measures[].data_through",
    "time.measures[].data_through_from",
    "time.empty_periods.omitted",
    "time.empty_periods.filled",
    "for[].passing",
    "for[].of",
    "unmatched",
}
FREE_ON_DRY = {"null_reasons", "dry_run", "sql_also", "columns[].read_on[].day"}


def differences(first: Any, second: Any, path: str = "") -> list[tuple[str, Any, Any]]:
    """Every place two JSON values differ: (path, first, second). Lists of unlike length differ whole."""
    if isinstance(first, dict) and isinstance(second, dict):
        out = []
        for key in list(first) + [k for k in second if k not in first]:
            inner = f"{path}.{key}" if path else str(key)
            if key not in first or key not in second:
                out.append((inner, first.get(key, "(absent)"), second.get(key, "(absent)")))
            else:
                out += differences(first[key], second[key], inner)
        return out
    if isinstance(first, list) and isinstance(second, list) and len(first) == len(second):
        out = []
        for index, (a, b) in enumerate(zip(first, second, strict=False)):
            out += differences(a, b, f"{path}[{index}]")
        return out
    return [] if deep_equal(first, second) else [(path, first, second)]


def _pattern(path: str) -> str:
    return re.sub(r"\[\d+\]", "[]", path)


def _under(pattern: str, names: set[str]) -> str | None:
    """The entry of names that the path is, or sits under."""
    for name in names:
        if pattern == name or pattern.startswith(name + ".") or pattern.startswith(name + "["):
            return name
    return None


def twin_dry_run(suite: Any, case: dict) -> list[str]:
    run = suite.caller.outcome(case["id"], "run")
    dry = suite.caller.outcome(case["id"], "dry_run")
    base = _reply(run)
    if dry.blocked or dry.raised is not None or not isinstance(dry.reply, dict):
        return ["the dry run gave no reply: " + dry.raised_line()]
    twin = dry.reply
    problems: list[str] = []
    if twin.get("dry_run") is not True:
        problems.append(
            f"dry_run is {brief(twin.get('dry_run'))} in the dry run's reply; expected true"
        )
    if base.get("verdict") == "failed":
        if twin.get("verdict") == "failed":
            return problems + [
                "the dry run is failed. A dry run opens no connection and never gives failed"
            ]
        if problems:
            return problems
        raise NotChecked(
            "the run failed in the warehouse, so there is no run to compare the dry run with"
        )
    answered = base.get("verdict") in bank.ANSWERED
    free = set(FREE_ON_DRY) if answered else {"dry_run"}
    if not (bank.call_map(case).get("time") or {}).get("now"):
        free.add("time.now")  # the engine's clock, read twice
    reasons = twin.get("null_reasons") or {}
    wanted_reasons: set[str] = set()
    for path, was, now in differences(base, twin):
        pattern = _pattern(path)
        if _under(pattern, free):
            continue
        nulled = _under(pattern, NULL_ON_DRY) if answered else None
        if nulled and now is None:
            wanted_reasons.add(nulled)
            continue
        problems.append(f"{path}: the run has {brief(was, 140)}, the dry run has {brief(now, 140)}")
    for name in sorted(wanted_reasons):
        if reasons.get(name) != "dry_run":
            problems.append(
                f"{name} is null on the dry run, and null_reasons does not give it the reason dry_run "
                f"(it gives {brief(reasons.get(name))})"
            )
    if answered:
        # A dry run lists every statement a run could need, so it may list more than the run did.
        # Only what each statement is for is compared; the text may hold the moment.
        would = [e.get("for") for e in twin.get("sql_also") or [] if isinstance(e, dict)]
        for entry in base.get("sql_also") or []:
            purpose = entry.get("for") if isinstance(entry, dict) else None
            if purpose in would:
                would.remove(purpose)
            else:
                problems.append(
                    f"sql_also: the run lists a statement for {purpose} that the dry run does not "
                    "(a dry run lists every statement a run could need)"
                )
    return problems


# ---------------------------------------------------------------- the renamed twin, and the table-name scan
def strip_table_sections(text: str) -> str:
    """The rendered text without the sections that may name a table: "Read from
    the warehouse", "SQL", the line "To make it the package's choice" and the line "The warehouse said"."""
    later = (
        "To make it the package's choice",
        "Definitions used",
        "Read from the warehouse",
        "SQL:",
        "Next page:",
        "Package ",
    )  # "Package <package>, revision <revision>.": the compact
    # default's last line
    kept: list[str] = []
    skipping: tuple[str, ...] | None = None
    for line in text.split("\n"):
        start = line.strip()
        if skipping is not None:
            if any(start.startswith(word) for word in skipping):
                skipping = None
            else:
                continue
        if (
            start.startswith("Read from the warehouse")
            or start.startswith("SQL:")
            or start == "SQL"
        ):
            skipping = ("Next page:",)
            continue
        if start.startswith("To make it the package's choice"):
            skipping = tuple(word for word in later if not word.startswith("To make"))
            continue
        if start.startswith("The warehouse said"):
            skipping = later
            continue
        kept.append(line)
    return "\n".join(kept)


def names_to_scan(suite: Any, package: str, dataset: str) -> list[str]:
    """Every model name of a package (its model files) and every table of its dataset."""
    models = sorted(path.stem for path in (bank.PACKAGES / package / "models").glob("*.yml"))
    tables = sorted((suite.datasets.get(dataset) or {}).get("tables") or {})
    return models + [table for table in tables if table not in models]


def scan_for_names(reply: Any, text: str | None, names: list[str], whole: bool) -> list[str]:
    """Where a table or model name appears outside the six fields that may hold one."""
    from .paths import without

    problems: list[str] = []
    body = reply if whole else without(reply, TABLE_FIELDS)

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                for name in names:
                    if name in str(key):
                        problems.append(
                            f"{path or 'the reply'}: the key {key} holds the name {name}"
                        )
                walk(value, f"{path}.{key}" if path else str(key))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")
        elif isinstance(node, str):
            for name in names:
                if name in node:
                    problems.append(f"{path}: holds the name {name} ({brief(node, 120)})")

    walk(body, "")
    if text is not None:
        searched = text if whole else strip_table_sections(text)
        for name in names:
            if name in searched:
                line = next((ln for ln in searched.split("\n") if name in ln), "")
                problems.append(
                    f"the rendered text holds the name {name}, outside its Read from the warehouse, SQL, "
                    f"To make it the package's choice and The warehouse said sections: {line.strip()[:160]}"
                )
    return problems


def twin_renamed(suite: Any, case: dict) -> list[str]:
    run = suite.caller.outcome(case["id"], "run")
    if run.blocked or run.raised is not None:
        raise NotChecked("the case itself gave no reply: " + run.raised_line())
    out = suite.caller.outcome(case["id"], "renamed")
    if out.blocked:
        return [out.blocked]
    expect = bank.expect_on(case, suite.warehouse.name)
    scorer = Scorer(suite)
    problems = [
        f"{p.what}: expected {p.expected}; got {p.got}" + (f" ({p.note})" if p.note else "")
        for p in scorer._query(case, expect, out)
    ]  # noqa: SLF001  (verdict, reason and rows, as the case's own)
    if out.raised is not None or not isinstance(out.reply, dict):
        return problems
    package, dataset = bank.RENAMED[case["dataset"]]
    names = names_to_scan(suite, package, dataset)
    whole = (case.get("caller_view") or {}).get("sees_sql") is False
    text = suite.caller.render(out)
    if text is None:
        problems.append(
            f"the rendered text could not be made, so it could not be scanned: {out.text_error}"
        )
    problems += scan_for_names(out.reply, text, names, whole)
    # The compact default prints no table section. verbose=True prints every section, so that text
    # is scanned too: its table sections are taken out, and the rest may name none.
    full = suite.caller.render(out, (), True)
    if full is None:
        problems.append(
            f"the rendered text with verbose=True could not be made, so it could not be scanned: {out.text_error}"
        )
    elif full is not None:
        problems += [line + " (verbose=True)" for line in scan_for_names({}, full, names, whole)]
    return problems


TWINS: dict[str, Callable[[Any, dict], list[str]]] = {
    "dry_run": twin_dry_run,
    "renamed": twin_renamed,
}
