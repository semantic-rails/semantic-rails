"""semantic_rails.api: the public Python functions.

Holds the exact signatures, the checks on the arguments that need only their types, and
`query`'s replies that need no later stage: a call with no metric, and a call or argument the
engine cannot read (`invalid_request`). Each later stage is wired in here.

`connection` is a map of options or an executor (`SqlExecutor`) on
warehouse operations that accept an executor. Export streams through a native warehouse connection.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable, Mapping, Sequence
from importlib import import_module
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from semantic_rails._arguments import (
    QUERY_TAG_FIX,
    TIMEOUT_FIX,
    ConnectionFault,
    connection_faults,
    query_tag_fault,
    timeout_fault,
)
from semantic_rails._call_errors import Place, at_of, call_errors
from semantic_rails._export import export
from semantic_rails._hidden import (
    answer_without_hidden,
    hidden_names,
    reference_hidden,
    shows_hidden_column,
)
from semantic_rails._render_text import render_text
from semantic_rails.call import Call, parse_call
from semantic_rails.caller_view import CallerView
from semantic_rails.contracts.model import Contract, MetricCatalog
from semantic_rails.findings import ArgumentInvalid, Finding
from semantic_rails.grammar import Reference
from semantic_rails.package_model import LoadedPackage, Package
from semantic_rails.refusal import CallError, Instead, Refusal
from semantic_rails.reports import (
    Catalog,
    CatalogEntry,
    CheckReport,
    ListRefusal,
    LoadsTable,
    MeasureEntry,
    MetricEntry,
    Profile,
    Values,
)
from semantic_rails.result import QueryResult, withhold_from_caller
from semantic_rails.seam import (
    BoundView,
    bind_view,
    check_view,
    condition_reach,
    not_permitted_message,
    permit,
    permit_clocks,
)

__all__ = [
    "SqlExecutor",
    "catalog",
    "check_package",
    "export",
    "export_contract",
    "load_package",
    "profile",
    "query",
    "render_text",
    "values",
]


class SqlExecutor(Protocol):
    """What `connection=` takes beside a map of options: an object
    that runs one statement and returns its rows. An optional attribute `supports_parameters` is
    read from the object when it has one, and is false otherwise; it is no member of the shape."""

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Sequence[Mapping[str, Any]]: ...


def load_package(path: str | Path) -> Package:
    _require_path(path, "path")
    from semantic_rails.loader import folder_name, load_package_texts, read_package, static_identity
    from semantic_rails.reports import CheckLive, CheckStatic, CheckSummary, PackageInvalid

    # the resolved folder, whatever path was given; no operating-system error leaves for the
    # path
    files, root = read_package(path)
    result = load_package_texts(files, root=root)
    if result.package is not None:
        return result.package
    name, warehouse = static_identity(files)
    report = CheckReport(
        package=name or folder_name(root),
        revision=None,
        warehouse=warehouse,
        static=CheckStatic(findings=list(result.findings)),
        live=CheckLive(
            ran=False, reason="package_error", seconds=0.0, items=[], warehouse_error=None
        ),
        compare=None,
        tests=None,
        summary=CheckSummary(fail=0, warn=0, ok=0, not_measured=0, stopped=0, failed=0),
    )
    raise PackageInvalid(report)


def check_package(
    package: str | Path | Package,
    *,
    live: bool = True,
    only: list[str] | None = None,
    models: list[str] | None = None,
    full: bool = False,
    counts_only: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    connection: Mapping[str, Any] | SqlExecutor | None = None,
    against: str | Path | Package | None = None,
    calls: Sequence[Mapping[str, Any] | str] | None = None,
    snapshot_id: str | None = None,
    suggest_links: bool | int = False,
    source_column: str | None = None,
    cache_dir: str | Path | None = None,
    recheck: bool = False,
) -> CheckReport:
    _require_loaded(package)
    _check_connection_argument(package, connection)
    import time
    from contextlib import ExitStack

    from semantic_rails._catalog import summarize_reachability
    from semantic_rails._check_history import CheckHistory
    from semantic_rails._connection import ConnectionFailed, opened_connection
    from semantic_rails._connection_executor import timed_out
    from semantic_rails._live_checks import CHECKS, live_items, summary_of
    from semantic_rails.db_parts.base import WarehouseAdapter
    from semantic_rails.loader import (
        folder_name,
        load_package_texts,
        read_package,
        read_package_folder,
        readable_folder,
        static_identity,
    )
    from semantic_rails.reports import (
        CheckLive,
        CheckStatic,
        CheckSummary,
        Compatibility,
        PackageInvalid,
    )

    if snapshot_id is not None and (not isinstance(snapshot_id, str) or not snapshot_id.strip()):
        raise _invalid_argument("snapshot_id must name a snapshot.", "supply a nonempty identifier")
    if calls is not None and (
        against is None or isinstance(calls, str) or not isinstance(calls, Sequence)
    ):
        raise _invalid_argument(
            "calls requires a baseline and a sequence.", "pass against and a list of calls"
        )

    def _texts_as_loaded(loaded_package: Package) -> dict[str, str] | None:
        """The package's texts, for the line each subject quotes, only while its folder still
        reads as what was loaded, every line where it was; else None, and each subject is
        printed from the loaded definitions. A Package never changes after it is loaded, and a
        folder that cannot be read now is no fault of the call."""
        root = loaded_package._loaded.root
        try:
            texts = read_package_folder(root) if root and Path(root).is_dir() else None
        except (OSError, UnicodeError):
            return None
        if texts is None or load_package_texts(texts, root=root).loaded != loaded_package._loaded:
            return None
        return texts

    _require_type(live, bool, "live is true or false")
    _require_type(recheck, bool, "recheck is true or false")
    if cache_dir is not None:
        _require_type(cache_dir, str | Path, "cache_dir is a folder")
        if not str(cache_dir).strip():
            raise _invalid_argument("cache_dir must name a folder.", "supply a nonempty path")
    _require_type(suggest_links, bool | int, "suggest_links is true, false or a whole number")
    if suggest_links < 0:
        raise _invalid_argument("suggest_links cannot be negative.", "pass true or a pair limit")
    if source_column is not None:
        _require_type(source_column, str, "source_column is a physical column name")
        if not suggest_links or not source_column.strip():
            raise _invalid_argument(
                "source_column needs link discovery and a physical column name.",
                "enable suggest_links and pass the column as listed by the warehouse",
            )
    seconds = _read_bounds(full, counts_only, timeout_s, max_rows)
    for listed, what in ((only, "only"), (models, "models")):
        if listed is not None and (
            isinstance(listed, str)
            or not isinstance(listed, list | tuple)
            or not all(isinstance(entry, str) for entry in listed)
        ):
            raise TypeError(f"{what} is a list of names, or None")
    if any(check not in CHECKS for check in only or ()):
        # an argument fault is ArgumentInvalid; the problem names the argument, never the value
        # sent, and the fix the names it takes
        raise ArgumentInvalid(
            [
                _argument_fault(
                    "only names a check the engine does not have.",
                    f"only takes these names: {', '.join(CHECKS)}",
                )
            ]
        )
    zero = CheckSummary(fail=0, warn=0, ok=0, not_measured=0, stopped=0, failed=0)
    files: dict[str, str] | None = None
    shown = ""  # the folder's name, for a package that names none
    if isinstance(package, Package):
        pkg: Package | None = package
        findings = list(package.findings)
        name: str | None = package.name
        warehouse: str | None = package.warehouse
        files = _texts_as_loaded(package)
    else:
        # the resolved folder, so a relative path reads the same files later; no
        # operating-system error leaves for the path
        files, root = read_package(package)
        shown = folder_name(root)
        result = load_package_texts(files, root=root)
        pkg, findings = result.package, list(result.findings)
        name, warehouse = (pkg.name, pkg.warehouse) if pkg is not None else static_identity(files)
        if pkg is not None and connection is not None:
            faults = connection_faults(pkg.warehouse, connection)
            if faults:
                raise ArgumentInvalid([_finding(fault) for fault in faults])
    loaded = pkg._loaded if pkg is not None else None
    if loaded is not None and any(model not in loaded.models for model in models or ()):
        raise ArgumentInvalid(  # as for only above
            [
                _argument_fault(
                    "models names a model the package does not have.",
                    f"models takes these names: {', '.join(sorted(loaded.models))}",
                )
            ]
        )

    comparison = None
    baseline = None
    pairs: list[Any] = []
    if against is not None and pkg is not None:
        from semantic_rails._compatibility import compare_packages

        baseline = against if isinstance(against, Package) else load_package(against)
        _require_loaded(baseline)
        reviewed = []
        for call in calls or ():
            data, errors = _read_call(call)
            if data is None or errors:
                raise _invalid_argument(
                    "Invalid review call.", "supply one JSON object with distinct keys per call"
                )
            reviewed.append(data)
        compared, pairs = compare_packages(baseline, pkg, reviewed)
        comparison = Compatibility.model_validate(compared)

    def report(live_part: CheckLive, summary: CheckSummary) -> CheckReport:
        return CheckReport(
            package=name or shown,
            revision=pkg.revision if pkg is not None else None,
            warehouse=warehouse,
            static=CheckStatic(
                findings=findings,
                reachability=summarize_reachability(pkg._loaded, catalog(pkg))
                if pkg is not None
                else None,
            ),
            live=live_part,
            compare=comparison,
            tests=None,
            summary=summary,
        )

    def not_run(reason: Literal["static", "package_error", "no_connection"]) -> CheckReport:
        return report(
            CheckLive(ran=False, reason=reason, seconds=0.0, items=[], warehouse_error=None), zero
        )

    if not isinstance(package, Package) and not readable_folder(package):
        # no folder to report on: the one case check_package raises
        raise PackageInvalid(not_run("package_error"))
    if pkg is None or loaded is None:  # no live check on a package with an error
        return not_run("package_error")
    if not live or (
        against is not None and connection is None and snapshot_id is None and not suggest_links
    ):
        return not_run("static")
    started = time.monotonic()
    stack = ExitStack()
    try:  # one connection for the call, read-only where the adapter can
        adapter = stack.enter_context(opened_connection(pkg, connection, time_zone=loaded.timezone))
    except ConnectionFailed as fault:  # the warehouse could not be reached
        failed = CheckLive(
            ran=False,
            reason="connection_failed",
            seconds=round(time.monotonic() - started, 3),
            items=[],
            warehouse_error=fault.error,
        )
        return report(failed, zero.model_copy(update={"failed": 1}))
    with stack:  # closed when the call ends
        if adapter is None:
            return not_run("no_connection")

        adapters: list[WarehouseAdapter] = [adapter]

        def reopen() -> WarehouseAdapter | None:
            # a new read-only session with the same options, after an item on a connection that
            # did not survive it; closed with the first when the call ends
            try:
                again = stack.enter_context(
                    opened_connection(pkg, connection, time_zone=loaded.timezone)
                )
            except ConnectionFailed:
                return None
            if again is not None:
                adapters.append(again)
            return again

        # an executor's row that lacks a column fails its own item where the row is read
        # (`_profiler._Session`), never the whole run
        history = None
        # A caller-supplied connection or executor can change tenancy between calls.
        if (
            cache_dir is not None
            and snapshot_id is not None
            and connection is None
            and loaded.root
            and loaded.connection
        ):
            selective = only is not None or models is not None
            history = CheckHistory(
                Path(cache_dir),
                loaded,
                snapshot_id=snapshot_id,
                refresh=recheck or full or selective,
                partial=selective,
            )
            stack.callback(history.save)  # persist invalidations even if a later check raises
        items = live_items(
            adapter,
            loaded,
            files,
            only=only,
            models=models,
            full=full,
            counts_only=counts_only,
            timeout_s=seconds,
            max_rows=max_rows,
            reopen=reopen,
            history=history,
        )
        items = [  # an executor's TimeoutError is kind timeout
            item.model_copy(update={"warehouse_error": timed_out(item.warehouse_error, adapters)})
            for item in items
        ]
        bounds: dict[str, Any] = dict(full=full, max_rows=max_rows, timeout_s=seconds)
        if comparison is not None and baseline is not None:
            from semantic_rails._compatibility_data import route_evidence

            evidence = route_evidence(
                baseline, pkg, pairs, adapters[-1], snapshot_id=snapshot_id, **bounds
            )
            comparison = comparison.model_copy(update={"data": evidence})
        suggestions = None
        if suggest_links:
            from semantic_rails._link_suggestions import suggest_links as discover_links

            cap = None if suggest_links is True else suggest_links
            suggestions = discover_links(
                loaded, adapters[-1], models, cap, source_column=source_column, **bounds
            )
    ran = CheckLive(
        suggestions=suggestions,
        snapshot_id=snapshot_id,
        ran=True,
        reason=None,
        seconds=round(time.monotonic() - started, 3),
        items=items,
        warehouse_error=None,
    )
    return report(ran, summary_of(items))


def catalog(
    package: Package,
    *,
    search: str | None = None,
    kind: str | None = None,
    name: str | None = None,
    tag: str | list[str] | None = None,  # one tag or a list
    caller_view: CallerView | None = None,
    tables_read: bool = False,  # fill each entry's own `tables_read`
) -> Catalog:
    _require_package(package)
    _require_type(tables_read, bool, "tables_read is true or false")
    caller_view = _require_view(caller_view)
    if caller_view is not None:  # a view with a fault raises
        _check_view_argument(package, caller_view)
    import difflib

    from semantic_rails._catalog import KINDS, catalog_entries, inspection_index
    from semantic_rails.reports import ListRefusal

    loaded = package._loaded

    def refused(code: Literal["unknown_kind", "not_defined"], message: str, fix: str) -> Catalog:
        refusal = ListRefusal(code=code, message=message, fix=fix)
        return Catalog(
            package=package.name, revision=package.revision, entries=[], total=0, refusal=refusal
        )

    if kind is not None and kind not in KINDS:
        return refused(
            "unknown_kind",
            f"{kind!r} is not a kind the catalog lists.",
            "kind is one of " + ", ".join(KINDS),
        )
    # _require_package has refused a Package rebuilt from its dump. Under a view, a hidden name
    # is absent and nothing says it exists: a name asked for that the view hides is refused as
    # one the package never defined
    inspecting = name is not None or bool(search)
    if inspecting:
        visible, suppliers = inspection_index(loaded, caller_view)
        entries = [e for e in visible if name is None or e.name == name]
    else:
        entries = catalog_entries(loaded, caller_view)
    if name is not None and not entries:
        closest = difflib.get_close_matches(
            name, sorted({e.name for e in visible}), n=3, cutoff=0.5
        )
        return refused(
            "not_defined",
            f"{name} is not a name this package defines.",
            ("the closest names: " + ", ".join(closest))
            if closest
            else "call catalog() with no name to see every name the package defines",
        )
    if kind is not None:
        entries = [e for e in entries if e.kind == kind]
    if inspecting:
        from semantic_rails._discovery import inspect_entries

        entries = inspect_entries(loaded, caller_view, suppliers, entries, name, search)
    if tag is not None:
        tags = {tag} if isinstance(tag, str) else set(tag)
        entries = [e for e in entries if tags & set(e.tags)]
    if inspecting and entries:
        # Resolve dimensions only for selected measures and metrics. Never expose cached lists.
        selected = {(e.kind, e.name): e.details for e in entries}
        entries = [
            e.model_copy(update={"details": list(selected[e.kind, e.name])})
            for e in catalog_entries(loaded, caller_view, exact={e.name for e in entries})
            if (e.kind, e.name) in selected
        ]
    if tables_read:
        entries = [
            e.model_copy(update={"tables_read": _tables_read_alone(package, e, caller_view)})
            for e in entries
        ]
    return Catalog(
        package=package.name,
        revision=package.revision,
        loads=_loads_shown(loaded, caller_view),
        entries=entries,
        total=len(entries),
        refusal=None,
    )


def _loads_shown(loaded: LoadedPackage, view: CallerView | None) -> LoadsTable | None:
    """The package's loads table as the catalog lists it; None to a caller who sees no SQL."""
    from semantic_rails._load_dates import loads_table

    loads = loaded.loads
    if loads is None or (view is not None and not view.sees_sql):
        return None
    return LoadsTable.model_validate(
        {
            "table": loads_table(loaded, loads),
            "name": loads.name,
            "from": loads.from_,
            "through": loads.through,
        }
    )


def _tables_read_alone(
    package: Package,
    entry: MeasureEntry | MetricEntry | CatalogEntry,
    view: CallerView | None,
) -> dict[str, list[str]] | None:
    """The `tables_read` of the caller's own dry run that names the entry alone. A measure or a
    metric that has to be told which of its clocks dates it reads what the dry runs by every clock
    read. No call names a clock alone: it reads its own column, on each table that lists it."""
    if view is not None and not view.sees_sql:
        return None
    if entry.kind == "clock":
        from semantic_rails.contracts._walk import named_columns, table_of

        loaded = package._loaded
        found: dict[str, set[str]] = {}
        for model, named in named_columns(loaded).items():
            own = {column for column, by in named.items() if f"clock:{entry.name}" in by}
            if own:
                found.setdefault(table_of(loaded, model), set()).update(own)
        return {table: sorted(found[table]) for table in sorted(found)}

    def read(call: dict[str, Any]) -> dict[str, list[str]] | None:
        return query(package, call, caller_view=view, dry_run=True).tables_read

    if not isinstance(entry, MeasureEntry | MetricEntry):
        return read({"by": [entry.name]})
    alone = read({"metrics": [entry.name]})
    if alone is not None or not entry.clocks:
        return alone
    dated = [read({"metrics": [entry.name], "time": {"clock": c}}) for c in entry.clocks]
    kept = [tables for tables in dated if tables is not None]
    if len(kept) < len(dated):
        return None
    return {
        table: sorted(set(kept[0][table]).intersection(*(tables[table] for tables in kept)))
        for table in kept[0]
        if all(table in tables for tables in kept)
    }


def values(
    package: Package,
    name: str,
    *,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
    caller_view: CallerView | None = None,
    connection: Mapping[str, Any] | SqlExecutor | None = None,
) -> Values:
    """One page of an attribute's or a dimension's values, each with how many members hold
    it, through the caller's view as `query` is; the listing itself is `_values.values_page`.
    Raises `ArgumentInvalid` for a malformed `connection`, a view with a fault, or a `limit` or
    `offset` out of range, and
    `TypeError` for an argument of the wrong type; nothing else."""
    _require_package(package)
    _require_type(name, str, "name is an attribute's or dimension's name")
    _require_type(search, str | None, "search is text, or None")
    _require_type(limit, int, "limit is a whole number")
    _require_type(offset, int, "offset is a whole number")
    caller_view = _require_view(caller_view)
    _check_connection_argument(package, connection)
    _check_page(limit, offset)
    named_in: LoadedPackage = package._loaded  # the package, or the edition, `name` is read in
    if caller_view is not None:  # before any connection
        _check_view_argument(package, caller_view)
        hidden = hidden_names(package._loaded, caller_view)
        if hidden and caller_view.hidden_as == "not_defined":
            from semantic_rails._undefined import edition

            named_in = edition(package, hidden)._loaded
        stopped = _values_stopped(package, name, caller_view, connection, named_in)
        if stopped is not None:
            return Values(
                name=name,
                count_of=None,
                as_of=None,
                values=[],
                total=0,
                offset=offset,
                limit=limit,
                refusal=stopped,
                warehouse_error=None,
            )
    from semantic_rails._values import values_page

    return values_page(
        package,
        name,
        search=search,
        limit=limit,
        offset=offset,
        view=caller_view,
        connection=connection,
        named_in=named_in,
    )


def _check_page(limit: int, offset: int) -> None:
    """A `limit` below 1, an `offset` below 0, or either past a signed 64-bit integer, is an
    argument fault, `ArgumentInvalid`. The problem names the argument, never the value sent."""
    largest = 2**63 - 1
    faults = []
    if not 1 <= limit <= largest:
        faults.append(_argument_fault("limit is not a whole number from 1.", "pass limit=50"))
    if not 0 <= offset <= largest:
        faults.append(_argument_fault("offset is not a whole number from 0.", "pass offset=0"))
    if faults:
        raise ArgumentInvalid(faults)


def _unhidden(error: CallError, unnamed: set[str]) -> CallError:
    """A fault whose fix offers a name the caller's view hides, one the call did not write
    (``unnamed``), offers the catalog instead: nothing says a hidden name exists (no part of a
    refusal, every fix included, prints one)."""
    from semantic_rails._hidden import text_hidden

    leaks_fix = text_hidden(error.fix, unnamed)
    leaks_problem = text_hidden(error.problem, unnamed)
    if not leaks_fix and not leaks_problem:
        return error
    return CallError(
        at=error.at,
        problem=f"{error.at} is not read as written." if leaks_problem else error.problem,
        fix="use a name catalog() lists for you" if leaks_fix else error.fix,
    )


def _check_view_argument(package: Package, view: CallerView) -> None:
    """`ArgumentInvalid` for a view with a fault, on `catalog` and `values`, which have no
    verdict; each finding names the place in the view and no value."""
    faults = check_view(package._loaded, view)
    if faults:
        raise ArgumentInvalid(
            [
                Finding(
                    code="bad_value",
                    severity="error",
                    file=None,
                    line=None,
                    problem=f"{fault.at}: {fault.problem}",
                    fix=fault.fix,
                )
                for fault in faults
            ]
        )


def _values_stopped(
    package: Package, name: str, view: CallerView, connection: object, named_in: LoadedPackage
) -> ListRefusal | None:
    """What the caller's view stops of a `values` call, in this order: a hidden attribute, then
    a table that cannot reach a filtered entity, both
    `not_permitted`; then, for a name the package defines, a row condition on a warehouse whose
    adapter binds nothing, `unsupported`. The tables are those that list the values: the one
    that supplies the attribute, and the own table of each entity or role a chain passes (a
    role's attribute is its entity's). A name that is no
    attribute, key or dimension the package defines is the values piece's to answer, never
    `unsupported`; nothing is sent. A name hidden as one nothing defines is no name of the
    edition it is read in (`named_in`)."""
    from semantic_rails.grammar import GrammarError, parse
    from semantic_rails.reports import ListRefusal
    from semantic_rails.seam import not_permitted_fix

    loaded = package._loaded
    try:
        reference = parse(name, "reference")
    except GrammarError:
        return None  # not an attribute: the values piece answers it
    assert isinstance(reference, Reference)
    hidden = hidden_names(loaded, view)
    suppliers = _value_tables(named_in, reference)

    def refused(cause: str, entity: str | None) -> ListRefusal:
        found = not_permitted_fix(cause, entity, [name])
        return ListRefusal(
            code="not_permitted",
            message=not_permitted_message(found),
            fix=found.fix,
            not_permitted=found,
        )

    spelled = named_in is loaded  # an edition defines no hidden name
    if spelled and reference_hidden(loaded, reference, hidden, suppliers or ()) is not None:
        return refused("hidden_name", None)
    if suppliers is None:
        return None  # not a name the package defines: the values piece answers not_defined
    filtered = sorted(e for e in view.row_conditions if e in loaded.graph.entities)
    for wanted in ("cannot_reach", "no_single_way"):
        for entity in filtered:
            if any(condition_reach(loaded, m, entity, view).cause == wanted for m in suppliers):
                # a hidden entity is never named
                return refused("hidden_name", None) if entity in hidden else refused(wanted, entity)
    from semantic_rails._connection import native_refuses_row_conditions

    if filtered and native_refuses_row_conditions(loaded, connection):
        return ListRefusal(
            code="unsupported",
            message=(
                "A row condition needs a warehouse whose adapter binds parameters, and this one "
                "binds none, so nothing ran."
            ),
            fix="ask on a warehouse that binds parameters, or without a row condition",
        )
    return None


def _value_tables(loaded: LoadedPackage, reference: Reference) -> list[str] | None:
    """The tables a `values` call of one name reads, or None when the package defines no such
    name: a bare dimension, every table that lists it; an entity, its own table; a chain, the own
    table of each entity or role it passes, and the table that supplies its last attribute (a
    chain that ends in an entity or a role reads that entity's key, from the tables passed). A
    chain that starts with a role is listed from the table that holds the role, which is read
    too (the same on every warehouse)."""
    from semantic_rails._hidden import roles
    from semantic_rails.routing import _own_columns
    from semantic_rails.seam import own_table

    entities = loaded.graph.entities
    by_role = roles(loaded)
    steps = [step.name for step in reference.steps]
    pairs = {f"{one}.{two}" for one, two in itertools.pairwise(steps)}
    if not loaded.unknown.isdisjoint({*steps, *pairs}):
        return None  # an edition: no name of it
    if len(steps) == 1:
        if steps[0] in entities:
            found = own_table(loaded, steps[0])
            return None if found is None else [found]
        dim_holders = [m for m, d in loaded.models.items() if steps[0] in _own_columns(d)]
        if dim_holders:
            listed = [m for m in dim_holders if steps[0] in loaded.models[m].dimensions]
            return listed or None
        if steps[0] in by_role and not any(steps[0] in d.derived for d in loaded.models.values()):
            holders = [
                m for m, d in loaded.models.items() if any(k.role == steps[0] for k in d.keys)
            ]
            return holders or None
        return None
    passed: list[str] = []
    for step in steps[:-1]:
        entity = step if step in entities else by_role.get(step)
        if entity is None or entity not in entities:
            return None
        passed.append(entity)
    tables = [own_table(loaded, e) for e in passed]
    if steps[0] not in entities:  # a role: the tables whose key lines name it
        tables[:0] = [
            m for m, d in loaded.models.items() if any(k.role == steps[0] for k in d.keys)
        ]
    last = steps[-1]
    supplier = entities[passed[-1]].attributes.get(last)
    if supplier is not None:
        tables.append(supplier)
    elif last in entities or last in by_role:
        tables.append(own_table(loaded, last if last in entities else by_role[last]))
    elif last not in _key_columns(loaded, passed[-1]):
        return None
    if any(t is None or t not in loaded.models for t in tables):
        return None
    return list(dict.fromkeys(t for t in tables if t is not None))


def _key_columns(loaded: LoadedPackage, entity: str) -> set[str]:
    """How a chain writes an entity's own key: the entity's name, or its own table's key column."""
    from semantic_rails.seam import own_table

    words = {entity}
    own = own_table(loaded, entity)
    if own is not None:
        for key in loaded.models[own].keys:
            if key.entity == entity and key.role is None and len(key.columns) == 1:
                words.add(key.columns[0])
    return words


def query(
    package: Package,
    call: Mapping[str, Any],
    *,
    caller_view: CallerView | None = None,
    dry_run: bool = False,
    connection: Mapping[str, Any] | SqlExecutor | None = None,
    timeout_s: float | None = None,
    query_tag: str | None = None,
) -> QueryResult:
    """What query does, in order (`_query`). A metric that nests more
    metrics inside one another than the engine's walks read is refused `not_available`,
    `unsupported`, never raised: `_query` refuses it where routing, the
    view's binding and the statement builder read the call, after the view's own checks."""
    return _query(
        package,
        call,
        caller_view=caller_view,
        dry_run=dry_run,
        connection=connection,
        timeout_s=timeout_s,
        query_tag=query_tag,
    )


def _query(
    package: Package,
    call: Mapping[str, Any] | str,
    *,
    caller_view: CallerView | None = None,
    dry_run: bool = False,
    connection: Mapping[str, Any] | SqlExecutor | None = None,
    timeout_s: float | None = None,
    query_tag: str | None = None,
    prepare_export: Callable[[Call, Any, Any, Any], None] | None = None,
) -> QueryResult:
    """What query does, in order.

    Every fault of the call (no metric and no `by` entry among them), of the arguments beside it,
    of the call against the package's names and of the caller's view (`check_view`) is one
    `errors[]` entry of an `invalid_request` reply. Then, with a view, `permit`: a hidden name, or
    a table the call counts or lists that cannot reach a filtered entity, is `not_permitted` on
    every warehouse. Then `check_formula` and `route_call`, or for a call with no metric what a
    listing does not take and `route_listing`: a refusal they decide is the reply. Then, with a
    view, `bind_view` (on a
    warehouse that binds nothing a row condition is `unsupported` here); `build_statements`
    through the bound view; `verify_statement` on every statement; and, on a run, every statement
    on the call's one connection with its values bound apart from its text (`_answer`). With
    `sees_sql` false the six table-naming fields are withheld on every reply. Nothing about the
    call makes it raise.
    """
    from semantic_rails._answer import answer
    from semantic_rails._internal_names import as_written, told, unwritten, written_internal
    from semantic_rails._query_route import (
        answerable_only,
        decide,
        hidden_routing,
        order_inputs,
        package_faults,
        refusal_reply,
        too_deep,
        without_hidden,
    )
    from semantic_rails._undefined import answered_as_seen, decide_seen, edition, route_names
    from semantic_rails.routing import members_read

    _require_package(package)
    _require_type(dry_run, bool, "dry_run is true or false")
    caller_view = _require_view(caller_view)
    loaded = package._loaded
    data, errors = _read_call(call)
    view_echo = (
        None
        if caller_view is None
        else {"row_conditions_applied": [], "sees_sql": caller_view.sees_sql}
    )
    asked_dry_run = dry_run is True or (data is not None and data.get("dry_run") is True)
    read: Call | None = None
    if data is not None:
        if _names_nothing(data):
            errors.append(_NOTHING_NAMED)
        try:
            read = Call.model_validate(data)
        except ValidationError as error:
            errors.extend(call_errors(error))
    errors.extend(_argument_errors(package, connection, timeout_s, query_tag))
    hidden = hidden_names(loaded, caller_view)
    internal = written_internal(loaded, data, hidden)
    if internal:  # a word that is no name for a call; an answer to it is given below
        reply = _query(
            unwritten(package, internal),
            call,
            caller_view=caller_view,
            dry_run=True,
            connection=connection,
            timeout_s=timeout_s,
            query_tag=query_tag,
        )
        if reply.verdict not in ("defined", "composed"):
            to_author = None
            if caller_view is None and read is not None:
                asked = parse_call(read)
                to_author = told(reply, internal - {m.name for m in asked.metrics if m.composed})
            if to_author is not None:
                return refusal_reply(
                    package, to_author, asked, dry_run=asked_dry_run, view_echo=view_echo
                )
            return as_written(reply).model_copy(update={"dry_run": asked_dry_run})
    # The package a refusal speaks of: under a view that answers a hidden name as one nothing
    # defines, the edition of it with those names left out
    said_of = package
    as_undefined = caller_view is not None and caller_view.hidden_as == "not_defined"
    if as_undefined and hidden:
        said_of = edition(package, hidden)
    if read is not None:
        errors.extend(package_faults(said_of, read, frozenset() if as_undefined else hidden))
    if caller_view is not None:  # step 1: the view's own faults, in the same list
        errors.extend(check_view(loaded, caller_view))
    if errors or read is None:
        # a fault of the view speaks to the embedder who built it; a fault of the call never
        # offers a hidden name the call did not write (an edition has none to offer)
        if not as_undefined:
            from semantic_rails._hidden import text_hidden

            written = _written(data)
            unnamed = {h for h in hidden if not text_hidden(written, {h})}
            errors = [
                e if e.at.startswith("caller_view") else _unhidden(e, unnamed) for e in errors
            ]
        return _could_not_read(package, data, errors, asked_dry_run, view_echo)
    if caller_view is not None and said_of is package:  # step 2: what the call may see
        sorted_call = order_inputs(loaded, parse_call(read), hidden)
        found = permit(loaded, sorted_call, caller_view)
        if found is not None:
            stopped = Refusal(
                "not_available",
                "not_permitted",
                None,
                not_permitted_message(found),
                not_permitted=found,
            )
            return refusal_reply(
                package,
                stopped,
                parse_call(read),
                dry_run=asked_dry_run,
                view_echo=view_echo,
                hidden=hidden,
            )
    try:  # a metric nested deeper than these walks read
        decided: Any
        if caller_view is None or said_of is package:
            decided = decide(
                package, read, dry_run=asked_dry_run, view_echo=view_echo, hidden=hidden
            )
        else:  # steps 2 and 3 in the whole package, then in its edition
            decided = decide_seen(package, said_of, read, caller_view, hidden)
            if isinstance(decided, Refusal):
                if decided.not_permitted is None:
                    decided = answerable_only(said_of, decided, read, hidden)
                decided = refusal_reply(
                    said_of,
                    decided,
                    parse_call(read),
                    dry_run=asked_dry_run,
                    view_echo=view_echo,
                    hidden=hidden,
                )
        if isinstance(decided, QueryResult):
            return decided
        bound: BoundView | None = None
        if caller_view is not None:  # step 3: the clock the router chose, which no call wrote
            by_time = permit_clocks(loaded, decided, caller_view)
            if by_time is not None:
                return refusal_reply(
                    package,
                    Refusal(
                        "not_available",
                        "not_permitted",
                        None,
                        not_permitted_message(by_time),
                        not_permitted=by_time,
                    ),
                    decided.call,
                    dry_run=asked_dry_run,
                    view_echo=view_echo,
                    hidden=hidden,
                )
        if caller_view is not None:  # step 4: what each table the call reads is read through
            binding = bind_view(loaded, decided, caller_view, connection=connection)
            if isinstance(binding, Refusal):
                return refusal_reply(
                    said_of,
                    binding,
                    decided.call,
                    dry_run=asked_dry_run,
                    view_echo=view_echo,
                    hidden=hidden,
                )
            bound = binding
            view_echo = {  # never a hidden name
                "row_conditions_applied": [e for e in bound.applied if e not in hidden],
                "sees_sql": caller_view.sees_sql,
            }
        read_from, members = package, members_read(loaded, decided, hidden)
        if members is not loaded:
            read_from = package.model_copy()
            read_from._loaded = members
        replied = answer(
            read_from,
            read,
            decided,
            dry_run=asked_dry_run,
            view_echo=view_echo,
            connection=connection,
            timeout_s=timeout_s,
            query_tag=query_tag,
            view=caller_view,
            bound=bound,
            prepare_export=prepare_export,
        )
    except RecursionError:  # the view's own checks and `permit` have passed: nothing hidden
        return too_deep(said_of, read, dry_run=asked_dry_run, view_echo=view_echo)
    if isinstance(replied, QueryResult):
        if hidden:  # the package's route may pass a hidden name the call never wrote
            routing = hidden_routing(loaded, replied.routing, hidden)
            replied = answer_without_hidden(
                loaded, replied.model_copy(update={"routing": routing}), hidden
            )
            if as_undefined:
                replied = answered_as_seen(replied, decided.call)
            composed = {m.name for m in decided.call.metrics if m.composed}
            if shows_hidden_column(loaded, replied, hidden, composed):
                # a statement reads a column the view hides, though the call named none: the
                # SQL and what it read are withheld, as they are with `sees_sql` false
                replied = withhold_from_caller(replied)
        return replied
    if said_of is not package:  # a statement's own sentence may name a step on its way
        own = {m.name for m in decided.call.metrics if m.composed}
        replied = without_hidden(loaded, replied, route_names(loaded, hidden) - own, own)
    if replied.not_permitted is None:
        replied = answerable_only(said_of, replied, read, hidden)
    return refusal_reply(
        said_of,
        replied,
        decided.call,
        dry_run=asked_dry_run,
        view_echo=view_echo,
        hidden=hidden,
    )


def export_contract(
    package: str | Path | Package,
    *,
    format: Literal["contract", "metrics"] = "contract",
    physical_types: bool = True,
    connection: Mapping[str, Any] | SqlExecutor | None = None,
) -> Contract | MetricCatalog:
    """The package's v1 contract.

    A path is loaded first (`PackageInvalid` when it does not load); a malformed `connection` raises
    `ArgumentInvalid`. With `physical_types=False` no connection is opened. Otherwise column types
    and whether a named column exists are read on at most one connection, read-only, from the
    argument or the package's own map; only from DuckDB in 0.4.0. A
    connection that is missing, cannot open or cannot be read leaves the types out and the columns
    unchecked; the export never fails for it. `format="metrics"` returns the
    metric document of version 2, which reads no warehouse.
    """
    _require_loaded(package)
    if format not in ("contract", "metrics"):
        raise ValueError('format is "contract" or "metrics"')
    _require_type(physical_types, bool, "physical_types is true or false")
    _check_connection_argument(package, connection)
    pkg = package if isinstance(package, Package) else load_package(package)
    faults = [] if connection is None else connection_faults(pkg.warehouse, connection)
    if faults:
        raise ArgumentInvalid([_finding(fault) for fault in faults])
    if format == "metrics":  # the metric document, from the package alone
        from semantic_rails._catalog import catalog_entries
        from semantic_rails.contracts._metrics import metric_catalog

        entries = catalog_entries(pkg._loaded)
        named = [e for e in entries if e.kind in ("measure", "metric")]
        return metric_catalog(pkg._loaded, {e.name: e.model_dump(mode="json") for e in named})
    from semantic_rails._connection import opened_connection
    from semantic_rails.contracts._walk import table_of
    from semantic_rails.contracts.producer import package_contract, read_column_catalog

    loaded = pkg._loaded
    catalog = None
    if physical_types and loaded.warehouse == "duckdb":
        tables = sorted({table_of(loaded, model) for model in loaded.models})
        try:
            with opened_connection(loaded, connection) as warehouse:
                if warehouse is not None:
                    catalog = read_column_catalog(warehouse, tables)
        except Exception:  # cannot open: as with no connection
            catalog = None
    return package_contract(loaded, catalog)


def profile(
    package: str | Path | Package,
    table: str | None = None,
    *,
    full: bool = False,
    counts_only: bool = False,
    timeout_s: float = 30.0,
    max_rows: int = 1_000_000,
    connection: Mapping[str, Any] | SqlExecutor | None = None,
) -> Profile:
    _require_loaded(package)
    if table is not None and not isinstance(table, str):
        raise TypeError("table is a warehouse table's name, or None")
    seconds = _read_bounds(full, counts_only, timeout_s, max_rows)
    _check_connection_argument(package, connection)
    from contextlib import ExitStack

    from semantic_rails import _profiler
    from semantic_rails._connection import ConnectionFailed, opened_connection
    from semantic_rails._connection_executor import timed_out

    facts = _profiler.package_facts(package)  # package.yml only, when given a path
    faults = [] if connection is None else connection_faults(facts.warehouse, connection)
    if faults:
        raise ArgumentInvalid([_finding(fault) for fault in faults])
    stack = ExitStack()
    try:  # one connection for the call, read-only where the adapter can
        adapter = stack.enter_context(opened_connection(facts, connection))
    except ConnectionFailed as fault:  # the warehouse could not be reached
        failed = _profiler.profile_of(None, facts, table, unreachable=fault)
        # the connection module's own error: kind connection_failed
        return failed.model_copy(update={"warehouse_error": fault.error})
    with stack:  # closed when the call ends
        # an executor's row that lacks a column fails the profile where the row is read
        # (`_profiler._Session`)
        done = _profiler.profile_of(
            adapter,
            facts,
            table,
            full=full,
            counts_only=counts_only,
            timeout_s=seconds,
            max_rows=max_rows,
        )
        error = timed_out(done.warehouse_error, [adapter])
        return (
            done
            if error is done.warehouse_error
            else done.model_copy(update={"warehouse_error": error})
        )


# ---------------------------------------------------------------- the arguments' own types


def _read_bounds(full: object, counts_only: object, timeout_s: object, max_rows: object) -> float:
    """The arguments `check_package` and `profile` share, each of the wrong type a `TypeError`;
    the bound in seconds, where one too large for a float is no bound, as an infinite one is."""
    _require_type(full, bool, "full is true or false")
    _require_type(counts_only, bool, "counts_only is true or false")
    _require_type(max_rows, int, "max_rows is a whole number of rows")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int | float):
        raise TypeError("timeout_s is a number of seconds")
    # a value out of range is the argument fault, ArgumentInvalid, itself a ValueError (these
    # two functions raise nothing but ArgumentInvalid and PackageInvalid)
    if not timeout_s > 0:
        raise ArgumentInvalid(
            [_argument_fault("timeout_s is not a number of seconds above 0.", "pass timeout_s=30")]
        )
    if max_rows < 1:  # type: ignore[operator]
        raise ArgumentInvalid(
            [
                _argument_fault(
                    "max_rows is not 1 or more.", "pass max_rows=1000000, or leave it out"
                )
            ]
        )
    return float(timeout_s) if timeout_s < 1e300 else float("inf")


def _invalid_argument(problem: str, fix: str) -> ArgumentInvalid:
    return ArgumentInvalid([_argument_fault(problem, fix)])


def _argument_fault(problem: str, fix: str) -> Finding:
    return Finding(
        code="bad_value", severity="error", file=None, line=None, problem=problem, fix=fix
    )


def _require_package(package: object) -> None:
    if not isinstance(package, Package):
        raise TypeError("package is a Package, as load_package returns it")
    _require_loaded(package)


def _require_loaded(package: object) -> None:
    """A `Package` rebuilt from its dump carries nothing that was loaded: every public function
    given one raises `TypeError`. It never reads the folder again."""
    if isinstance(package, Package) and package._loaded is None:
        raise TypeError("package is a Package rebuilt from its dump: call load_package")


def _require_path(path: object, name: str) -> None:
    if not isinstance(path, str | Path):
        raise TypeError(f"{name} is a package folder, as a str or a Path")


def _require_type(value: object, kind: Any, message: str) -> None:
    """An argument of the wrong Python type; true and false are not numbers."""
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is int):
        raise TypeError(message)


def _require_view(caller_view: object) -> CallerView | None:
    """A view is a `CallerView`, whose structure Pydantic checks. Anything
    else is an argument of the wrong Python type, and so is a view built
    past Pydantic's checks (`model_construct`) whose fields do not hold: the view is read again
    from its fields, and the copy is the view the call goes on with."""
    if caller_view is None:
        return None
    if not isinstance(caller_view, CallerView):
        raise TypeError("caller_view is a CallerView, or None")
    try:
        return CallerView.model_validate(
            {
                "hidden_names": caller_view.hidden_names,
                "row_conditions": {
                    entity: {"where": condition.where, "params": condition.params}
                    for entity, condition in caller_view.row_conditions.items()
                },
                "shared": caller_view.shared,
                "sees_sql": caller_view.sees_sql,
                "hidden_as": caller_view.hidden_as,
            },
            strict=True,
        )
    except (AttributeError, TypeError, ValueError):  # pydantic's ValidationError is a ValueError
        raise TypeError("caller_view is a CallerView, or None") from None


def _check_connection_argument(package: object, connection: object) -> None:
    """`ArgumentInvalid` for a malformed `connection=`.

    Its keys depend on the warehouse. Given a path, the warehouse is in `package.yml`, which only
    the loader reads, so the check waits for the function's own piece; a path raises nothing here.
    """
    if isinstance(package, Package):
        faults = [] if connection is None else connection_faults(package.warehouse, connection)
        if faults:
            raise ArgumentInvalid([_finding(fault) for fault in faults])
    else:
        _require_path(package, "package")


def _finding(fault: ConnectionFault) -> Finding:
    return Finding(
        code=fault.code,
        severity="error",
        file=None,
        line=None,
        problem=fault.problem,
        fix=fault.fix,
    )


# ---------------------------------------------------------------- query's own replies


def _read_call(call: object) -> tuple[dict[str, Any] | None, list[CallError]]:
    """The call as a plain dict, from a mapping or from JSON text.

    JSON text that is not one object, or that repeats a key, is `invalid_request`; the data is
    None only when there is no object to read at all.
    """
    if isinstance(call, Mapping):
        return _plain(call), []
    if not isinstance(call, str):
        raise TypeError("call is a mapping, or a JSON object as text")
    errors: list[CallError] = []
    try:
        read = json.loads(call, object_pairs_hook=_JsonObject, parse_int=_json_int)
        data = _unpacked(read, (), errors)
    except (ValueError, RecursionError):  # not JSON, or nested past what Python can read
        data = None
    if not isinstance(data, dict):
        not_json = CallError(
            at="call",
            problem="The call is not one JSON object.",
            fix='send one JSON object, such as {"metrics": ["emails_sent"]}',
        )
        return None, [not_json]
    return data, errors


def _json_int(text: str) -> int:
    """A whole number of the JSON text. One with more digits than Python reads from text is
    far beyond any bound the call checks, so it is read as one just past signed 64 bits, of its
    sign: the fault is then reported at its own key, not at `call`."""
    try:
        return int(text)
    except ValueError:
        return -(2**64) if text.startswith("-") else 2**64


class _JsonObject(dict[str, Any]):
    """One JSON object of the text, with the keys it repeats, since a dict keeps only the last
    value (the same key twice in the JSON text is a fault)."""

    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        super().__init__(pairs)
        seen: set[str] = set()
        self.repeated: list[str] = []
        for key, _ in pairs:
            if key in seen and key not in self.repeated:
                self.repeated.append(key)
            seen.add(key)


def _unpacked(value: Any, place: Place, errors: list[CallError]) -> Any:
    """The value as plain dicts and lists, noting each repeated key at its place in the call. An
    object a later repeat of its own key replaced is not in the call; its parent key is noted."""
    if isinstance(value, _JsonObject):
        for key in value.repeated:
            at = at_of((*place, key))
            errors.append(CallError(at=at, problem=f"{at} is sent twice.", fix="send it once"))
        return {key: _unpacked(inner, (*place, key), errors) for key, inner in value.items()}
    if isinstance(value, list):
        return [_unpacked(inner, (*place, index), errors) for index, inner in enumerate(value)]
    return value


def _plain(call: Mapping[str, Any]) -> dict[str, Any]:
    """A plain dict for the `Call` model, which is strict: a read-only mapping is still a call."""
    data = dict(call)
    if isinstance(data.get("time"), Mapping):
        data["time"] = dict(data["time"])
    if isinstance(data.get("metrics"), list):
        data["metrics"] = [
            dict(entry) if isinstance(entry, Mapping) else entry for entry in data["metrics"]
        ]
    return data


def _written(data: Mapping[str, Any] | None) -> str:
    """The call as text, for whether it wrote a name; a key JSON has no text for (a tuple) is
    written as Python writes it."""
    if data is None:
        return ""
    try:
        return json.dumps(data, default=str)
    except (TypeError, ValueError):
        return repr(data)


def _names_nothing(data: Mapping[str, Any]) -> bool:
    """No metric and no `by` entry to list: `metrics` and `by` each missing or an empty list.
    A call that also carries a key the call does not have is refused at that key alone, each
    such key named with its fix."""
    metrics, by = data.get("metrics", []), data.get("by", [])
    if not (isinstance(metrics, list) and not metrics and isinstance(by, list) and not by):
        return False
    known = {field.alias or name for name, field in Call.model_fields.items()}
    return all(key in known for key in data)


_NOTHING_NAMED = CallError(
    at="metrics",
    problem="a call names a metric, or a by entry to list",
    fix='name a measure or metric in "metrics", or list with "by" alone: '
    '{"by": ["<entity>.<attribute>"]}',
)


def _argument_errors(
    package: Package, connection: object, timeout_s: object, query_tag: object
) -> list[CallError]:
    """The arguments beside the call, each fault at the argument's name."""
    from semantic_rails._connection import executor_argument_faults, is_executor

    errors: list[CallError] = []
    if connection is not None:
        for fault in connection_faults(package.warehouse, connection):
            at = "connection" if fault.key is None else f"connection.{fault.key}"
            errors.append(CallError(at=at, problem=fault.problem, fix=fault.fix))
    if is_executor(connection):  # set them in the executor
        for found in executor_argument_faults(timeout_s, query_tag):
            at = "timeout_s" if found.problem.startswith("timeout_s") else "query_tag"
            errors.append(CallError(at=at, problem=found.problem, fix=found.fix))
        return errors
    problem = timeout_fault(timeout_s)
    if problem:
        errors.append(CallError(at="timeout_s", problem=problem, fix=TIMEOUT_FIX))
    problem = query_tag_fault(query_tag)
    if problem:
        errors.append(CallError(at="query_tag", problem=problem, fix=QUERY_TAG_FIX))
    return errors


def _could_not_read(
    package: Package,
    data: Mapping[str, Any] | None,
    errors: list[CallError],
    dry_run: bool,
    view_echo: dict[str, Any] | None,
) -> QueryResult:
    """`invalid_request`, every fault one entry of `errors`."""
    return _refusal(
        package,
        verdict="invalid_request",
        reason=None,
        subject=None,
        message="the call could not be read",
        instead=[],
        errors=errors,
        page=_page(data),
        dry_run=dry_run,
        view_echo=view_echo,
    )


def _page(data: Mapping[str, Any] | None) -> tuple[int, int]:
    """The call's limit and offset where they are valid; otherwise the defaults."""
    limit, offset = 50, 0
    if data is not None:
        sent_limit, sent_offset = data.get("limit"), data.get("offset")
        if type(sent_limit) is int and sent_limit >= 1:
            limit = sent_limit
        if type(sent_offset) is int and sent_offset >= 0:
            offset = sent_offset
    return limit, offset


def _refusal(
    package: Package,
    *,
    verdict: Literal["not_available", "invalid_request"],
    reason: Literal["unsupported"] | None,
    subject: str | None,
    message: str,
    instead: list[Instead],
    errors: list[CallError],
    page: tuple[int, int],
    dry_run: bool,
    view_echo: dict[str, Any] | None,
    time: dict[str, Any] | None = None,
) -> QueryResult:
    """A reply on which nothing ran: every key of a reply present, null or empty where it
    does not apply. `sql_also` is an empty list. For a caller who may not see SQL the
    six table-naming fields are null and listed as withheld."""
    withheld = view_echo is not None and not view_echo["sees_sql"]
    limit, offset = page
    result = QueryResult.model_validate(
        {
            "verdict": verdict,
            "reason": reason,
            "message": message,
            "subject": subject,
            "computed": None,
            "package": package.name,
            "revision": package.revision,
            "columns": [],
            "rows": None,
            "rows_total": None,
            "offset": offset,
            "limit": limit,
            "next_offset": None,
            "order": [],
            "column_summaries": None,
            "time": time,
            "for": [],
            "unmatched": None,
            "routing": [],
            "composed_columns": [],
            "options": [],
            "closest": [],
            "instead": [entry.model_dump(mode="json") for entry in instead],
            "errors": [entry.model_dump(mode="json") for entry in errors],
            "not_permitted": None,
            "warehouse_error": None,
            "definitions_used": [],
            "tables_read": None,
            "physical_lineage": None,
            "sql": None,
            "sql_also": [],
            "caller_view": view_echo,
            "dry_run": dry_run,
            "statement_sent": False,
            "null_reasons": {},
        }
    )
    # the six fields withheld and listed on every reply
    return withhold_from_caller(result) if withheld else result


# The public functions may be called from several threads at once, the first
# calls included. The modules they import inside a function (to keep this module's own import
# light and free of cycles) are imported here, once, when this module is imported: a first call
# then never meets a module another thread is still importing, which raises `ImportError` on a
# name of a partially initialized module. The list is every engine module those functions, and
# the modules they read, import inside a function, the DuckDB adapter's among them.
_IMPORTED_AT_IMPORT = (
    "semantic_rails._answer",
    "semantic_rails._arguments",
    "semantic_rails._catalog",
    "semantic_rails._connection",
    "semantic_rails._connection_adapters",
    "semantic_rails._internal_names",
    "semantic_rails._live_checks",
    "semantic_rails._profiler",
    "semantic_rails._query_route",
    "semantic_rails._report_text",
    "semantic_rails._statements",
    "semantic_rails._warehouse_errors",
    "semantic_rails.compiler",
    "semantic_rails.contracts",
    "semantic_rails.contracts._metrics",
    "semantic_rails.contracts._walk",
    "semantic_rails.contracts.model",
    "semantic_rails.contracts.producer",
    "semantic_rails.db",
    "semantic_rails.db_parts.base",
    "semantic_rails.db_parts.common",
    "semantic_rails.db_parts.duckdb_setup",
    "semantic_rails.dialects",
    "semantic_rails.lineage",
    "semantic_rails.loader",
    "semantic_rails.package_files",
    "semantic_rails.package_model",
    "semantic_rails.reports",
    "semantic_rails.shapes",
    "semantic_rails.sql_preparation",
)
for _module in _IMPORTED_AT_IMPORT:
    import_module(_module)
