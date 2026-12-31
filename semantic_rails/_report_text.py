"""semantic_rails._report_text: the text of the four reports, and the pieces every text shares.

Private to the package. The text half of the reports: the catalog, a values page, the check
report (at most 2,000 characters, one line per passing check group and a block per `fail` or
`warn` item) and the profile (at most 1,000 characters, first line what was read, last line the
verdict). `render_text` calls it; `PackageInvalid` takes its message from it, which is why it reads
the report types only for their annotations and imports no module that imports `reports.py`.

Every function reads only its argument: no file, no warehouse, no clock, no environment.

No value shapes the text: a control character in any value or name a result
carries (a line break, a tab, an escape code, any C0 or C1 character, and the two Unicode line
separators) is printed as a visible escape, `\\n`, `\\t`, `\\x1b`. Each text first reads its result
through `visible_result`, which escapes every text the result holds; the typed result keeps the
value itself.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypeVar, cast

from pydantic import BaseModel

if TYPE_CHECKING:
    from semantic_rails.reports import (
        Catalog,
        CatalogEntry,
        CheckItem,
        CheckReport,
        Compare,
        MeasureEntry,
        MetricEntry,
        PackageTests,
        Profile,
        Values,
    )
    from semantic_rails.result import WarehouseError

CHECK_LIMIT = 2000
PROFILE_LIMIT = 1000
BLANK = "(blank)"


# ---------------------------------------------------------------- no value shapes the text

# C0, DEL, C1, and the line and paragraph separators some readers break a line at
_CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029]")
_NAMED = {"\n": "\\n", "\t": "\\t", "\r": "\\r"}
# a quoted value or name of SQL text, where every control character is the data's
_SQL_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", re.S)
_Result = TypeVar("_Result", bound=BaseModel)


def _escape(match: re.Match[str]) -> str:
    char = match.group()
    if char in _NAMED:
        return _NAMED[char]
    point = ord(char)
    return f"\\x{point:02x}" if point < 0x100 else f"\\u{point:04x}"


def visible(text: str) -> str:
    """The text with every control character written as a visible escape."""
    return _CONTROL.sub(_escape, text)


def visible_sql(sql: str) -> str:
    """SQL text as printed: its own line breaks stay, since the statement is written over several
    lines; inside a quoted literal or name every control character is the data's and is escaped,
    and outside one every control character but the line break is."""
    out: list[str] = []
    at = 0
    for quoted in _SQL_QUOTED.finditer(sql):
        out.append(
            _CONTROL.sub(
                lambda m: m.group() if m.group() == "\n" else _escape(m), sql[at : quoted.start()]
            )
        )
        out.append(visible(quoted.group()))
        at = quoted.end()
    out.append(_CONTROL.sub(lambda m: m.group() if m.group() == "\n" else _escape(m), sql[at:]))
    return "".join(out)


_PLAIN = frozenset({bool, int, float, Decimal, dt.date, dt.datetime, dt.time})


def visible_result(result: _Result) -> _Result:
    """The result with every text it holds made visible, at any depth: values, names, messages,
    keys of a mapping. Two fields keep their own form: `sql`, printed by `visible_sql`, and a call
    fragment (`send` as a mapping), printed as JSON by `fragment`, whose escapes are JSON's."""
    return cast("_Result", _visible_value(result))


def _visible_value(value: Any, field: str | None = None) -> Any:
    if value is None or type(value) in _PLAIN:  # most of a result: nothing to make visible
        return value
    if isinstance(value, str):
        return visible_sql(value) if field == "sql" else visible(value)
    if isinstance(value, BaseModel):
        changed = {}
        for name in type(value).model_fields:
            held = getattr(value, name)
            new = _visible_value(held, name)
            if new is not held:
                changed[name] = new
        return value.model_copy(update=changed) if changed else value
    if isinstance(value, Mapping):
        if field == "send":
            return value
        return {_visible_value(k): _visible_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        items = [_visible_value(v) for v in value]
        if all(new is old for new, old in zip(items, value, strict=True)):
            return value
        return type(value)(items)
    return value


# ---------------------------------------------------------------- the pieces every text shares


def cell_text(value: Any) -> str:
    """One value as the text prints it: an integer with thousands separators,
    a float and a decimal string as held, never rounded; a blank as `(blank)`."""
    if value is None:
        return BLANK
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return format(Decimal(repr(value)), "f") if math.isfinite(value) else repr(value)
    if isinstance(value, list):
        return "(" + ", ".join(cell_text(v) for v in value) + ")"
    return visible(str(value))


def sentence(text: str) -> str:
    """The text as one sentence: ending in a full stop unless it already ends a sentence."""
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def plural(count: int, word: str, many: str | None = None) -> str:
    """`1 account`, `3 accounts`, the count with thousands separators."""
    return f"{count:,} {word}" if count == 1 else f"{count:,} {many or word + 's'}"


def fragment(send: Mapping[str, Any]) -> str:
    """A call fragment as a line to send: `"by": ["owner.country"]`. It stays JSON: JSON escapes
    a C0 character itself, and the other control characters are written `\\u0085`."""
    return _CONTROL.sub(
        lambda m: f"\\u{ord(m.group()):04x}",
        ", ".join(
            f"{json.dumps(key, ensure_ascii=False)}: {json.dumps(value, ensure_ascii=False)}"
            for key, value in send.items()
        ),
    )


def table(heads: Sequence[str], rows: Iterable[Sequence[str]], right: Sequence[bool]) -> list[str]:
    """Columns two spaces apart, numbers to the right; trailing spaces dropped."""
    body = [list(row) for row in rows]
    widths = [max([len(head)] + [len(row[i]) for row in body]) for i, head in enumerate(heads)]

    def line(cells: Sequence[str]) -> str:
        parts = [
            cell.rjust(width) if is_right else cell.ljust(width)
            for cell, width, is_right in zip(cells, widths, right, strict=False)
        ]
        return "  ".join(parts).rstrip()

    return [line(heads)] + [line(row) for row in body]


def within(head: list[str], body: list[str], tail: list[str], limit: int) -> str:
    """Head, as much of the body as fits, and tail, in at most `limit` characters when head
    allows; a body line that does not fit is left out and counted on one line that points at the
    typed report, and a tail too long for the room left is cut."""
    note_room = len(_more(len(body))) + 1 if body else 0
    room = limit - len("\n".join(head)) - 1 - note_room
    if tail and len("\n".join(tail)) > room:
        tail = [*tail[:-1], _cut(tail[-1], room - len("\n".join(tail[:-1])) - 1)]
    fixed = len("\n".join(head + tail))
    kept: list[str] = []
    used = fixed
    for line in body:
        left_out = len(body) - len(kept) - 1
        note = len(_more(left_out)) + 1 if left_out else 0
        if used + len(line) + 1 + note <= limit:
            kept.append(line)
            used += len(line) + 1
    if len(kept) < len(body):
        kept.append(_more(len(body) - len(kept)))
    return "\n".join(head + kept + tail)


def _cut(line: str, room: int) -> str:
    if len(line) <= room:
        return line
    return line[: max(room - 3, 0)] + "..."


def _more(count: int) -> str:
    return f"... {plural(count, 'more line')} in the typed report (--json)."


def warehouse_said(error: WarehouseError) -> str:
    """The warehouse's own text, or that it is withheld."""
    code = f" (code {error.code})" if error.code is not None else ""
    if error.message is None:
        return f"The warehouse's own message is withheld from this caller{code}."
    if error.kind == "memory_limit_exceeded":
        said = re.split(r"\n|\\n", error.message, maxsplit=1)[0].rstrip(".")  # escaped or not
        return f"The warehouse said: {said}{code}. Fix: {out_of_memory(error)[1]}."
    return f"The warehouse said: {error.message}{code}"


def out_of_memory(error: WarehouseError) -> tuple[str, str]:
    """What DuckDB ran out of, and what helps. Its own advice is SET statements, which no caller
    can send. It raises the same error when its temporary files fill the disk, and then names the
    setting that holds them."""
    more = (
        "raise memory_limit in connection:, and an MCP server's own ceiling with its "
        "--duckdb-memory-limit"
    )
    if "max_temp_directory_size" in (error.message or ""):
        return "disk space for its temporary files", f"free disk space, or {more}"
    return "memory", more


def seconds(value: float) -> str:
    return f"{value:.1f} s"


# ---------------------------------------------------------------- the catalog

_ON_LIST_REFUSAL = {
    "unknown_kind": "Unknown kind",
    "not_defined": "Not defined",
    "not_an_attribute": "Not an attribute",
    "two_baselines": "Two baselines",
    "baseline_invalid": "The baseline does not load",
    "base_ref_not_found": "The base ref was not found",
    "not_permitted": "Not permitted",
    "unsupported": "Unsupported",
}


def catalog_text(catalog: Catalog) -> str:
    catalog = visible_result(catalog)
    head = f"Catalog of {catalog.package}, revision {catalog.revision}: {plural(catalog.total, 'entry', 'entries')}."
    lines = [head]
    if catalog.loads is not None:
        at = catalog.loads
        start = f"{at.from_} to " if at.from_ else "the last day in "
        lines.append(f"Covered days: {at.table}, by {at.name}, {start}{at.through}.")
    if catalog.refusal is not None:
        lines.append(
            f"{_ON_LIST_REFUSAL[catalog.refusal.code]}: {sentence(catalog.refusal.message)}"
        )
        lines.append(f"Fix: {catalog.refusal.fix}")
    for entry in catalog.entries:
        lines.append("")
        lines.extend(_entry_lines(entry))
    return "\n".join(lines)


def _entry_lines(entry: MeasureEntry | MetricEntry | CatalogEntry) -> list[str]:
    if entry.kind == "measure":
        measure = cast("MeasureEntry", entry)
        added = measure.may_be_added_up
        lines = [
            f"{measure.name} (measure, {measure.class_})",
            f"  may be added up: across groups {_yes_no(added.across_groups)},"
            f" across periods {_yes_no(added.across_periods)}",
            *_grouped_and_dated(measure.dimensions, measure.clocks),
            "  reaches: "
            + (
                "; ".join(f"{name}: {how}" for name, how in measure.entities.items()) or "no entity"
            ),
            f"  allows: {', '.join(measure.allows) or 'nothing but its own name'}",
        ]
    elif entry.kind == "metric":
        metric = cast("MetricEntry", entry)
        lines = [f"{metric.name} (metric)", *_grouped_and_dated(metric.dimensions, metric.clocks)]
    else:
        lines = [f"{entry.name} ({entry.kind})"]
    lines[1:1] = [f"  {detail}" for detail in entry.details]
    label = getattr(entry, "label", None)  # a measure's or a metric's display name, when it has one
    if label is not None:
        lines.insert(1, f"  label: {label}")
    if entry.description is not None:
        lines.append(f"  {entry.description}")
    if entry.tags:
        lines.append(f"  tags: {', '.join(entry.tags)}")
    if entry.cannot_reach:
        lines.append(f"  cannot reach, under your view: {', '.join(entry.cannot_reach)}")
    return lines


def _grouped_and_dated(dimensions: Sequence[str], clocks: Sequence[str]) -> list[str]:
    """Both lists on every measure's and metric's entry, one line each."""
    return [
        f"  Group by: {', '.join(dimensions) or 'none'}",
        f"  Clocks: {', '.join(clocks) or 'none'}",
    ]


def _yes_no(value: bool | None) -> str:
    return "not applicable" if value is None else ("yes" if value else "no")


# ---------------------------------------------------------------- values


def values_text(page: Values) -> str:
    page = visible_result(page)
    if page.refusal is not None:
        return "\n".join(
            [
                f"{page.name}: {_ON_LIST_REFUSAL[page.refusal.code].lower()}. {sentence(page.refusal.message)}",
                f"Fix: {page.refusal.fix}",
            ]
        )
    if page.warehouse_error is not None:
        # nothing was listed or counted: `total` is 0 here, which is no count of 0 values
        return "\n".join(
            [
                f"{page.name}: failed. The values could not be listed.",
                warehouse_said(page.warehouse_error),
            ]
        )
    # count_of null on a page that is no refusal: the table's rows are counted (it has no entity)
    held = f"how many {page.count_of}s hold it" if page.count_of is not None else "how many rows"
    moment = ", as of now" if page.as_of == "now" else ""
    lines = [f"{page.name}: {plural(page.total, 'value')}, each with {held}{moment}."]
    if not page.values:
        lines.append("No values on this page.")
        return "\n".join(lines)
    lines.append("")
    lines.extend(
        table(
            ["value", "count"],
            ([cell_text(v.value), cell_text(v.count)] for v in page.values),
            [False, True],
        )
    )
    first, last = page.offset + 1, page.offset + len(page.values)
    lines.append("")
    lines.append(f"Values {first:,} to {last:,} of {page.total:,}.")
    if last < page.total:
        lines.append(f'Next page: the same call with "offset": {last}.')
    return "\n".join(lines)


# ---------------------------------------------------------------- the check report

_NOT_RUN = {
    "static": "only the static checks were asked for",
    "package_error": "the package has errors",
    "no_connection": "no connection was found (package.yml has no connection: map, and no "
    "connection= was given to the engine)",
    "connection_failed": "the connection could not be opened",
}


def _candidate_line(candidate: dict[str, Any], room: int | None) -> str:
    names = [
        visible(candidate[k])
        for k in ("source_model", "source_column", "target_model", "target_column", "entity")
    ]
    fields = "  advisory link: {}.{} -> {}.{} (entity={}"
    counts = ", ".join(
        f"{k}={candidate[k]}"
        for k in ("null_source", "zero_matches", "one_match", "multiple_matches")
    )
    evidence = (
        f", {candidate['kind']}, {candidate['coverage']}, {candidate['namespace']}, {counts})"
    )
    if room is not None:
        # Even a physical identifier longer than a page must leave room for its evidence and
        # the next offset. Keep short names whole before sharing the rest among longer names.
        left = room - len(fields.format(*[""] * len(names)) + evidence)
        for n, idx in enumerate(sorted(range(len(names)), key=lambda i: len(names[i]))):
            names[idx] = _cut(names[idx], left // (len(names) - n))
            left -= len(names[idx])
    return fields.format(*names) + evidence


def check_header(report: CheckReport, budget: int, suggestion_offset: int | None) -> list[str]:
    loaded = (
        f"revision {report.revision}" if report.revision is not None else "the package did not load"
    )
    warehouse = f", warehouse {report.warehouse}" if report.warehouse is not None else ""
    s = report.summary
    head = [
        visible(f"Check of {report.package}: {loaded}{warehouse}."),
        f"{s.fail} fail, {s.warn} warn, {s.ok} ok, {s.not_measured} not measured,"
        f" {s.stopped} stopped, {s.failed} failed.",
    ]
    reach = report.static.reachability
    if reach:
        head.append(
            f"Catalog: {reach.reachable_pairs}/{reach.possible_pairs} measure-grouping pairs, "
            f"{len(reach.isolated_models)} isolated models, {len(reach.entityless_models)} entityless models, "
            f"{len(reach.unreachable_models)} outside catalog reach."
        )
    if suggestions := report.live.suggestions:
        if suggestion_offset is not None:
            head[0] = _cut(head[0], min(240, budget // 4))
        total = suggestions["total"] if suggestions["total"] is not None else "unknown"
        head.append(
            f"Advisory links: {len(suggestions['candidates'])} candidates, "
            f"{suggestions['examined']}/{total} column pairs examined, "
            f"{suggestions['skipped']} skipped on {len(suggestions['blocked'])} blocked targets."
        )
    compare: Any = report.compare
    patch = getattr(compare, "patch", None)  # held by a comparison with a baseline package
    if patch is not None:
        changes = compare.changes
        head.append(
            f"Compared: {compare.compared} selectors and calls: {len(changes)} changed. "
            f"Proposed pins repair {len(patch.repaired)}, leave {len(patch.remaining)}, introduce {len(patch.introduced)} regressions."
        )
    if suggestions:
        candidates = sorted(
            suggestions["candidates"],
            key=lambda c: (c["coverage"] != "all_examined", c["namespace"] != "single"),
        )
        if suggestion_offset is not None and suggestions.get("truncated"):
            if suggestions["examined"] == suggestions["limit"]:
                head.append(
                    f'More pairs remain. Repeat check with "suggestion_pair_limit": {2 * suggestions["limit"]} '
                    'and "suggestion_offset": 0, or narrow models and source_column.'
                )
            else:
                head.append(
                    "Probe incomplete. Narrow models and source_column, or ask the operator to check table access and timeout."
                )

        def remaining(start: int) -> str:
            left = len(candidates) - start
            if left <= 0:
                return ""
            if suggestion_offset is None:
                return f"  ... and {left} more in the JSON report."
            return f'  {left} more. Repeat check with the same arguments and "suggestion_offset": {start}.'

        room = budget - len("\n".join(head))
        start = suggestion_offset or 0
        for i, c in enumerate(candidates[start : start + 15], start):
            available = room - len(remaining(i + 1)) - 2
            line = _candidate_line(c, available if i == suggestion_offset else None)
            if len(line) > available:
                break
            head.append(line)
            room -= len(line) + 1
            start = i + 1
        if more := remaining(start):
            head.append(more)
    return head


def zero_match_warning(item: CheckItem) -> bool:
    """Some populated keys were checked, but none matched a member."""
    return (
        item.status == "warn"
        and item.check in ("link_orphans", "key_orphans")
        and item.counts.get("matched") == 0
        and (item.counts.get("orphan_rows") or 0) > 0
    )


def check_text(report: CheckReport) -> str:
    head = check_header(report, CHECK_LIMIT - 160, None)
    report = visible_result(report)
    body: list[str] = []
    compare: Any = report.compare
    patch = getattr(compare, "patch", None)
    if patch is not None:
        for change in compare.changes[:3]:
            body.append(f"  {change.kind.replace('_', ' ')}: {change.selector}")
        for key, value in list(patch.routes.items())[:3]:
            body.append(f"  proposed pin: {key}: {value}")
    # Put failures and wholly unmatched relationships ahead of lesser warnings.
    live = report.live
    items = live.items if live.ran else []
    unmatched = [item for item in items if zero_match_warning(item)]
    if unmatched:
        for item in items:
            if item.status == "fail":
                body.extend(_item_lines(item))
        for item in unmatched:
            body.extend(_item_lines(item))
        items = [i for i in items if i.status != "fail" and not zero_match_warning(i)]
    findings = report.static.findings
    if findings:
        body.append("")
        body.append(f"Findings in the package files ({len(findings)}):")
        for f in findings:
            where = f.file if f.file is not None else "an argument"
            line = f", line {f.line}" if f.line is not None else ""
            body.append(f"  {where}{line}: {f.severity} {f.code}. {sentence(f.problem)}")
            body.append(f"    Write: {f.fix}")
    body.append("")
    if not live.ran:
        reason = _NOT_RUN[live.reason] if live.reason is not None else "they were not asked for"
        body.append(f"Live checks not run: {reason}.")
        if live.warehouse_error is not None:
            body.append(warehouse_said(live.warehouse_error))
    else:
        body.append(f"Live checks: {plural(len(live.items), 'item')}, {seconds(live.seconds)}.")
        reused = sum(item.reused for item in live.items)
        if reused:
            body.append(
                f"  Reused {plural(reused, 'previous check')}. "
                "Use --recheck (recheck=True in Python) to verify current rows."
            )
        body.extend(_passing_groups([item for item in live.items if not item.reused]))
        for item in items:
            body.extend(_item_lines(item))
    if compare is not None and patch is None:
        body.append("")
        body.extend(_compare_lines(compare))
    if report.tests is not None:
        body.append("")
        body.extend(_tests_lines(report.tests))
    return within(head, body, [], CHECK_LIMIT)


def _passing_groups(items: Sequence[CheckItem]) -> list[str]:
    """One line per check whose every item is ok."""
    groups: dict[str, list[CheckItem]] = {}
    for item in items:
        groups.setdefault(item.check, []).append(item)
    return [
        f"  ok  {check}: {plural(len(group), 'claim')} {'holds' if len(group) == 1 else 'hold'}"
        for check, group in groups.items()
        if all(item.status == "ok" for item in group)
    ] + [
        f"  ok  {check}: {sum(item.status == 'ok' for item in group)} of {len(group)} claims hold"
        for check, group in groups.items()
        if any(item.status == "ok" for item in group)
        and not all(item.status == "ok" for item in group)
    ]


def _subject(item: CheckItem) -> str:
    subject = item.subject
    place = subject.file + (f", line {subject.line}" if subject.line is not None else "")
    if subject.text is not None:
        place += f": {subject.text}"
    if subject.entity is not None:
        place += f" (to {subject.entity})"
    return place


def _item_lines(item: CheckItem) -> list[str]:
    if item.status == "ok":
        return []
    if item.status in ("fail", "warn"):
        lines = [
            "",
            f"{item.status.upper()} {item.check}: {_subject(item)}",
            f"  {sentence(item.message)}",
        ]
        if item.fix is not None:
            lines.append(f"  Fix: {item.fix}")
        if item.examples:
            shown = "; ".join(
                ", ".join(f"{k} {_raw(v)}" for k, v in e.model_dump(mode="json").items())
                for e in item.examples
            )
            lines.append(f"  Examples: {shown}")
        if item.warehouse_error is not None:
            lines.append(f"  {warehouse_said(item.warehouse_error)}")
        return lines
    words = {"not_measured": "not measured", "stopped": "stopped", "failed": "failed"}[item.status]
    reason = f" ({item.reason.replace('_', ' ')})" if item.reason is not None else ""
    line = f"  {words}  {item.check}: {_subject(item)}{reason}"
    if item.warehouse_error is None:
        return [line]
    line += f". {warehouse_said(item.warehouse_error)}"
    return [line]


def _raw(value: Any) -> str:
    """A key or a date as the warehouse holds it: no thousands separators in an identifier. A
    text is printed as it is, already made visible."""
    if isinstance(value, list):
        return "(" + ", ".join(_raw(v) for v in value) + ")"
    if isinstance(value, str):
        return value
    return BLANK if value is None else json.dumps(value, ensure_ascii=False)


def _compare_lines(compare: Compare) -> list[str]:
    base = compare.baseline
    against = base.compare_to if base.compare_to is not None else base.base_ref
    if compare.refusal is not None:
        return [
            f"Compare with {against}: {sentence(compare.refusal.message)}",
            f"  Fix: {compare.refusal.fix}",
        ]
    s = compare.summary
    lines = [
        f"Compare with {against}: {s.added} added, {s.removed} removed, {s.changed} changed,"
        f" {s.ways_changed} ways changed."
    ]
    for d in compare.definitions:
        line = f", line {d.line}" if d.line is not None else ""
        used = f" (used by {', '.join(d.used_by)})" if d.used_by else ""
        lines.append(f"  {d.change} {d.kind} {d.name}: {d.file}{line}{used}")
    for w in compare.ways:
        lines.append(
            f"  way to {w.entity} in {w.file}: {w.before or 'none'} -> {w.after or 'none'}"
            f" ({', '.join(w.measures)})"
        )
    return lines


def _tests_lines(tests: PackageTests) -> list[str]:
    s = tests.summary
    if not tests.ran:
        reason = (tests.reason or "not asked").replace("_", " ")
        return [f"Tests not run: {reason}."]
    lines = [f"Tests: {s.pass_} pass, {s.fail} fail, {s.failed} failed, {s.not_run} not run."]
    for t in tests.items:
        if t.status in ("fail", "failed"):
            got = f", got {t.got.verdict}" if t.got is not None else ""
            lines.append(
                f"  {t.status} {t.name} ({t.file}, line {t.line}): expected {t.expected.verdict}{got}"
            )
            if t.difference is not None:
                lines.append(f"    {t.difference}")
    return lines


# ---------------------------------------------------------------- the profile


def profile_text(profile: Profile) -> str:
    profile = visible_result(profile)
    read = profile.read
    if profile.table is None:
        what = f"Read the catalog of {profile.schema_} ({profile.warehouse})"
    elif read.rows is None:
        what = f"Read {profile.schema_}.{profile.table} ({profile.warehouse})"
    else:
        sample = (
            "every row"
            if read.whole
            else f"a block sample of {plural(read.sampled_rows, 'row')}"
            if read.sampled_rows is not None
            else "part of the table"
        )
        what = f"Read {plural(read.rows, 'row')} of {profile.schema_}.{profile.table} ({sample}, {profile.warehouse})"
    head = [f"{what}: {plural(read.statements, 'statement')}, {seconds(read.seconds)}."]
    body: list[str] = []
    if profile.status == "stopped":
        body.append("Stopped at its time limit: the fields reached are shown.")
    if profile.warehouse_error is not None:
        body.append(warehouse_said(profile.warehouse_error))
    if profile.tables is not None:
        body.append(f"{plural(len(profile.tables), 'table')} in {profile.schema_}:")
        for t in profile.tables:
            estimate = (
                f", about {plural(t.row_estimate, 'row')}" if t.row_estimate is not None else ""
            )
            keys = (
                "; keys " + ", ".join("+".join(k) for k in t.declared_keys)
                if t.declared_keys
                else ""
            )
            columns = ", ".join(f"{c.name} {c.type}" for c in t.columns)
            body.append(f"  {t.name} ({t.kind}{estimate}{keys}): {columns}")
    if profile.rows is not None and profile.table is not None:
        body.append(f"{profile.table}: {plural(profile.rows, 'row')}.")
    for c in profile.columns or []:
        body.append(_column_line(c))
    if profile.not_profiled:
        body.append(f"Not profiled (no order): {', '.join(profile.not_profiled)}.")
    for g in profile.grain_checks:
        body.append(_grain_line(g))
    if profile.snapshot is not None and profile.snapshot.looks_like is not None:
        body.append(_snapshot_line(profile.snapshot))
    return within(head, body, [profile.message], PROFILE_LIMIT)


def _column_line(c: Any) -> str:
    parts = []
    if c.blank is not None:
        parts.append(f"{c.blank:,} blank")
    if c.distinct is not None:
        parts.append(f"{c.distinct:,} distinct")
    parts.append(
        "unique"
        if c.unique is True
        else "not unique"
        if c.unique is False
        else "unique not measured"
    )
    if c.values is not None:
        parts.append("values " + ", ".join(f"{cell_text(v.value)} {v.count:,}" for v in c.values))
    if c.first is not None or c.last is not None:
        parts.append(f"{cell_text(c.first)} to {cell_text(c.last)}")
    return f"  {c.name} {c.type}: " + ", ".join(parts)


def _grain_line(g: Any) -> str:
    state = (
        "one row each" if g.unique else "not one row each" if g.unique is False else "not measured"
    )
    most = f", up to {g.most_rows_per_group:,} rows in a group" if g.most_rows_per_group else ""
    declared = " (declared)" if g.declared else ""
    return f"Grain {' + '.join(g.columns)}{declared}: {state}{most}."


def _snapshot_line(s: Any) -> str:
    if not s.looks_like:
        return "Does not look like a snapshot."
    of = " + ".join(s.of or [])
    fill = f", {s.fill:.0%} of the grid filled" if s.fill is not None else ""
    missing = f", {plural(s.missing_pairs, 'missing pair')}" if s.missing_pairs is not None else ""
    return f"Looks like a snapshot of {of} every {s.every}{fill}{missing}."
