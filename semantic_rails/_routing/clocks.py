"""Which clocks may date the rows of a call, when the caller's view hides some."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import replace

from semantic_rails.package_files import columns_read
from semantic_rails.package_model import UNNAMED, LoadedPackage, ModelDef

from .types import RoutedCall


def hidden_day(defn: ModelDef, hidden: Collection[str]) -> str | None:
    """The clock a snapshot table is kept by (its `every:`) when the caller's view hides it or an
    edition leaves it out; None otherwise. It dates the table's measures and no other clock is put
    in its place, whatever the call names, so a call that reads one is `not_permitted`
    (`seam.permit_clocks`)."""
    day = None if defn.snapshot is None else defn.snapshot.every
    return day if day is not None and (day in hidden or day.startswith(UNNAMED)) else None


def clocks_for(defn: ModelDef, hidden: Collection[str], *, own: bool = False) -> list[str]:
    """The clocks a call may date a table's rows by: those the table lists that the caller's view
    does not hide, as if it listed no other. ``own`` leaves out those another table lends it.

    Every clock the table lists stays when none is left, and for a snapshot kept by a hidden one
    (`hidden_day`), that one with them."""
    clocks = [c.name for c in defn.clocks if not own or c.borrowed is None]
    day = hidden_day(defn, hidden)
    if day is not None:
        return clocks if day in clocks else [*clocks, day]
    return [name for name in clocks if name not in hidden] or clocks


def member_clocks_for(
    package: LoadedPackage, member: str, counted: Iterable[str], hidden: Collection[str]
) -> list[str]:
    """The table's own clocks that may date a lookup past `any()`, whose members it lists. All of
    them when a measure of `counted` is defined on the table by one the view hides: that
    definition is built from the clocks the table lists."""
    defn = package.models[member]
    own = clocks_for(defn, (), own=True)
    kept = clocks_for(defn, hidden, own=True)
    left_out = set(own) - set(kept)
    for name in counted if left_out else ():
        measure = package.measures.get(name)
        if measure is not None and measure.model == member:
            read = {*columns_read(measure.tree.argument), *columns_read(measure.tree.where)}
            if left_out & {*read, measure.pinned_clock}:
                return own
    return kept


def members_read(
    package: LoadedPackage, routed: RoutedCall, hidden: Collection[str]
) -> LoadedPackage:
    """The package a routed call's statements are built from: each table whose members it looks up
    past `any()` lists, of its own clocks, those of `member_clocks_for`. The same package when
    that leaves none out."""
    reads = (*routed.measures, *(() if routed.listing is None else (routed.listing,)))
    counted = [measure.name for measure in reads]
    ways = [r.way for measure in reads for r in measure.readings if r.way is not None]
    models = dict(package.models)
    for name in {hop.model for way in ways for hop in way.hops if hop.kind == "any"}:
        defn = models[name]
        kept = member_clocks_for(package, name, counted, hidden)
        clocks = tuple(c for c in defn.clocks if c.borrowed is not None or c.name in kept)
        if clocks != defn.clocks:
            models[name] = replace(defn, clocks=clocks)
    return package if models == package.models else replace(package, models=models)
