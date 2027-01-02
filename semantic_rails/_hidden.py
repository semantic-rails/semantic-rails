"""semantic_rails._hidden: which names a caller's view hides, in every spelling.

Used by the seam (`seam.permit`), the catalog (`_catalog`) and the closest names of a refusal
(`_query_route`). Private to the engine.

- **What is hidden.** The names of `hidden_names` (each is a name the package defines: one it
  does not define is a fault of the view, `seam.check_view`, so a misspelled name never hides
  nothing in silence), every role of a hidden entity, a hidden clock as another table borrows
  it (`order.ordered_at`, also when its chain passes a hidden entity or role), every `derived:`
  column that reads a hidden column of its own table, and every metric whose own text, or the
  text of a metric it reads at any depth, names a hidden measure, metric, attribute, entity or
  role: in its formula, its `where`, its `for:` entries, a `per` and a `share ... across`. An
  `internal: true` helper is not hidden by being internal.
- **Every spelling.** An attribute is hidden when `<entity>.<attribute>` is hidden or
  its entity is; it is then hidden as `<role>.<attribute>` for a role of that entity, inside a
  longer chain, and as the bare column of the table that supplies it (`column_hidden`): in a
  call, in a definition's line and in a refusal. Its bare name is hidden everywhere when the
  package uses that word for nothing else; a column of that name in another table is another
  column. A hidden entity or role is hidden wherever a chain writes it as a step, the last step
  included: `customer.store` reads the key of `store` as `store` alone does.
- **What a call wrote** is reported as it wrote it: the hidden step of a chain (`user` of
  `user.country`), otherwise the whole reference (`plan`, `account.region`, `owner.country`). A
  way the package's route takes through a hidden entity is no name the call wrote.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import fields, is_dataclass
from typing import Any

from semantic_rails.call import ParsedCall
from semantic_rails.caller_view import CallerView
from semantic_rails.grammar import (
    AnyEntry,
    ChainStep,
    Conversion,
    ForEntry,
    GrammarError,
    NameRef,
    Reference,
    names_in,
    parse,
    print_tree,
)
from semantic_rails.package_files import columns_read
from semantic_rails.package_model import LoadedPackage
from semantic_rails.result import ComposedColumn, QueryResult, ValueColumn


# ---------------------------------------------------------------- what the package defines
def roles(package: LoadedPackage) -> dict[str, str]:
    """Every role a model's key line names, with the entity it names."""
    found: dict[str, str] = {}
    for defn in package.models.values():
        for key in defn.keys:
            if key.role is not None:
                found.setdefault(key.role, key.entity)
    return found


def defined_names(package: LoadedPackage) -> set[str]:
    """Every name a view may hide: measures, metrics, entities, roles, attributes in their
    two-part forms, the tables' own dimensions and clocks."""
    names: set[str] = set(package.measures) | set(package.metrics) | set(package.graph.entities)
    by_role = roles(package)
    names |= set(by_role)
    for entity in package.graph.entities.values():
        names |= {f"{entity.name}.{a}" for a in entity.attributes}
    for role, entity_name in by_role.items():
        held = package.graph.entities.get(entity_name)
        if held is not None:
            names |= {f"{role}.{a}" for a in held.attributes}
    for defn in package.models.values():
        names |= set(defn.dimensions) | set(defn.derived)
        names |= {clock.name for clock in defn.clocks}
    return names


def hidden_names(package: LoadedPackage, view: CallerView | None) -> frozenset[str]:
    """The names the view hides that the package defines, every role of an entity among them (a
    role names a member of its entity), every clock as another table borrows it, every derived
    column that reads a hidden column, and every metric hidden by what it reads."""
    if view is None or not view.hidden_names:
        return frozenset()
    given = frozenset(view.hidden_names) & defined_names(package)
    wide = set(given) | {role for role, entity in roles(package).items() if entity in given}
    # a clock another table borrows (`order.ordered_at`) is the clock it borrows, and is reached
    # through each entity and role its chain writes
    wide |= {
        clock.name
        for defn in package.models.values()
        for clock in defn.clocks
        if clock.borrowed is not None
        and (
            clock.borrowed.steps[-1].name in given
            or any(step.name in wide for step in clock.borrowed.steps[:-1])
        )
    }
    wide |= _derived_reading_hidden(package, wide)
    wide |= _bare_names(package, wide)
    named = frozenset(wide)
    hidden = set(named)
    hidden |= {metric for metric, found in _metrics_reading_hidden(package, named).items() if found}
    return frozenset(hidden)


def column_hidden(package: LoadedPackage, model: str, column: str, hidden: Collection[str]) -> bool:
    """Whether a bare column of one table is hidden: by its own name, or as an attribute of an
    entity the table supplies (`<entity>.<column>`, or the entity itself)."""
    if column in hidden:
        return True
    derived = column in package.models[model].derived
    for entity in package.graph.entities.values():
        supplied = entity.attributes.get(column) == model
        if supplied and entity.name in hidden:
            return True
        # a derived column that is not listed is no attribute, and is hidden with what it reads
        if (supplied or (derived and model in _suppliers(entity))) and (
            f"{entity.name}.{column}" in hidden
        ):
            return True
    return False


def line_hidden(package: LoadedPackage, name: str, hidden: Collection[str]) -> bool:
    """Whether a measure's own line names a hidden name: as `text_hidden` reads its words, or as
    a bare column of its table."""
    measure = package.measures.get(name)
    if measure is None or not hidden:
        return False
    return text_hidden(measure.text, hidden) or any(
        len(reference.steps) == 1
        and column_hidden(package, measure.model, reference.steps[0].name, hidden)
        for reference in _references(measure.tree)
    )


def _bare_names(package: LoadedPackage, named: set[str]) -> set[str]:
    """The bare name of each column hidden in an entity's spelling, when the package uses that
    word for nothing else. Where it does, `column_hidden` tells the two apart by the table. A
    column that another entity gives by a name the view leaves (`trial.phase` beside a hidden
    `sponsor.phase`) is read by that name, so its bare name is not hidden everywhere."""
    columns = {
        (column, defn.name)
        for defn in package.models.values()
        for column in (*defn.dimensions, *defn.derived)
        if column not in named
        and column_hidden(package, defn.name, column, named)
        and not any(
            entity.attributes.get(column) == defn.name
            and named.isdisjoint({entity.name, f"{entity.name}.{column}"})
            for entity in package.graph.entities.values()
        )
    }
    if not columns:
        return set()
    words = {*package.measures, *package.metrics, *package.graph.entities, *roles(package)}
    held: dict[str, set[str]] = {}
    for defn in package.models.values():
        words |= {clock.name for clock in defn.clocks}
        read = {*defn.dimensions, *defn.derived}
        read.update(column for key in defn.keys for column in key.columns)
        for value in defn.derived.values():
            read.update(columns_read(value.value))
        for measure in defn.measures:
            read.update(
                reference.steps[0].name
                for reference in _references(package.measures[measure].tree)
                if len(reference.steps) == 1
            )
        for column in read:
            held.setdefault(column, set()).add(defn.name)
    return {column for column, model in columns if column not in words and held[column] == {model}}


def _derived_reading_hidden(package: LoadedPackage, named: Collection[str]) -> set[str]:
    """Every `derived:` column whose value reads a hidden column of its own table, directly or
    through another derived column: a cleaned or bucketed copy of a hidden column shows that
    column's values. A column is hidden by its bare name, as an attribute of an entity the table
    lists (`<entity>.<column>`, or the entity itself), or as the key of a hidden entity or role.
    The derived column is hidden the way the column it reads is: by its bare name when that one
    is, and as `<entity>.<derived>` for each entity that hides the column it reads."""
    found: set[str] = set()
    for defn in package.models.values():
        if not defn.derived:
            continue
        bare, by_entity = _columns_hidden(package, defn, named)
        reads = {name: set(columns_read(column.value)) for name, column in defn.derived.items()}
        changed = True
        while changed:  # a derived column that reads a derived column, until nothing is added
            changed = False
            for name, read in reads.items():
                if name not in bare and read & bare:
                    bare.add(name)
                    changed = True
                for hidden_here in by_entity.values():
                    if name not in hidden_here and read & hidden_here:
                        hidden_here.add(name)
                        changed = True
        found |= {name for name in reads if name in bare}
        found |= {
            f"{entity}.{name}"
            for entity, hidden_here in by_entity.items()
            for name in reads
            if name in hidden_here
        }
    return found


def _columns_hidden(
    package: LoadedPackage, defn: Any, named: Collection[str]
) -> tuple[set[str], dict[str, set[str]]]:
    """The columns of one table a view hides: by their bare name or as the key of a hidden entity
    or role, and, for each entity the table lists, as that entity's attributes."""
    listing = [e.name for e in package.graph.entities.values() if defn.name in _suppliers(e)]
    # a key column is the key of its entity, by the entity's name or the line's role
    keyed = {
        column
        for key in defn.keys
        if key.entity in named or (key.role is not None and key.role in named)
        for column in key.columns
    }
    bare: set[str] = {c for c in _own_columns(defn) if c in named} | keyed
    by_entity: dict[str, set[str]] = {
        entity: set(_own_columns(defn))
        if entity in named
        else {c for c in _own_columns(defn) if f"{entity}.{c}" in named}
        for entity in listing
    }
    return bare, by_entity


def _own_columns(defn: Any) -> tuple[str, ...]:
    """The columns of a table a view can hide by name: its dimensions and its own clocks."""
    return (*defn.dimensions, *(c.name for c in defn.clocks if c.borrowed is None))


def _suppliers(entity: Any) -> set[str]:
    """The tables that supply an entity's attributes."""
    return set(entity.attributes.values())


def _metrics_reading_hidden(package: LoadedPackage, named: frozenset[str]) -> dict[str, bool]:
    """Each metric, with whether its own text, or the text of a metric it reads at any depth
    (through its formula, `where`, `for:` entries), names a hidden name. Every metric's own text
    is read once and the metrics are walked once, inner metrics first, with no recursion, so a
    chain of any depth is read in time that grows with its length. A loop through
    a `for:` entry loads; a metric in one reads what the loop reads."""
    models = _models_by_metric(package)
    edges: dict[str, list[str]] = {}
    own: dict[str, frozenset[str]] = {}
    for metric, defn in package.metrics.items():
        written = list(_names_written(defn.tree, defn.for_))
        edges[metric] = [n for n in written if n in package.metrics]
        found = any(name in named for name in written) or any(
            reference_hidden(package, reference, named, models[metric]) is not None
            for reference in _references(defn.tree, defn.for_)
        )
        own[metric] = frozenset({"hidden"}) if found else frozenset()
    return {metric: bool(found) for metric, found in reached(edges, own).items()}


def reached(
    edges: Mapping[str, Sequence[str]], own: Mapping[str, frozenset[str]]
) -> dict[str, frozenset[str]]:
    """For each node of `edges`, `own` of every node it reaches, itself included, joined. Exact on
    any graph, a loop included; each node and edge is read once, with no recursion: the graph's
    strongly connected parts (Tarjan), each finished after every part it reaches."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    out: dict[str, frozenset[str]] = {}
    for start in edges:
        if start in index:
            continue
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        work: list[tuple[str, int]] = [(start, 0)]
        while work:
            node, at = work[-1]
            if at < len(edges[node]):
                work[-1] = (node, at + 1)
                after = edges[node][at]
                if after not in edges:
                    continue
                if after not in index:
                    index[after] = low[after] = len(index)
                    stack.append(after)
                    on_stack.add(after)
                    work.append((after, 0))
                elif after in on_stack:
                    low[node] = min(low[node], index[after])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] != index[node]:
                continue
            part: list[str] = []
            while not part or part[-1] != node:
                part.append(stack.pop())
                on_stack.discard(part[-1])
            joined = set().union(*(own[m] for m in part))
            for m in part:
                for after in edges[m]:
                    joined |= out.get(after, frozenset())  # another part, already finished
            for m in part:
                out[m] = frozenset(joined)
    return out


# ---------------------------------------------------------------- walking a formula
def _nodes(node: Any) -> Iterator[Any]:
    """Every node of a parsed tree, in the order its fields are written."""
    yield node
    if isinstance(node, Conversion):
        # Bare dimensions can also be hidden by a qualified attribute on either table.
        yield from node.match_refs
    elif isinstance(node, list | tuple):
        for item in node:
            yield from _nodes(item)
    elif is_dataclass(node) and not isinstance(node, type):
        for f in fields(node):
            yield from _nodes(getattr(node, f.name))


def _names_written(formula: Any, for_entries: Collection[ForEntry] = ()) -> Iterator[str]:
    """The measures, metrics and entities a formula and its `for` entries name, in order."""
    for node in _nodes((formula, tuple(for_entries))):
        if isinstance(node, NameRef):
            yield node.name
        elif isinstance(node, Conversion):
            yield node.base
            yield node.converted
            yield from node.per
        elif isinstance(node, ForEntry):
            yield node.entity
            yield node.measure


def _references(formula: Any, for_entries: Collection[ForEntry] = ()) -> Iterator[Reference]:
    """Every chain a formula and its `for` entries write: a `per`, an `across`, a reference in a
    `where`, a composed `count_distinct(...)`, in order."""
    for node in _nodes((formula, tuple(for_entries))):
        if isinstance(node, Reference):
            yield node


def _models_read(package: LoadedPackage, formula: Any) -> set[str]:
    """The tables of the measures a formula reads at any depth: the tables a bare name in it is
    read against."""
    formulas = {name: m.tree for name, m in package.metrics.items()}
    try:
        read = names_in(formula, formulas)
    except Exception:  # noqa: BLE001 - a loop between metrics: read the formula's own names
        read = names_in(formula)
    return {package.measures[n].model for n in read if n in package.measures}


def _models_by_metric(package: LoadedPackage) -> dict[str, frozenset[str]]:
    """`_models_read` of every metric's own formula at once: the tables of the measures its formula
    names, joined with those of each metric it names (a loop between formulas never loads)."""
    edges: dict[str, list[str]] = {}
    own: dict[str, frozenset[str]] = {}
    for metric, defn in package.metrics.items():
        read = names_in(defn.tree)
        edges[metric] = [n for n in read if n in package.metrics]
        own[metric] = frozenset(package.measures[n].model for n in read if n in package.measures)
    return reached(edges, own)


# ---------------------------------------------------------------- one reference
def reference_hidden(
    package: LoadedPackage,
    reference: Reference,
    hidden: Collection[str],
    models: Collection[str],
) -> str | None:
    """The name to report when the reference writes a hidden name in any spelling, as the call
    wrote it; None when it writes none. `models` are the tables a bare name is read against."""
    if not hidden:
        return None
    text = print_tree(reference)
    if text in hidden:
        return text
    entities = package.graph.entities
    by_role = roles(package)
    steps = reference.steps
    for step in steps:  # the last step too: a chain that ends on an entity reads its key
        if step.name in hidden and (step.name in entities or step.name in by_role):
            return text  # the name as the call wrote it
    # an attribute in a two-part spelling, alone or at the end of a longer chain
    for before, step in zip(steps, steps[1:], strict=False):
        entity = before.name if before.name in entities else by_role.get(before.name)
        if entity is None or entity not in entities:
            continue
        supplier = entities[entity].attributes.get(step.name)
        if supplier is not None and (
            entity in hidden
            or f"{entity}.{step.name}" in hidden
            or f"{before.name}.{step.name}" in hidden
            or (step.name in hidden and step.name in package.models[supplier].dimensions)
        ):
            return text
    if len(steps) == 1:
        bare = steps[0].name
        if any(column_hidden(package, model, bare, hidden) for model in models):
            return text
    return None


# ---------------------------------------------------------------- a call
def call_models(package: LoadedPackage, call: ParsedCall) -> set[str]:
    """The tables of every measure the call reads, at any depth: what a bare name in it may be a
    column of."""
    models: set[str] = set()
    for metric in call.read_metrics:
        models |= _models_read(package, metric.formula)
    for entry in call.for_:
        models |= _models_read(package, NameRef(entry.measure))
        if isinstance(entry, AnyEntry) and entry.model:
            models.add(entry.model)
    return models


def written_hidden(
    package: LoadedPackage,
    call: ParsedCall,
    hidden: Collection[str],
    listed: Collection[str] = (),
) -> list[str]:
    """Every hidden name the call wrote, in the order it wrote them, each once: inside
    its metrics and composed columns, `by`, `where`, `for`, `having` and
    `time.clock`. A bare name is read against the tables of the call's measures and the
    ``listed`` tables (a listing's anchor)."""
    if not hidden:
        return []
    models = call_models(package, call) | set(listed)
    found: dict[str, None] = {}

    def look(node: Any) -> None:
        for part in _nodes(node):
            if isinstance(part, NameRef) and "." in part.name:  # an attribute in a formula
                steps = tuple(ChainStep(step) for step in part.name.split("."))
                spelled = reference_hidden(package, Reference(steps), hidden, models)
                if spelled is not None:
                    found.setdefault(spelled)
            elif isinstance(part, NameRef) and part.name in hidden:
                found.setdefault(part.name)
            elif isinstance(part, Conversion):
                for name in (part.base, part.converted):
                    if name in hidden:
                        found.setdefault(name)
            elif isinstance(part, ForEntry):
                tested = part.member if isinstance(part, AnyEntry) else part.measure
                for name in (part.entity, tested):
                    if name in hidden:
                        found.setdefault(name)
            elif isinstance(part, Reference):
                spelled = reference_hidden(package, part, hidden, models)
                if spelled is not None:
                    found.setdefault(spelled)

    columns = {m.name for m in call.metrics if m.composed}
    for metric in call.read_metrics:
        look(metric.formula)
    for shown in call.show or ():
        if shown in hidden and shown not in columns:
            found.setdefault(shown)
    for column in (*(call.show or ()), *(entry.column for entry in call.order)):
        # a group column made by `any()`, in the long form an open reply names it by
        if "any(" in column:
            with contextlib.suppress(GrammarError):
                look(parse(column, "reference"))
    for reference in (*call.by, *call.order_attributes):
        look(reference)
    for condition in call.where:
        look(condition)
    for entry in call.for_:
        look(entry)
    for condition in call.having:
        # `having` compares result columns; a composed column's own name is the caller's
        for part in _nodes(condition):
            if isinstance(part, Reference) and print_tree(part) not in columns:
                name = reference_hidden(package, part, hidden, models)
                if name is not None:
                    found.setdefault(name)
    if call.time is not None and call.time.clock is not None:
        # the clock by its own name, looked up as written, whatever node the call's model holds
        clock = call.time.clock
        text = print_tree(clock) if isinstance(clock, Reference) else str(clock)
        if text in hidden:
            found.setdefault(text)
        elif isinstance(clock, Reference):
            look(clock)
    return list(found)


# ---------------------------------------------------------------- the catalog's entries
def text_hidden(text: str, hidden: Collection[str]) -> bool:
    """Whether a text the engine wrote (a definition's one line, a fix) names a hidden name as a
    word or as a step of a chain."""
    if not hidden:
        return False
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", text):
        parts = word.split(".")
        spelled = {word, *parts, *(".".join(parts[i : i + 2]) for i in range(len(parts) - 1))}
        if spelled & set(hidden):
            return True
    return False


def entry_hidden(package: LoadedPackage, name: str, kind: str, hidden: Collection[str]) -> bool:
    """Whether a catalog entry is a hidden name in any spelling: a bare dimension that is an
    attribute of a hidden entity, or of an entity whose attribute is hidden, goes with it."""
    if not hidden:
        return False
    if name in hidden:
        return True
    if kind in ("attribute", "role"):
        # a role is listed alone as well, as a call writes it in `by`
        reference = Reference(tuple(ChainStep(part) for part in name.split(".")))
        return reference_hidden(package, reference, hidden, ()) is not None
    if kind == "dimension":
        for entity in package.graph.entities.values():
            if name in entity.attributes and (
                entity.name in hidden or f"{entity.name}.{name}" in hidden
            ):
                return True
    return False


# ---------------------------------------------------------------- an answered reply
def answer_without_hidden(
    package: LoadedPackage, result: QueryResult, hidden: Collection[str]
) -> QueryResult:
    """An answer with every hidden name the engine wrote left out: hidden names are left
    out everywhere. The call wrote none,
    or `permit` would have refused it, so a hidden name in an answer is one the package's route,
    a definition's own line or a clock brought: a routing entry for a hidden entity, an
    unmatched count at a hidden step, a definition whose line names one, and a moment read at a
    hidden clock are left out; a hidden clock's name is null where a field holds one. The metric
    a composed column is the same as is the first the caller may use, or none."""
    if not hidden:
        return result

    def named(text: str | None) -> bool:
        return text is not None and text_hidden(text, hidden)

    def clock(text: str | None) -> str | None:
        return None if named(text) else text

    columns = [
        c.model_copy(update={"clock": clock(c.clock)}) if isinstance(c, ValueColumn) else c
        for c in result.columns
    ]

    def same_as(made: ComposedColumn) -> str | None:
        if made.same_as_metric not in hidden:
            return made.same_as_metric
        same = (name for name, m in package.metrics.items() if m.text == made.expr)
        return next((name for name in same if name not in hidden), None)

    time = result.time
    if time is not None:
        measures = [
            m.model_copy(
                update={
                    "clock": clock(m.clock),
                    "moments": [
                        o
                        for o in m.moments
                        if not (named(o.reads) or named(o.clock) or named(o.text))
                    ],
                }
            )
            for m in time.measures
        ]
        time = time.model_copy(update={"clock": clock(time.clock), "measures": measures})
    return result.model_copy(
        update={
            "columns": columns,
            "time": time,
            "for_": [f.model_copy(update={"clock": clock(f.clock)}) for f in result.for_],
            "unmatched": None
            if result.unmatched is None
            else [u for u in result.unmatched if not named(u.step)],
            "routing": [r for r in result.routing if not named(r.entity)],
            "composed_columns": [
                c.model_copy(update={"same_as_metric": same_as(c)}) for c in result.composed_columns
            ],
            "definitions_used": [
                d
                for d in result.definitions_used
                if not (named(d.name) or named(d.expr) or line_hidden(package, d.name, hidden))
            ],
        }
    )


def hidden_columns(package: LoadedPackage, hidden: Collection[str]) -> dict[str, set[str]]:
    """For each warehouse table, by the last part of its name, the columns a view's hidden names
    stand for: a hidden dimension or clock, every attribute of a hidden entity, and the key of a
    hidden entity or role on each table that holds it."""
    found: dict[str, set[str]] = {}
    for defn in package.models.values():
        bare, by_entity = _columns_hidden(package, defn, hidden)
        columns = bare.union(*by_entity.values())
        if columns:
            found.setdefault(defn.table.split(".")[-1], set()).update(columns)
    return found


def _columns_behind(package: LoadedPackage, hidden: Collection[str]) -> dict[str, set[str]]:
    """`hidden_columns`, and the real columns every hidden `derived:` column is computed from: a
    statement writes those, not the derived column's name."""
    found = hidden_columns(package, hidden)
    real = {table: set(columns) for table, columns in found.items()}
    for defn in package.models.values():
        table = defn.table.split(".")[-1]
        for name, column in defn.derived.items():
            read = set(columns_read(column.value))
            # one hidden with a real column it reads shows that column wherever it is written
            if read.isdisjoint(real.get(table, ())) and column_hidden(
                package, defn.name, name, hidden
            ):
                found.setdefault(table, set()).update(read)
    return found


def _reads_hidden(tables: Any, columns: dict[str, set[str]]) -> bool:
    """Whether a `{table: [columns]}` map names a hidden column of its table."""
    if not isinstance(tables, dict):
        return False
    return any(
        not columns.get(str(table).split(".")[-1], set()).isdisjoint(read or ())
        for table, read in tables.items()
    )


def _without_composed(text: str, composed: Collection[str], models: Collection[str]) -> str:
    """A statement's text without the places that write a composed column's name as the call's
    own: after AS, or read off a step of the statement. Read off a table (`orders_1.status`, or
    `p0.status` in a lookup's projection) the name is the table's column, and stays."""
    if not composed:
        return text

    def kept(found: re.Match[str]) -> str:
        step = found["step"] or ""
        off_a_table = step == "p0" or re.sub(r"_\d+$", "", step) in models
        return found[0] if off_a_table else ""

    names = "|".join(map(re.escape, composed))
    return re.sub(rf"""\b(?:AS |(?P<step>\w+)\.)["`]?(?:{names})\b["`]?""", kept, text)


def _holds_a_name(text: str, names: Collection[str]) -> bool:
    """Whether a text holds one of the names, whole: `kind` is not in `client_kind`. A name of
    several words or with a sign in it (`client-kind`) is looked for as it is written."""
    if not set(re.findall(r"\w+", text)).isdisjoint(names):
        return True
    return any(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None
        for name in names
        if name and re.fullmatch(r"\w+", name) is None
    )


def error_names_hidden(
    package: LoadedPackage, message: str | None, hidden: Collection[str]
) -> bool:
    """Whether the warehouse's own error text holds a hidden name or a column one stands for. The
    text may offer a column that no statement reads, and need not name its table: DuckDB and
    PostgreSQL offer the one spelled most like a missing column, in the table's own letters."""
    if not message or not hidden:
        return False
    names = {name.split(".")[-1] for name in hidden}
    names = names.union(*_columns_behind(package, hidden).values())
    return _holds_a_name(message.casefold(), {name.casefold() for name in names})


def shows_hidden_column(
    package: LoadedPackage,
    result: QueryResult,
    hidden: Collection[str],
    composed: Collection[str] = (),
) -> bool:
    """Whether what a reply says of the warehouse names a column a hidden name stands for. The
    call wrote no hidden name, but a statement may read one all the same: a snapshot reads its
    clock with no window, a route passes the key of a hidden entity, a measure's own line reads a
    hidden derived column. The lineage is asked first;
    each statement's text is read too, so nothing rests on the lineage being whole. `composed`
    are the call's composed names, which its statements write as their own."""
    if result.warehouse_error is not None:
        told = _without_composed(result.warehouse_error.message or "", composed, package.models)
        if error_names_hidden(package, told, hidden):
            return True
    columns = _columns_behind(package, hidden)
    if not columns:
        return False
    if _reads_hidden(result.tables_read, columns):
        return True
    if any(_reads_hidden(read, columns) for read in (result.physical_lineage or {}).values()):
        return True
    others = [*(result.sql_also or []), *result.sql_remembered]
    for text in (result.sql or "", *(other.sql or "" for other in others)):
        text = _without_composed(text, composed, package.models)
        for table, names in columns.items():
            if _holds_a_name(text, {table}) and _holds_a_name(text, names):
                return True
    return False
