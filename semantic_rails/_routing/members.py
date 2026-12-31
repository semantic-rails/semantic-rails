"""The member table a call with `include_empty: true` lists its groups from.

A call groups the rows its measures count, so a group no counted row falls in is not there. With
`include_empty`, the groups of one member table stand beside them. That table is the primary table
of the entity the call's `by` entries start from, and it must read every entry as each measure
does: past that entity, by the same steps to the same column. Anything else would put a group in
the reply under a name that means something different there, so it is refused.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace
from typing import Any

from semantic_rails.grammar import And, ChainStep, Reference, print_tree
from semantic_rails.package_files import references_in
from semantic_rails.package_model import LoadedPackage
from semantic_rails.refusal import Instead, Refusal

from .call_router import _CallRouter
from .references import _read
from .types import MemberScan, Place, Reading, RoutedCall

_WITHOUT = Instead(
    send={"include_empty": False}, means="leave include_empty out, for the groups that have rows"
)


def route_members(
    package: LoadedPackage, routed: RoutedCall, *, fill: bool
) -> RoutedCall | Refusal:
    """The routed call with the member table its empty groups are listed from, or the refusal of a
    call that has none. ``fill``: whether the call fills the periods with no rows."""
    call = routed.call
    if not call.include_empty:
        return routed
    if routed.listing is not None or not call.metrics:
        return _refused(
            "a call with no metric reads its groups from the table that lists them: include_empty "
            "has nothing to add."
        )
    if not call.by:
        return _refused("include_empty lists the members by names, and the call has no by.")
    if call.detail_model is not None:
        return _refused(
            "every metric is read at a parent's grain, so the groups are the rows of one table "
            "already, and include_empty has nothing to add."
        )
    time = call.time
    grain = None if time is None else time.grain
    if grain is not None and not fill:
        assert time is not None
        return _refused(
            f"by {grain}, a member with no rows has no period of its own to stand in; fill the "
            "periods with no rows too.",
            Instead(send={"time": {"fill": "zero"}}, means="fill each period with no rows"),
        )
    if grain is not None and call.order_attributes:
        return _refused(
            f"{print_tree(call.order_attributes[0])} is not in by, and a member with no rows has "
            f"no {grain} to sort it in.",
            Instead(send=None, means="put the sort attribute in by"),
        )
    anchors: list[tuple[str, str]] = []
    for reference in call.by:
        head = reference.steps[0]
        defined = None if head.any else package.graph.entities.get(head.name)
        if defined is None or defined.primary_model is None:
            return _refused(
                f"{print_tree(reference)} does not start from an entity with a table of its own "
                "members, so nothing says which groups have no rows.",
                subject=print_tree(reference),
            )
        if (head.name, defined.primary_model) not in anchors:
            anchors.append((head.name, defined.primary_model))
    found = [
        (e, m) for e, m in anchors if all(_same(package, routed, m, e, r, "by") for r in call.by)
    ]
    entries = ", ".join(print_tree(r) for r in call.by)
    if len(found) != 1:
        return _refused(
            f"{entries} can be listed from the members of more than one entity: "
            f"{' or '.join(e for e, _ in found)}."
            if found
            else f"no one entity's members list {entries} as the metrics reach them.",
            *(
                ()
                if len(anchors) == 1
                else (
                    Instead(
                        send=None,
                        means="start every by entry from one entity, such as product.brand.name",
                    ),
                )
            ),
        )
    ((entity, model),) = found
    defn = package.models[model]
    if defn.valid is not None or defn.snapshot is not None:
        return _refused(
            f"the table of the members of {entity} holds them over time, so nothing says at which "
            "moment to list them."
        )
    where = tuple(
        part
        for part in _conjuncts(call.where)
        if (read := list(references_in(part)))
        and all(_same(package, routed, model, entity, r, "where") for r in read)
    )
    kept = tuple(
        entry
        for entry in call.for_
        if _same(package, routed, model, entity, Reference((ChainStep(entry.entity),)), "for")
    )
    if grain is not None and any(entry.scope is None for entry in kept):
        return _refused(
            f"a for entry counts each {grain} on its own, and a member with no rows stands in all "
            "of them.",
            Instead(send=None, means="end the for entry with over window"),
        )
    asked = replace(
        call, metrics=(), order_metrics=(), having=(), time=None, where=where, for_=kept
    )
    router = _CallRouter(package, asked)
    listed = router.listing(model)
    if listed is None or listed.listing is None:
        unread = next(
            (print_tree(r) for r in call.order_attributes if not _reads(package, model, r)), entries
        )
        return _refused(f"{unread} is not read from the members of {entity}.", subject=unread)
    lead = listed.listing
    if lead.moments:
        return _refused(
            f"{lead.moments[0].reads} is read from a table dated over time, and a member with no "
            "rows has no moment to read it at.",
            subject=lead.moments[0].reads,
        )
    # Members are not cut by the call's window, so no clock of theirs is read.
    lead = replace(lead, clock=None, clock_set_by=None)
    return replace(routed, members=MemberScan(entity, lead, where, kept))


def _refused(message: str, *instead: Instead, subject: str = "include_empty") -> Refusal:
    return Refusal("not_available", "unsupported", subject, message, instead=(*instead, _WITHOUT))


def _conjuncts(conditions: Sequence[Any]) -> Iterator[Any]:
    """Each condition the call's `where` joins by `and`, at the top of an entry or across them."""
    for condition in conditions:
        if isinstance(condition, And):
            yield from _conjuncts(condition.args)
        else:
            yield condition


def _reads(package: LoadedPackage, model: str, reference: Reference) -> bool:
    return isinstance(_read(package, model, reference, "by"), Reading)


def _same(
    package: LoadedPackage,
    routed: RoutedCall,
    model: str,
    entity: str,
    reference: Reference,
    place: Place,
) -> bool:
    """Whether a name reads the same thing of a member of ``entity`` as every measure of the call
    reads it of its own rows. A bare column belongs to the rows that hold it, so it never does."""
    listed = _past(_read(package, model, reference, place), entity, model)
    # by is asked of each measure it groups (not of a parent's, for a name below it), and where and
    # for of each of them; a measure that a for entry alone reads is grouped by none
    counted = {
        measure.model
        for measure in routed.measures
        if any(
            reading.place == "by" and (place != "by" or reading.reference == print_tree(reference))
            for reading in measure.readings
        )
    }
    return listed is not None and all(
        _past(_read(package, m, reference, place), entity, model) == listed for m in counted
    )


def _past(got: object, entity: str, anchor: str) -> tuple[object, ...] | None:
    """What a reading reads once it stands on ``entity``: the steps after it and the column; None
    when it never does. Read from the entity's own table, a step it holds comes first."""
    if not isinstance(got, Reading) or got.way is None:
        return None
    hops = got.way.hops
    at = next((i for i, hop in enumerate(hops) if hop.entity == entity), None)
    if at is None and got.way.model != anchor:
        return None
    rest = hops if at is None else hops[at + 1 :]
    column = () if got.reads == "key" else (got.supplier, got.columns)
    return got.reads, got.entity, tuple((h.entity, h.model, h.columns) for h in rest), column
