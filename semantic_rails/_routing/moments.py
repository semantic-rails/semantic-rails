from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from semantic_rails.call import ParsedCall
from semantic_rails.package_model import LoadedPackage, ModelDef

from .clocks import clocks_for
from .types import MomentRead, Reading
from .ways import _members


def moment_text(moment: MomentRead) -> str:
    """When a dated table is read, as a reply words it: `as of now`, `as of each period's closing
    day`, `as of each row's <clock>` or `as of each member's <clock>`."""
    if moment.moment == "row_time":
        return f"as of each row's {moment.clock}"
    if moment.moment == "period_closing_day":
        return "as of each period's closing day"
    if moment.moment == "member_time":
        return f"as of each member's {moment.clock}"
    return "as of now"


def _moment_words(
    package: LoadedPackage,
    model: str,
    reading: Reading,
    clocks: Sequence[str | None],
    call: ParsedCall,
    *,
    listed: bool = False,
) -> str:
    """The moment a reply reading `reading` from `model` would state, worded: under each of
    `clocks` in turn (the one that dates the rows, or each a call could name), the clocks of a
    moment they set joined with " or "; as of now when no dated table is read. `listed` reads
    the moment as a listing does, at each listed row's clock."""
    found: list[MomentRead] = []
    for clock in clocks:
        moments = _moments(package, model, [reading], clock, call)
        if listed:
            moments = _row_moments(moments, clock)
        found += [m for m in moments if m not in found]
    if not found:
        return "as of now"
    named = [m.clock for m in found if m.clock is not None]
    if len(found) > 1 and len(named) == len(found):
        return moment_text(replace(found[0], clock=" or ".join(named)))
    return moment_text(found[0])


def _as_the_rows_hold(reading: Reading) -> str:
    """A reading that takes its first step into the listed or counted row, written from that row:
    the chain after the first step, then the attribute (`customer.store.city` is `store.city`,
    `customer.level` is `level`)."""
    assert reading.way is not None
    names = [hop.name for hop in reading.way.hops[1:]]
    if reading.attribute is not None:
        names.append(reading.attribute)
    return ".".join(names)


def _in_listed_row(package: LoadedPackage, anchor: str, reading: Reading) -> bool:
    """Whether a reading takes a step, or an attribute, from the listed or counted row itself, as
    the statement reads it: the step after the first stays in the row when the anchor holds the
    entity before it on the very columns the first step stands on (nothing is looked up); past a
    step that leaves the row, every read is a lookup. With no later step, an attribute the anchor
    supplies is read from the row when the first step stands on the anchor's own key of it."""
    assert reading.way is not None
    hops = reading.way.hops
    at = hops[0].columns
    if len(hops) > 1:
        before, hop = hops[0], hops[1]
        on = _own_key(package.models[hop.model], before.entity)
        return hop.kind != "any" and hop.model == anchor and on is not None and set(on) == set(at)
    if reading.reads != "attribute" or reading.supplier != anchor or reading.entity is None:
        return False
    held = _own_key(package.models[anchor], reading.entity)
    return held is not None and set(held) == set(at)


def _own_key(defn: ModelDef, entity: str) -> tuple[str, ...] | None:
    """The columns that hold an entity's key as a model's own row: its plain primary or unique
    key; None when the model holds none."""
    for key in defn.keys:
        if key.entity == entity and key.kind in {"primary", "unique"} and key.role is None:
            return key.columns
    return None


def _row_moments(moments: tuple[MomentRead, ...], clock: str | None) -> tuple[MomentRead, ...]:
    """A listing reads every row of its anchor, a snapshot's every day included, so a dated table
    that is not read as of now is read at each row's own clock."""
    if clock is None:
        return moments
    out: list[MomentRead] = []
    for moment in moments:
        row = moment if moment.moment == "now" else MomentRead(moment.reads, "row_time", clock)
        if row not in out:
            out.append(row)
    return tuple(out)


def _moments(
    package: LoadedPackage,
    model: str,
    readings: list[Reading],
    clock: str | None,
    call: ParsedCall,
) -> tuple[MomentRead, ...]:
    """The moment each dated table a measure reads is read at."""
    time = call.time
    defn = package.models[model]
    out: list[MomentRead] = []
    for reading in readings:
        way = reading.way
        if way is None:
            continue
        hops = way.hops
        dated_supplier = (
            reading.reads == "attribute" and package.models[reading.supplier].valid is not None
        )
        if not (dated_supplier or any(h.dated for h in hops)):
            continue
        after_any = [h for h in hops if h.kind == "any"]
        if after_any:
            member = package.models[after_any[-1].model]
            own = clocks_for(member, call.hidden, own=True)
            # the members' own clock; with none, as of now.
            # Several clocks are refused before this (Router.member_clocks).
            moment = (
                MomentRead(reading.reference, "member_time", own[0])
                if len(own) == 1
                else MomentRead(reading.reference, "now", None)
            )
        elif defn.snapshot is not None:
            moment = MomentRead(reading.reference, "period_closing_day", defn.snapshot.every)
        elif reading.entity is not None and model in _members(package, reading.entity):
            grain = time is not None and time.grain is not None
            moment = MomentRead(reading.reference, "period_closing_day" if grain else "now", None)
        elif clock is not None:
            moment = MomentRead(reading.reference, "row_time", clock)
        else:
            moment = MomentRead(reading.reference, "now", None)
        if moment not in out:
            out.append(moment)
    return tuple(out)
