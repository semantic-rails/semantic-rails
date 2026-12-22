"""The Architect's replies that must keep within a size: what each says when the rest does not fit.

A profiling reply is at most 1,000 characters, first line what was read, last line a plain
verdict; a write reply is at most 1,000 characters. And:

- no reply points at `--json`, which an agent on this server cannot ask for; a reply
  that does not fit says how to get the rest through the tools. `list_tables(table=...)` names
  every column with its type, `name type`, within 4,000 characters. `profile_table` shows as many
  columns as fit and ends by naming the columns not shown and how to ask for them (`columns`).
  `check`, `project_status` and a write reply with more findings than fit show the errors first,
  then say how many findings are not shown and that fixing the shown ones and asking again shows
  the rest;
- `create_project`'s replies are at most 4,000 characters; the dbt models are listed
  whole, those of the package's schema first and each part in the manifest's order, while they
  fit, then how many are not shown and where the rest are read (`list_tables` and `profile_table`
  read the package's schema only);
- a control character in a name or a value (from the warehouse, a dbt manifest or a
  package file) never shapes the text; it is printed as a visible escape.

`render_text` is used wherever its text fits; where it would cut, the reply is written here from
the typed report, in the same words, so that what is left out is said in this server's terms.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Any

from semantic_rails import CheckItem, CheckReport, Finding, Profile
from semantic_rails._report_text import check_header, zero_match_warning
from semantic_rails.query_mcp._serve import text_of

from ._dbt import DbtProject, model_line

WRITE_BUDGET = 1_000  # a write reply
PROFILE_BUDGET = 1_000  # a profiling reply
TABLE_BUDGET = 4_000  # list_tables with table
CHECK_BUDGET = 2_000  # a check report's text
CREATE_BUDGET = 4_000  # create_project
PART = 300  # the most characters of each fixed line of a cut profiling reply
_CUT = "(--json)"  # how render_text says a body line did not fit: never sent
_CUT_LINE = re.compile(r"^\.\.\. ([\d,]+) more lines? in the typed report \(--json\)\.$", re.M)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_NOT_RUN = {
    "static": "only the static checks were asked for",
    "package_error": "the package has errors",
    "no_connection": "no connection was found (add a connection: map to package.yml)",
    "connection_failed": "the connection could not be opened",
}


# ---------------------------------------------------------------- shared pieces


def visible(text: str) -> str:
    """One line of a reply, with every control character printed as a visible escape: a tab
    as \\t, any other as \\xNN or \\x{NN}."""

    def escaped(found: re.Match[str]) -> str:
        char = found.group()
        return "\\t" if char == "\t" else f"\\x{ord(char):02x}"

    return _CONTROL.sub(escaped, text.replace("\n", "\\n"))


def lines_text(lines: Sequence[str]) -> str:
    """Lines joined into a reply, each made visible first."""
    return "\n".join(visible(line) for line in lines)


def scrubbed(text: str) -> str:
    """A reply with any line that points at `--json` said in this server's terms."""
    return _CUT_LINE.sub(
        lambda found: (
            f"... {found.group(1)} more not shown here: ask for less (one table, columns, "
            "only or models) to see the rest."
        ),
        text,
    )


def fits(text: str, budget: int) -> bool:
    return _CUT not in text and len(text) <= budget


def sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count:,} {word}" if count == 1 else f"{count:,} {many or word + 's'}"


def cut(line: str, most: int) -> str:
    """`line` in at most `most` characters, its middle left out, so its end (a lead's
    "columns: ") stays."""
    return line if len(line) <= most else line[: most - 33] + "..." + line[-30:]


def bounded(head: str, lead: str, items: list[str], last: str, budget: int) -> str:
    """`head`, then `lead` and as many items as fit, then how many were left out, then `last`, in
    at most `budget` characters. `head`, `lead` and `last` may hold names the warehouse gives, so
    each is cut to `PART` characters first; whether an item fits is measured on the whole reply
    it would give."""

    def whole(kept: list[str], left: int) -> str:
        if not kept:
            many = f"{left} {'name' if left == 1 else 'names'}, too long to show here"
            body = lead + (many if left else "none") + "."
        else:
            body = lead + ", ".join(kept) + (f", and {left} more" if left else "") + "."
        return lines_text([line for line in (head, body, last) if line])

    head, lead, last = (cut(line, PART) for line in (head, lead, last))
    kept: list[str] = []
    for item in items:
        if len(whole([*kept, item], len(items) - len(kept) - 1)) > budget:
            break
        kept.append(item)
    return whole(kept, len(items) - len(kept))


# ---------------------------------------------------------------- findings and check reports


def _rank(finding: Finding) -> int:
    return 0 if finding.severity == "error" else 1


def errors_first(findings: Sequence[Finding]) -> list[Finding]:
    """The findings, errors before warnings, each kind in the report's order."""
    return sorted(findings, key=_rank)


def finding_lines(finding: Finding) -> list[str]:
    where = finding.file if finding.file is not None else "an argument"
    line = f", line {finding.line}" if finding.line is not None else ""
    return [
        f"  {where}{line}: {finding.severity} {finding.code}. {sentence(finding.problem)}",
        f"    Write: {finding.fix}",
    ]


def _subject(item: CheckItem) -> str:
    subject = item.subject
    place = subject.file + (f", line {subject.line}" if subject.line is not None else "")
    if subject.text is not None:
        place += f": {subject.text}"
    if subject.entity is not None:
        place += f" (to {subject.entity})"
    return place


def _raw(value: Any) -> str:
    if isinstance(value, list):
        return "(" + ", ".join(_raw(v) for v in value) + ")"
    return "(blank)" if value is None else json.dumps(value, ensure_ascii=False).strip('"')


def _warehouse_said(error: Any) -> str:
    code = f" (code {error.code})" if error.code is not None else ""
    if error.message is None:
        return f"The warehouse's own message is withheld from this caller{code}."
    return f"The warehouse said: {error.message}{code}"


def item_lines(item: CheckItem) -> list[str]:
    if item.status in ("fail", "warn"):
        lines = [
            f"{item.status.upper()} {item.check}: {_subject(item)}",
            f"  {sentence(item.message)}",
        ]
        if item.fix is not None:
            lines.append(f"  Fix: {item.fix}")
        if item.examples:
            shown = "; ".join(
                ", ".join(f"{k} {_raw(v)}" for k, v in example.model_dump(mode="json").items())
                for example in item.examples
            )
            lines.append(f"  Examples: {shown}")
        if item.warehouse_error is not None:
            lines.append(f"  {_warehouse_said(item.warehouse_error)}")
        return lines
    words = {"not_measured": "not measured", "stopped": "stopped", "failed": "failed"}
    reason = f" ({item.reason.replace('_', ' ')})" if item.reason is not None else ""
    line = f"  {words.get(item.status, item.status)}  {item.check}: {_subject(item)}{reason}"
    if item.warehouse_error is None:
        return [line]
    if item.warehouse_error.kind == "memory_limit_exceeded":  # DuckDB's advice is SET statements
        return [f"{line}. DuckDB ran out of memory. Fix: {item.fix}"]
    line += f". {_warehouse_said(item.warehouse_error)}"
    return [line]


def _passing(items: Sequence[CheckItem]) -> list[str]:
    groups: dict[str, list[CheckItem]] = {}
    for item in items:
        groups.setdefault(item.check, []).append(item)
    lines = []
    for check, group in groups.items():
        ok = sum(item.status == "ok" for item in group)
        if ok:
            lines.append(f"  ok  {check}: {ok} of {len(group)} claims hold")
    return lines


def check_reply(
    report: CheckReport, *, again: str, budget: int = CHECK_BUDGET, suggestion_offset: int = 0
) -> str:
    """A check report's text within `budget`: `render_text`'s when it fits; else the errors and
    the failing items first, then warnings and the rest, as many as fit, then how many findings
    are not shown and how to see them (`again` says how to ask again)."""
    if report.live.suggestions is None:
        text = text_of(report)
        if fits(text, budget):
            return text
    live = report.live
    if not live.ran:
        reason = _NOT_RUN.get(live.reason or "", "they were not asked for")
        live_summary = f"Live checks not run: {reason}."
    else:
        live_summary = f"Live checks: {plural(len(live.items), 'item')}, {live.seconds:.1f} s."
    blocks: list[tuple[int, bool, list[str]]] = []  # (rank, is an error, lines)
    for finding in report.static.findings:
        blocks.append((3 * _rank(finding), finding.severity == "error", finding_lines(finding)))
    order = {"fail": 1, "warn": 4, "failed": 5, "stopped": 5, "not_measured": 6}
    for item in live.items if live.ran else []:
        if item.status != "ok":
            rank = 2 if zero_match_warning(item) else order[item.status]
            blocks.append((rank, item.status == "fail", item_lines(item)))
    blocks.sort(key=lambda block: block[0])
    passing = _passing(live.items) if live.ran else []
    room = budget // 2 if blocks else budget - len(live_summary) - 1
    head = check_header(report, room, suggestion_offset)
    return _fitted([*head, live_summary], blocks, passing, budget, again)


def _fitted(
    head: list[str],
    blocks: list[tuple[int, bool, list[str]]],
    extra: list[str],
    budget: int,
    again: str,
) -> str:
    def tail(left: list[tuple[int, bool, list[str]]]) -> list[str]:
        if not left:
            return []
        errors = sum(1 for block in left if block[1])
        which = f" ({plural(errors, 'error')} among them)" if errors else ""
        return [
            f"{plural(len(left), 'finding')} not shown{which}: fix the ones shown and {again} "
            "to see the rest."
        ]

    shown: list[str] = []
    kept = 0
    for _, _, lines in blocks:
        trial = lines_text([*head, *shown, *lines, *tail(blocks[kept + 1 :])])
        if len(trial) > budget:
            break
        shown.extend(lines)
        kept += 1
    for line in extra:  # the checks that hold, one line each, when there is room
        if len(lines_text([*head, *shown, line, *tail(blocks[kept:])])) <= budget:
            shown.append(line)
    return lines_text([*head, *shown, *tail(blocks[kept:])])


def write_reply(head: str, report: CheckReport) -> str:
    """A write reply within 1,000 characters: the check report's text when
    it fits; else the findings, errors first, one line each, for as many as fit, then how many
    are not shown."""
    whole = f"{head}\n{text_of(report)}"
    if fits(whole, WRITE_BUDGET):
        return whole
    findings = errors_first(report.static.findings)
    errors = sum(1 for finding in findings if finding.severity == "error")
    lines = [head, f"{plural(len(findings), 'finding')}, {plural(errors, 'error')}; errors first:"]

    def more(count: int) -> str:
        left = findings[len(findings) - count :]
        left_errors = sum(1 for finding in left if finding.severity == "error")
        which = f" ({plural(left_errors, 'error')} among them)" if left_errors else ""
        return (
            f"{plural(count, 'finding')} not shown{which}: fix the ones shown, then write the "
            "files again to see the rest."
        )

    shown = 0
    for finding in findings:
        where = finding.file if finding.file is not None else "an argument"
        where += f":{finding.line}" if finding.line is not None else ""
        line = f"{where} {finding.severity} {finding.code}: {finding.problem} Fix: {finding.fix}"
        left = len(findings) - shown - 1
        candidate = [*lines, line, *([more(left)] if left else [])]
        if len(lines_text(candidate)) > WRITE_BUDGET:
            break
        lines.append(line)
        shown += 1
    if shown < len(findings):
        lines.append(more(len(findings) - shown))
    return lines_text(lines)


# ---------------------------------------------------------------- the profiling tools


def listing_reply(listing: Profile) -> str:
    """`list_tables` with no table, in at most 1,000 characters: every table
    with its columns when that fits; else every table without them, saying how to get them; else
    as many table names as fit."""
    text = text_of(listing)
    tables = listing.tables
    if fits(text, PROFILE_BUDGET) or not tables:
        return scrubbed(text)
    bare = [entry.model_copy(update={"columns": []}) for entry in tables]
    text = text_of(listing.model_copy(update={"tables": bare}))
    hint = "Each table's columns and types: list_tables with table."
    lines = [line.removesuffix(": ") for line in text.splitlines()]  # no columns: ends in ": "
    trial = lines_text([*lines[:-1], hint, lines[-1]])
    if fits(trial, PROFILE_BUDGET):
        return trial
    head = text.splitlines()[0]
    names = [entry.name for entry in tables]
    return bounded(
        head,
        f"{len(names)} tables in {listing.schema_}: ",
        names,
        f"{hint} {listing.message}",
        PROFILE_BUDGET,
    )


def table_reply(listing: Profile) -> str:
    """`list_tables(table=...)`: that table's every column with its type, `name type`, within
    4,000 characters."""
    (entry,) = listing.tables or []
    head = text_of(listing.model_copy(update={"tables": []})).splitlines()[0]
    estimate = (
        f", about {plural(entry.row_estimate, 'row')}" if entry.row_estimate is not None else ""
    )
    keys = (
        "; keys " + ", ".join("+".join(key) for key in entry.declared_keys)
        if entry.declared_keys
        else ""
    )
    lead = f"{entry.name} ({entry.kind}{estimate}{keys}), {plural(len(entry.columns), 'column')}: "
    columns = [f"{column.name} {column.type}" for column in entry.columns]
    return bounded(head, lead, columns, listing.message, TABLE_BUDGET)


def profile_reply(found: Profile) -> str:
    """`profile_table`'s reply in at most 1,000 characters: as
    many columns as fit, in the table's order, then the columns not shown and how to ask for
    them."""
    columns = list(found.columns or [])
    for count in range(len(columns), -1, -1):
        shown = found.model_copy(update={"columns": columns[:count]})
        text = text_of(shown)
        rest = [column.name for column in columns[count:]]
        whole = text if not rest else f"{text}\n{_not_shown(rest)}"
        if fits(whole, PROFILE_BUDGET):
            return lines_text(whole.splitlines())
    return scrubbed(text_of(found.model_copy(update={"columns": []})))


def narrowed(found: Profile, asked: Sequence[str]) -> Profile:
    """A profile cut to the columns asked for (only those columns are profiled and shown):
    their column lines, the grain checks and snapshot guess made of them
    only, and a verdict line that names no other column. `profile()` reads the whole table
    still; the statement count is its."""
    keep = set(asked)
    columns = [column for column in found.columns or [] if column.name in keep]
    grains = [check for check in found.grain_checks if set(check.columns) <= keep]
    snapshot = found.snapshot
    if snapshot is not None and not set(snapshot.of or []) <= keep:
        snapshot = None
    message = found.message
    if found.status == "ok" and found.read.whole and found.table is not None:
        unique = [column.name for column in columns if column.unique]
        unique += [" + ".join(g.columns) for g in grains if g.unique and len(g.columns) > 1]
        parts = [
            f"{found.table}: {found.read.rows or 0:,} rows, all read",
            "unique: " + ", ".join(unique)
            if unique
            else "no unique column or column set among those asked",
        ]
        if snapshot is not None and snapshot.looks_like is not None:
            parts.append(
                f"looks like a snapshot of {', '.join(snapshot.of or [])} by {snapshot.every}"
                if snapshot.looks_like
                else "does not look like a snapshot"
            )
        message = "; ".join(parts) + "."
    return found.model_copy(
        update={
            "columns": columns,
            "not_profiled": [name for name in found.not_profiled if name in keep],
            "grain_checks": grains,
            "snapshot": snapshot,
            "message": message,
        }
    )


def _not_shown(names: list[str]) -> str:
    """The last line of a cut profile: the columns not shown, and how to ask for them."""
    listed = names if len(", ".join(names)) <= PART else []
    if not listed:
        kept: list[str] = []
        for name in names:
            if len(", ".join([*kept, name])) > PART - 40:
                break
            kept.append(name)
        listed = [*kept, f"and {len(names) - len(kept)} more"]
    return (
        f"{plural(len(names), 'column')} not shown: {', '.join(listed)}. "
        "Ask again with columns: [names] to profile them."
    )


def not_in_schema(table: str, listing: Profile, shown: str) -> str:
    """The reply to a table name the schema does not hold, naming those it does."""
    names = [entry.name for entry in listing.tables or []]
    head = f"No table or view named {shown} in {listing.schema_}."
    if not names:
        return lines_text([f"{head} It holds none."])
    return bounded(head, "It holds: ", names, "Send one of these as table.", PROFILE_BUDGET)


# ---------------------------------------------------------------- create_project


def create_reply(
    head: str, report: CheckReport, dbt: DbtProject | None, note: str = "", schema: str = ""
) -> str:
    """`create_project`'s reply within 4,000 characters: what was written, the check, and with a
    dbt project its models whole, in the project's order (the package's `schema` first), while they
    fit."""
    first = [head, check_reply(report, again="call project_status again")]
    if note:
        first.append(note)
    text = "\n".join(first)
    if dbt is None:
        return text
    lines = [
        f"Read {plural(len(dbt.models), 'model')} from dbt project {dbt.name or '(unnamed)'}: "
        "for each, its table, columns and tests. Write models/<name>.yml for the ones to keep "
        "with write_files; a unique and not-null column is a primary key candidate."
    ]
    closing = (
        [
            f"Left out: {dbt.filtered} tests with a where filter, which hold for part of the rows "
            "only."
        ]
        if dbt.filtered
        else []
    )

    def rest(first: int) -> list[str]:
        left = dbt.models[first:]
        if not left:
            return []
        said, listed = f"{plural(len(left), 'model')} not shown", sum(m.in_schema for m in left)
        if listed == len(left):
            return [
                f"{said}: read them with list_tables and profile_table, or from the dbt project "
                "itself."
            ]
        if not listed:
            return [
                f"{said}: read them from the dbt project, since none is in schema {schema}, the "
                "only one list_tables and profile_table read."
            ]
        return [
            f"{said}: read the {listed} in schema {schema} with list_tables and profile_table, "
            f"and the other {len(left) - listed} from the dbt project."
        ]

    shown = 0
    for model in dbt.models:
        candidate = [*lines, model_line(model), *rest(shown + 1), *closing]
        if len(text) + 2 + len(lines_text(candidate)) > CREATE_BUDGET:
            break
        lines.append(model_line(model))
        shown += 1
    lines.extend(rest(shown))
    lines.extend(closing)
    return f"{text}\n\n{lines_text(lines)}"
