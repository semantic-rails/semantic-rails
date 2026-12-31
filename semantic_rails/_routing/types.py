from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from semantic_rails.call import ParsedCall
from semantic_rails.grammar import ForEntry
from semantic_rails.refusal import ByName, RoutingEntry

Place = Literal["by", "where", "for", "measure", "per", "clock"]
ChosenBy = Literal["own_key", "caller_chain", "package_route", "single_way", "measure_prefix"]


# ---------------------------------------------------------------- the types
@dataclass(frozen=True)
class Hop:  # one step of a way
    name: str  # as a chain writes it: "user", "owner", "any(user)"
    entity: str  # the entity this step lands on
    kind: Literal["own_key", "many_to_one", "one_to_one", "role", "any"]
    model: str  # the model whose row carries the key read at this step
    columns: tuple[
        str, ...
    ]  # that model's column(s) carrying the key; a derived name may stand here
    dated: bool  # that model has valid:, so the step is read at a moment


@dataclass(frozen=True)
class EntityWay:  # a way from a model to an entity
    model: str  # where it starts
    entity: str  # where it ends
    hops: tuple[Hop, ...]  # at least one; the chain is the hops' names


@dataclass(frozen=True)
class WayChoice:  # the default way from one model to one entity
    model: str
    entity: str
    way: EntityWay | None  # the default way, with no caller chain; None when it picks none
    chosen_by: Literal["own_key", "package_route", "single_way"] | None
    ways: tuple[EntityWay, ...]  # every plain way
    by_name: tuple[
        ByName, ...
    ]  # when there is no plain way: the readings by name; send holds the prefix alone
    to_set_one: str | None  # the graph.yml line that would set a default;
    # None when one is picked, and None when the only readings
    # are any(), which a routes line may never name


@dataclass(frozen=True)
class Reading:  # what one written reference reads
    reference: str  # as the call wrote it: "account.plan"
    name: str  # as the reply names it: any() in its long form
    place: Literal["by", "where", "for", "measure", "per", "clock"]
    reads: Literal[
        "key", "attribute", "dimension", "clock"
    ]  # dimension: a column of the counted model's own rows
    entity: str | None  # the entity whose key or attribute is read; None for a dimension
    attribute: str | None  # None for a key
    way: EntityWay | None  # None when nothing is travelled
    chosen_by: (
        Literal["own_key", "caller_chain", "package_route", "single_way", "measure_prefix"] | None
    )
    ways: tuple[EntityWay, ...]  # every plain way to that entity, for the reply
    supplier: str  # the model the value is read from: for a key, the nearest that carries it
    columns: tuple[str, ...]  # the column(s) read there
    overlapping: bool  # an any() step: one counted row may stand in several groups


@dataclass(frozen=True)
class MomentRead:  # when a dated model is read
    reads: str  # the reference that reads it
    moment: Literal["row_time", "now", "period_closing_day", "member_time"]
    clock: str | None  # the clock that sets the moment, by its own name


@dataclass(frozen=True)
class RoutedMeasure:
    name: str  # a measure the call reads: named, inside a metric or composition, or in a for entry
    model: str
    clock: str | None  # the clock that dates it; None when its table has none
    clock_set_by: Literal["only_clock", "measure_pin", "call"] | None
    window_applied: (
        bool | None
    )  # False: the call has a window and the table has no clock; None: no window
    readings: tuple[Reading, ...]  # one per reference this measure had to reach
    moments: tuple[MomentRead, ...]
    # the entity whose members an any() entry of `for` tests: the rows that hold one are counted,
    # of a dated table the versions valid now
    member: str | None = None


@dataclass(frozen=True)
class MemberScan:  # the member table a call with include_empty lists its groups from
    entity: str  # whose members
    lead: RoutedMeasure  # its primary table and what by, where and for read from it
    where: tuple[Any, ...]  # the conditions of the call that test a member
    for_: tuple[ForEntry, ...]  # the call's for entries that keep or drop a member


@dataclass(frozen=True)
class RoutedCall:
    call: ParsedCall
    measures: tuple[RoutedMeasure, ...]  # in order of first use
    routing: tuple[RoutingEntry, ...]  # the reply's routing
    # a call with no metric: the anchor model and what by and where read from it, shaped as a
    # routed measure with an empty name; never in `measures`
    listing: RoutedMeasure | None = None
    # with include_empty, the member table whose groups stand beside those that have rows
    members: MemberScan | None = None

    @property
    def listed(self) -> tuple[RoutedMeasure, ...]:
        """The tables read for their members and not for a measure: a listing's anchor, or the
        member table of a call with include_empty."""
        found = () if self.listing is None else (self.listing,)
        return found if self.members is None else (*found, self.members.lead)
