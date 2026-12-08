"""Building the entity graph and validating its keys and links."""

from __future__ import annotations

import difflib
from types import MappingProxyType
from typing import Any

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
        listed = self.entity_names()
        pairs: dict[frozenset[str], LinkDef] = {}
        for raw, value in graph.links.items():
            line = glines.line(("links", raw))
            key = parse(raw, "link_key")
            assert isinstance(key, LinkKey)
            model_name = value if isinstance(value, str) else value.model
            long = value if isinstance(value, LinkLong) else None
            missing = [e for e in (key.source, key.target) if e not in listed]
            if missing:
                self.add(
                    "unknown_entity",
                    "graph.yml",
                    line,
                    f"The link names {', '.join(missing)}, which entities: does not list.",
                    f"name entities graph.yml lists: {', '.join(listed) or 'none'}",
                )
                continue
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
            plain = {k.entity: k for k in model.keys if k.role is None}
            source, target = plain.get(key.source), plain.get(key.target)
            cardinality: Any = None
            if key.arrow == "->":
                ok = (
                    source is not None
                    and source.kind in ("primary", "unique")
                    and target is not None
                    and target.kind in ("foreign", "unique")
                )
                needs = (
                    f"a plain primary or unique key of {key.source} and a plain foreign or unique key "
                    f"of {key.target}"
                )
                if ok and target is not None:
                    cardinality = "many_to_one" if target.kind == "foreign" else "one_to_one"
            else:
                ok = (
                    source is not None
                    and source.kind == "foreign"
                    and target is not None
                    and target.kind == "foreign"
                )
                needs = f"plain foreign keys of both {key.source} and {key.target}"
            if not ok:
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
            link = LinkDef(
                key.source,
                key.target,
                key.arrow,
                model_name,
                cardinality,
                model.valid is not None,
                long.description if long else None,
                line,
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
                    f"give that model's key a role: in {model.file}, write the key of "
                    f"{key.target} as <column>: foreign {key.target} as <role>, and remove this line",
                )
                continue
            pairs[pair] = link
            self.links.append(link)
