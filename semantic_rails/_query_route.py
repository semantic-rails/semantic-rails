"""semantic_rails._query_route: what `query` decides before any SQL is built.

Implements the call faults that need the package's names (a table or model name where an entity
is due, `any()` and a measure in `where`, a `time.clock` no measure's table lists, an `order` or
`having` entry that names no result column, a composition named like a definition or one that
names itself), then `check_formula` on every formula and `route_call`, or, for a call with no
metric, what a listing does not take and `route_listing`; and the reply for a refusal decided
there: the verdict, reason, subject, message, `options`, `closest`, `instead` and `routing`, with
nothing compiled. Every refusal has the per-entity forms of its `instead` whose entity does not
reach the measure dropped before it leaves. For api.py only.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import fields, is_dataclass, replace
from typing import Any

from semantic_rails import _hidden
from semantic_rails._answer import computed_text, now_of, refusal_time
from semantic_rails._catalog import catalog_entries
from semantic_rails._comparison_types import column_pairs
from semantic_rails.call import (
    Call,
    ParsedCall,
    ParsedMetric,
    formula_names,
    having_fix,
    parse_call,
)
from semantic_rails.compiler import build_statements
from semantic_rails.grammar import (
    ChainStep,
    Formula,
    GrammarError,
    MeasureFacts,
    NameRef,
    Reference,
    check_formula,
    names_in,
    parse,
    print_tree,
)
from semantic_rails.package_files import references_in
from semantic_rails.package_model import LoadedPackage, Package
from semantic_rails.refusal import CallError, Closest, Instead, Refusal, RoutingEntry
from semantic_rails.result import QueryResult, withhold_from_caller
from semantic_rails.routing import (
    UNANSWERED,
    VERDICT_RANK,
    RoutedCall,
    _disallowed,
    call_faults,
    column_readers,
    counted_entities,
    drop_unreached,
    members_read,
    route_call_ranked,
    route_listing,
    unlisted_column_message,
)
from semantic_rails.seam import queried_tables

_COULD_NOT_READ = "the call could not be read"
_RESULT_FIX = "name a result column: the grain word, a by entry as written, or a metric's name"


def _detail_rows(package: LoadedPackage, call: ParsedCall) -> RoutedCall | Refusal:
    """The rows a call with parent values only groups: those a listing of the same `by`, `where`
    and `for` reads, from the one table that lists them."""
    return route_listing(package, replace(call, metrics=(), order_metrics=(), having=(), time=None))


def order_inputs(
    package: LoadedPackage, call: ParsedCall, hidden: Collection[str] = ()
) -> ParsedCall:
    """Resolve additional sort inputs and the detail rows once, before authorization and
    routing. `hidden` holds the names the caller's view hides, which no date is chosen from."""
    call = replace(call, hidden=frozenset(hidden))
    columns = _result_columns(call)
    metrics = []
    attributes = []
    for name in dict.fromkeys(entry.column for entry in call.order):
        if _names_a_column(package, name, columns):
            continue
        if name in package.metrics or name in package.measures:
            metrics.append(ParsedMetric(name, NameRef(name), False))
        else:
            try:
                ref = parse(name, "reference")
            except GrammarError:  # a grain word outside a time grouping
                continue
            assert isinstance(ref, Reference)
            head = ref.steps[0].name
            if head in package.graph.entities or any(
                head in model.dimensions
                or head in model.derived
                or any(k.role == head for k in model.keys)
                for model in package.models.values()
            ):
                attributes.append(ref)
    call = replace(call, order_metrics=tuple(metrics), order_attributes=tuple(attributes))
    rows = _detail_rows(package, call) if call.needs_detail_model else None
    if isinstance(rows, RoutedCall) and rows.listing is not None:
        call = replace(call, detail_model=rows.listing.model)
    return call


def package_faults(
    package: Package, call: Call, hidden: Collection[str] = frozenset()
) -> list[CallError]:
    """Every `invalid_request` fault of a call that read, that needs the package. `hidden` holds
    the names the caller's view hides."""
    loaded: LoadedPackage = package._loaded
    parsed = parse_call(call)
    sorts = order_inputs(loaded, parsed)
    asked = replace(parsed, order_metrics=sorts.order_metrics)
    errors = list(call_faults(loaded, asked, hidden))
    errors += _composed_name_faults(loaded, parsed, hidden)
    errors += _repeated_columns(parsed)
    columns = _result_columns(parsed)
    available = [
        *columns,
        *(m.name for m in sorts.order_metrics),
        *(print_tree(r) for r in sorts.order_attributes),
    ]
    for index, name in enumerate(parsed.show or ()):
        if not _names_a_column(loaded, name, columns):
            errors.append(
                CallError(
                    at=f"show[{index}]", problem=f"{name} is not a result column.", fix=_RESULT_FIX
                )
            )
    for index, entry in enumerate(parsed.order):
        if not _names_a_column(loaded, entry.column, available):
            errors.append(
                CallError(
                    at=f"order[{index}]",
                    problem=f"{entry.column} is not a result column.",
                    fix=f"{_RESULT_FIX}: {', '.join(columns)}",
                )
            )
    for index, condition in enumerate(parsed.having):
        unknown = [
            r
            for r in references_in(condition)
            if not _names_a_column(loaded, print_tree(r), columns)
        ]
        if unknown:
            offered = columns if parsed.metrics else []  # a listing has no value to compare
            fix = having_fix(offered) or "name a metric in metrics, and compare it by name"
            if any(right is unknown[0] for _, right in column_pairs(condition)):
                fix += ", or use single quotes for a text literal"
            errors.append(
                CallError(
                    at=f"having[{index}]",
                    problem=f"{print_tree(unknown[0])} is not a result column.",
                    fix=fix,
                )
            )
    return errors


def _composed_name_faults(
    loaded: LoadedPackage, call: ParsedCall, hidden: Collection[str]
) -> list[CallError]:
    """A composition named like a measure or a metric the caller may use, and a composition whose
    formula names itself under any other name; a name given twice is judged at its first place.
    Any other name is free, and its column is `composed` whatever it is named."""
    defined = (set(loaded.measures) | set(loaded.metrics)).difference(hidden)
    first: dict[str, int] = {}
    for index, metric in enumerate(call.metrics):
        first.setdefault(metric.name, index)
    errors: list[CallError] = []
    for index, metric in enumerate(call.metrics):
        if not metric.composed:
            continue
        if metric.name in defined:
            errors.append(
                CallError(
                    at=f"metrics[{index}]",
                    problem=f"{metric.name} is the name of a definition.",
                    fix="choose a name no definition uses",
                )
            )
        elif first[metric.name] == index and any(
            ref.name == metric.name for ref in formula_names(metric.formula)
        ):
            errors.append(
                CallError(
                    at=f"metrics[{index}]",
                    problem=f"{metric.name} names itself",
                    fix="a composed column cannot name itself",
                )
            )
    return errors


def _repeated_columns(call: ParsedCall) -> list[CallError]:
    """Every column of a result has its own name: a name given twice (a metric listed twice, a
    by entry twice, a composition named like a by entry, another column or the grain's period
    column) is refused at its second place."""
    places: list[tuple[str, str]] = []
    if call.time is not None and call.time.grain is not None:
        places.append((call.time.grain, "time.grain"))
    places += [(print_tree(r), f"by[{i}]") for i, r in enumerate(call.by)]
    places += [(m.name, f"metrics[{i}]") for i, m in enumerate(call.metrics)]
    seen: dict[str, str] = {}
    errors: list[CallError] = []
    for name, at in places:
        if name in seen:
            errors.append(
                CallError(
                    at=at,
                    problem=f"{name} names a result column {seen[name]} already names.",
                    fix="rename it or remove it: every result column has its own name",
                )
            )
        else:
            seen[name] = at
    return errors


def answerable_only(
    package: Package, refusal: Refusal, call: Call, hidden: Collection[str] = frozenset()
) -> Refusal:
    """The refusal with only the options and `instead` entries whose `send`, put in place of
    those keys of the call, is a call the engine would answer this caller (a refusal
    never offers something that would itself be refused). An entry with no `send` is kept."""
    asked = call.model_dump(mode="json", by_alias=True, exclude_unset=True)
    options = tuple(o for o in refusal.options if _answered(package, asked, o.send, hidden))
    instead = tuple(
        i for i in refusal.instead if i.send is None or _answered(package, asked, i.send, hidden)
    )
    if options == refusal.options and instead == refusal.instead:
        return refusal
    return _replace(refusal, options=options, instead=instead)


def _answered(
    package: Package, asked: dict[str, Any], send: dict[str, Any], hidden: Collection[str]
) -> bool:
    """Whether the call changed by `send` is answered, read any way a fragment is read: its
    keys in place of the call's; a `time` map merged into the call's (`{"time": {"clock":
    "paid_at"}}`); or, where every metric it holds has the name of one the call asks for, those
    metrics changed and the call's other metrics kept."""
    changed = {**asked, **send}
    if _answers(package, changed, hidden):
        return True
    time = send.get("time")
    merged = (
        isinstance(time, dict)
        and isinstance(asked.get("time"), dict)
        and _answers(package, {**changed, "time": {**asked["time"], **time}}, hidden)
    )
    if merged:
        return True
    named = {_metric_name(m): m for m in send.get("metrics") or []}
    asked_metrics = asked.get("metrics") or []
    if not named or not set(named) <= {_metric_name(m) for m in asked_metrics}:
        return False
    kept = [named.get(_metric_name(m), m) for m in asked_metrics]
    return _answers(package, {**changed, "metrics": kept}, hidden)


def _metric_name(entry: Any) -> str | None:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict) and len(entry) == 1:
        return str(next(iter(entry)))
    return None


def _answers(package: Package, data: dict[str, Any], hidden: Collection[str]) -> bool:
    """Whether the call with `send` in place of its keys is answered: it reads, it names no
    fault and nothing hidden, check_formula and route_call accept it and its statements can be
    built. Nothing is run. An offer of an edition is routed in it and built from its whole."""
    try:
        changed = Call.model_validate(data)
        if package_faults(package, changed, hidden):
            return False
        loaded: LoadedPackage = package._loaded
        parsed = order_inputs(loaded, parse_call(changed), () if loaded.whole else hidden)
        whole = loaded.whole or loaded
        if _hidden.written_hidden(whole, parsed, hidden):
            return False
        routed = _route(loaded, parsed, hidden)
        if isinstance(routed, Refusal):
            return False
        if loaded.whole is not None:
            from semantic_rails._undefined import built_from_whole

            routed = built_from_whole(routed)
        built = build_statements(members_read(whole, routed, hidden), routed, now=now_of(parsed))
    except Exception:  # noqa: BLE001 - an offer that cannot be checked is not made
        return False
    return not isinstance(built, Refusal)


def _repeated_by_columns(routed: RoutedCall) -> Refusal | None:
    """Two by entries the reply names by one column (``any(user).country`` and its long form
    ``account.any(user).country``) are refused at the second, as a name given twice is;
    only the routed call knows the long form."""
    seen: dict[str, int] = {}
    errors: list[CallError] = []
    listed = () if routed.listing is None else (routed.listing,)
    for index, reference in enumerate(routed.call.by):
        text = print_tree(reference)
        name = next(
            (
                r.name
                for m in (*routed.measures, *listed)
                for r in m.readings
                if r.reference == text and r.place == "by"
            ),
            text,
        )
        if name in seen:
            errors.append(
                CallError(
                    at=f"by[{index}]",
                    problem=f"{text} names the result column {name}, which by[{seen[name]}] "
                    "already names.",
                    fix="rename it or remove it: every result column has its own name",
                )
            )
        else:
            seen[name] = index
    if not errors:
        return None
    return Refusal("invalid_request", None, None, _COULD_NOT_READ, errors=tuple(errors))


def _names_a_column(package: LoadedPackage, text: str, columns: list[str]) -> bool:
    """Whether ``text`` names a result column: as written, or, for a group column made by
    `any()`, in the long form the reply names it by, the counted rows' entity or role before it
    (`account.any(user).country`)."""
    if text in columns:
        return True
    names = set(package.graph.entities)
    names |= {k.role for d in package.models.values() for k in d.keys if k.role is not None}
    for column in columns:
        long_form = column.startswith("any(") and text.endswith("." + column)
        if long_form and text[: -len(column) - 1] in names:
            return True
    return False


def _result_columns(call: ParsedCall) -> list[str]:
    """The result column names: the grain word, each by entry as written,
    each metric's or composition's name."""
    names: list[str] = [] if call.time is None or call.time.grain is None else [call.time.grain]
    names += [print_tree(reference) for reference in call.by]
    names += [metric.name for metric in call.metrics]
    return list(dict.fromkeys(names))


def decide(
    package: Package,
    call: Call,
    *,
    dry_run: bool,
    view_echo: dict[str, Any] | None,
    hidden: frozenset[str] = frozenset(),
) -> QueryResult | RoutedCall:
    """`check_formula` on every formula, then `route_call`. A
    refusal is returned as the reply; a call the router accepts is returned routed, for the
    statement builder."""
    loaded: LoadedPackage = package._loaded
    parsed = order_inputs(loaded, parse_call(call), hidden)
    routed = _route(loaded, parsed, hidden)
    if isinstance(routed, RoutedCall):
        return routed
    refusal = answerable_only(package, routed, call, hidden)
    return refusal_reply(
        package, refusal, parsed, dry_run=dry_run, view_echo=view_echo, hidden=hidden
    )


def _route(
    package: LoadedPackage, call: ParsedCall, hidden: Collection[str]
) -> RoutedCall | Refusal:
    if not call.distinct and call.read_metrics:
        return Refusal(
            "not_available",
            "unsupported",
            "distinct",
            "distinct: false requires a listing over one model's rows.",
        )
    if any(step.any for ref in call.order_attributes for step in ref.steps):
        return Refusal(
            "not_available",
            "unsupported",
            "order",
            "an unprojected sort key requires a to-one lookup",
        )
    listed = None
    if not call.metrics:
        fault = listing_fault(call)
        if fault is not None:
            return fault
        if (
            call.for_
            and (fault := _formula_refusal(package, call, frozenset(hidden))[0]) is not None
        ):
            return fault
        listing = route_listing(package, call)
        if isinstance(listing, Refusal):
            if not call.distinct and listing.verdict == "more_than_one_meaning":
                return Refusal("not_available", "unsupported", listing.subject, listing.message)
            return listing
        if not call.order_metrics:
            return _repeated_by_columns(listing) or listing
        listed = listing.listing
    planned = replace(
        call,
        metrics=call.read_metrics,
        order_metrics=(),
        order_attributes=() if listed else call.order_attributes,
    )
    fault, at = _formula_refusal(package, planned, frozenset(hidden))
    if fault is None and call.metrics and not any(names_in(m.formula) for m in call.metrics):
        # numbers alone are read from no table; beside a measure they stand in its rows
        name = call.metrics[0].name
        return Refusal(
            "not_available",
            "unsupported",
            name,
            f"{name} reads no measure; a composed metric needs at least one measure or metric.",
            instead=(Instead(send=None, means="name a measure or a metric in the formula"),),
        )
    if call.needs_detail_model and call.detail_model is None:
        unlisted = _detail_rows(package, call)  # no one table lists the groups: its refusal
        if isinstance(unlisted, Refusal):
            return fault or unlisted
    routed, rank = route_call_ranked(package, planned, hidden)
    if isinstance(routed, Refusal):
        if fault is not None and rank is not None and rank >= (VERDICT_RANK[fault.verdict], 0, at):
            return fault
        return routed
    routed = replace(
        routed,
        call=call,
        listing=listed,
        routing=(*listing.routing, *routed.routing) if listed else routed.routing,
    )
    return fault or _repeated_by_columns(routed) or routed


def listing_fault(call: ParsedCall) -> Refusal | None:
    """What a listing does not take, the first in this order: a time block (a listing has no
    window), `having` (no value to test), and `any()` in `by`
    (nothing is counted over the members). Each `not_available`, `unsupported`."""
    faults: list[tuple[bool, str, str, str]] = [
        (
            call.time is not None,
            "time",
            "a listing with no metric takes no time block: it has no window, and where narrows "
            "its rows.",
            "name a metric in metrics to use time",
        ),
        (
            bool(call.having),
            "having",
            "a listing with no metric has no value to test: write the condition in where.",
            "write the condition in where",
        ),
    ]
    faults += [
        (
            True,
            print_tree(reference),
            "a listing with no metric does not read any().",
            "name a metric in metrics to group by any()",
        )
        for reference in (*call.by, *call.order_attributes)
        if any(step.any for step in reference.steps)
    ]
    for given, subject, message, means in faults:
        if given:
            return Refusal(
                "not_available",
                "unsupported",
                subject,
                message,
                instead=(Instead(send=None, means=means),),
            )
    return None


def too_deep(
    package: Package, call: Call, *, dry_run: bool, view_echo: dict[str, Any] | None
) -> QueryResult:
    """The reply when a metric of the call nests more metrics inside one another than the
    engine's walks read: `not_available`, `unsupported`, nothing compiled (nothing about
    the call makes `query` raise). The
    subject is what the call reads that nests the most metrics: a metric of the call (a composed
    one by its own name), or the metric a `for` entry counts; the first of them on a tie."""
    loaded: LoadedPackage = package._loaded
    parsed = parse_call(call)
    depths = _nesting(loaded)
    readers = [
        (m.name, max((depths[n] + 1 for n in names_in(m.formula) if n in depths), default=0))
        for m in parsed.metrics
    ]
    readers += [(f.measure, depths[f.measure]) for f in parsed.for_ if f.measure in depths]
    subject = max(readers, key=lambda reader: reader[1])[0] if readers else None
    refusal = Refusal(
        "not_available",
        "unsupported",
        subject,
        f"{subject} reads more metrics inside one another than the engine reads in one statement.",
        instead=(
            Instead(
                send=None,
                means="define the metric with fewer metrics between it and its measures",
            ),
        ),
    )
    return _reply(package, refusal, parsed, dry_run, view_echo)


def _nesting(loaded: LoadedPackage) -> dict[str, int]:
    """How many metrics each defined metric reads inside one another: 0 for one that reads only
    measures. Walked with no recursion, each metric once (the loader has refused every loop)."""
    reads = {
        name: [n for n in names_in(m.tree) if n in loaded.metrics]
        for name, m in loaded.metrics.items()
    }
    depths: dict[str, int] = {}
    for start in reads:
        stack = [start]
        while stack:
            name = stack[-1]
            waiting = [n for n in reads[name] if n not in depths]
            if waiting:
                stack += waiting
                continue
            stack.pop()
            depths[name] = max((depths[n] + 1 for n in reads[name]), default=0)
    return depths


def refusal_reply(
    package: Package,
    refusal: Refusal,
    call: ParsedCall,
    *,
    dry_run: bool,
    view_echo: dict[str, Any] | None,
    hidden: frozenset[str] = frozenset(),
) -> QueryResult:
    """The reply for a refusal, with the forms whose entity does not
    reach the measure dropped and `closest` filled. Under a caller's view the names it hides are
    left out of `closest`, of the readings `routing` lists by name and as ways, and of every
    option and `instead` whose `send` writes one. In an edition they are defined nowhere, so its
    refusals stand as they are but for a hidden clock it keeps."""
    loaded: LoadedPackage = package._loaded
    if loaded.whole is not None:
        from semantic_rails._undefined import said

        refusal = _with_closest(loaded, drop_unreached(loaded, refusal), loaded.unknown)
        return _reply(package, said(refusal, loaded.unknown), call, dry_run, view_echo)
    if (
        hidden
        and refusal.reason == "raw_column"
        and refusal.subject is not None
        and refusal.message == unlisted_column_message(refusal.subject)
    ):
        refusal = _raw_column_seen(loaded, refusal, call, hidden)
    refusal = _with_closest(loaded, drop_unreached(loaded, refusal), hidden)
    if hidden:
        composed = {m.name for m in call.metrics if m.composed}
        refusal = without_hidden(loaded, refusal, hidden, composed)
    return _reply(package, refusal, call, dry_run, view_echo)


def _raw_column_seen(
    package: LoadedPackage, refusal: Refusal, call: ParsedCall, hidden: frozenset[str]
) -> Refusal:
    """A column of the counted rows that no line lists is known only by
    the measures that read it (`routing.column_readers`). Under a view, such a column that only
    hidden measures of the call's tables read is not known to the caller: it is `not_defined`, as
    it would be with no such measure (the reply tells nothing of a
    hidden definition). A column in a formula is read against the view first (`_columns`); a key
    column's refusal is decided without the view and is left as it is."""
    assert refusal.subject is not None
    models = list(dict.fromkeys(model for _, model in queried_tables(package, call)))
    if any(m not in hidden for m in column_readers(package, refusal.subject, models)):
        return refusal
    return _replace(
        refusal,
        reason="not_defined",
        message=f"{refusal.subject} is not defined for these rows.",
    )


def without_hidden(
    package: LoadedPackage, refusal: Refusal, hidden: frozenset[str], composed: Collection[str]
) -> Refusal:
    """The refusal with every reading, option and offer that writes a hidden name left out. A
    refusal past `permit` answers a call that wrote no hidden name, so a sentence that names one
    (a reading it lists, a definition it offers) is said again without the names, and a subject
    that names one is left blank. `composed` are the call's composed names: a sentence past
    `permit` that names one of them, and no attribute, entity or clock, speaks of that column."""
    said = hidden - {n for n in composed if n in package.measures or n in package.metrics}
    options = tuple(o for o in refusal.options if not _sends_hidden(package, o.send, hidden))
    instead = tuple(
        i
        for i in refusal.instead
        if (i.send is None or not _sends_hidden(package, i.send, hidden))
        and not _hidden.text_hidden(i.means, said)
    )
    # an entry for a hidden entity itself is left out, as in an answer
    routing = tuple(
        entry
        for entry in hidden_routing(package, refusal.routing, hidden)
        if not _hidden.text_hidden(entry.entity, hidden)
    )
    message = refusal.message
    subject = refusal.subject
    if refusal.not_permitted is None and _hidden.text_hidden(message, said):
        message = UNANSWERED
    # a subject read from a definition the call did not write can name a hidden name
    if refusal.not_permitted is None and subject is not None and _hidden.text_hidden(subject, said):
        subject = None
    return _replace(
        refusal, options=options, instead=instead, routing=routing, message=message, subject=subject
    )


def hidden_routing(
    package: LoadedPackage, entries: Sequence[RoutingEntry], hidden: frozenset[str]
) -> list[RoutingEntry]:
    """Routing entries with every hidden name left out (hidden names are
    left out everywhere): the ways and the readings by name that pass one; the way
    used, when it passes one (the package's route may pass a hidden entity the call never wrote);
    and the ready-made routes line, when it writes one. Such a field is null
    as one that holds nothing for this caller."""
    out = []
    for entry in entries:
        ways = [
            w
            for w in entry.ways
            if not set(w.chain) & hidden
            and (w.send is None or not _text_hidden(package, w.send, hidden))
        ]
        by_name = [b for b in entry.by_name if not _text_hidden(package, b.send, hidden)]
        changes: dict[str, Any] = {"ways": ways, "by_name": by_name}
        if entry.used is not None and set(entry.used.split(".")) & hidden:
            changes["used"] = None
        line = entry.to_set_one
        if line is not None and set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", line)) & hidden:
            changes["to_set_one"] = None
        out.append(entry.model_copy(update=changes))
    return out


def _sends_hidden(package: LoadedPackage, send: Any, hidden: frozenset[str]) -> bool:
    """Whether a call fragment writes a hidden name anywhere. A key is one of the call's own or
    the name of a composed column, and names no definition."""
    if isinstance(send, str):
        return _text_hidden(package, send, hidden)
    if isinstance(send, dict):
        return any(_sends_hidden(package, value, hidden) for value in send.values())
    if isinstance(send, list | tuple):
        return any(_sends_hidden(package, item, hidden) for item in send)
    return False


def _text_hidden(package: LoadedPackage, text: str, hidden: frozenset[str]) -> bool:
    """Whether a text sent as a call's part writes a hidden name, read as the grammar reads it; a
    text the grammar cannot read is held hidden when a hidden name stands in it as a word."""
    models = set(package.models)
    for form in ("reference", "condition", "call_formula"):
        try:
            tree = parse(text, form)
        except GrammarError:
            continue
        refs = [n for n in _hidden_nodes(tree) if isinstance(n, Reference)]
        names = [n.name for n in _hidden_nodes(tree) if isinstance(n, NameRef)]
        if any(name in hidden for name in names):
            return True
        return any(_hidden.reference_hidden(package, r, hidden, models) for r in refs)
    words = set(re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", text))
    return any(word in hidden or word.split(".")[0] in hidden for word in words)


def _formula_refusal(
    package: LoadedPackage, call: ParsedCall, hidden_names: frozenset[str] = frozenset()
) -> tuple[Refusal | None, int]:
    """`check_formula` on each formula of the call, in order, a composed column whose name
    graph.yml disallows refused first; the first refusal and the index of its metric."""
    facts = _facts(package)
    formulas: dict[str, Formula] = {name: m.tree for name, m in package.metrics.items()}
    columns = _columns(package, hidden_names)
    grain = None if call.time is None else call.time.grain
    for index, metric in enumerate(call.metrics):
        disallowed = _disallowed(package, metric.name) if metric.composed else None
        if disallowed is not None:  # a composed column's own name, as graph.yml disallows it
            return Refusal(
                "not_available",
                "forbidden_by_rule",
                metric.name,
                f"{metric.name} is a name the package disallows for {disallowed}; choose "
                "another name for the column.",
                instead=(Instead(send=None, means="choose another name for the composed column"),),
            ), index
        # an internal metric may be used by a metric, never named by a call
        hidden = [
            name
            for name in names_in(metric.formula)
            if name in package.metrics and package.metrics[name].internal
        ]
        if hidden:
            name = hidden[0]
            return Refusal(
                "not_available", "not_defined", name, f"{name} is not defined for a call."
            ), index
        refusal = check_formula(
            metric.formula,
            measures=facts,
            metrics=formulas,
            columns=columns,
            by=list(call.by),
            grain=grain,
        )
        if refusal is not None:
            return refusal, index
    # a for entry groups its measure by the entry's entity, so the non-additive grouping rule
    # holds there too
    for entry in call.for_:
        # nor is an internal measure or metric named in a for entry (not_defined)
        definition = package.metrics.get(entry.measure) or package.measures.get(entry.measure)
        if definition is not None and definition.internal:
            return Refusal(
                "not_available",
                "not_defined",
                entry.measure,
                f"{entry.measure} is not defined for a call.",
            ), len(call.metrics)
        refusal = check_formula(
            NameRef(entry.measure),
            measures=facts,
            metrics=formulas,
            columns=columns,
            by=[Reference((ChainStep(entry.entity),))],
            grain=None,
        )
        if refusal is not None and refusal.reason == "forbidden_by_rule":
            # The forms check_formula offers are formulas for metrics; a for entry names one
            # measure, so what can be done is a change to the entry.
            means = (
                f"test {entry.entity} with a measure that may be added up for each "
                f"{entry.entity}; {entry.measure} may not be"
            )
            return _replace(refusal, instead=(Instead(send=None, means=means),)), len(call.metrics)
    return None, 0


def _facts(package: LoadedPackage) -> dict[str, MeasureFacts]:
    out: dict[str, MeasureFacts] = {}
    for name, measure in package.measures.items():
        model = package.models[measure.model]
        primary = next((k.entity for k in model.keys if k.kind == "primary"), None)
        snapshot = model.snapshot
        out[name] = MeasureFacts(
            name,
            measure.governance,
            primary,
            None if snapshot is None else snapshot.of,
            None if snapshot is None else snapshot.every,
            measure.internal,
        )
    return out


def _columns(package: LoadedPackage, hidden: frozenset[str] = frozenset()) -> list[str]:
    """Every column a model file names: dimensions, derived columns, own clocks, key columns, and
    the columns its measure lines read. Under a view, the ones that view shows, in an edition of
    the package too."""
    found: list[str] = []
    hidden |= package.unknown
    withheld = _hidden.hidden_columns(package.whole or package, hidden) if hidden else {}
    for defn in package.models.values():
        named = [*defn.dimensions, *defn.derived]
        named += [c.name for c in defn.clocks if c.borrowed is None]
        named += [column for key in defn.keys for column in key.columns]
        for name in defn.measures:
            if name not in hidden:
                named += _read_by(package, name)
        of_table = withheld.get(defn.table.split(".")[-1], set()) | hidden
        found += [column for column in named if column not in of_table]
    return list(dict.fromkeys(found))


def _read_by(package: LoadedPackage, measure: str) -> list[str]:
    """The columns a measure line reads as row values (not the member a count_distinct counts)."""
    tree = package.measures[measure].tree
    parts = (tree.where,) if tree.function == "count_distinct" else (tree.argument, tree.where)
    return [
        ref.steps[0].name
        for part in parts
        if part is not None
        for ref in references_in(part)
        if len(ref.steps) == 1
    ]


def _with_closest(
    package: LoadedPackage, refusal: Refusal, hidden: frozenset[str] = frozenset()
) -> Refusal:
    """`closest` for `not_defined` and `raw_column`, and for a composed count_distinct of an entity:
    up to five defined names, those the refusal names first, never
    a name the caller's view hides."""
    subject = refusal.subject or ""
    entries = {
        e.name: e
        for e in catalog_entries(package.whole or package, names_only=True)
        if not _hidden.entry_hidden(package.whole or package, e.name, e.kind, hidden)
    }
    named: list[str] = []
    if refusal.reason == "unsupported":
        inner = subject.removeprefix("count_distinct(").removesuffix(")")
        if inner == subject or inner not in package.graph.entities:
            return refusal
        named = list(counted_entities(package, inner))
    elif refusal.reason in ("not_defined", "raw_column"):
        if refusal.reason == "raw_column":
            named = [m for m in package.measures if subject in _read_by(package, m)]
            keys = [
                k.entity for d in package.models.values() for k in d.keys if subject in k.columns
            ]
            for entity in dict.fromkeys(keys):
                named += counted_entities(package, entity)
        named += difflib.get_close_matches(subject, list(entries), n=5, cutoff=0.0)
    else:
        return refusal
    # what the refusal itself put first (the entity of a disallowed name) is offered by the
    # same rule as every other name: never one the view hides
    out = [c for c in refusal.closest if not _hidden.text_hidden(c.name, hidden)]
    for name in dict.fromkeys(named):
        if len(out) < 5 and name in entries and name not in [c.name for c in out]:
            offered = _closest(package, name, entries[name].kind)
            # a definition whose own line names a hidden name is not offered
            if not _hidden.text_hidden(offered.expr or "", hidden):
                out.append(offered)
    return _replace(refusal, closest=tuple(out))


def _closest(package: LoadedPackage, name: str, kind: str) -> Closest:
    expr = None
    if kind == "measure":
        expr = package.measures[name].text
    elif kind == "metric":
        metric = package.metrics[name]
        expr = metric.text if metric.unit is None else f"{metric.text} as {metric.unit}"
    return Closest(name=name, kind=kind, expr=expr)  # type: ignore[arg-type]


def _replace(refusal: Refusal, **changes: Any) -> Refusal:
    values = {name: getattr(refusal, name) for name in refusal.__dataclass_fields__}
    values.update(changes)
    return Refusal(**values)


def _reply(
    package: Package,
    refusal: Refusal,
    call: ParsedCall,
    dry_run: bool,
    view_echo: dict[str, Any] | None,
) -> QueryResult:
    """A reply on which nothing compiled: every key present,
    `sql`, `tables_read` and `physical_lineage` null and `sql_also` empty, none of them listed in
    `null_reasons`; for a caller who may not see SQL, the six table-naming fields are withheld and
    listed as withheld."""
    withheld = view_echo is not None and not view_echo["sees_sql"]
    routing = [entry.model_dump(mode="json") for entry in refusal.routing]
    found = refusal.not_permitted
    result = QueryResult.model_validate(
        {
            "verdict": refusal.verdict,
            "reason": refusal.reason,
            "message": refusal.message,
            "subject": refusal.subject,
            "computed": computed_text(call),
            "package": package.name,
            "revision": package.revision,
            "columns": [],
            "rows": None,
            "rows_total": None,
            "offset": call.offset,
            "limit": call.limit,
            "next_offset": None,
            "order": [],
            "column_summaries": None,
            "time": refusal_time(package._loaded, call).model_dump(mode="json", by_alias=True),
            "for": [],
            "unmatched": None,
            "routing": routing,
            "composed_columns": [],
            "options": [o.model_dump(mode="json") for o in refusal.options],
            "closest": [c.model_dump(mode="json") for c in refusal.closest],
            "instead": [i.model_dump(mode="json") for i in refusal.instead],
            "errors": [e.model_dump(mode="json") for e in refusal.errors],
            "not_permitted": None if found is None else found.model_dump(mode="json"),
            "warehouse_error": None,
            "definitions_used": [],
            "tables_read": None,
            "physical_lineage": None,
            "sql": None,
            "sql_also": [],
            "caller_view": view_echo,
            "dry_run": dry_run,
            "statement_sent": refusal.statement_sent,
            "null_reasons": {},
        }
    )
    # A caller who may not see SQL gets the six fields null
    # and listed as withheld on every reply, a refusal on which nothing compiled included.
    return withhold_from_caller(result) if withheld else result


def _hidden_nodes(node: Any) -> Iterator[Any]:
    """Every node of a parsed tree."""
    yield node
    if isinstance(node, list | tuple):
        for item in node:
            yield from _hidden_nodes(item)
    elif is_dataclass(node) and not isinstance(node, type):
        for f in fields(node):
            yield from _hidden_nodes(getattr(node, f.name))
