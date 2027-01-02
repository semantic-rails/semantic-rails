from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from semantic_rails._hidden import column_hidden
from semantic_rails.grammar import ChainStep, Reference, print_tree
from semantic_rails.package_model import KeyLine, LoadedPackage, ModelDef
from semantic_rails.refusal import ByName, CallError, Instead, Option, Refusal

from .memo import _once
from .types import ChosenBy, EntityWay, Hop, Place, Reading
from .ways import (
    _any_hop,
    _first_line,
    _hangs_off,
    _link_hop,
    _link_step,
    _member_role,
    _members,
    _pick,
    _plain_keys,
    _reached,
    _roles,
    _suggest,
    plain_ways,
    shadowed_ways,
)


# ---------------------------------------------------------------- one reference
@dataclass(frozen=True)
class _Fail:
    """A refusal, with what a routing entry needs to say about it and the readings it offers."""

    refusal: Refusal
    entity: str | None = None  # the entity a routing entry names; None when there is no entry
    ways: tuple[EntityWay, ...] = ()
    by_name: tuple[ByName, ...] = ()  # sends written in full
    to_set_one: str | None = None
    rest: str = ""  # what the reference writes after the entity, for each way's send
    readings: tuple[
        tuple[str, str, bool], ...
    ] = ()  # the references offered: (text, means, overlapping)
    fault: tuple[str, str] | None = None  # invalid_request: (problem, fix)


def resolve_reference(
    package: LoadedPackage,
    model: str,
    reference: Reference,
    *,
    place: Place,
    in_package: bool = False,
) -> Reading | Refusal:
    """What one written reference reads from one model at one place in a call. ``in_package``:
    the package's own text writes it, not the call (``_single``)."""
    package.models[model]  # KeyError for a model the package does not have
    got = _read(package, model, reference, place, in_package)
    if isinstance(got, Reading):
        return got
    return _with_options(got, lambda text: {_call_key(place): [text]}, place).refusal


def _call_key(place: Place) -> str:
    return place if place in ("by", "where", "for") else "by"


def _with_options(fail: _Fail, send: Any, place: Place, at: str | None = None) -> _Fail:
    """The refusal with its options or its error filled for the place it was asked at."""
    refusal = fail.refusal
    if fail.fault is not None:
        problem, fix = fail.fault
        error = CallError(at=at or place, problem=problem, fix=fix)
        refusal = _replace_refusal(refusal, errors=(error,))
    elif (
        refusal.verdict == "more_than_one_meaning"
        and fail.readings
        and place not in ("measure", "for")
    ):
        # A for entry names its entity with no way, so no reading of one
        # can be sent: the ways are in routing.
        options = tuple(
            Option(send=send(text), means=means, overlapping=overlapping)
            for text, means, overlapping in fail.readings
        )
        refusal = _replace_refusal(refusal, options=options)
    by_name = fail.by_name
    if place == "for":
        # any() is read in by only, so a for is never offered one
        by_name = tuple(b for b in by_name if b.kind != "any")
        if fail.by_name and not by_name:
            refusal = _replace_refusal(refusal, message=_NOTHING_REACHES.format(fail.entity))
    return _Fail(
        refusal, fail.entity, fail.ways, by_name, fail.to_set_one, fail.rest, fail.readings
    )


def _replace_refusal(refusal: Refusal, **changes: Any) -> Refusal:
    values = {name: getattr(refusal, name) for name in refusal.__dataclass_fields__}
    values.update(changes)
    return Refusal(**values)


def _invalid(problem: str, fix: str) -> _Fail:
    return _Fail(
        Refusal("invalid_request", None, None, "the call could not be read"), fault=(problem, fix)
    )


def _refuse(
    reason: Literal["not_defined", "raw_column", "forbidden_by_rule", "unsupported", "no_route"],
    subject: str,
    message: str,
    *,
    instead: tuple[Instead, ...] = (),
    closest: tuple[Any, ...] = (),
) -> _Fail:
    return _Fail(
        Refusal("not_available", reason, subject, message, instead=instead, closest=closest)
    )


def _ask(subject: str, message: str, readings: tuple[tuple[str, str, bool], ...]) -> _Fail:
    return _Fail(Refusal("more_than_one_meaning", None, subject, message), readings=readings)


def _is_model_name(package: LoadedPackage, name: str) -> bool:
    return name not in package.unknown and (name in package.models or name in _tables(package))


def _tables(package: LoadedPackage) -> frozenset[str]:
    """Every model's `table:`, read once per package."""
    found: frozenset[str] = _once(
        package, ("tables",), lambda: frozenset(m.table for m in package.models.values())
    )
    return found


def _longest_table(package: LoadedPackage) -> int:
    """How many parts the table name with the most has, such as 2 for schema.table."""
    parts: int = _once(
        package,
        ("longest table",),
        lambda: max((table.count(".") + 1 for table in _tables(package)), default=0),
    )
    return parts


def _defined_elsewhere(package: LoadedPackage, name: str, in_package: bool) -> bool:
    """A name that is something a call may write besides a model: entity, role, measure, metric,
    dimension or clock; in the package's own text any derived column too."""
    if name in package.graph.entities or name in package.measures or name in package.metrics:
        return True
    for defn in package.models.values():
        if name in _roles(defn) or name in _own_columns(defn):
            return True
        if in_package and name in defn.derived:
            return True
        if any(clock.name == name for clock in defn.clocks):
            return True
    return False


def _model_name_fault(
    package: LoadedPackage,
    reference: Reference,
    *,
    entity_slot: bool = False,
    in_package: bool = False,
) -> bool:
    """A table or model name where a call names entities. A dotted
    warehouse name (schema.table) is found in the steps it spans. In an entity slot (a for entry's
    entity) only an entity or a role is due, so a model name that is also a measure is a fault."""
    steps = reference.steps
    names = [step.name for step in steps]
    tables = _tables(package)
    most = _longest_table(package)
    if not any(step.any for step in steps) and any(
        ".".join(names[:end]) in tables and package.unknown.isdisjoint(names[:end])
        for end in range(2, min(len(names), most) + 1)
    ):
        return True
    heads = steps if len(steps) == 1 else steps[:-1]
    for step in heads:
        if step.any or not _is_model_name(package, step.name):
            continue
        if (
            len(steps) == 1
            and not entity_slot
            and _defined_elsewhere(package, step.name, in_package)
        ):
            continue
        if step.name in package.graph.entities or any(
            step.name in _roles(d) for d in package.models.values()
        ):
            continue
        return True
    return False


_MODEL_NAME_FIX = "write the entity or role, such as account.plan or owner.country"
_ANY_IN_WHERE_FIX = "filter entities in for, such as account with any(user).country = 'US'"
_MEASURE_IN_WHERE_FIX = "filter entities by it in for, such as account with sms_sent > 1"


def _disallowed(package: LoadedPackage, name: str) -> str | None:
    """The entity whose disallowed names hold this one, in any letter case."""
    lowered = name.lower()
    for entity in package.graph.entities.values():
        if lowered in (n.lower() for n in entity.disallowed_names):
            return entity.name
    return None


def _read(
    package: LoadedPackage,
    model: str,
    reference: Reference,
    place: Place,
    in_package: bool = False,
) -> Reading | _Fail:
    text = print_tree(reference)
    if _model_name_fault(package, reference, in_package=in_package):
        return _invalid(f"{text} names a table, where the call names entities.", _MODEL_NAME_FIX)
    if any(step.any for step in reference.steps):
        if place in ("where", "for"):
            return _invalid(f"any() is for by and for only: {text}.", _ANY_IN_WHERE_FIX)
        if place != "by":
            return _refuse("unsupported", text, f"any() is read in by only: {text}.")
    if len(reference.steps) == 1 and not reference.steps[0].any:
        return _single(package, model, reference.steps[0].name, text, place, in_package)
    return _Chain(package, model, reference, place, text).walk()


def _single(
    package: LoadedPackage, model: str, name: str, text: str, place: Place, in_package: bool
) -> Reading | _Fail:
    """A bare name. A call may filter by a model's ``_own_columns`` and split by its
    ``_split_columns``; the package's own text (``in_package``) may name every derived column."""
    defn = package.models[model]
    clock_names = [clock.name for clock in defn.clocks]
    if name in package.unknown and place != "clock":
        return _refuse("not_defined", text, f"{text} is not defined for these rows.")
    if place == "clock":
        if name in clock_names:
            return Reading(
                text, text, place, "clock", None, None, None, None, (), model, (name,), False
            )
        return _refuse("not_defined", text, f"{text} is not a clock of the counted rows.")
    disallowed = _disallowed(package, name)
    if disallowed is not None:
        return _not_defined_disallowed(text, disallowed)
    own = _roles(defn)
    if name in own:
        return _role_reading(package, model, own[name], name, text, place, "")
    if name in package.graph.entities:
        return _entity_reading(package, model, name, text, place, "")
    if left_out(package, model, name):
        return _refuse("not_defined", text, f"{text} is not defined for these rows.")
    if in_package:
        named = set(defn.derived)
    else:
        named = _own_columns(defn) if place == "where" else _split_columns(defn)
    if name in defn.dimensions or (name in named and not _is_key_column(defn, name)):
        return Reading(
            text, text, place, "dimension", None, None, None, None, (), model, (name,), False
        )
    if name in clock_names:
        if place == "where":
            return Reading(
                text, text, place, "clock", None, None, None, None, (), model, (name,), False
            )
        return _refuse(
            "unsupported",
            text,
            f"{text} is a clock; a call groups by time with time.grain, not in by.",
            instead=(
                Instead(send={"time": {"grain": "day"}}, means=f"group by the day of {text}"),
            ),
        )
    key = next((k for k in defn.keys if name in k.columns), None)
    if key is not None:
        written = key.role or key.entity
        return _refuse(
            "raw_column",
            text,
            f"{text} is a key column; a call names the {'role' if key.role else 'entity'} {written}.",
            instead=(Instead(send={_call_key(place): [written]}, means=f"write {written}"),),
        )
    if name in package.measures or name in package.metrics:
        if place == "where":
            return _invalid(
                f"{text} is a measure or a metric, not a column of the rows.", _MEASURE_IN_WHERE_FIX
            )
        return _refuse(
            "unsupported", text, f"{text} is a measure or a metric, which is not grouped on."
        )
    reached = _reached_role(package, model, name, text, place, "")
    if reached is not None:
        return reached
    return _elsewhere(package, model, name, text, place)


def left_out(package: LoadedPackage, model: str, name: str) -> bool:
    """Whether a bare column of one table is left out of an edition of the package, whatever the
    warehouse holds."""
    return package.whole is not None and column_hidden(package.whole, model, name, package.unknown)


def column_readers(
    package: LoadedPackage, name: str, models: Sequence[str] | None = None
) -> list[str]:
    """The measures (of ``models``, or of every table) whose argument or own ``where`` reads the
    column ``name``. The package holds no list of a table's columns, so what its measures read
    is what is known of them; nothing is, of a column left out of an edition."""
    found: list[str] = []
    for model in package.models if models is None else models:
        for measure in package.models[model].measures:
            tree = package.measures[measure].tree
            if name in _row_names(tree.argument) or name in _row_names(tree.where):
                if left_out(package, model, name):
                    break
                found.append(measure)
    return found


def _raw_column(package: LoadedPackage, model: str, name: str) -> bool:
    """A column the counted table holds that no line lists for a call: one its own measures
    read."""
    return bool(column_readers(package, name, [model]))


def unlisted_column_message(text: str) -> str:
    """The sentence of a column of the counted rows that no line lists: the one `raw_column`
    refusal known only by the measures that read
    the column."""
    return f"{text} is a column of these rows that is not listed."


def _is_key_column(defn: ModelDef, name: str) -> bool:
    return any(name in key.columns for key in defn.keys)


def _not_defined_disallowed(text: str, entity: str) -> _Fail:
    from semantic_rails.refusal import Closest

    return _refuse(
        "not_defined",
        text,
        f"{text} is not a name this package uses; the entity is called {entity}.",
        closest=(Closest(name=entity, kind="entity", expr=None),),
    )


def _elsewhere(package: LoadedPackage, model: str, name: str, text: str, place: Place) -> _Fail:
    """A bare name that is not of the counted rows: a column of another table,
    or nothing defined. An attribute is offered written with its entity only when these rows
    reach that entity; otherwise the reply is the one the written form would get (a
    refusal never offers what would itself be refused)."""
    holders = [d for d in package.models.values() if d.name != model and name in d.dimensions]
    if not holders:
        if _raw_column(package, model, name):
            # a column of these rows that is not listed: only listed dimensions can be named in
            # a call
            return _refuse("raw_column", text, unlisted_column_message(text))
        return _refuse("not_defined", text, f"{text} is not defined for these rows.")
    for holder in holders:
        entity = _row_entity(holder)
        if entity is not None and name in package.graph.entities[entity].attributes:
            written = f"{entity}.{name}"
            reference = Reference((ChainStep(entity), ChainStep(name)))
            got = _read(package, model, reference, place)
            if isinstance(got, _Fail):
                if got.refusal.verdict != "not_available":
                    return got
                refusal = _replace_refusal(got.refusal, subject=text)
                return _Fail(refusal, got.entity, got.ways, got.by_name, got.to_set_one, got.rest)
            return _refuse(
                "unsupported",
                text,
                f"{text} is an attribute of {entity}, written with its entity.",
                instead=(Instead(send=None, means=f"write {written}"),),
            )
    entities = [e for holder in holders for e in _plain_keys(holder)]
    means = (
        f"define count_distinct({entities[0]}) where {text} is a column, and group it by {text}"
        if entities
        else f"define a measure where {text} is a column, and group it by {text}"
    )
    return _refuse(
        "unsupported",
        text,
        f"{text} is a column of rows that belong to no entity, so other rows cannot be grouped by it.",
        instead=(Instead(send=None, means=means),),
    )


def _row_entity(defn: ModelDef) -> str | None:
    """The entity a model's rows are members of: its primary or unique key's entity."""
    return next((k.entity for k in defn.keys if k.role is None and k.kind != "foreign"), None)


def _role_reading(
    package: LoadedPackage,
    model: str,
    key: KeyLine,
    role: str,
    text: str,
    place: Place,
    attribute: str,
) -> Reading | _Fail:
    way = EntityWay(model, key.entity, (Hop(role, key.entity, "role", model, key.columns, False),))
    return _finish(package, model, way, "caller_chain", text, text, place, attribute, False)


def _entity_reading(
    package: LoadedPackage, model: str, entity: str, text: str, place: Place, attribute: str
) -> Reading | _Fail:
    way, chosen, _ = _pick(package, model, entity)
    if way is None:
        return _no_way(package, model, entity, text, attribute)
    return _finish(package, model, way, chosen, text, text, place, attribute, False)


# What a refusal says when its own sentence would name something the caller's view hides
UNANSWERED = "the call cannot be answered as written; catalog() lists the names you may use"
_NOTHING_REACHES = "Nothing declared reaches {} from these rows."
_BY_NAME = "Nothing declared reaches {} from these rows; it can be read by name."


def _no_way(package: LoadedPackage, model: str, entity: str, text: str, attribute: str) -> _Fail:
    """No way picked: several ways ask back; none gives the readings by name, or nothing."""
    rest = f".{attribute}" if attribute else ""
    ways = plain_ways(package, model, entity)
    line = _first_line(model, entity, ways, _suggest(package, model, entity) if not ways else [])
    if ways:
        readings = tuple(
            (
                ".".join(h.name for h in w.hops) + rest,
                "by way of " + " then ".join(h.name for h in w.hops),
                False,
            )
            for w in ways
        )
        fail = _ask(
            text,
            f"{text} can be reached more than one way, and the package names no default.",
            readings,
        )
        return _Fail(fail.refusal, entity, ways, (), line, rest, readings)
    found = _suggest(package, model, entity)
    by_name = tuple(
        ByName(send=s.send + rest, kind=s.kind, overlapping=s.kind == "any") for s in found
    )
    message = _BY_NAME.format(entity) if found else _NOTHING_REACHES.format(entity)
    fail = _refuse("no_route", text, message)
    return _Fail(fail.refusal, entity, (), by_name, line, rest)


def _reached_role(
    package: LoadedPackage, model: str, role: str, text: str, place: Place, attribute: str
) -> Reading | _Fail | None:
    """A short role name held by the member table of an entity the model reaches."""
    places: list[tuple[str, EntityWay, Hop]] = []
    for start, way in _reached(package, model, plain_only=False):
        if model in _members(package, start):
            continue
        hop = _member_role(package, start, role)
        if hop is not None:
            places.append((start, way, hop))
    if not places:
        return None
    rest = f".{attribute}" if attribute else ""
    if len(places) > 1:
        readings = tuple(
            (f"{s}.{role}{rest}", f"the {role} of the {s}", False) for s, _, _ in places
        )
        return _ask(text, f"Two entities have a role {role}; write which.", readings)
    _, way, hop = places[0]
    routed = EntityWay(model, hop.entity, (*way.hops, hop))
    return _finish(package, model, routed, "caller_chain", text, text, place, attribute, False)


def _finish(
    package: LoadedPackage,
    model: str,
    way: EntityWay,
    chosen: ChosenBy | None,
    text: str,
    name: str,
    place: Place,
    attribute: str,
    overlapping: bool,
) -> Reading | _Fail:
    """The reading at the end of a way: the key, or an attribute of the entity reached."""
    entity = way.hops[-1].entity
    ways = (*plain_ways(package, model, entity), *shadowed_ways(package, model, entity))
    if not attribute:
        last = way.hops[-1]
        return Reading(
            text,
            name,
            place,
            "key",
            entity,
            None,
            way,
            chosen,
            ways,
            last.model,
            last.columns,
            overlapping,
        )
    supplier = package.graph.entities[entity].attributes.get(attribute)
    if f"{way.hops[-1].name}.{attribute}" in package.unknown:
        supplier = None  # left out as this role's alone
    if supplier is not None:
        return Reading(
            text,
            name,
            place,
            "attribute",
            entity,
            attribute,
            way,
            chosen,
            ways,
            supplier,
            (attribute,),
            overlapping,
        )
    if place == "clock":
        owner = package.graph.entities[entity].primary_model
        if owner is not None and attribute in [c.name for c in package.models[owner].clocks]:
            return Reading(
                text,
                name,
                place,
                "clock",
                entity,
                None,
                way,
                chosen,
                ways,
                owner,
                (attribute,),
                overlapping,
            )
    prefix = text[: -len(attribute) - 1]
    if not _members(package, entity):
        return _refuse(
            "not_defined",
            text,
            f"{entity} has no table that lists its members, so it has no attribute {attribute}.",
            instead=(
                Instead(send={_call_key(place): [prefix]}, means=f"group by the {entity} key"),
                Instead(send=None, means=f"add a table that holds {entity} as primary or unique"),
            ),
        )
    return _refuse("not_defined", text, f"{entity} has no attribute {attribute}.")


class _Chain:
    """A reference of several steps, walked from the model."""

    def __init__(
        self, package: LoadedPackage, model: str, reference: Reference, place: Place, text: str
    ) -> None:
        self.package = package
        self.model = model
        self.steps = reference.steps
        self.place = place
        self.text = text

    def walk(self) -> Reading | _Fail:
        package, steps = self.package, self.steps
        first = steps[0]
        defn = package.models[self.model]
        entities = package.graph.entities
        rest = steps[1:]
        if first.any:
            started = self.any_start(first.name)
            if not isinstance(started, tuple):
                return started
            hops, name_prefix = started
            chosen: ChosenBy | None = "caller_chain"
            overlapping = True
        elif first.name in _roles(defn):
            key = _roles(defn)[first.name]
            hops = (Hop(first.name, key.entity, "role", self.model, key.columns, False),)
            name_prefix, chosen, overlapping = first.name, "caller_chain", False
        elif first.name in entities:
            way, picked, _ = _pick(package, self.model, first.name)
            if way is None:
                return _no_way(package, self.model, first.name, self.text, _print_steps(rest))
            hops, name_prefix, chosen, overlapping = way.hops, first.name, picked, False
        else:
            entity = _disallowed(package, first.name)
            if entity is not None:
                return _not_defined_disallowed(self.text, entity)
            reached = _reached_role(package, self.model, first.name, self.text, self.place, "")
            if isinstance(reached, _Fail):
                rest_text = _print_steps(rest)
                return _with_rest(reached, rest_text)
            if reached is None or reached.way is None:
                return _refuse(
                    "not_defined",
                    self.text,
                    f"{first.name} is not an entity or a role these rows reach.",
                )
            hops, name_prefix, chosen, overlapping = (
                reached.way.hops,
                first.name,
                "caller_chain",
                False,
            )
        return self.onward(tuple(hops), name_prefix, chosen, overlapping, rest)

    def any_start(self, member: str) -> tuple[tuple[Hop, ...], str] | _Fail:
        """Where it starts, for the short form any(x)."""
        package, model = self.package, self.model
        rest = _print_steps(self.steps[1:])
        tail = f".{rest}" if rest else ""
        if member not in package.graph.entities:
            if any(member in _roles(d) for d in package.models.values()):
                return _refuse("unsupported", self.text, "any() names an entity, never a role.")
            return _refuse("not_defined", self.text, f"{member} is not an entity.")
        plain = _reached(package, model, plain_only=True)
        starts = [
            (s, w, link) for s, w in plain if (link := _hangs_off(package, member, s)) is not None
        ]
        if plain_ways(package, model, member) and not starts:
            plain_name = f"{member}{tail}"
            return _refuse(
                "unsupported",
                self.text,
                f"These rows reach {member} already, and no entity they reach holds every {member}.",
                instead=(
                    Instead(
                        send={_call_key(self.place): [plain_name]},
                        means=f"the {member} of each counted row",
                    ),
                ),
            )
        if plain_ways(package, model, member):
            readings = ((f"{member}{tail}", f"the {member} of each counted row", False),) + tuple(
                (f"{s}.any({member}){tail}", f"every {member} of the {s}", True)
                for s, _, _ in starts
            )
            return _ask(
                self.text,
                f"These rows reach {member} already; write {member}{tail} for that one, or the long form for every {member} of the {starts[0][0] if starts else member}.",
                readings,
            )
        if not starts:
            return _no_way(package, model, member, self.text, rest)
        if len(starts) > 1:
            readings = tuple(
                (f"{s}.any({member}){tail}", f"every {member} of the {s}", True)
                for s, _, _ in starts
            )
            return _ask(
                self.text,
                f"any({member}) could hang off more than one entity; write which.",
                readings,
            )
        start, way, link = starts[0]
        hop = _any_hop(package, link, member)
        if hop is None:
            return _refuse(
                "unsupported", self.text, f"any({member}) cannot be read from these rows."
            )
        return (*way.hops, hop), f"{start}.any({member})"

    def onward(
        self,
        hops: tuple[Hop, ...],
        name: str,
        chosen: ChosenBy | None,
        overlapping: bool,
        rest: tuple[ChainStep, ...],
    ) -> Reading | _Fail:
        package = self.package
        for index, step in enumerate(rest):
            at = hops[-1].entity
            last = index == len(rest) - 1
            if step.any:
                link = _hangs_off(package, step.name, at)
                hop = None if link is None else _any_hop(package, link, step.name)
                if hop is None:
                    return _refuse(
                        "unsupported",
                        self.text,
                        f"no {step.name} hangs off the {at} in a many relation.",
                    )
                hops, overlapping = (*hops, hop), True
            elif step.name in package.graph.entities and _link_step(package, at, step.name):
                hop = _link_hop(package, at, step.name)
                if hop is None or step.name in _since_member_step(hops):
                    return _refuse(
                        "unsupported", self.text, f"{self.text} returns to an entity it passed."
                    )
                hops = (*hops, hop)
            elif (role := _member_role(package, at, step.name)) is not None:
                hops = (*hops, role)
            elif step.name in package.graph.entities:
                fail = _refuse(
                    "no_route",
                    self.text,
                    f"Nothing declared leads from {at} to {step.name}; a key is never read backwards.",
                )
                return _Fail(fail.refusal, step.name)
            elif last:
                return self.end(hops, name, chosen, overlapping, step.name)
            else:
                return _refuse(
                    "not_defined", self.text, f"{step.name} is not an entity or a role of the {at}."
                )
            name = f"{name}.{_print_steps((step,))}"
        return self.end(hops, name, chosen, overlapping, "")

    def end(
        self,
        hops: tuple[Hop, ...],
        name: str,
        chosen: ChosenBy | None,
        overlapping: bool,
        attribute: str,
    ) -> Reading | _Fail:
        written = len(self.steps) - (1 if attribute else 0)
        if written > 1 or (written == 1 and self.steps[0].any):
            chosen = "measure_prefix" if self.place == "measure" else "caller_chain"
        full = f"{name}.{attribute}" if attribute else name
        way = EntityWay(self.model, hops[-1].entity, hops)
        return _finish(
            self.package,
            self.model,
            way,
            chosen,
            self.text,
            full,
            self.place,
            attribute,
            overlapping,
        )


def _since_member_step(hops: tuple[Hop, ...]) -> set[str]:
    """The entities passed since the last role or any() step: a role names a different member, so a
    chain written in full may land again on an entity it passed before one."""
    last = max((i for i, h in enumerate(hops) if h.kind in ("role", "any")), default=-1)
    return {h.entity for h in hops[last + 1 :]} | ({hops[last].entity} if last >= 0 else set())


def _with_rest(fail: _Fail, rest: str) -> _Fail:
    if not rest:
        return fail
    readings = tuple((f"{text}.{rest}", means, o) for text, means, o in fail.readings)
    return _Fail(
        fail.refusal, fail.entity, fail.ways, fail.by_name, fail.to_set_one, fail.rest, readings
    )


def _print_steps(steps: tuple[ChainStep, ...]) -> str:
    return print_tree(Reference(steps)) if steps else ""


def _own_columns(model: ModelDef) -> set[str]:
    """The columns a call may name of a model's own rows: its dimensions, and the derived columns
    a clock or a key line names. Any other derived column is a raw column to a call."""
    lines = {clock.name for clock in model.clocks} | {c for key in model.keys for c in key.columns}
    return {*model.dimensions, *(name for name in model.derived if name in lines)}


def _split_columns(model: ModelDef) -> set[str]:
    """Those of ``_own_columns`` a call may split or sort by: not a derived column that is a clock
    and that ``dimensions`` does not list, which is refused there as any clock is."""
    clocks = {clock.name for clock in model.clocks}
    return _own_columns(model) - (clocks - set(model.dimensions))


def _row_names(node: Any) -> set[str]:
    """The column names a row value or condition reads, by walking its dataclass fields."""
    found: set[str] = set()
    if isinstance(node, Reference):
        found.add(node.steps[-1].name)
    elif isinstance(node, tuple):
        for item in node:
            found |= _row_names(item)
    elif hasattr(node, "__dataclass_fields__"):
        for name in node.__dataclass_fields__:
            found |= _row_names(getattr(node, name))
    return found
