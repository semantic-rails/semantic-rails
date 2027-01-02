"""The Query MCP tools: catalog, values, query and, with --export-dir, export_dataset.

What each tool takes, and how it replies:

- `catalog` takes `search`, `kind` and `name`; `catalog()`'s `tag` is not offered. `values` takes
  `name` (required), `search`, `limit` and `offset`. `query` takes the call's keys,
  `dry_run` among them, and an optional `include` list that only the text reply reads, and
  nothing else: `timeout_s` and `query_tag` are the operator's start
  flags, and `connection` and `caller_view` are never an agent's.
- Every parameter is typed in the listing, loosely enough that a fault reaches the engine: no
  `minimum` and no closed list on a key the engine checks. `catalog` and
  `values` refuse a key they do not take (a key is never accepted and
  ignored); a parameter sent as null is left out. The `query` tool's schema is the listing only:
  the server hands the call to `query()` as sent, which reads it and names each fault, an unknown
  key or a wrong type included, as `invalid_request` with its fix, `isError` false.
  A kind the catalog does not list is its refusal `unknown_kind`. `catalog` and
  `values` take their arguments as sent and check their types as the Python functions do (a
  wrong type is Python's `TypeError` there): an argument of the wrong type, or
  `values` without its `name`, is the refusal `argument_invalid` with its fix, `isError` false,
  which echoes no value sent. A whole number sent as 50.0 is a wrong type,
  as `values()` reads it: refused, never coerced.
- Oversized text catalog listings summarize matches by kind. With `--typed` a reply is one
  line and the typed result as `structuredContent`.
- The operator may supply a connection factory for warehouse tools and set the query timeout and tag.
- A package that does not load is a tool error that gives the count of its errors; the check
  report, which names model files, goes to the operator's log.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path
from typing import Any

from semantic_rails import (
    Catalog,
    CheckReport,
    Package,
    PackageInvalid,
    QueryResult,
    SqlExecutor,
    Values,
    catalog,
    load_package,
    query,
    values,
)
from semantic_rails._connection_adapters import SharedFiles
from semantic_rails._connection_deadline import Managed, connection_deadline, deadline_scope

from ._serve import Refused, Repeats, Reply, Tool, text_of

INSTRUCTIONS = (
    "Answers questions from one semantic package: governed measures and metrics, split by "
    "entities, attributes and time. Find names with catalog, an attribute's values with values, "
    "then ask with query. Write names as catalog lists them, never a table or SQL. A refusal is "
    "an answer: it says why and what to send instead."
)

# Not an enum: a kind the catalog does not list is its refusal `unknown_kind`, with the fix,
# not a tool error.
KIND_DESCRIPTION = "measure, metric, dimension, attribute, entity, role or clock"


def _texts(description: str) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description}


# The call keys, and the six of `time`, as the listing shows them. The server
# holds a call to none of it: the engine reads the call and names each fault with its fix,
# so a limit of 0 or a bare string in `by` is `invalid_request`, not a tool error.
CALL_PROPERTIES: dict[str, Any] = {
    "metrics": {
        "type": "array",
        "items": {
            "anyOf": [
                {"type": "string"},
                {"type": "object", "additionalProperties": {"type": "string"}},
            ]
        },
        "description": 'Names, or {"n": "formula"}: a / b, count_distinct(dim), rank(a desc), at(a, key)',
    },
    "by": _texts("Split by: entity, dimension, entity.attribute, role.attribute"),
    "where": _texts(
        "\"status = 'x'\"; contains, starts_with, ends_with ignore case (no like, ilike)"
    ),
    "for": _texts('Entity filters: "account with sms_sent > 1", "account with any(user)"'),
    "having": _texts('Result filters; rank aliases filter after ranking: "r = 1"'),
    "show": _texts("Output columns in this order; omit keys used only to group, every row stays"),
    "distinct": {"type": "boolean", "description": "False keeps duplicate rows in a listing"},
    "include_empty": {
        "type": "boolean",
        "description": "True adds members with no rows: counts and sums 0, averages blank",
    },
    "time": {
        "type": "object",
        "properties": {
            "from": {
                "type": "string",
                "description": "First period: 2026, 2026-Q1, 2026-01, 2026-01-05",
            },
            "to": {"type": "string", "description": "Last period, included"},
            "grain": {"type": "string", "description": "day, week, month, quarter or year"},
            "clock": {"type": "string", "description": "Which clock dates the measures"},
            "fill": {"type": "string", "description": "Empty periods: none or zero"},
            "now": {
                "type": "string",
                "description": "The moment taken as now: 2026-07-01T00:00:00Z",
            },
        },
        "description": "Window (both ends included), grain, clock, fill, now",
    },
    "order": _texts('"emails_sent desc"; default: the grouping columns'),
    "limit": {"type": "integer", "description": "Rows in this page, at least 1; default 50"},
    "offset": {"type": "integer", "description": "Rows skipped; the next page"},
    "dry_run": {"type": "boolean", "description": "true: compile and explain, run nothing"},
}

INCLUDE: dict[str, Any] = {  # read by the text reply only
    "type": "array",
    "items": {"enum": ["definitions", "lineage", "sql"]},
    "description": "Sections the text adds: definitions used, tables read, SQL (each check's too)",
}

QUERY_DESCRIPTION = (
    'Use catalog names. {"metrics":["<measure>"],"by":["<entity>.<attribute>"],'
    '"time":{"from":"2026-01","to":"2026-03","grain":"month"}}. '
    'With "metrics": [] the query lists the by columns. Formulas include '
    "share(m across key), rolling(m, 7 days), running(m), max(dimension). "
    "One may name an earlier one."
)
CATALOG_DESCRIPTION = (
    "Find measures, metrics, dimensions, entity.attribute, roles, entities and clocks. "
    "Search names, descriptions or source columns. Use an exact name for full details."
)
VALUES_DESCRIPTION = (
    "List the values of one entity, dimension or attribute (entity.attribute), with how many "
    "members hold each, a page at a time."
)


Connection = Mapping[str, Any] | SqlExecutor
ConnectionFactory = Callable[[], Connection]

# Warehouses whose calls take turns, since every connection to them in one process shares state:
# DuckLake opens its catalog file for writing, and MotherDuck's connections are one database.
_IN_TURN = frozenset({"ducklake", "motherduck"})


@dataclass(frozen=True)
class Operator:
    """What the operator set at start: never an agent's."""

    typed: bool
    timeout_s: float | None
    query_tag: str | None
    connection_factory: ConnectionFactory | None = None
    duckdb_limit: int = 10**9

    turns: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    unfinished: set[threading.Event] = field(default_factory=set, repr=False, compare=False)
    files: SharedFiles = field(default_factory=SharedFiles, repr=False, compare=False)

    @contextmanager
    def connected(self, package: Package, *, dry_run: bool = False) -> Iterator[Connection | None]:
        """The connection of one call, within its deadline. Calls overlap, except that an
        embedder's factory and executor are used by one call at a time, as are the warehouses of
        `_IN_TURN`; a call waits for its turn before its deadline starts."""
        in_turn = package.warehouse in _IN_TURN
        factory = None if dry_run else self.connection_factory
        with ExitStack() as turn, ExitStack() as within:
            if not dry_run and (in_turn or factory is not None):
                turn.enter_context(self.turns)
            within.enter_context(self.deadline())
            if factory is None:
                yield None
                return
            with deadline_scope(None):
                connection = factory()
            if isinstance(connection, Mapping) and not in_turn:
                turn.close()  # the engine opens a connection of the call's own from the map
            yield connection

    def deadline(self) -> AbstractContextManager[None]:
        return connection_deadline(
            self.timeout_s if self.timeout_s is not None else 30,
            self.unfinished,
            Managed(self.duckdb_limit, self.files),
        )

    def timeout(self, connection: Connection | None) -> float | None:
        if self.timeout_s is not None:
            return self.timeout_s or None  # zero disables the bound
        # Borrowed executors own their deadlines. Explicit options reach query for validation.
        return 30.0 if connection is None or isinstance(connection, Mapping) else None


class Loaded:
    """The package, loaded once and again when one of its files changes (a server may keep
    the input between calls, never an answer). A load that fails is written to
    the operator's log once, when it is first seen."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._seen: tuple[tuple[str, int, int], ...] | None = None
        self._outcome: Package | CheckReport | None = None

    def package(self) -> Package:
        with self._lock:
            if not self.root.is_dir():
                self._seen, self._outcome = None, None
                raise Refused(
                    "The package folder this server serves is not there; the operator starts "
                    "the server again with --path.",
                    "package_missing",
                )
            seen = _fingerprint(self.root)
            if seen != self._seen or self._outcome is None:
                try:
                    self._outcome = load_package(self.root)
                except PackageInvalid as invalid:
                    self._outcome = invalid.report
                    print(f"The package does not load:\n{text_of(invalid.report)}", file=sys.stderr)
                self._seen = seen
            outcome = self._outcome
        if isinstance(outcome, CheckReport):
            raise PackageInvalid(outcome)  # a new exception each call, its own traceback
        return outcome


def _fingerprint(root: Path) -> tuple[tuple[str, int, int], ...]:
    """Every file of the package folder with its size and time, hidden folders left out."""
    found: list[tuple[str, int, int]] = []
    for folder, folders, files in os.walk(root):
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        for name in sorted(files):
            path = Path(folder, name)
            try:
                stat = path.stat()
            except OSError:
                continue
            found.append((str(path.relative_to(root)), stat.st_mtime_ns, stat.st_size))
    return tuple(found)


_CATALOG_BYTES = 16 * 1024
# Match render_text's visible escapes for controls and Unicode line separators.
_ESCAPES = {
    code: chr(code).encode("unicode_escape").decode("ascii")
    for code in (*range(32), *range(127, 160), 0x2028, 0x2029)
}


def _catalog_overview(found: Catalog) -> str:
    """Use only visible matches. Share space across kinds and keep names before details."""
    head = text_of(found.model_copy(update={"entries": []}))
    if len(head.encode()) > _CATALOG_BYTES // 2:
        head = f"Catalog with {found.total} matches."
    head += "\nNarrow with catalog(search=...) or use catalog(name=...) for full details."
    groups: dict[str, list[tuple[str, str]]] = {}
    for entry in found.entries:
        name = entry.name.translate(_ESCAPES) + (" [restricted]" if entry.cannot_reach else "")
        detail = "" if entry.cannot_reach else " | ".join(entry.details).translate(_ESCAPES)
        groups.setdefault(entry.kind, []).append((name, detail))

    def heading(kind: str, shown: int, omitted: int) -> str:
        return f"\n{kind} ({shown} shown, {omitted} omitted)"

    # Reserve the widest possible count labels. Include only whole names and details.
    left = (
        _CATALOG_BYTES
        - len(head.encode())
        - sum(len(heading(kind, len(items), len(items)).encode()) for kind, items in groups.items())
    )
    shown: dict[str, list[str]] = {kind: [] for kind in groups}
    extras = []
    for batch in zip_longest(*groups.values()):
        for kind, item in zip(groups, batch, strict=True):
            if item is None:
                continue
            name, detail = item
            size = len(name.encode()) + 1
            if size <= left:
                left -= size
                if detail:
                    extras.append((kind, len(shown[kind]), "  " + detail))
                shown[kind].append("\n" + name)
    for kind, i, suffix in extras:
        size = len(suffix.encode())
        if size <= left:
            shown[kind][i] += suffix
            left -= size
    return head + "".join(
        heading(kind, len(lines), len(groups[kind]) - len(lines)) + "".join(lines)
        for kind, lines in shown.items()
    )


def tools(loaded: Loaded, operator: Operator) -> list[Tool]:
    """List tools enabled by the operator."""

    def typed_or_text(
        result: QueryResult | Catalog | Values, line: str, include: Sequence[str] = ()
    ) -> Reply:
        if operator.typed:
            return Reply(line, structured=result.model_dump(mode="json"))
        return Reply(text_of(result, include))

    def run_catalog(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=operator.typed) or argument_refused(
            "catalog", arguments, CATALOG_ARGUMENTS, typed=operator.typed
        )
        if refused is not None:
            return refused
        found = catalog(
            loaded.package(),
            search=arguments.get("search"),
            kind=arguments.get("kind"),
            name=arguments.get("name"),
        )
        line = (
            f"catalog: {found.refusal.code}"
            if found.refusal is not None
            else f"catalog: {found.total} entries"
        )
        reply = typed_or_text(found, line)
        if (
            not operator.typed
            and arguments.get("name") is None
            and found.refusal is None
            and len(reply.text.encode()) > _CATALOG_BYTES
        ):
            return Reply(_catalog_overview(found))
        return reply

    def run_values(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=operator.typed) or argument_refused(
            "values", arguments, VALUES_ARGUMENTS, typed=operator.typed
        )
        if refused is not None:
            return refused
        package = loaded.package()
        with operator.connected(package) as connection:
            page = values(
                package,
                arguments["name"],
                search=arguments.get("search"),
                limit=arguments.get("limit", 50),
                offset=arguments.get("offset", 0),
                connection=connection,
            )
        if page.refusal is not None:
            line = f"values: {page.refusal.code}"
        elif page.warehouse_error is not None:
            line = f"values: {page.warehouse_error.kind}"
        else:
            line = f"values: {page.total} values"
        return typed_or_text(page, line)

    def run_query(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        # `include` is the text reply's, never the call's; sent twice, it is
        # refused as the other tools refuse a repeat, since no verdict carries it
        if repeats is not None and "include" in repeats.places:
            return sent_twice(("include",), typed=operator.typed)
        include = arguments.get("include", [])
        call: Any = (
            {key: value for key, value in arguments.items() if key != "include"}
            if repeats is None
            else repeats.text(leave_out=("include",))
        )
        package = loaded.package()
        with operator.connected(package, dry_run=arguments.get("dry_run") is True) as connection:
            result = query(
                package,
                call,
                connection=connection,
                timeout_s=operator.timeout(connection),
                query_tag=operator.query_tag,
            )
        return typed_or_text(result, verdict_line(result), include)

    text = {"type": "string"}
    return [
        Tool(
            "catalog",
            CATALOG_DESCRIPTION,
            {
                "type": "object",
                "properties": {
                    "search": {**text, "description": "Match name, description or source column"},
                    "kind": {**text, "description": KIND_DESCRIPTION},
                    "name": {**text, "description": "One name, returned in full"},
                },
                "additionalProperties": False,
            },
            run_catalog,
            holds=_untyped(("search", "kind", "name")),
        ),
        Tool(
            "values",
            VALUES_DESCRIPTION,
            {
                "type": "object",
                "properties": {
                    "name": {**text, "description": "As a call writes it: account.plan or plan"},
                    "search": {**text, "description": "Keep values that hold this text"},
                    "limit": {"type": "integer", "description": "At least 1; default 50"},
                    "offset": {"type": "integer", "description": "Default 0"},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            run_values,
            holds=_untyped(("name", "search", "limit", "offset")),
        ),
        Tool(
            "query",
            QUERY_DESCRIPTION,
            {"type": "object", "properties": {**CALL_PROPERTIES, "include": INCLUDE}},
            run_query,
            holds={"type": "object", "properties": {"include": INCLUDE}},
        ),
    ]


def verdict_line(result: QueryResult) -> str:
    """The one line under `--typed`: the verdict and the
    row count, or the reason when there are no rows, or that a dry run ran nothing; then the
    checks the answer came back without."""
    verdict = result.verdict
    if result.rows is not None:
        count = "unknown" if result.rows_total is None else result.rows_total
        line = f"{verdict}: {count} {'row' if count == 1 else 'rows'}"
        checks = ", ".join(entry.check for entry in result.not_measured)
        return f"{line}; not measured: {checks}" if checks else line
    if result.reason is not None:
        return f"{verdict}: {result.reason}"
    if result.errors:
        count = len(result.errors)
        return f"{verdict}: {count} {'error' if count == 1 else 'errors'} in the call"
    if result.warehouse_error is not None:
        return f"{verdict}: {result.warehouse_error.kind}"
    if result.dry_run:
        return f"{verdict}: dry run, nothing was run"
    return str(verdict)


def _untyped(names: Sequence[str]) -> dict[str, Any]:
    """What the server holds a `catalog` or `values` call to: its parameters' names only. A type
    or a missing `name` is the tool's refusal with a fix, not a tool error."""
    return {
        "type": "object",
        "properties": {name: {} for name in names},
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class Argument:
    """One argument of `catalog` or `values`, as the Python function types it: what it is, and
    the fix when it is sent of another type or, if required, left out."""

    name: str
    kind: type
    problem: str
    fix: str
    required: bool = False

    def fits(self, value: Any) -> bool:
        return isinstance(value, self.kind) and not isinstance(value, bool)


CATALOG_ARGUMENTS = (
    Argument("search", str, "search is text.", 'send search as a string: "email".'),
    Argument("kind", str, "kind is text.", f"send kind as one word: {KIND_DESCRIPTION}."),
    Argument("name", str, "name is text.", 'send name as a string: "emails_sent".'),
)
VALUES_ARGUMENTS = (
    Argument(
        "name",
        str,
        "name is an entity's, attribute's or dimension's name, as text, and is required.",
        'send name as catalog lists it: "account.plan" or "account".',
        required=True,
    ),
    Argument("search", str, "search is text.", 'send search as a string: "pro".'),
    Argument("limit", int, "limit is a whole number.", "send limit as a whole number, 1 or more."),
    Argument(
        "offset", int, "offset is a whole number.", "send offset as a whole number, 0 or more."
    ),
)


def argument_refused(
    function: str, arguments: dict[str, Any], expected: Sequence[Argument], *, typed: bool
) -> Reply | None:
    """The refusal `argument_invalid` for arguments of the wrong type or a required one left
    out, each with its fix, `isError` false: the tool read the call and
    says what to send instead. No value sent is echoed. None when every argument fits."""
    wrong = [
        argument
        for argument in expected
        if (argument.name in arguments and not argument.fits(arguments[argument.name]))
        or (argument.required and argument.name not in arguments)
    ]
    if not wrong:
        return None
    if typed:
        errors = [{"at": a.name, "problem": a.problem, "fix": a.fix} for a in wrong]
        return Reply(
            f"{function}: argument_invalid",
            structured={"refusal": "argument_invalid", "errors": errors},
        )
    lines = [f"{function} refused the arguments: nothing was run."]
    lines.extend(f"{a.problem} Fix: {a.fix}" for a in wrong)
    return Reply("\n".join(lines))


def repeat_refused(repeats: Repeats | None, *, typed: bool) -> Reply | None:
    """A key sent twice to a tool that has no verdict to carry it: a tool error naming the key
    (send it once)."""
    if repeats is None:
        return None
    return sent_twice(repeats.places, typed=typed)


def sent_twice(places: Sequence[str], *, typed: bool) -> Reply:
    """The tool error for keys sent twice, each named at its place."""
    text = f"{', '.join(places)} is sent twice; send it once."
    structured = {"failure": "key_sent_twice", "at": list(places)} if typed else None
    return Reply(text, structured=structured, is_error=True)
