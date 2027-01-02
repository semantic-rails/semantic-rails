"""Cross-file validation of metric formulas and their references."""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any

from semantic_rails._loader.formulas import _first_loop, _formula_nodes, _MetricReads
from semantic_rails._loader.state import _LoadState, _Metric
from semantic_rails.grammar import (
    Conversion,
    MeasureFacts,
    MeasureLine,
    NameRef,
    Reference,
    _FormulaChecks,
    names_in,
    print_tree,
)
from semantic_rails.package_files import MetricLong, references_in
from semantic_rails.package_model import MetricDef, ModelDef


def _columns_read(line: MeasureLine) -> tuple[Any, ...]:
    """The parts of a measure line that read row values: its argument (not the member of a
    count_distinct, which is an entity, role or dimension) and its where."""
    if line.function == "count_distinct":
        return (line.where,)
    return (line.argument, line.where)


# A refusal of check_formula, as the load error a metric gets.
_REFUSAL_CODE = {
    "forbidden_by_rule": "forbidden_by_rule",
    "unsupported": "unsupported",
    "raw_column": "raw_column",
    "not_defined": "unknown_name",
}


def _instead(instead: Any, name: str) -> str:
    """A refusal's suggestions as lines to write."""
    lines: list[str] = []
    for entry in instead:
        send = entry.send
        if isinstance(send, dict) and isinstance(send.get("metrics"), list):
            for item in send["metrics"]:
                if isinstance(item, dict):
                    lines += [f"{name}: {expr}" for expr in item.values()]
                else:
                    lines.append(f"{name}: {item} ({entry.means})")
        else:
            lines.append(entry.means)
    return "; or ".join(lines) or "write the formula in one of the forms the measure's class allows"


class _MetricChecks(_LoadState):
    # ------------------------------------------------------------ metrics
    def check_metrics(self) -> None:
        formulas = {name: m.line_tree.formula for name, m in self.metrics.items()}
        facts = self.facts()
        cycles: dict[frozenset[str], tuple[str, ...]] = {}
        clean: dict[str, None] = {}  # the metrics that reach no loop, each after those it reads
        looped: dict[str, tuple[str, ...]] = {}  # every other metric read so far, with its loop
        for name, metric in self.metrics.items():
            long = metric.entry if isinstance(metric.entry, MetricLong) else None
            self.metric_defs[name] = MetricDef(
                name=name,
                tree=metric.line_tree.formula,
                text=print_tree(metric.line_tree.formula),
                unit=metric.line_tree.unit,
                for_=metric.for_,
                internal=long.internal if long else False,
                description=long.description if long else None,
                tags=tuple(long.tags) if long else (),
                business_owner=long.business_owner if long else None,
                technical_owner=long.technical_owner if long else None,
                label=long.label if long else None,
                file=metric.file,
                line=metric.line,
            )
            found = _first_loop(formulas[name], formulas, clean, looped)
            if found is not None:
                looped[name] = found
                cycles.setdefault(frozenset(found), found)
                self.reads_cycle.add(name)
        for members, loop in cycles.items():
            first = min((self.metrics[n] for n in members), key=lambda m: (m.file, m.line))
            self.add(
                "metric_cycle",
                first.file,
                first.line,
                f"The metrics {', '.join(sorted(members))} name each other in a loop.",
                f"break the loop {' -> '.join(loop)}: define one of them by measures only",
            )
        self.reads = _MetricReads(formulas, set(self.measures), list(clean))
        checks = _FormulaChecks(facts, formulas)
        for name in clean:  # inner metrics first: each is checked once
            checks.check_metric(name)
        for name, metric in self.metrics.items():
            if name in self.reads_cycle:
                continue  # in a loop, or reads one: metric_cycle says why
            self.check_metric(metric, formulas, facts, checks)

    def facts(self) -> dict[str, MeasureFacts]:
        out: dict[str, MeasureFacts] = {}
        for name, measure in self.measures.items():
            model = self.models[measure.model].defn
            assert model is not None
            primary = next((k.entity for k in model.keys if k.kind == "primary"), None)
            out[name] = MeasureFacts(
                name,
                measure.governance,
                primary,
                model.snapshot.of if model.snapshot else None,
                model.snapshot.every if model.snapshot else None,
            )
        return out

    def check_metric(
        self,
        metric: _Metric,
        formulas: dict[str, Any],
        facts: dict[str, MeasureFacts],
        checks: _FormulaChecks,
    ) -> None:
        formula = metric.line_tree.formula
        direct = list(names_in(formula))
        direct += [entry.measure for entry in metric.for_]
        if any(n in self.failed_names for n in direct):
            return  # a file it reads did not load; its own findings say why
        columns = self.table_columns()
        faults = 0
        for name in dict.fromkeys(direct):
            if name in self.measures or name in self.metrics:
                continue
            faults += 1
            column = name.rpartition(".")[2]  # of `orders.amount`, a column with its table
            if column in columns:
                on_table = [n for n, d in self.measures.items() if d.model == columns[column].name]
                self.add(
                    "raw_column",
                    metric.file,
                    metric.line,
                    f"{metric.name} reads {column}, a column; a formula reads measures and metrics.",
                    f"name a measure of {columns[column].name}: {', '.join(on_table)}"
                    if on_table
                    else f"define a measure on {column} in {columns[column].file}, and name it here",
                )
            else:
                known = [*self.measures, *self.metrics]
                close = difflib.get_close_matches(column, known, n=3)
                self.add(
                    "unknown_name",
                    metric.file,
                    metric.line,
                    f"{metric.name} reads {name}, which no measure or metric defines.",
                    f"name a measure or metric: {', '.join(close or known[:5])}",
                )
        faults += self.unknown_places(metric, columns)
        if faults:
            return
        if self.conversion_without_primary(metric, facts) or self.nested_time(metric, formulas):
            return
        refusal = checks.check_metric(metric.name)
        if refusal is not None:
            self.add(
                _REFUSAL_CODE.get(refusal.reason or "", "unsupported"),
                metric.file,
                metric.line,
                refusal.message,
                _instead(refusal.instead, metric.name),
            )
            return
        for entry in metric.for_:  # the measure inside a for: entry
            refusal = checks.check_name(entry.measure)
            if refusal is not None:
                self.add(
                    _REFUSAL_CODE.get(refusal.reason or "", "unsupported"),
                    metric.file,
                    metric.line,
                    refusal.message,
                    _instead(refusal.instead, metric.name),
                )
                return
        if (
            isinstance(formula, NameRef)
            and formula.where is None
            and formula.name in self.measures
            and not metric.for_
        ):
            self.warn(
                "pass_through_metric",
                metric.file,
                metric.line,
                f"{metric.name} is the measure {formula.name} and nothing else.",
                f"ask for the measure {formula.name} by its own name, and remove {metric.name}",
            )

    def table_columns(self) -> dict[str, ModelDef]:
        """Every column a model file names, real or derived, with the first model that names it:
        its dimensions, derived columns, own clocks and key columns, and the columns its measure
        lines and derived values read (a metric that names one is
        raw_column)."""
        columns: dict[str, ModelDef] = {}
        for m in self.defs():
            read: list[str] = []
            for node in (
                *(d.value for d in m.derived.values()),
                *(
                    part
                    for name in m.measures
                    if name in self.measures and self.measures[name].model == m.name
                    for part in _columns_read(self.measures[name].tree)
                ),
            ):
                read += [ref.steps[0].name for ref in references_in(node) if len(ref.steps) == 1]
            for column in (
                *m.dimensions,
                *m.derived,
                *(c.name for c in m.clocks if c.borrowed is None),
                *(column for k in m.keys for column in k.columns),
                *read,
            ):
                columns.setdefault(column, m)
        return columns

    def unknown_places(self, metric: _Metric, columns: Mapping[str, ModelDef]) -> int:
        """unknown_name for each name of a metric's where conditions and for: entries that names
        no column, entity, role or attribute; how many it found."""
        entities = self.entities
        roles = {k.role: k.entity for m in self.defs() for k in m.keys if k.role}
        refs: list[Reference] = []
        for node in _formula_nodes(metric.line_tree.formula):
            if isinstance(node, NameRef) and node.where is not None:
                refs += references_in(node.where)
        found = 0
        for entry in metric.for_:
            if entry.where is not None:
                refs += references_in(entry.where)
            if entry.entity not in entities and entry.entity not in roles:
                found += 1
                self.unknown(metric, entry.entity, [*entities, *roles])
        for ref in refs:
            names = [step.name for step in ref.steps]
            if len(names) == 1:
                known = [*columns, *entities, *roles]
                if names[0] not in known:
                    found += 1
                    self.unknown(metric, names[0], known)
                continue
            entity: str | None = None
            for index, step in enumerate(names[:-1]):
                entity = step if step in entities else roles.get(step)
                if entity is None:
                    found += 1
                    self.unknown(metric, ".".join(names[: index + 1]), [*entities, *roles])
                    break
            if entity not in entities:
                continue  # unknown, as said above, or a role of an entity graph.yml does not give
            held = [
                m
                for m in self.defs()
                if any(
                    k.entity == entity and k.role is None and k.kind != "foreign" for k in m.keys
                )
            ]
            known = [
                *entities[entity].attributes,
                *(c.name for m in held for c in m.clocks),
                *(d for m in held for d in m.derived),
                *entities,
                *roles,
            ]
            if names[-1] not in known:
                found += 1
                prefix = ".".join(names[:-1])
                self.unknown(metric, ".".join(names), [f"{prefix}.{n}" for n in known])
        return found

    def unknown(self, metric: _Metric, name: str, known: list[str]) -> None:
        close = difflib.get_close_matches(name, known, n=3)
        self.add(
            "unknown_name",
            metric.file,
            metric.line,
            f"{metric.name} names {name}, which the package does not define.",
            f"name one of: {', '.join(close or sorted(known)[:5]) or 'nothing defined yet'}",
        )

    def conversion_without_primary(self, metric: _Metric, facts: dict[str, MeasureFacts]) -> bool:
        found = False
        for node in _formula_nodes(metric.line_tree.formula):
            if not isinstance(node, Conversion):
                continue
            for operand in (node.base, node.converted):
                fact = facts.get(operand)
                if fact is None or fact.primary_entity is not None:
                    continue
                model = self.measures[operand].model
                if fact.governance.measure_class != "event_count":
                    continue  # not an event count: unsupported, from check_formula
                self.add(
                    "conversion_needs_primary",
                    metric.file,
                    metric.line,
                    f"{operand}, an operand of conversion, is on {model}, which has no primary key line; "
                    "conversion counts the events of a table whose rows have their own key.",
                    f"add a key line under keys: in {self.measures[operand].file}: "
                    + "; or ".join(f"<column>: primary {e}" for e in self.free_entities(model)),
                )
                found = True
                break
        return found

    def free_entities(self, model: str) -> list[str]:
        """The entities a primary key line on `model` could name: those graph.yml lists that no
        table holds as primary and `model` holds no key of; `<entity>` when there is none."""
        held = {k.entity for m in self.defs() for k in m.keys if k.kind == "primary"}
        defn = self.models[model].defn
        own = {k.entity for k in defn.keys} if defn is not None else set()
        free = [e for e in self.entities if e not in held and e not in own]
        return free or ["<entity>"]

    def nested_time(self, metric: _Metric, formulas: dict[str, Any]) -> bool:
        """A time function inside another, beyond previous wrapping one."""
        assert self.reads is not None
        function = self.reads.nested_time(metric.line_tree.formula)
        if function is None:
            return False
        self.add(
            "nested_time_function",
            metric.file,
            metric.line,
            f"{metric.name} puts a time function inside {function}(); only previous may wrap one "
            "other time function.",
            "write one time function, or previous wrapping one other, such as previous(ytd(<measure>))",
        )
        return True
