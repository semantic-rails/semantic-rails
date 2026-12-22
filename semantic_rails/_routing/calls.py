from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from typing import Any

from semantic_rails.call import ParsedCall
from semantic_rails.grammar import (
    Arithmetic,
    At,
    GrammarError,
    MeasureLine,
    MetricLine,
    Negative,
    Rank,
    Reference,
    Share,
    Statistic,
    TimeFunction,
    parse,
    print_tree,
)
from semantic_rails.package_files import references_in
from semantic_rails.package_model import LoadedPackage
from semantic_rails.refusal import Instead, Refusal

from .call_inputs import _formula_names, call_faults
from .call_router import _PLACE_RANK, VERDICT_RANK, _CallRouter
from .clocks import clocks_for
from .moments import _as_the_rows_hold, _in_listed_row, _moment_words, _moments
from .references import _BY_NAME, _NOTHING_REACHES, _replace_refusal, _row_entity
from .types import Place, RoutedCall
from .ways import _pick, _roles


def route_call(package: LoadedPackage, call: ParsedCall) -> RoutedCall | Refusal:
    """A whole parsed call: every measure it reads, every reference each must reach, the moments
    of its dated models and the clock of each measure; or the refusal that ranks first."""
    return route_call_ranked(package, call)[0]


def route_call_ranked(
    package: LoadedPackage, call: ParsedCall, hidden: Collection[str] = ()
) -> tuple[RoutedCall | Refusal, tuple[int, int, int] | None]:
    """`route_call`, with the rank of the refusal that won: (verdict, call key, index), so
    `query` can weigh it against `check_formula`'s. The rank is None when the call is routed.
    No fault offers a name in `hidden`, those the caller's view hides."""
    errors = call_faults(package, call, hidden)
    if errors:
        refusal = Refusal(
            "invalid_request", None, None, "the call could not be read", errors=errors
        )
        return refusal, (VERDICT_RANK["invalid_request"], 0, 0)
    if not call.metrics:  # a call with no metric is a listing: it is read from its anchor
        listed = route_listing(package, call)
        if isinstance(listed, RoutedCall):
            return listed, None
        return listed, (VERDICT_RANK[listed.verdict], _PLACE_RANK["by"], 0)
    router = _CallRouter(package, call)
    routed = router.run()
    if isinstance(routed, RoutedCall):
        return routed, None
    return routed, min(rank for rank, *_ in router.fails)


def route_listing(package: LoadedPackage, call: ParsedCall) -> RoutedCall | Refusal:
    """A call with no metric: the distinct groups of its `by`, read from one anchor model.

    The candidates are the home models of every `by` entry and every reference inside `where`,
    in the order they are written: an entity's primary table, each table that holds a role, each
    table that lists a bare dimension. Each reference is read from a candidate as a measure of
    that table reads it. A candidate is possible when every reference reads from it, or fails
    from it only because it can be reached more than one way. The one possible candidate is the
    anchor when it reads everything, and otherwise its question back is the reply; several
    possible candidates are several sets of rows, and refused. With none, the failure of the
    first candidate; with no candidate at all, what the models, read by name in turn, give the
    references (`_unlisted`). An anchor with several clocks is refused when a reference reads a
    dated table at the row's clock (`_dated_by_several`), and a dated anchor when a reference
    reads its entity back from the anchor's own rows (`_reads_own_versions`)."""
    if not call.by:
        return Refusal(
            "not_available",
            "unsupported",
            "by",
            "a call with no metric lists its by entries, and this one has none.",
        )
    references = _listing_references(call)
    tried = _tried(package, call)
    possible = [(router, routed) for _, router, routed in tried if _possible(router, routed)]
    entries = ", ".join(print_tree(r) for r in call.by)
    subject = print_tree(call.by[0])
    if len(possible) == 1:
        router, routed = possible[0]
        if routed is None:
            return _no_any(router.refusal())
        return _dated_by_several(package, routed) or _reads_own_versions(package, routed) or routed
    if possible:
        return Refusal(
            "not_available",
            "unsupported",
            subject,
            f"{entries} can be listed from more than one set of rows; name a metric to say "
            "which rows are meant.",
            instead=(Instead(send=None, means="name a metric in metrics, and keep by"),),
        )
    refused = [_no_any(router.refusal()) for _, router, _ in tried]
    if refused:
        return refused[0]
    unread = _unlisted(package, call)
    if unread is not None:
        return unread
    lone = next(
        (
            r.steps[0].name
            for r, _ in references
            if len(r.steps) == 1 and r.steps[0].name in package.graph.entities
        ),
        None,
    )
    if lone is None:
        return Refusal(
            "not_available",
            "unsupported",
            subject,
            f"no one table lists {entries}; name a metric to say which rows are meant.",
            instead=(Instead(send=None, means="name a metric in metrics, and keep by"),),
        )
    return Refusal(
        "not_available",
        "unsupported",
        lone,
        f"no table lists the members of {lone}; name a metric to list the {lone} values it counts.",
        instead=(Instead(send=None, means="name a measure in metrics, and the entity in by"),),
    )


def _tried(
    package: LoadedPackage, call: ParsedCall
) -> list[tuple[str, _CallRouter, RoutedCall | None]]:
    """Each candidate of a listing, its router (holding its failures) and the routed listing
    read from it, or None when a reference fails from it."""
    tried: list[tuple[str, _CallRouter, RoutedCall | None]] = []
    for model in listing_candidates(package, call):
        router = _CallRouter(package, call)
        tried.append((model, router, router.listing(model)))
    return tried


def _possible(router: _CallRouter, routed: RoutedCall | None) -> bool:
    """A candidate every reference reads from, or fails from only because it is reached more
    than one way."""
    return routed is not None or all(
        fail.refusal.verdict == "more_than_one_meaning" for _, fail, _, _ in router.fails
    )


def listing_possible(package: LoadedPackage, call: ParsedCall) -> list[str]:
    """The possible candidates of a call with no metric, in the order they are written: the
    models every reference reads from, or fails from only because it is reached more than one
    way. Empty for a call that names a metric."""
    if call.metrics or not call.by:
        return []
    return [model for model, router, routed in _tried(package, call) if _possible(router, routed)]


def _dated_by_several(package: LoadedPackage, routed: RoutedCall) -> Refusal | None:
    """A listing whose anchor has more than one clock, and that reads a dated table at a moment a
    clock sets (a row's clock, a snapshot's day): nothing in the call says which clock, so it is
    refused naming the first such reference. None when nothing it reads depends on the clock."""
    listed = routed.listing
    if listed is None:
        return None
    clocks = clocks_for(package.models[listed.model], routed.call.hidden)
    if len(clocks) < 2:
        return None
    dated = _moments(package, listed.model, list(listed.readings), clocks[0], routed.call)
    first = next((m.reads for m in dated if m.moment != "now"), None)
    if first is None:
        return None
    return Refusal(
        "not_available",
        "unsupported",
        first,
        f"{first} is read from a dated table, and the rows listed can be dated by "
        f"{' or '.join(clocks)}; nothing in a listing says which.",
        instead=(Instead(send=None, means="name a metric in metrics and a clock in time.clock"),),
    )


def _reads_own_versions(package: LoadedPackage, routed: RoutedCall) -> Refusal | None:
    """A listing whose anchor is a dated table, so that its rows are versions over time, and that
    reads through an entity an attribute or a step the listed row itself holds: each row would
    read its own version, not the entity as of now. Refused, naming the first such reference and
    the name that reads what each listed row holds; None when no reference does. A way that
    leaves the listed row (through a role, or a table looked up) reads another row at a moment,
    as a measure of the anchor reads it."""
    listed = routed.listing
    if listed is None or package.models[listed.model].valid is None:
        return None
    for reading in listed.readings:
        if reading.way is not None and _in_listed_row(package, listed.model, reading):
            held = _as_the_rows_hold(reading)
            moment = "as of now"
            if listed.clock is not None:
                moment = _moment_words(
                    package, listed.model, reading, [listed.clock], routed.call, listed=True
                )
            return Refusal(
                "not_available",
                "unsupported",
                reading.reference,
                f"{reading.reference} would be read from each listed row's own version, not "
                f"{moment}; write {held} for what each listed row holds.",
                instead=(Instead(send=None, means=f"write {held}, read from each listed row"),),
            )
    return None


def _unlisted(package: LoadedPackage, call: ParsedCall) -> Refusal | None:
    """A listing whose references have no home, read from each model by name in turn: None when
    one model reads them all; else the refusal of the first model that knows a name it refuses
    (a key column, a clock, a column it does not list), or the first model's refusal."""
    refused: list[Refusal] = []
    for model in sorted(package.models):
        router = _CallRouter(package, call)
        if router.listing(model) is not None:
            return None
        refused.append(_no_any(router.refusal()))
    return next((r for r in refused if r.reason != "not_defined"), refused[0])


def _no_any(refusal: Refusal) -> Refusal:
    """A listing's refusal with no reading by name through any(), which a listing does not
    read; an entry left with no reading by name says nothing reaches its entity."""
    if not any(b.kind == "any" for entry in refusal.routing for b in entry.by_name):
        return refusal
    routing = []
    for entry in refusal.routing:
        kept = [b for b in entry.by_name if b.kind != "any"]
        routing.append(entry.model_copy(update={"by_name": kept}))
    message = refusal.message
    first = routing[0]
    if message == _BY_NAME.format(first.entity) and not first.by_name:
        message = _NOTHING_REACHES.format(first.entity)
    return _replace_refusal(refusal, routing=tuple(routing), message=message)


def listing_anchor(package: LoadedPackage, call: ParsedCall) -> str | None:
    """The anchor model of a call with no metric; None when the call names a metric or its
    listing is refused."""
    if call.metrics:
        return None
    routed = route_listing(package, call)
    if isinstance(routed, Refusal) or routed.listing is None:
        return None
    return routed.listing.model


def listing_candidates(package: LoadedPackage, call: ParsedCall) -> list[str]:
    """The home models of a listing's references, in the order they are written, each once."""
    found: list[str] = []
    for reference, _ in _listing_references(call):
        for model in _homes(package, reference):
            if model not in found:
                found.append(model)
    return found


def _listing_references(call: ParsedCall) -> list[tuple[Reference, Place]]:
    """Every `by` entry, then every reference inside `where`."""
    found: list[tuple[Reference, Place]] = [(r, "by") for r in call.by]
    found += [(r, "where") for c in call.where for r in references_in(c)]
    found += [(r, "by") for r in call.order_attributes]
    return found


def _homes(package: LoadedPackage, reference: Reference) -> list[str]:
    """The models a reference starts from: an entity's primary table, the tables that hold a
    role, the tables that list a bare dimension or derived column. A name that is none of these
    has no home."""
    head = reference.steps[0]
    if head.any:
        return []
    found: list[str] = []
    entity = package.graph.entities.get(head.name)
    primary = None if entity is None else entity.primary_model
    if primary is not None and primary in package.models:
        found.append(primary)
    found += [name for name, d in package.models.items() if head.name in _roles(d)]
    if len(reference.steps) == 1:
        found += [
            name
            for name, d in package.models.items()
            if head.name in d.dimensions or head.name in d.derived
        ]
    return list(dict.fromkeys(found))


# ---------------------------------------------------------------- the forms a refusal offers
def drop_unreached(package: LoadedPackage, refusal: Refusal) -> Refusal:
    """Drop from a refusal's `instead` every per-entity form whose entity does
    not reach the measure, so a refusal never offers a form the engine would then refuse."""
    kept = tuple(entry for entry in refusal.instead if _reaches(package, entry))
    return refusal if kept == refusal.instead else _replace_refusal(refusal, instead=kept)


def _reaches(package: LoadedPackage, entry: Instead) -> bool:
    send = entry.send
    if not isinstance(send, Mapping) or not isinstance(send.get("metrics"), list):
        return True
    for metric in send["metrics"]:
        if not isinstance(metric, Mapping):
            continue
        for text in metric.values():
            try:
                tree = parse(text, "call_formula")
            except GrammarError:
                continue
            for node in _statistics(tree):
                per = node.per
                if not isinstance(per, Reference) or len(per.steps) != 1:
                    continue
                entity = per.steps[0].name
                if entity not in package.graph.entities:
                    continue
                for name in _formula_names(package, node.input):
                    if _pick(package, package.measures[name].model, entity)[0] is None:
                        return False
    return True


def _statistics(node: Any) -> Iterator[Statistic]:
    if isinstance(node, Statistic):
        yield node
        yield from _statistics(node.input)
    elif isinstance(node, TimeFunction | Share | At | Rank):
        yield from _statistics(node.input)
    elif isinstance(node, Arithmetic):
        yield from _statistics(node.left)
        yield from _statistics(node.right)
    elif isinstance(node, Negative):
        yield from _statistics(node.operand)
    elif isinstance(node, MetricLine):
        yield from _statistics(node.formula)


def counted_entities(package: LoadedPackage, entity: str) -> tuple[str, ...]:
    """The measures that count an entity: a distinct count of it, or a count of its member rows
    (`closest` for a composed count_distinct of an entity or of its key)."""
    out: list[str] = []
    for measure in package.measures.values():
        if measure.internal:
            continue
        tree: MeasureLine = measure.tree
        if tree.function == "count_distinct" and isinstance(tree.argument, Reference):
            if tree.argument.steps[-1].name == entity:
                out.append(measure.name)
        elif (
            tree.function == "count"
            and tree.where is None
            and _row_entity(package.models[measure.model]) == entity
        ):
            out.append(measure.name)
    return tuple(out)
