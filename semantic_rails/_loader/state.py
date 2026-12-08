"""The state and shared diagnostics of one package load."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from semantic_rails._loader.formulas import _MetricReads
from semantic_rails.findings import Finding, YamlText, error
from semantic_rails.grammar import ForEntry, MeasureLine, MetricLine
from semantic_rails.package_files import GraphFile, MetricLong, MetricsFile, ModelFile, PackageFile
from semantic_rails.package_model import (
    EntityDef,
    LinkDef,
    MeasureDef,
    MetricDef,
    ModelDef,
    RouteDef,
)


# ---------------------------------------------------------------- one load
@dataclass
class _Model:
    name: str
    file: str
    text: YamlText
    spec: ModelFile | None = None
    defn: ModelDef | None = None
    trees: dict[str, MeasureLine] = field(default_factory=dict)


@dataclass
class _Metric:
    name: str
    file: str
    line: int
    entry: str | MetricLong
    line_tree: MetricLine
    for_: tuple[ForEntry, ...]


class _LoadState:
    def __init__(self, files: Mapping[str, str], root: str) -> None:
        self.files = files
        self.root = root
        self.findings: list[Finding] = []
        self.package_text: YamlText | None = None
        self.package: PackageFile | None = None
        self.graph_text: YamlText | None = None
        self.graph: GraphFile | None = None
        self.models: dict[str, _Model] = {}
        self.failed_names: set[str] = (
            set()
        )  # measure and metric names of files that did not validate
        self.metric_texts: list[YamlText] = []
        self.metric_files: dict[str, MetricsFile] = {}
        self.metrics: dict[str, _Metric] = {}
        self.entities: dict[str, EntityDef] = {}
        self.links: list[LinkDef] = []
        self.routes: list[RouteDef] = []
        # (model, entity) of every routes line written, valid or not: the census does not ask
        # again for a line the author wrote, whose own finding says what is wrong with it
        self.routes_written: set[tuple[str, str]] = set()
        self.bad_routes: dict[Any, Any] = {}  # routes lines the grammar refused, as written
        self.measures: dict[str, MeasureDef] = {}
        self.metric_defs: dict[str, MetricDef] = {}
        self.package_ok = False
        self.graph_ok = False
        self.links_dropped = False  # a link's model file did not load, so its link is not known
        self.reads_cycle: set[str] = set()  # metrics in a loop, and every metric that reads one
        self.reads: _MetricReads | None = None  # what each metric reads, once the loops are known

    def add(self, code: str, file: str, line: int | None, problem: str, fix: str) -> None:
        self.findings.append(error(code, file, line, problem, fix))

    def warn(self, code: str, file: str, line: int, problem: str, fix: str) -> None:
        self.findings.append(
            Finding(code=code, severity="warning", file=file, line=line, problem=problem, fix=fix)
        )

    def twice(self, name: str, first: tuple[str, int], second: tuple[str, int]) -> None:
        """name_defined_twice on the later of the two places."""
        earlier, later = sorted([first, second])
        self.add(
            "name_defined_twice",
            later[0],
            later[1],
            f"{name} is defined here and in {earlier[0]} at line {earlier[1]}; a measure or metric "
            "name is defined once in the package.",
            f"rename one of them, or remove one: {earlier[0]} line {earlier[1]}, {later[0]} line {later[1]}",
        )

    def defs(self) -> list[ModelDef]:
        return [m.defn for m in self.models.values() if m.defn is not None]

    def entity_names(self) -> list[str]:
        if self.graph is None:
            return []
        return list(self.graph.entities)
