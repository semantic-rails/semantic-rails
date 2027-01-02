"""render_text, the text of every result type.

Implements one pure function that takes any of the five result types and returns the text a
person or an agent reads. The text of a query result is compact by default and detail is opt-in:
`verbose=True` prints every section; `include` adds back the definitions, what was read and the
SQL. The text of the four reports is in `_report_text`.

It reads only its argument: no package, no warehouse, no clock, no environment. A control
character in any value or name is printed as a visible escape. A table name reaches the text
only from six places (`tables_read`, `sql`, `sql_also`, `sql_remembered`, `to_set_one`,
`warehouse_error.message`); `physical_lineage` is never printed.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Sequence
from typing import Literal
from zoneinfo import ZoneInfo

from semantic_rails._report_text import (
    catalog_text,
    cell_text,
    check_text,
    fragment,
    plural,
    profile_text,
    sentence,
    table,
    values_text,
    visible_result,
    warehouse_said,
)
from semantic_rails.findings import ArgumentInvalid, Finding
from semantic_rails.reports import Catalog, CheckReport, Profile, Values
from semantic_rails.result import (
    Check,
    ForResult,
    GroupColumn,
    NotMeasuredReason,
    QueryResult,
    ResultColumn,
    TimeColumn,
    Unmatched,
    ValueColumn,
)
from semantic_rails.shapes import Cell, Grain

Include = Literal["definitions", "lineage", "sql"]
_INCLUDE_WORDS: tuple[Include, ...] = ("definitions", "lineage", "sql")


def render_text(
    result: QueryResult | Catalog | Values | CheckReport | Profile,
    *,
    include: Collection[Include] = (),
    verbose: bool = False,
) -> str:
    """The text of a query result or of a report.

    A query result's text is compact by default: `include` adds back the definitions, what was
    read from the warehouse or the SQL, and `verbose=True` prints every section. For the four
    reports the two change nothing.
    """
    if not isinstance(result, QueryResult | Catalog | Values | CheckReport | Profile):
        raise TypeError("render_text takes a QueryResult, Catalog, Values, CheckReport or Profile")
    words = _included(include)
    if not isinstance(verbose, bool):
        raise TypeError("verbose is true or false")
    if isinstance(result, QueryResult):
        # no value shapes the text; the four reports do the same in theirs
        shown = visible_result(result)
        return _query_text(shown, set(_INCLUDE_WORDS) if verbose else words, verbose=verbose)
    if isinstance(result, Catalog):
        return catalog_text(result)
    if isinstance(result, Values):
        return values_text(result)
    if isinstance(result, CheckReport):
        return check_text(result)
    return profile_text(result)


def _included(include: object) -> set[str]:
    """The words of `include`; a word that is not one of the three is `ArgumentInvalid` naming
    `include`, a value that is no collection a `TypeError`."""
    if isinstance(include, str) or not isinstance(include, Collection):
        raise TypeError('include is a collection of the words "definitions", "lineage", "sql"')
    if any(word not in _INCLUDE_WORDS for word in include):
        raise ArgumentInvalid(  # no finding echoes the value sent
            [
                Finding(
                    code="bad_value",
                    severity="error",
                    file=None,
                    line=None,
                    problem="include holds a word that is not one of the three sections it adds.",
                    fix='include takes "definitions", "lineage" and "sql"',
                )
            ]
        )
    return set(include)


# ---------------------------------------------------------------- the rows of a query's text

_VERDICT_WORDS = {
    "defined": "DEFINED",
    "composed": "COMPOSED",
    "more_than_one_meaning": "MORE THAN ONE MEANING",
    "not_available": "NOT AVAILABLE",
    "invalid_request": "INVALID REQUEST",
    "failed": "FAILED",
}
_VERDICT_LINE = {
    "defined": "every name in the query is one governed definition.",
    "composed": "built in this query from governed definitions.",
    "more_than_one_meaning": "nothing was run.",
    "not_available": "nothing was run.",
    "invalid_request": "nothing was run.",
}
_REASON_WORDS = {
    "not_defined": "not defined",
    "raw_column": "a raw column",
    "forbidden_by_rule": "forbidden by a rule",
    "unsupported": "unsupported",
    "no_route": "no route",
    "not_permitted": "not permitted",
}
_CHOSEN_BY_WORDS = {
    "own_key": "its own key",
    "caller_chain": "the chain the query wrote",
    "package_route": "the package's route",
    "single_way": "the only way",
    "measure_prefix": "the measure's own line",
}
_SET_BY_WORDS = {
    "call": "set by the call",
    "package": "set by the package",
    "default": "the default",
}
_ANSWERED = ("defined", "composed")


def _query_text(r: QueryResult, include: set[str], *, verbose: bool) -> str:
    """A query result's text, its rows in order.

    The default prints rows 1 to 11 and the first line of 16, the empty-periods lines only when
    a period was left out or filled; `include` adds 13, 14 and 15 each in its place, a dry run
    prints 15 (the SQL) without being asked. Asked for the SQL, the statements beside it come
    after the next page, so "the SQL above" is the answer's. A field withheld from the caller is null, so its
    row never prints. The package line ends the text whenever row 13 (the definitions) does not
    print.
    """
    sections: list[list[str]] = [[_verdict_line(r)]]
    if r.verdict == "failed" and r.warehouse_error is not None:
        sections.append([warehouse_said(r.warehouse_error)])  # first
    if r.verdict in (*_ANSWERED, "failed"):
        sections.append(_what(r) + _moments(r) + _for(r) + _rows_line(r))
    empty = _empty_periods(r) if verbose or _periods_left_out_or_filled(r) else []
    if r.rows is not None:
        block = _table(r)
        unmeasured = _not_measured(r)
        if unmeasured:  # straight after the rows, before anything read from them
            sections += [block, unmeasured]
            block = []
        block += _added_up(r)
        about = _about(r)
        if about:
            sections += [block, about]
            block = []
        sections.append(block + empty + _unmatched(r))
    elif r.verdict in _ANSWERED:
        sections.append(empty)
    sections.append(_ways(r))
    sections.append(_composed(r))
    sections.extend(_refusal(r))
    sections.append(_to_set_one(r))
    definitions = "definitions" in include and r.verdict != "invalid_request"
    if definitions:
        sections.append(_definitions(r))
    if "lineage" in include and r.tables_read is not None:
        sections.append(
            ["Read from the warehouse:"]
            + [f"  {name}: {', '.join(columns)}" for name, columns in r.tables_read.items()]
        )
    sql_printed = ("sql" in include or r.dry_run) and r.sql is not None
    if sql_printed:
        sections.append(["SQL:", r.sql or ""])
    if r.next_offset is not None:
        next_page = [f'Next page: the same query with "offset": {r.next_offset}.']
        if sql_printed:
            next_page.append("The whole table: run the SQL above yourself.")
        sections.append(next_page)
    if sql_printed and "sql" in include:
        sections += [[f"SQL ({other.for_}):", other.sql] for other in r.sql_also or ()]
        sections += [
            [f"SQL ({other.for_}), not run by this call, which used the rows held:", other.sql]
            for other in r.sql_remembered
        ]
    if not definitions:
        sections.append([f"Package {r.package}, revision {r.revision}."])
    return "\n\n".join("\n".join(lines) for lines in sections if lines)


def _periods_left_out_or_filled(r: QueryResult) -> bool:
    """The default prints row 6 only when `omitted` or `filled` is above 0."""
    if r.time is None:
        return False
    counts = r.time.empty_periods
    return (counts.omitted or 0) > 0 or (counts.filled or 0) > 0


# a connection that could not be opened sent nothing, so it is told apart
_FAILED_LINE = {
    "timeout": "the call ran past its time limit.",
    "memory_limit_exceeded": "DuckDB ran out of memory.",
    "connection_failed": "the connection could not be opened, so nothing was sent.",
}


def _verdict_line(r: QueryResult) -> str:
    word = _VERDICT_WORDS[r.verdict]
    if r.dry_run:
        word += " (dry run: nothing was run)"
    if r.verdict == "failed":
        kind = "" if r.warehouse_error is None else r.warehouse_error.kind
        return f"{word}: " + _FAILED_LINE.get(kind, "the warehouse returned an error.")
    if r.rows is None and r.statement_sent:
        return f"{word}: refused after a statement was sent to the warehouse; no rows came back."
    return f"{word}: {_VERDICT_LINE[r.verdict]}"


# ---------------------------------------------------------------- the checks not measured

_UNMEASURED_WORDS: dict[Check, str] = {
    "unmatched": "unmatched rows",
    "rows_total": "the row count",
    "data_through": "the data's last day",
    "for": "how many entities pass each for entry",
    "total": "totals",
    "column_summaries": "column summaries",
    "coverage": "the covered days",
}
_UNMEASURED_WHY: dict[NotMeasuredReason, str] = {
    "warehouse_error": "the warehouse returned an error",
    "timeout": "the call ran past its time limit",
    "memory_limit_exceeded": "DuckDB ran out of memory",
    "connection_failed": "the connection closed after an earlier check failed",
    "out_of_time": "the time for checks ran out",
    "unusable_dates": "the loads table does not give one usable pair of days for each table",
}


def _not_measured(r: QueryResult) -> list[str]:
    """A line for each check the answer came back without: what, why, and what the rows may hide."""
    return [
        f"Not measured: {_UNMEASURED_WORDS[entry.check]} ({_UNMEASURED_WHY[entry.reason]})."
        + _unknown_without(r, entry.check)
        for entry in r.not_measured
    ]


def _unknown_without(r: QueryResult, check: Check) -> str:
    if check == "unmatched":
        return " Rows may be missing from this answer."
    if check == "data_through":
        what = "The last period" if _grain(r) is not None else "The window"
        return f" {what} may be incomplete."
    if check == "coverage":
        return " No period is filled, and a period or a window may be incomplete."
    if check == "total":
        return " Each total is unknown."
    if check == "column_summaries":
        if _grain(r) is not None:
            return " Periods with no rows are not counted."
        if not any(isinstance(c, GroupColumn) for c in r.columns):
            return " The source may have no rows."
    return ""


def _missed(r: QueryResult, check: Check) -> bool:
    return any(entry.check == check for entry in r.not_measured)


# ---------------------------------------------------------------- rows 2 to 4


def _what(r: QueryResult) -> list[str]:
    lines = [r.computed] if r.computed is not None else []
    if r.time is None:
        return lines
    t = r.time
    listing = next((m for m in t.measures if not m.measure), None)
    today = t.now.astimezone(ZoneInfo(t.timezone)).date()
    if t.first_day is not None and t.last_day is not None:
        parts = [f"Window: {t.first_day.isoformat()} to {t.last_day.isoformat()}."]
        declared = any(m.declared_through for m in t.measures)
        late: dict[dt.date, list[str]] = {}
        incomplete = next((p for p in t.partial_periods or () if p.why == "data_not_through"), None)
        for m in t.measures if t.grain is None else ():
            if incomplete and (not incomplete.measures or m.measure in incomplete.measures):
                day = m.effective_through(today)
                if day is not None and t.first_day > day:
                    late.setdefault(day, []).append(m.measure)
        for day, names in sorted(late.items()):
            scope = " for " + ", ".join(names) if len(t.measures) > 1 else ""
            what = "coverage date" if declared else "data's last day"
            parts.append(f"The window lies after the {what} ({day}){scope}.")
    else:
        parts = ["No window: every row is read."]
        if t.as_of is not None:
            sources = (listing,) if listing is not None else t.measures
            models = dict.fromkeys(m.coverage_model for m in sources if m.coverage_model)
            source = f"declared by {', '.join(models)}" if models else "model declaration"
            parts.append(f"Data as of {t.as_of} ({source}).")
    for partial in t.partial_periods or ():
        affected = ", ".join(partial.measures)
        if partial.why == "empty_source":
            parts.append(f"No source rows are visible for {affected}.")
        elif partial.why == "before_first_row":
            parts.append(f"The window lies before the first source row for {affected}.")
        elif partial.why == "before_coverage":
            span = "The window" if t.grain is None else f"The {t.grain} of {partial.period}"
            parts.append(f"{span} has days before the first covered day of {affected}.")
        elif partial.why == "data_not_through" and t.grain is not None:
            read = [m for m in t.measures if not partial.measures or m.measure in partial.measures]
            days = {m.effective_through(today) for m in read} - {None}
            on = f" ({days.pop()})" if len(days) == 1 else ""
            scope = f" for {affected}" if affected else ""
            what = "coverage date" if any(m.declared_through for m in read) else "data's last day"
            parts.append(f"The {t.grain} of {partial.period} ends after the {what}{on}{scope}.")
    for m in t.measures:
        if m.declared_through is not None and (t.as_of is None or (listing and m.measure)):
            source = f" (model {m.coverage_model})" if m.coverage_model else ""
            start = f" from {m.declared_from}" if m.declared_from else ""
            parts.append(
                f"{m.measure or 'Listed rows'}: declared coverage{start} through "
                f"{m.declared_through}{source}."
            )
        if not m.measure:  # a listing: its rows, no measure
            if m.clock is not None:  # none set: no clock, several, or one the caller cannot see
                parts.append(f"The rows listed are dated by {m.clock}.")
        elif m.clock is not None:
            parts.append(f"{m.measure} dated by {m.clock}.")
        elif m.window_applied is False:
            parts.append(f"{m.measure} has no clock; the window did not apply to it.")
        else:
            parts.append(f"{m.measure} has no clock.")
    if r.dry_run and "time.measures[].declared_through" in r.null_reasons:
        parts.append("The loads table was not read, so the covered days are not known.")
    lines.append(" ".join(parts))
    return lines


def _moments(r: QueryResult) -> list[str]:
    lines = []
    if r.time is not None:
        for m in r.time.measures:
            for moment in m.moments:
                said = f"{moment.reads} read {moment.text}."
                lines.append(f"{m.measure}: {said}" if m.measure else said)
    day = "calendar closing day" if r.dry_run else "closing day"
    for c in _value_columns(r.columns):
        earlier = c.computed_over == "earlier_period" and "snapshot" in c.marks
        if c.read_on:
            days = ", ".join(entry.day.isoformat() for entry in c.read_on)
            also = ", and on an earlier period's" if earlier else ""
            lines.append(f"{c.name}: the balance on each period's {day} ({days}){also}.")
        elif earlier:
            lines.append(f"{c.name}: the balance on an earlier period's {day}.")
    return lines


def _for(r: QueryResult) -> list[str]:
    lines = []
    grain = r.time.grain if r.time is not None else None
    for entry in r.for_:
        clock = f" by {entry.clock}" if entry.clock is not None else ""
        lines.append(f"For: {entry.entry}, {entry.scope_text}{clock}.")
        passing = _passing(entry, grain)
        if passing:
            lines.append(passing)
    return lines


def _passing(entry: ForResult, grain: Grain | None) -> str:
    if not entry.passing:
        return ""
    counts = [p.entities for p in entry.passing]
    of = f" of {entry.of:,}" if entry.of is not None else ""
    many = f"{entry.entity}s"
    if len(counts) == 1:
        return f"{counts[0]:,}{of} {many} pass."
    per = grain or "period"
    return f"{min(counts):,} to {max(counts):,}{of} {many} pass, depending on the {per}."


def _rows_line(r: QueryResult) -> list[str]:
    if r.rows is None:
        return []
    total = f"{r.rows_total:,}" if r.rows_total is not None else "an unknown number"
    if not r.rows:
        return ["Rows: none."] if r.rows_total == 0 else [f"Rows: none on this page, of {total}."]
    order = ", ".join(o[: -len(" asc")] if o.endswith(" asc") else o for o in r.order)
    in_order = f", in order of {order}" if order else ""
    lines = [f"Rows: {r.offset + 1:,} to {r.offset + len(r.rows):,} of {total}{in_order}."]
    if r.next_offset is not None:
        grain = _grain(r)
        detail = (
            " Later periods may be on the next page."
            if grain and r.order[:1] == [f"{grain} asc"]
            else ""
        )
        follow = "follow" if r.rows_total is not None else "may follow"
        lines.append(f"Row limit {r.limit:,} reached. More rows {follow} this page.{detail}")
    return lines


# ---------------------------------------------------------------- row 5: the rows


def _table(r: QueryResult) -> list[str]:
    if not r.rows:
        return []
    heads = [_head(c) for c in r.columns]
    right = [_right_aligned(c) for c in r.columns]
    cells = ([_cell(c, v) for c, v in zip(r.columns, row, strict=False)] for row in r.rows)
    return table(heads, cells, right)


def _head(column: ResultColumn) -> str:
    if isinstance(column, ValueColumn) and column.unit is not None:
        return f"{column.name} ({column.unit})"
    return column.name


def _right_aligned(column: ResultColumn) -> bool:
    if isinstance(column, TimeColumn):
        return False
    if isinstance(column, GroupColumn):
        return column.type in ("integer", "decimal", "float")
    return column.type not in ("string", "boolean", "date", "timestamp")


def _cell(column: ResultColumn, value: Cell) -> str:
    if isinstance(column, TimeColumn) and isinstance(value, str):
        return _period_literal(value, column.grain)
    return cell_text(value)


def _summary_cell(column: ResultColumn | None, value: Cell) -> str:
    """A summary's min or max as the column's cells print."""
    return cell_text(value) if column is None else _cell(column, value)


def _period_literal(value: str, grain: Grain) -> str:
    """A period as printed: `2026-01`, `2026-Q1`, `2026`, a day or a week's first day in full."""
    try:
        day = dt.date.fromisoformat(value[:10])
    except ValueError:
        return value
    if grain == "month":
        return f"{day.year:04d}-{day.month:02d}"
    if grain == "quarter":
        return f"{day.year:04d}-Q{(day.month - 1) // 3 + 1}"
    if grain == "year":
        return f"{day.year:04d}"
    return day.isoformat()


def _added_up(r: QueryResult) -> list[str]:
    lines = []
    groups = ", ".join(c.name for c in r.columns if isinstance(c, GroupColumn)) or "groups"
    periods = f"{_grain(r) or 'period'}s"
    for c in _value_columns(r.columns):
        axes = (
            (groups, c.may_be_added_up.across_groups),
            (periods, c.may_be_added_up.across_periods),
        )
        for axis, may in axes:
            if may is None:
                continue
            start = f"{c.name} may be added up across {axis}"
            if may:
                total = f" ({cell_text(c.total)})" if c.total is not None else ""
                if not total and _missed(r, "total"):
                    total = " (total unknown)"
                lines.append(f"{start}: yes{total}.")
            else:
                total = f" {cell_text(c.total)} in all." if c.total is not None else ""
                lines.append(f"{start}: no.{total}")
    return lines


def _about(r: QueryResult) -> list[str]:
    """Row 5a: printed only when the page does not hold every row."""
    if r.column_summaries is None or r.rows is None or r.rows_total is None:
        return []
    if r.rows_total <= len(r.rows):
        return []
    columns = {c.name: c for c in r.columns}
    rows: list[list[str]] = []
    for name, s in r.column_summaries.items():
        column = columns.get(name)
        span = (
            f"{_summary_cell(column, s.min)} to {_summary_cell(column, s.max)}"
            if s.min is not None or s.max is not None
            else ""
        )
        if s.values is not None:
            text = f"{plural(s.values, 'value')}" + (f", {span}" if span else "")
        else:
            median = f", median {cell_text(s.median)}" if s.median is not None else ""
            text = (span + median).lstrip(", ") or "no values"
        rows.append([name, text])
    return [f"About all {r.rows_total:,} rows:"] + table(["", ""], rows, [False, False])[1:]


def _empty_periods(r: QueryResult) -> list[str]:
    """Row 6, whenever a grain was asked, the counts 0 included. On a dry run the counts are
    null and the line is left out."""
    if r.time is None or _grain(r) is None:
        return []
    e = r.time.empty_periods
    grouped = any(isinstance(c, GroupColumn) for c in r.columns)
    periods = "(group, period) pairs" if grouped else "periods"
    set_by = _SET_BY_WORDS[e.set_by]
    if e.fill == "none":
        if e.omitted is None:
            return []
        return [
            f"{e.omitted:,} {periods} in the window have no rows and are not shown"
            f' (fill: none, {set_by}). To show them as 0, add "fill": "zero" inside "time".'
        ]
    if e.filled is None:
        return []
    # a period that ends before the first covered day of a measure is filled with a blank
    blank = (
        f", or blank before a measure's first covered day (the latest: {r.time.coverage_from})"
        if r.time.coverage_from is not None
        else ""
    )
    lines = [
        f"{e.filled:,} of them are {periods} with no rows, shown as 0{blank}"
        f" (fill: zero, {set_by})."
    ]
    if e.omitted:
        if r.time.coverage_through is not None:
            lines.append(
                f"{e.omitted:,} {periods} after the coverage date ({r.time.coverage_through}) are not shown."
            )
            return lines
        if _missed(r, "coverage") or any(m.declared_through for m in r.time.measures):
            lines.append(
                f"Coverage is unknown for some measures. {e.omitted:,} empty {periods} are not shown."
            )
            return lines
        through = r.time.data_through.isoformat() if r.time.data_through is not None else "unknown"
        lines.append(
            f"{e.omitted:,} {periods} after the data's last day ({through}) are not shown."
        )
    return lines


# ---------------------------------------------------------------- row 7: unmatched

_BLANK_GROUP = ("blank_key", "no_member", "no_version", "no_any_member")


def _unmatched(r: QueryResult) -> list[str]:
    """Row 7: each case with rows above 0; the rows that land
    in the blank group under `Blank:`; snapshot gaps always, the zero periods on one line."""
    if not r.unmatched:
        return []
    several = len({u.measure for u in r.unmatched}) > 1
    blank: list[str] = []
    other: list[str] = []
    for u in r.unmatched:
        if u.case != "snapshot_missing" and u.rows:
            line = _unmatched_line(u)
            (blank if u.case in _BLANK_GROUP else other).append(
                f"{u.measure}: {line}" if several else line
            )
    other += _snapshot_gaps([u for u in r.unmatched if u.case == "snapshot_missing"], several)
    lines = [f"Blank: {blank[0]}"] + [f"       {line}" for line in blank[1:]] if blank else []
    return lines + other


def _snapshot_gaps(entries: Sequence[Unmatched], several: bool) -> list[str]:
    """Each period with entities missing on its own line; the periods with none on one line."""
    lines = []
    clean: dict[tuple[str, str, str | None, int | None], int] = {}
    for u in entries:
        if u.keys:
            lines.append(_measure_prefix(u, several) + _snapshot_line(u))
        else:
            key = (u.measure, u.step, u.gaps, u.of)
            clean[key] = clean.get(key, 0) + 1
    for (measure, step, gaps, of), days in clean.items():
        prefix = f"{measure}: " if several else ""
        out_of = f" of {of:,}" if of is not None else ""
        on = "the closing day" if days == 1 else f"any of the {days} closing days"
        setting = f" (gaps: {gaps})" if gaps is not None else ""
        lines.append(f"{prefix}0{out_of} {step}s have no row on {on}{setting}.")
    return lines


def _measure_prefix(u: Unmatched, several: bool) -> str:
    return f"{u.measure}: " if several else ""


def _snapshot_line(u: Unmatched) -> str:
    of = f" of {u.of:,}" if u.of is not None else ""
    day = u.day.isoformat() if u.day is not None else "the closing day"
    done = {
        "none": " and are left out",
        "carry_forward": " and are read from their last row before it",
    }.get(u.gaps or "", "")
    gaps = f" (gaps: {u.gaps})" if u.gaps is not None else ""
    return f"{u.keys or 0:,}{of} {u.step}s have no row on {day}{done}{gaps}."


def _unmatched_line(u: Unmatched) -> str:
    chain = u.step.split(".")
    last, earlier = chain[-1], chain[:-1]
    through = f", through {' and '.join(earlier)}," if earlier else ""
    count = u.rows or 0
    one = count == 1
    rows = plural(count, "row")
    keys = plural(u.keys, last) if u.keys is not None else f"some {last}s"
    if u.case == "no_member":
        verb = ("reaches" if one else "reach") if earlier else ("names" if one else "name")
        return f"{rows} {verb} {_a(last)}{through} that is not in the {last} list ({keys})."
    if u.case == "blank_key":
        if earlier:
            verb = "reaches" if one else "reach"
            return f"{rows} {verb} {_a(earlier[-1])} with no {last}."
        verb = "names" if one else "name"
        return f"{rows} {verb} no {last}."
    if u.case == "no_version":
        find = "finds" if one else "find"
        their = "its" if one else "their"
        return f"{rows} {find} no version of {their} {last}{through} at the row's moment ({keys})."
    if u.case == "two_versions":
        find = "finds" if one else "find"
        their = "its" if one else "their"
        stand = "stands" if one else "stand"
        return (
            f"{rows} {find} two versions of {their} {last}{through} at the row's moment and"
            f" {stand} in each group ({keys})."
        )
    if u.case == "no_any_member":
        have = "has" if one else "have"
        return f"{rows} {have} no member for {u.step}."
    if u.case == "filter_untested":
        be = "is" if one else "are"
        return f"{rows} could not be tested by {u.filter or 'a filter'} and {be} not in the answer."
    have = "has" if one else "have"
    be = "is" if one else "are"
    return f"{rows} {have} a blank {u.step} and {be} left out of the window."  # blank_clock


def _a(word: str) -> str:
    """The article before an entity's name; `u` words (user, unit) take `a`."""
    return f"an {word}" if word[:1] in "aeio" else f"a {word}"


# ---------------------------------------------------------------- rows 8 and 9


def _ways(r: QueryResult) -> list[str]:
    lines = []
    for entry in r.routing:
        if entry.used is None:
            continue  # nothing ran: the refusal's readings say what to send
        chosen = _CHOSEN_BY_WORDS[entry.chosen_by] if entry.chosen_by is not None else "the rules"
        words = _way_words(entry.used, entry.entity)
        if entry.measure:
            lines.append(f"{entry.measure} reaches {entry.entity} {words} ({chosen}).")
        else:  # a listing: no measure, the entry as the call wrote it
            lines.append(f"{entry.asked_by} reads {entry.entity} {words} ({chosen}).")
        used = entry.used.split(".")
        for way in entry.ways:
            if way.chain == used:
                continue
            if way.send is not None:
                lines.append(f"  Another way: {way.send}.")
            else:
                lines.append(
                    f"  Another way exists: {_way_words('.'.join(way.chain), entry.entity)}."
                    " The measure's own line decides it; a query cannot change what a measure"
                    " counts."
                )
    return lines


def _way_words(chain: str, entity: str) -> str:
    steps = chain.split(".")
    if steps and steps[-1] == entity:
        steps = steps[:-1]
    return f"through {' and '.join(steps)}" if steps else "by its own key"


def _composed(r: QueryResult) -> list[str]:
    if r.verdict != "composed":
        return []
    composed = {c.name: c for c in r.composed_columns}
    rows = []
    for c in _value_columns(r.columns):
        if c.basis == "composed" and c.name in composed:
            made = composed[c.name]
            same = (
                f"; same as the metric {made.same_as_metric}"
                if made.same_as_metric is not None
                else ""
            )
            rows.append([c.name, f"composed in this query: {made.expr}{same}"])
        else:
            rows.append([c.name, "defined" if c.basis == "defined" else "composed in this query"])
    return [f"{name.ljust(max(len(n) for n, _ in rows))}   {what}" for name, what in rows]


# ---------------------------------------------------------------- rows 10 and 11: refusals


def _refusal(r: QueryResult) -> list[list[str]]:
    if r.verdict == "not_available":
        return _not_available(r)
    if r.verdict == "more_than_one_meaning":
        return _more_than_one_meaning(r)
    if r.verdict == "invalid_request":
        return [[_error_line(e.at, e.problem, e.fix) for e in r.errors]]
    return []


def _about_line(r: QueryResult) -> str:
    message = sentence(r.message)
    return f"{r.subject}: {message}" if r.subject is not None else message


def _not_available(r: QueryResult) -> list[list[str]]:
    reason = _REASON_WORDS[r.reason] if r.reason is not None else "not available"
    out = [[_about_line(r), f"Reason: {reason}."]]
    if r.closest:
        out.append(
            ["Closest definitions:"]
            + [
                f"  {c.name} = {c.expr}" if c.expr is not None else f"  {c.name} ({c.kind})"
                for c in r.closest
            ]
        )
    if r.instead:
        lines = ["Available instead:"]
        for number, entry in enumerate(r.instead, 1):
            lines.append(f"{number}. {entry.means}")
            if entry.send is not None:
                lines.append(f"   Send: {fragment(entry.send)}")
        out.append(lines)
    readings = [(e.asked_by, b) for e in r.routing for b in e.by_name]
    if readings:
        lines = ["Readings you can send:"]
        for number, (asked_by, b) in enumerate(readings, 1):
            how = (
                "any member: a row may stand in more than one group"
                if b.overlapping
                else "by a role"
                if b.kind == "role"
                else "by name"
            )
            lines.append(f"{number}. {b.send}   ({how})")
            lines.append(f'   Send: "{b.send}" in place of "{asked_by}"')
        out.append(lines)
    if r.not_permitted is not None:
        out.append([f"To ask it: {r.not_permitted.fix}"])
    return out


def _more_than_one_meaning(r: QueryResult) -> list[list[str]]:
    lines: list[str] = []
    if r.options:
        for number, option in enumerate(r.options, 1):
            overlap = " A row may stand in more than one group." if option.overlapping else ""
            lines.append(f"{number}. {option.means}{overlap}")
            lines.append(f"   Send: {fragment(option.send)}")
    else:
        sends = [(e, w) for e in r.routing for w in e.ways if w.send is not None]
        for number, (entry, way) in enumerate(sends, 1):
            lines.append(f"{number}. {_way_words('.'.join(way.chain), entry.entity)}")
            lines.append(f'   Send: "{way.send}" in place of "{entry.asked_by}"')
    out = [[_about_line(r)]]
    if lines:
        out.append(lines)
        gives = "different rows" if _a_listing(r) else "different numbers"
        out.append([f"These are different questions and give {gives}."])
    return out


def _a_listing(r: QueryResult) -> bool:
    """A reply to a call with no metric: what it computed is `distinct` and its by entries
    (`distinct account.plan, status`), never a metric `by` its keys."""
    computed = r.computed or ""
    return computed.startswith("distinct ") and " by " not in computed


def _error_line(at: str, problem: str, fix: str) -> str:
    problem = problem.strip().rstrip(".")
    fix = fix.strip()
    return f"{at}: {problem}. {sentence(fix[:1].upper() + fix[1:])}"


def _to_set_one(r: QueryResult) -> list[str]:
    lines: list[str] = []
    for entry in r.routing:
        line = (
            f"To make it the package's choice, add to {entry.to_set_one}"
            if entry.to_set_one is not None
            else None
        )
        if line is not None and line not in lines:
            lines.append(line)
    return lines


# ---------------------------------------------------------------- row 13


def _definitions(r: QueryResult) -> list[str]:
    lines = [f"Definitions used (package {r.package}, revision {r.revision}):"]
    for d in r.definitions_used:
        line = f"  {d.name} = {d.expr}" if d.expr is not None else f"  {d.name}"
        lines.append(line + (" (internal)" if d.internal else ""))
    if not r.definitions_used:
        lines.append("  none")
    return lines


# ---------------------------------------------------------------- small readers


def _value_columns(columns: Sequence[ResultColumn]) -> list[ValueColumn]:
    return [c for c in columns if isinstance(c, ValueColumn)]


def _grain(r: QueryResult) -> Grain | None:
    for c in r.columns:
        if isinstance(c, TimeColumn):
            return c.grain
    return r.time.grain if r.time is not None else None
