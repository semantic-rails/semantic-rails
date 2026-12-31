"""Building model definitions and checking names across the package."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from semantic_rails._loader.state import _LoadState
from semantic_rails.findings import Finding, LineMap, Loc, YamlText
from semantic_rails.grammar import (
    GrammarError,
    KeySpec,
    MeasureLine,
    Reference,
    classify_measure,
    parse,
    print_tree,
)
from semantic_rails.package_files import MeasureLong, is_rename, measure_text
from semantic_rails.package_model import (
    ClockDef,
    DerivedColumn,
    KeyLine,
    MeasureDef,
    ModelDef,
    RollupDef,
    SnapshotDef,
    same_table,
)


def _stored(column: str, derived: Mapping[str, DerivedColumn]) -> str:
    """The table's own column: the one a rename stands for, or the column itself."""
    value = derived[column].value if column in derived else None
    return value.steps[0].name if value is not None and is_rename(value) else column


def _in_quotes(columns: Sequence[str], derived: Mapping[str, DerivedColumn]) -> frozenset[str]:
    """The table's own columns that the renames among ``columns`` write in double quotes."""
    values = [derived[column].value for column in columns if column in derived]
    return frozenset(v.steps[0].name for v in values if is_rename(v) and v.steps[0].quoted)


class _ModelDefinitions(_LoadState):
    def loads_apart(self) -> None:
        """The loads table is a separate table from model tables: it has one row per table, and no
        measure, filter or key of a model describes it."""
        package = self.package
        if package is None or package.loads is None or self.package_text is None:
            return
        for model in self.models.values():
            if model.spec is None:
                continue
            for table in (model.spec.table, *model.spec.rollups):
                if same_table(package.warehouse, package.schema_, package.loads.table, table):
                    self.add(
                        "loads_table_is_a_model",
                        self.package_text.file,
                        self.package_text.lines.line(("loads", "table")),
                        "The loads table must be a separate table from model tables, and "
                        f"{package.loads.table} is a table of {model.file}.",
                        "name the table that records the loads under loads: in package.yml, with "
                        "one row per table",
                    )
                    return

    # ------------------------------------------------------------ the models' definitions
    def build_models(self) -> None:
        warehouse = self.package.warehouse if self.package is not None else None
        self.loads_apart()
        for model in self.models.values():
            spec = model.spec
            if spec is None:
                continue
            lines = model.text.lines
            if spec.as_of == "loads" and self.package is not None and self.package.loads is None:
                self.add(
                    "loads_not_declared",
                    model.file,
                    lines.line(("as_of",)),
                    "as_of: loads reads the covered days from the loads: table of package.yml, "
                    "which declares none.",
                    "add loads: {table: <table>, name: <column>, through: <column>} to "
                    "package.yml, or write as_of as a date",
                )
            keys = []
            for raw, value in spec.keys.items():
                columns = parse(raw, "key_columns")
                key = parse(value, "key_line")
                assert isinstance(columns, tuple) and isinstance(key, KeySpec)
                line = lines.line(("keys", raw))
                keys.append(KeyLine(columns, key.kind, key.entity, key.role, line))
                if len(set(columns)) < len(columns):
                    self.findings.append(
                        Finding(
                            code="repeated_key_column",
                            severity="info",
                            file=model.file,
                            line=line,
                            problem=f"The key {raw} uses the same column in more than one position.",
                            fix="Keep the key if intended, or name the distinct columns it should pair.",
                        )
                    )
            derived = {
                name: DerivedColumn(
                    name,
                    parse(text, "row_value", warehouse=warehouse),
                    lines.line(("derived", name)),
                )
                for name, text in spec.derived.items()
            }
            clocks = tuple(
                ClockDef(clock, parse(clock, "reference") if "." in clock else None)  # type: ignore[arg-type]
                for clock in spec.clocks
            )
            snapshot = (
                None
                if spec.snapshot is None
                else SnapshotDef(
                    spec.snapshot.of,
                    spec.snapshot.every,
                    spec.snapshot.gaps,
                    lines.line(("snapshot",)),
                )
            )
            rollups = {
                table: RollupDef(
                    table,
                    rollup.grain,
                    rollup.clock,
                    rollup.date,
                    tuple(rollup.keys),
                    tuple(rollup.dimensions),
                    MappingProxyType(dict(rollup.measures)),
                )
                for table, rollup in spec.rollups.items()
            }
            model.defn = ModelDef(
                name=model.name,
                file=model.file,
                table=spec.table,
                as_of=None if spec.as_of == "loads" else spec.as_of,
                from_loads=spec.as_of == "loads",
                unique=tuple(spec.unique),
                distinct=tuple(spec.distinct),
                unique_line=lines.line(("unique",)) if spec.unique else None,
                keys=tuple(keys),
                derived=MappingProxyType(derived),
                clocks=clocks,
                dimensions=tuple(spec.dimensions),
                measures=tuple(spec.measures),
                snapshot=snapshot,
                valid=None
                if spec.valid is None
                else (_stored(spec.valid[0], derived), _stored(spec.valid[1], derived)),
                valid_in_quotes=_in_quotes(spec.valid or (), derived),
                shared=spec.shared,
                rollups=MappingProxyType(rollups),
                description=spec.description,
                business_owner=spec.business_owner
                or (self.package.business_owner if self.package else None),
                technical_owner=spec.technical_owner
                or (self.package.technical_owner if self.package else None),
            )
            has_primary = any(key.kind == "primary" for key in keys)
            derived_values = {name: column.value for name, column in derived.items()}
            for name, entry in spec.measures.items():
                tree = parse(measure_text(entry), "measure_line", warehouse=warehouse)
                assert isinstance(tree, MeasureLine)
                long = entry if isinstance(entry, MeasureLong) else None
                allow = None if long is None or long.allow is None else tuple(long.allow)
                governance = classify_measure(
                    tree,
                    on_snapshot=snapshot is not None,
                    has_primary_key=has_primary,
                    allow=allow,
                    derived=derived_values,
                    clocks=tuple(spec.clocks),
                )
                model.trees[name] = tree
                measure = MeasureDef(
                    name=name,
                    model=model.name,
                    tree=tree,
                    text=print_tree(tree),
                    governance=governance,
                    allow=allow,
                    pinned_clock=None if tree.by is None else print_tree(tree.by),
                    unit=tree.unit,
                    internal=long.internal if long else False,
                    gaps=long.gaps if long else None,
                    description=long.description if long else None,
                    tags=tuple(long.tags) if long else (),
                    business_owner=(long.business_owner if long else None)
                    or model.defn.business_owner,
                    technical_owner=(long.technical_owner if long else None)
                    or model.defn.technical_owner,
                    label=long.label if long else None,
                    empty=long.empty if long else None,
                    file=model.file,
                    line=lines.line(("measures", name)),
                )
                if name in self.measures:
                    first = self.measures[name]
                    self.twice(name, (first.file, first.line), (measure.file, measure.line))
                    continue
                self.measures[name] = measure
        for name, metric in self.metrics.items():
            if name in self.measures:
                measure = self.measures[name]
                self.twice(name, (measure.file, measure.line), (metric.file, metric.line))

    # ------------------------------------------------------------ names
    def check_names(self) -> None:
        models = self.defs()
        listed = self.entity_names()
        # each name a measure or metric may not take, with where it is defined
        taken: dict[str, str] = {}
        for m in sorted(models, key=lambda m: m.file):
            lines = self.models[m.name].text.lines
            for index, dimension in enumerate(m.dimensions):
                place = f"{m.file} line {lines.line(('dimensions', index))}"
                taken.setdefault(dimension, f"the dimension {dimension} ({place})")
            for index, clock in enumerate(m.clocks):
                if clock.borrowed is None:
                    place = f"{m.file} line {lines.line(('clocks', index))}"
                    taken.setdefault(clock.name, f"the clock {clock.name} ({place})")
        glines = self.graph_text.lines if self.graph_text else LineMap({(): 1})
        for index, entity in enumerate(listed):
            loc: Loc = (
                ("entities", entity)
                if self.graph is not None and isinstance(self.graph.entities, dict)
                else ("entities", index)
            )
            taken.setdefault(entity, f"the entity {entity} (graph.yml line {glines.line(loc)})")
        for m in sorted(models, key=lambda m: m.file):
            for k in m.keys:
                if k.role:
                    taken.setdefault(k.role, f"the role {k.role} ({m.file} line {k.line})")
        named = [(n, d.file, d.line, "measure") for n, d in self.measures.items()]
        named += [(n, m.file, m.line, "metric") for n, m in self.metrics.items()]
        for name, file, line, what in named:
            if name in taken:
                self.add(
                    "name_collision",
                    file,
                    line,
                    f"The {what} {name} ({file} line {line}) has the name of {taken[name]}; a call "
                    "could not tell them apart.",
                    f"give the {what} another name, such as {name}_total",
                )
        if self.graph is None:
            return
        disallowed: dict[str, str] = {}
        for entity, defn in self.entities.items():
            for written in defn.disallowed_names:
                disallowed[written.lower()] = entity
        if not disallowed:
            return
        uses: list[tuple[str, str, int, str]] = []
        for index, entity in enumerate(listed):
            loc = (
                ("entities", entity)
                if isinstance(self.graph.entities, dict)
                else ("entities", index)
            )
            uses.append((entity, "graph.yml", glines.line(loc), "an entity"))
        for held in self.models.values():
            if held.defn is None:
                continue
            table, lines = held.defn, held.text.lines
            uses += [(k.role, table.file, k.line, "a role") for k in table.keys if k.role]
            uses += [
                (d, table.file, lines.line(("dimensions", i)), "a dimension")
                for i, d in enumerate(table.dimensions)
            ]
            uses += [
                (d, table.file, lines.line(("derived", d)), "a derived column")
                for d in table.derived
            ]
        uses += [(n, d.file, d.line, "a measure") for n, d in self.measures.items()]
        uses += [(n, m.file, m.line, "a metric") for n, m in self.metrics.items()]
        uses += self.names_of_refused_files()
        by_step_g = [f for f in self.findings if f.code == "disallowed_name"]
        for name, file, line, kind in uses:
            meant = disallowed.get(name.lower())
            if meant is None or name == meant:
                continue
            if any(
                (f.file, f.line) == (file, line) and re.search(rf"\b{re.escape(name)}\b", f.problem)
                for f in by_step_g
            ):
                continue  # step G already named it, on that line
            entity = meant
            self.add(
                "disallowed_name",
                file,
                line,
                f"{name} is used as the name of {kind}, and graph.yml disallows it for the entity {entity}.",
                f"use {entity}, the entity's one name, or give it another name",
            )

    def names_of_refused_files(self) -> list[tuple[str, str, int, str]]:
        """The names an author wrote in a model or metrics file that steps S and G refused, read
        from the file as written: graph.yml's disallowed names hold for every name in every file,
        the names that also break another rule included."""
        out: list[tuple[str, str, int, str]] = []
        for held in self.models.values():
            data = held.text.data
            if held.defn is not None or not isinstance(data, dict):
                continue
            for key, kind in (("measures", "a measure"), ("derived", "a derived column")):
                written = data.get(key)
                if isinstance(written, dict):
                    out += [
                        (n, held.file, held.text.lines.line((key, n)), kind)
                        for n in written
                        if isinstance(n, str)
                    ]
            out += self.counted_names(held.file, held.text)
        for text in self.metric_texts:
            if text.file in self.metric_files or not isinstance(text.data, dict):
                continue
            out += [
                (n, text.file, text.lines.line((n,)), "a metric")
                for n in text.data
                if isinstance(n, str)
            ]
        return out

    @staticmethod
    def counted_names(file: str, text: YamlText) -> list[tuple[str, str, int, str]]:
        """The names inside count_distinct(...) of a refused model file's measure lines, each on
        the line that writes the measure line."""
        measures = text.data.get("measures") if isinstance(text.data, dict) else None
        if not isinstance(measures, dict):
            return []
        out: list[tuple[str, str, int, str]] = []
        for name, entry in measures.items():
            long = isinstance(entry, dict)
            written = entry.get("is") if isinstance(entry, dict) else entry
            if not isinstance(name, str) or not isinstance(written, str):
                continue
            try:
                line = parse(written, "measure_line")
            except GrammarError:
                continue
            if not (
                isinstance(line, MeasureLine)
                and line.function == "count_distinct"
                and isinstance(line.argument, Reference)
            ):
                continue
            at = text.lines.line(("measures", name, "is") if long else ("measures", name))
            out += [
                (step.name, file, at, "the entity a measure counts") for step in line.argument.steps
            ]
        return out
