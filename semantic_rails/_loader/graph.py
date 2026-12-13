"""Building the entity graph and validating its keys and links."""

from __future__ import annotations

import difflib
from types import MappingProxyType
from typing import Literal

from semantic_rails._loader.routes import _meet, _plain_unique
from semantic_rails._loader.state import _LoadState
from semantic_rails.findings import LineMap
from semantic_rails.grammar import LinkKey, parse
from semantic_rails.package_files import LinkLong
from semantic_rails.package_model import EntityDef, KeyLine, LinkDef, ModelDef


class _EntityGraph(_LoadState):
    # ------------------------------------------------------------ the entity graph
    def build_graph(self) -> None:
        graph = self.graph
        if graph is None or self.graph_text is None:
            return
        glines = self.graph_text.lines
        listed = self.entity_names()
        options = graph.entities if isinstance(graph.entities, dict) else {}
        models = self.defs()
        primary: dict[str, ModelDef] = {}
        primary_line: dict[str, KeyLine] = {}
        for model in sorted(models, key=lambda m: m.file):
            for key in model.keys:
                if key.entity not in listed:
                    close = difflib.get_close_matches(key.entity, listed, n=1)
                    self.add(
                        "unknown_entity",
                        model.file,
                        key.line,
                        f"The key names the entity {key.entity}, which graph.yml does not list.",
                        f"name one of the entities graph.yml lists ({', '.join(listed) or 'none'})"
                        + (f", such as {close[0]}" if close else "")
                        + f", or add {key.entity} to entities: in graph.yml",
                    )
                    continue
                if key.role is not None and (key.role in listed or key.role in self.models):
                    self.add(
                        "role_name_taken",
                        model.file,
                        key.line,
                        f"The role {key.role} has the name of an entity or a model.",
                        f"give the role another name, such as {key.role}_{key.entity}",
                    )
                if key.kind != "primary":
                    continue
                if key.entity in primary:
                    first = primary[key.entity]
                    self.add(
                        "two_primary_tables",
                        model.file,
                        key.line,
                        f"{model.name} holds {key.entity} as primary, and so does {first.name} "
                        f"({first.file} line {primary_line[key.entity].line}); one table is the list of "
                        "an entity's members.",
                        f"make it unique: {' + '.join(key.columns)}: unique {key.entity}, or build a view",
                    )
                    continue
                primary[key.entity] = model
                primary_line[key.entity] = key
        for model in models:
            for key in model.keys:
                main = primary_line.get(key.entity)
                if (
                    main is not None
                    and key.kind != "primary"
                    and len(key.columns) != len(main.columns)
                ):
                    self.add(
                        "key_column_count",
                        model.file,
                        key.line,
                        f"The key has {len(key.columns)} column(s), and the primary line of {key.entity} "
                        f"has {len(main.columns)}.",
                        f"write as many columns as the primary line {' + '.join(main.columns)}: primary "
                        f"{key.entity} in {primary[key.entity].file}, joined by +",
                    )
        for name in listed:
            self.key_column_order(name, models, primary_line.get(name), primary.get(name))
        for name in listed:
            side = [
                m.name
                for m in sorted(models, key=lambda m: m.file)
                if any(k.entity == name and k.kind == "unique" and k.role is None for k in m.keys)
            ]
            members = [primary[name]] if name in primary else []
            members += [m for m in sorted(models, key=lambda m: m.file) if m.name in side]
            attributes: dict[str, str] = {}
            seen: dict[str, ModelDef] = {}
            for model in sorted(members, key=lambda m: m.file):
                for index, column in enumerate(model.dimensions):
                    if column in seen:
                        first = seen[column]
                        text = self.models[model.name].text
                        self.add(
                            "attribute_defined_twice",
                            model.file,
                            text.lines.line(("dimensions", index)),
                            f"{model.name} and {first.name} both offer {column} as an attribute of {name}.",
                            f"list {column} under dimensions in one of them: {first.file} or {model.file}",
                        )
                        continue
                    seen[column] = model
            for model in members:  # the primary table first, then the side tables
                for column in model.dimensions:
                    attributes.setdefault(column, model.name)
            entity_options = options.get(name)
            self.entities[name] = EntityDef(
                name=name,
                disallowed_names=tuple(entity_options.disallowed_names) if entity_options else (),
                primary_model=primary[name].name if name in primary else None,
                unique_models=tuple(side),
                attributes=MappingProxyType(attributes),
            )
        self.unused_entities(glines, listed)
        self.build_links(glines)

    def key_column_order(
        self, entity: str, models: list[ModelDef], main: KeyLine | None, holder: ModelDef | None
    ) -> None:
        """Two key lines of ``entity`` that name the same columns in two orders, where each pairs
        in the order written with a line of other columns, is ``key_column_order``, at the later
        line: with a primary line that names other columns, when one of the two is a plain
        ``unique`` line; with no primary line, when the two meet and a line as wide that names
        other columns meets both. Two lines meet when one of them is a plain ``unique`` line, the
        line a lookup lands on. A line that names the primary line's columns pairs with it by name
        and is never refused. A line that names a column twice is left out, and so is every
        line of an entity whose primary line names one twice: those pair directly (``paired``)."""
        lines = [
            (model, key)
            for model in sorted(models, key=lambda m: m.file)
            for key in sorted(model.keys, key=lambda k: k.line)
            if key.entity == entity
            and len(key.columns) > 1
            and len(set(key.columns)) == len(key.columns)
        ]
        if main is not None:
            if len(set(main.columns)) != len(main.columns):
                return
            assert holder is not None
            width = len(main.columns)
            lines = [
                (m, k)
                for m, k in lines
                if len(k.columns) == width and set(k.columns) != set(main.columns)
            ]
        for index, (model, key) in enumerate(lines):
            for earlier_model, earlier in lines[:index]:
                if set(earlier.columns) != set(key.columns) or earlier.columns == key.columns:
                    continue
                place = next(i for i, c in enumerate(key.columns) if c != earlier.columns[i])
                mine, theirs = key.columns[place], earlier.columns[place]
                if main is not None:
                    if not (_plain_unique(key) or _plain_unique(earlier)):
                        continue
                    assert holder is not None
                    that = f"the primary line {' + '.join(main.columns)}"
                    through = f"each pairs with {that} ({holder.file} line {main.line})"
                    meeting = f"this key's {mine} meets that key's {theirs}"
                else:
                    other = next(
                        (
                            (m, k)
                            for m, k in lines
                            if len(k.columns) == len(key.columns)
                            and set(k.columns) != set(key.columns)
                            and _meet(k, key)
                            and _meet(k, earlier)
                        ),
                        None,
                    )
                    if other is None or not _meet(key, earlier):
                        continue
                    that = f"the key {' + '.join(other[1].columns)}"
                    through = (
                        f"the two pair by name, but each pairs with {that} "
                        f"({other[0].file} line {other[1].line})"
                    )
                    meeting = (
                        f"this key's {mine} and that key's {theirs} both meet its "
                        f"{other[1].columns[place]}"
                    )
                self.add(
                    "key_column_order",
                    model.file,
                    key.line,
                    f"The key {' + '.join(key.columns)} names the columns of the key "
                    f"{' + '.join(earlier.columns)} ({earlier_model.file} line {earlier.line}) in "
                    f"another order; {through} in the order written, so {meeting}.",
                    f"write this key and the key in {earlier_model.file} line {earlier.line} in "
                    f"one order: each column in the place of the column of {that} it holds",
                )
                break

    def unused_entities(self, glines: LineMap, listed: list[str]) -> None:
        """An entity no model's key line names is the warning `unused_entity`,
        on the line of graph.yml that writes it. Read only when every model file was read, since
        a key line of a file that did not load is not known."""
        if any(m.defn is None for m in self.models.values()):
            return
        named = {key.entity for model in self.defs() for key in model.keys}
        as_map = self.graph is not None and isinstance(self.graph.entities, dict)
        for index, name in enumerate(listed):
            if name in named:
                continue
            self.warn(
                "unused_entity",
                "graph.yml",
                glines.line(("entities", name) if as_map else ("entities", index)),
                f"No model's key line names the entity {name}, so no call can reach it.",
                "remove it from graph.yml, or give a model a key for it",
            )

    def build_links(self, glines: LineMap) -> None:
        graph = self.graph
        assert graph is not None
        if not graph.links:
            return
        # Only declared links can travel. Index their possible holders by plain entity keys.
        by_entity: dict[str, dict[str, KeyLine]] = {}
        for definition in self.defs():
            for binding in definition.keys:
                if binding.role is None:
                    by_entity.setdefault(binding.entity, {})[definition.name] = binding
        pairs: dict[frozenset[str], LinkDef] = {}
        for raw, value in graph.links.items():
            line = glines.line(("links", raw))
            key = parse(raw, "link_key")
            assert isinstance(key, LinkKey)
            missing = [e for e in (key.source, key.target) if e not in self.entities]
            if missing:
                self.add(
                    "unknown_entity",
                    "graph.yml",
                    line,
                    f"The link names {', '.join(missing)}, which entities: does not list.",
                    f"name entities graph.yml lists: {', '.join(self.entities) or 'none'}",
                )
                continue
            bridge = key.arrow == "<->"
            sources = by_entity.get(key.source, {})
            targets = by_entity.get(key.target, {})
            from_kinds = ("foreign",) if bridge else ("primary", "unique")
            to_kinds = ("foreign",) if bridge else ("foreign", "unique")
            needs = (
                f"plain foreign keys of both {key.source} and {key.target}"
                if bridge
                else f"a plain primary or unique key of {key.source} and a plain foreign or unique key "
                f"of {key.target}"
            )
            model_name = value.model if isinstance(value, LinkLong) else value
            # A filename selects an existing model. It is never opened as a path.
            if model_name is not None:
                model_name = model_name.removesuffix(".yml")
            candidates = sources.keys() & targets.keys() if model_name is None else {model_name}
            eligible = sorted(
                name
                for name in candidates
                if name in sources
                and sources[name].kind in from_kinds
                and name in targets
                and targets[name].kind in to_kinds
            )
            if model_name is None:
                if len(eligible) != 1:
                    self.add(
                        "link_model_ambiguous" if eligible else "link_keys_not_held",
                        "graph.yml",
                        line,
                        f"Several models can supply {raw}: {', '.join(n + '.yml' for n in eligible)}."
                        if eligible
                        else f"No model can supply {raw}. It needs {needs}.",
                        f"choose one model, for example {raw}: {eligible[0]}.yml"
                        if eligible
                        else f"declare {needs} on one model",
                    )
                    continue
                model_name = eligible[0]
            holder = self.models.get(model_name)
            model = holder.defn if holder is not None else None
            if holder is None:
                self.add(
                    "link_keys_not_held",
                    "graph.yml",
                    line,
                    f"The link names the model {model_name}, and the package has no such model.",
                    f"name the model that holds the keys of {key.source} and {key.target}: "
                    f"{', '.join(sorted(self.models)) or 'none'}",
                )
                continue
            if model is None:
                self.links_dropped = True
                continue  # the model file has its own findings
            if not eligible:
                held = ", ".join(
                    f"{' + '.join(k.columns)}: {k.kind} {k.entity}"
                    + (f" as {k.role}" if k.role else "")
                    for k in model.keys
                )
                self.add(
                    "link_keys_not_held",
                    "graph.yml",
                    line,
                    f"{model_name} does not hold the keys the link needs: {needs}.",
                    f"{model_name} holds {held or 'no key'}; name the model that holds those keys, or "
                    "add the key lines to it",
                )
                continue
            cardinality: Literal["many_to_one", "one_to_one"] | None = None
            if not bridge:
                cardinality = (
                    "many_to_one" if targets[model_name].kind == "foreign" else "one_to_one"
                )
            link = LinkDef(
                key.source,
                key.target,
                "<->" if bridge else "->",
                model_name,
                cardinality,
                model.valid is not None,
                value.description if isinstance(value, LinkLong) else None,
                line,
                optional=key.arrow == "->?",
                inferred=value is None,
            )
            pair = frozenset((key.source, key.target))
            if pair in pairs:
                first = pairs[pair]
                self.add(
                    "link_defined_twice",
                    "graph.yml",
                    line,
                    f"{model_name} relates {key.source} and {key.target}, which line {first.line} "
                    f"already links through {first.model}.",
                    "keep one declaration, using -> for a required parent or ->? for an optional parent"
                    if first.arrow == link.arrow and first.optional != link.optional
                    else f"give that model's key a role: in {model.file}, write the key of "
                    f"{key.target} as <column>: foreign {key.target} as <role>, and remove this line",
                )
                continue
            pairs[pair] = link
            self.links.append(link)
