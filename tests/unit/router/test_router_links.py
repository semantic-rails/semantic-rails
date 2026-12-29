"""The router's search along the links: on any graph it gives the ways and the readings by name that
the rules give, in their order, and it enters no entity from which the one asked for can't be reached.

The rules are written here as a filter over every sequence of entities, not as a search."""

from __future__ import annotations

import gc
import itertools
import random
import weakref
from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest

from semantic_rails._routing import ways as search
from semantic_rails.loader import load_package_texts
from semantic_rails.package_model import LinkDef, LoadedPackage
from semantic_rails.routing import Hop, default_way, plain_ways

HEADER = "package: lab\nwarehouse: duckdb\nschema: lab\n"
SEEDS = range(60)


# ---------------------------------------------------------------- packages
def _load(
    entities: list[str], links: dict[str, str], tables: dict[str, dict[str, str]]
) -> LoadedPackage:
    """A package from its links (`a -> b`: table) and each table's keys (column: key line)."""
    graph = f"entities: [{', '.join(entities)}]\n"
    if links:
        graph += "links:\n" + "".join(f"  {link}: {table}\n" for link, table in links.items())
    texts = {"package.yml": HEADER, "graph.yml": graph}
    for table, keys in tables.items():
        lines = "".join(f"  {column}: {key}\n" for column, key in keys.items())
        dated = "valid: [valid_from, valid_to]\n" if table.startswith("dated") else ""
        texts[f"models/{table}.yml"] = f"table: {table}\nkeys:\n{lines}{dated}"
    result = load_package_texts(texts)
    assert result.loaded is not None, result.findings
    return result.loaded


def _random(seed: int, *, cycles: bool = True) -> LoadedPackage:
    """Links picked at random between two to five entities: many-to-one, one-to-one, optional and
    dated ones, bridges, side tables, and keys in roles. Without `cycles` each link goes from an
    entity to a later one."""
    rng = random.Random(f"links {seed}")
    entities = [f"e{number}" for number in range(rng.randint(2, 5))]
    tables = {f"t_{entity}": {f"{entity}_id": f"primary {entity}"} for entity in entities}
    links: dict[str, str] = {}
    pairs = list(itertools.combinations(entities, 2))
    for source, target in rng.sample(pairs, rng.randint(1, len(pairs))):
        if cycles and rng.random() < 0.5:
            source, target = target, source
        if cycles and rng.random() < 0.15:
            holder = f"pairs_{source}_{target}"
            links[f"{source} <-> {target}"] = holder
            tables[holder] = {
                f"{source}_id": f"foreign {source}",
                f"{target}_id": f"foreign {target}",
            }
            continue
        holder = rng.choice((f"t_{source}", f"t_{source}", "side", "dated"))
        if holder in ("side", "dated"):
            holder = f"{holder}_{source}_{target}"
            tables[holder] = {f"{source}_id": f"unique {source}"}
        kind = "unique" if cycles and rng.random() < 0.3 else "foreign"
        tables[holder][f"{target}_id"] = f"{kind} {target}"
        links[f"{source} {rng.choice(('->', '->?'))} {target}"] = holder
    tables["facts"] = {
        f"{entity}_id": f"foreign {entity}"
        for entity in rng.sample(entities, rng.randint(1, min(3, len(entities))))
    }
    for table in rng.sample(list(tables), 2):
        for role in rng.sample(("owner", "buyer"), rng.randint(1, 2)):
            tables[table][f"{role}_id"] = f"foreign {rng.choice(entities)} as {role}"
    order = rng.sample(list(links), len(links))
    listed = rng.sample(entities, len(entities))
    return _load(listed, {link: links[link] for link in order}, tables)


# ---------------------------------------------------------------- the rules
def _sequences(package: LoadedPackage) -> list[tuple[str, ...]]:
    """Every sequence of different entities."""
    entities = list(package.graph.entities)
    lengths = range(1, len(entities) + 1)
    return [way for length in lengths for way in itertools.permutations(entities, length)]


def _goes(link: LinkDef, at: str, step: str) -> bool:
    """A `->` link goes from the many side to the one side, and a one-to-one link both ways."""
    if link.arrow != "->":
        return False
    return (link.source, link.target) == (at, step) or (
        link.cardinality == "one_to_one" and (link.target, link.source) == (at, step)
    )


def _positions(package: LoadedPackage, way: tuple[str, ...]) -> list[int] | None:
    """Where graph.yml has the link of each step, or None when a step has none."""
    links = package.graph.links
    found = [
        [number for number, link in enumerate(links) if _goes(link, at, step)]
        for at, step in itertools.pairwise(way)
    ]
    return [numbers[0] for numbers in found] if all(found) else None


def _plain_columns(package: LoadedPackage, table: str) -> dict[str, tuple[str, ...]]:
    return {key.entity: key.columns for key in package.models[table].keys if key.role is None}


def _ways_by_the_rules(package: LoadedPackage, table: str, entity: str) -> list[tuple[Hop, ...]]:
    """An own key is the only way. Else a way starts from a plain key of the table and follows
    links past no other entity it holds one of: by the order of the keys, then of the links."""
    held = _plain_columns(package, table)
    found: list[tuple[list[int], tuple[Hop, ...]]] = []
    for way in _sequences(package):
        if way[0] not in held or way[-1] != entity or any(step in held for step in way[1:]):
            continue
        positions = _positions(package, way)
        if positions is None or (entity in held and len(way) > 1):
            continue
        hops = [Hop(way[0], way[0], "own_key", table, held[way[0]], False)]
        for number, step in zip(positions, way[1:], strict=True):
            link = package.graph.links[number]
            kind = "one_to_one" if link.cardinality == "one_to_one" else "many_to_one"
            columns = _plain_columns(package, link.model)[step]
            hops.append(Hop(step, step, kind, link.model, columns, link.dated))
        found.append(([list(held).index(way[0]), *positions], tuple(hops)))
    return [hops for _, hops in sorted(found, key=lambda pair: pair[0])]


def _onward_by_the_rules(
    package: LoadedPackage, start: str, entity: str, passed: set[str]
) -> list[str]:
    """What is written after a role or an any(): each step along links to the entity, past none
    already passed, by the order in which graph.yml lists the entities."""
    listed = list(package.graph.entities)
    found = [
        way[1:]
        for way in _sequences(package)
        if way[0] == start
        and way[-1] == entity
        and not passed.intersection(way[1:])
        and _positions(package, way) is not None
    ]
    found.sort(key=lambda way: [listed.index(step) for step in way])
    return ["".join(f".{step}" for step in way) for way in found]


def _own_roles_by_the_rules(package: LoadedPackage, table: str, entity: str) -> list[str]:
    """The readings by name that start from a role key of the table itself."""
    held = set(_plain_columns(package, table))
    return [
        f"{key.role}{rest}"
        for key in package.models[table].keys
        if key.role is not None and key.entity not in held
        for rest in _onward_by_the_rules(package, key.entity, entity, held)
    ]


def _any_by_the_rules(package: LoadedPackage, table: str, entity: str) -> list[str]:
    """The readings that start from any(): the members of an entity the table does not reach, off
    each entity its default way without a role reaches that they hang off by a many relation."""
    held = set(_plain_columns(package, table))
    found: list[str] = []
    for member in package.graph.entities:
        if _ways_by_the_rules(package, table, member):
            continue
        starts = []
        for start in package.graph.entities:
            way = default_way(package, table, start).way
            hangs = any(
                {link.source, link.target} == {member, start}
                if link.arrow == "<->"
                else link.cardinality == "many_to_one"
                and (link.source, link.target) == (member, start)
                for link in package.graph.links
            )
            if way is not None and hangs:
                starts.append((start, {hop.entity for hop in way.hops}))
        for start, passed in starts:
            prefix = f"any({member})" if len(starts) == 1 else f"{start}.any({member})"
            after = _onward_by_the_rules(package, member, entity, held | passed)
            found += [prefix + rest for rest in after]
    return found


# ---------------------------------------------------------------- the same on any graph
def _questions(package: LoadedPackage) -> Iterator[tuple[str, str]]:
    return itertools.product(package.models, package.graph.entities)


@pytest.mark.parametrize("seed", SEEDS)
def test_the_plain_ways_are_those_of_the_rules_in_their_order(seed):
    package = _random(seed)
    for table, entity in _questions(package):
        found = [way.hops for way in plain_ways(package, table, entity)]
        assert found == _ways_by_the_rules(package, table, entity), (table, entity)


@pytest.mark.parametrize("seed", SEEDS)
def test_the_readings_by_name_are_those_of_the_rules_in_their_order(seed):
    package = _random(seed)
    for table, entity in _questions(package):
        if plain_ways(package, table, entity):
            continue
        by_name = default_way(package, table, entity).by_name
        own = _own_roles_by_the_rules(package, table, entity)
        roles = [name.send for name in by_name if name.kind == "role"]
        assert roles[: len(own)] == own, (table, entity)
        anys = [name.send for name in by_name if name.kind == "any"]
        assert anys == _any_by_the_rules(package, table, entity), (table, entity)


def test_the_random_graphs_hold_what_the_rules_speak_of():
    packages = [_random(seed) for seed in SEEDS]
    ways = [plain_ways(p, table, entity) for p in packages for table, entity in _questions(p)]
    hops = [hop for found in ways for way in found for hop in way.hops]
    names = [
        name.send
        for p in packages
        for table, entity in _questions(p)
        for name in default_way(p, table, entity).by_name
    ]
    assert max(len(found) for found in ways) > 3
    assert {hop.kind for hop in hops} == {"own_key", "many_to_one", "one_to_one"}
    assert {hop.dated for hop in hops} == {True, False}
    assert any(name.startswith("any(") and name.count(".") > 1 for name in names)
    assert any(name.startswith("owner.") for name in names)
    assert any(link.arrow == "<->" for p in packages for link in p.graph.links)


# ---------------------------------------------------------------- packages made by hand
def test_the_first_link_that_goes_the_way_asked_for_is_travelled(chain):
    """The loader refuses a pair linked twice; a package made by hand can have one."""
    (link,) = chain.graph.links
    backwards = replace(link, source=link.target, target=link.source)
    bridge = replace(link, arrow="<->", cardinality=None)
    second = replace(link, dated=True)
    package = replace(chain, graph=replace(chain.graph, links=(backwards, bridge, link, second)))
    assert plain_ways(package, "order_items", "customer") == plain_ways(
        chain, "order_items", "customer"
    )


@pytest.mark.parametrize("without", ["the table", "its key"])
def test_a_link_whose_table_has_no_key_to_carry_gives_no_way(chain, without):
    models = dict(chain.models)
    orders = models.pop("orders")
    if without == "its key":
        models["orders"] = replace(
            orders, keys=tuple(key for key in orders.keys if key.entity != "customer")
        )
    package = replace(chain, models=models)
    assert plain_ways(package, "order_items", "customer") == ()


# ---------------------------------------------------------------- no step without a way
def _entered(monkeypatch: pytest.MonkeyPatch, name: str) -> list[tuple]:
    """The arguments of each call of a search, which calls itself once for each step it takes."""
    calls: list[tuple] = []
    real: Callable = getattr(search, name)

    def counted(*arguments):
        calls.append(arguments)
        return real(*arguments)

    monkeypatch.setattr(search, name, counted)
    return calls


@pytest.mark.parametrize("seed", SEEDS)
def test_without_cycles_every_step_taken_is_a_step_of_a_way(monkeypatch, seed):
    package = _random(seed, cycles=False)
    entered = _entered(monkeypatch, "_along_links")
    for table, entity in _questions(package):
        entered.clear()
        ways = [way.hops for way in plain_ways(package, table, entity)]
        steps = {hops[:end] for hops in ways for end in range(2, len(hops) + 1)}
        taken = [hops for _, hops, _, _ in entered if len(hops) > 1]
        assert len(taken) == len(steps) and set(taken) == steps, (table, entity)


@pytest.fixture
def corner() -> LoadedPackage:
    """From `start` one link leads to `goal`, and one into six diamonds in a row, which 64 paths
    go through and none leads out of. `facts` holds a plain key of `start`, and `notes` one in a
    role."""
    links = {"start -> goal": "t_start", "start -> d0": "t_start"}
    for top in range(6):
        for side in ("a", "b"):
            links[f"d{top} -> {side}{top}"] = f"t_d{top}"
            links[f"{side}{top} -> d{top + 1}"] = f"t_{side}{top}"
    entities = list(dict.fromkeys(name for link in links for name in link.split(" -> ")))
    tables = {f"t_{entity}": {f"{entity}_id": f"primary {entity}"} for entity in entities}
    for link, table in links.items():
        target = link.split(" -> ")[1]
        tables[table][f"{target}_id"] = f"foreign {target}"
    tables["facts"] = {"start_id": "foreign start"}
    tables["notes"] = {"buyer_id": "foreign start as buyer"}
    return _load(entities, links, tables)


def test_the_ways_are_searched_only_where_they_lead(corner, monkeypatch):
    entered = _entered(monkeypatch, "_along_links")
    assert len(plain_ways(corner, "facts", "goal")) == 1
    assert [hops[-1].entity for _, hops, _, _ in entered] == ["start", "goal"]


def test_the_readings_by_name_are_searched_only_where_they_lead(corner, monkeypatch):
    entered = _entered(monkeypatch, "_onward")
    assert [name.send for name in default_way(corner, "notes", "goal").by_name] == ["buyer.goal"]
    assert [start for _, _, start, _, _ in entered] == ["start", "goal"]


# ---------------------------------------------------------------- read once, and let go
def test_the_links_of_a_package_are_read_once(corner, monkeypatch):
    read = _entered(monkeypatch, "_read_links")
    for table, entity in _questions(corner):
        default_way(corner, table, entity)
    assert len(read) == 1


def test_a_package_nobody_holds_is_let_go():
    package = _random(0)
    for table, entity in _questions(package):
        default_way(package, table, entity)
    held = weakref.ref(package)
    del package
    gc.collect()
    assert held() is None
