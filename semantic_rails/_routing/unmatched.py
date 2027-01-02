from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from semantic_rails.package_model import LoadedPackage

from .call_inputs import _formula_names
from .types import RoutedCall


# ---------------------------------------------------------------- what the SQL piece counts
@dataclass(frozen=True)
class UnmatchedCheck:
    """One case a measure's rows are checked for."""

    measure: str
    step: str  # a chain as a call writes it, or a clock; never a table or a column
    case: Literal[
        "blank_key",
        "no_member",
        "no_version",
        "two_versions",
        "no_any_member",
        "filter_untested",
        "blank_clock",
        "snapshot_missing",
    ]
    filter: str | None  # for filter_untested: the where reference that could not be tested


def unmatched_checks(package: LoadedPackage, routed: RoutedCall) -> tuple[UnmatchedCheck, ...]:
    """Every (measure, step, case) the reply's `unmatched` holds an entry for, each once: a blank
    key on every step read; a key with no row on the step whose key is looked up in another table
    (for the next step's key, or for the attribute read); no version and two versions on a dated
    step; no member after any(); a filter or a counted measure's for entry the chain could not
    test; a blank clock when the question has a window or a grain; and a snapshot's
    missing members."""
    out: list[UnmatchedCheck] = []
    counted = {
        name
        for metric in routed.call.read_metrics
        for name in _formula_names(package, metric.formula, with_for=False)
    }

    def add(check: UnmatchedCheck) -> None:
        if check not in out:
            out.append(check)

    time = routed.call.time
    for measure in routed.measures:
        for reading in measure.readings:
            if reading.way is None:
                continue
            names: list[str] = []
            hops = reading.way.hops
            for index, hop in enumerate(hops):
                names.append(hop.name)
                step = ".".join(names)
                add(UnmatchedCheck(measure.name, step, "blank_key", None))
                # The key carried here is looked up when the next step reads another table for
                # its key, or when the attribute read sits in another table (a key-only read
                # looks nothing up).
                after = hops[index + 1] if index + 1 < len(hops) else None
                looked_up = (
                    after.kind != "any" and after.model != hop.model
                    if after is not None
                    else reading.reads == "attribute" and reading.supplier != hop.model
                )
                if looked_up:
                    add(UnmatchedCheck(measure.name, step, "no_member", None))
                # The versions are counted on the step whose key is looked up in the dated
                # table, beside its no_member. A dated table of any()'s members is not looked up:
                # a key none of its versions holds now has no member (no_any_member), and several
                # versions that hold are the members.
                dated = (
                    (index == 0 and hop.dated)
                    or (after is not None and after.dated and after.kind != "any")
                    or (
                        after is None
                        and reading.reads == "attribute"
                        and package.models[reading.supplier].valid is not None
                        and not (hop.kind == "any" and reading.supplier == hop.model)
                    )
                )
                if dated:
                    add(UnmatchedCheck(measure.name, step, "no_version", None))
                    add(UnmatchedCheck(measure.name, step, "two_versions", None))
                if hop.kind == "any":
                    # named by the chain up to the any() step, whatever is read after it
                    add(UnmatchedCheck(measure.name, step, "no_any_member", None))
            filtering = (reading.place == "where" and reading.reads == "attribute") or (
                reading.place == "for" and measure.name in counted
            )
            if filtering:
                add(
                    UnmatchedCheck(
                        measure.name, ".".join(names), "filter_untested", reading.reference
                    )
                )
            elif reading.place == "where" and reading.reads == "key":
                # A filter on a key carried by another table (user.account read from an email)
                # cannot test a row whose lookup of that table broke: named
                # by the step whose row carries the key.
                looked = [
                    index
                    for index in range(len(hops) - 1)
                    if hops[index + 1].kind != "any" and hops[index + 1].model != hops[index].model
                ]
                if looked:
                    step = ".".join(names[: looked[-1] + 1])
                    add(UnmatchedCheck(measure.name, step, "filter_untested", reading.reference))
        asked_by_time = time is not None and (time.start is not None or time.grain is not None)
        if asked_by_time and measure.clock is not None:
            add(UnmatchedCheck(measure.name, measure.clock, "blank_clock", None))
        snapshot = package.models[measure.model].snapshot
        if snapshot is not None:
            add(
                UnmatchedCheck(
                    measure.name, snapshot.of or snapshot.every, "snapshot_missing", None
                )
            )
    return tuple(out)
