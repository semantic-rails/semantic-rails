"""The package loading sequence, loaded representation, and revision."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from types import MappingProxyType

from semantic_rails._loader.files import _last_part
from semantic_rails._loader.graph import _EntityGraph
from semantic_rails._loader.metrics import _MetricChecks
from semantic_rails._loader.models import _ModelDefinitions
from semantic_rails._loader.read import _ReadFiles
from semantic_rails._loader.routes import _RouteChecks
from semantic_rails._ownership import with_metric_owners
from semantic_rails.findings import Finding, YamlText
from semantic_rails.grammar import print_tree
from semantic_rails.package_files import MeasureLong, MetricLong, OwnerFields, valid_metadata_text
from semantic_rails.package_model import (
    EntityGraph,
    LoadedPackage,
    LoadResult,
    LoadsDef,
    Package,
)


def load_package_texts(files: Mapping[str, str], *, root: str = "package") -> LoadResult:
    """The four steps of a load on texts held in memory. Pure; never
    raises, whatever the texts hold."""
    return _Load(files, root).run()


def _technical_owner(text: YamlText | None, inherited: str | None = None) -> str | None:
    """A separately readable owner for diagnostics of a file with other invalid fields."""
    if text is None or text.findings or not isinstance(text.data, dict):
        return None
    value = text.data.get("technical_owner")
    if value is None:
        return inherited
    return value if isinstance(value, str) and valid_metadata_text(value) else None


class _Load(_ReadFiles, _ModelDefinitions, _EntityGraph, _RouteChecks, _MetricChecks):
    def run(self) -> LoadResult:
        self.scan()
        self.read_package()
        self.read_graph()
        self.read_models()
        self.read_metrics()
        self.build_models()
        self.build_graph()
        self.check_names()
        provisional = self.loaded("", "")
        self.check_routes(provisional)
        provisional = self.loaded("", "")
        self.check_clocks(provisional)
        self.check_metrics()
        self.census(provisional)
        self.stranded_siblings(provisional)
        findings = self.attributed_findings()
        if any(f.severity == "error" for f in findings) or self.package is None:
            return LoadResult(loaded=None, package=None, findings=findings)
        digest = hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()
        loaded = with_metric_owners(self.loaded(digest[:12], digest))
        package = Package(
            name=loaded.name,
            root=self.root,
            revision=loaded.revision,
            warehouse=loaded.warehouse,
            timezone=loaded.timezone,
            findings=findings,
        )
        package._loaded = loaded
        return LoadResult(loaded=loaded, package=package, findings=findings)

    def attributed_findings(self) -> tuple[Finding, ...]:
        if not self.findings:
            return ()
        default = _technical_owner(self.package_text)
        by_file = {
            model.file: _technical_owner(model.text, default) for model in self.models.values()
        }
        return tuple(
            finding.model_copy(update={"technical_owner": owner})
            if (owner := by_file.get(finding.file or "")) is not None
            else finding
            for finding in sorted(self.findings, key=lambda f: (f.file or "", f.line or 0))
        )

    # ------------------------------------------------------------ the loaded package
    def loaded(self, revision: str, sha256: str) -> LoadedPackage:
        package = self.package
        fill_written = isinstance(
            self.package_text and self.package_text.data, dict
        ) and isinstance(self.package_text.data.get("fill") if self.package_text else None, dict)
        empty_written = bool(
            fill_written
            and self.package_text is not None
            and "empty_periods" in self.package_text.data["fill"]
        )
        name = (package.package if package else None) or _last_part(self.root)
        loads = package.loads if package else None
        connection = package.connection.root if package and package.connection else None
        graph = EntityGraph(
            entities=MappingProxyType(dict(self.entities)),
            links=tuple(self.links),
            routes=tuple(self.routes),
        )
        return LoadedPackage(
            name=name,
            root=self.root,
            revision=revision,
            sha256=sha256,
            warehouse=package.warehouse if package else "duckdb",
            schema=package.schema_ if package else "",
            timezone=package.timezone if package else "UTC",
            week_start=package.week_start if package else "monday",
            empty_periods=package.fill.empty_periods if package else "none",
            empty_periods_set_by="package" if empty_written else "default",
            snapshot_gaps=package.fill.snapshot_gaps if package else "none",
            business_owner=package.business_owner if package else None,
            technical_owner=package.technical_owner if package else None,
            loads=LoadsDef(loads.table, loads.name, loads.from_, loads.through) if loads else None,
            connection=None if connection is None else MappingProxyType(dict(connection)),
            graph=graph,
            models=MappingProxyType({m.name: m for m in sorted(self.defs(), key=lambda m: m.file)}),
            measures=MappingProxyType(dict(self.measures)),
            metrics=MappingProxyType(dict(self.metric_defs)),
        )

    # ------------------------------------------------------------ the revision
    def canonical(self) -> str:
        """The parsed definitions as one text: no line, no comment, no spacing, no key order, no
        connection, no root."""
        package = self.package
        assert package is not None
        models = {}
        for m in self.defs():
            models[m.name] = {
                "table": m.table,
                **({"unique": sorted(m.unique)} if m.unique else {}),
                **({"distinct": sorted(m.distinct)} if m.distinct else {}),
                **({"as_of": m.as_of.isoformat()} if m.as_of else {}),
                **({"as_of": "loads"} if m.from_loads else {}),
                "keys": sorted([list(k.columns), k.kind, k.entity, k.role] for k in m.keys),
                "derived": {n: print_tree(d.value) for n, d in m.derived.items()},
                "clocks": [c.name for c in m.clocks],
                "dimensions": list(m.dimensions),
                "snapshot": None
                if m.snapshot is None
                else [m.snapshot.of, m.snapshot.every, m.snapshot.gaps],
                "valid": m.valid,
                "shared": m.shared,
                "rollups": {
                    t: [
                        r.grain,
                        r.clock,
                        r.date,
                        list(r.keys),
                        list(r.dimensions),
                        dict(r.measures),
                    ]
                    for t, r in m.rollups.items()
                },
                "description": m.description,
            }
        measures = {
            n: [d.model, d.text, d.allow, d.internal, d.gaps, d.description, list(d.tags)]
            + ([d.empty] if d.empty else [])  # a package that sets none keeps its revision
            for n, d in self.measures.items()
        }
        metrics = {
            n: [
                d.text,
                d.unit,
                [print_tree(f) for f in d.for_],
                d.internal,
                d.description,
                list(d.tags),
            ]
            for n, d in self.metric_defs.items()
        }
        graph = {
            "entities": sorted(
                [e.name, sorted(e.disallowed_names)] for e in self.entities.values()
            ),
            "links": sorted(
                [lk.source, lk.target, lk.arrow, lk.model, lk.description]
                + ([True] if lk.optional else [])
                for lk in self.links
            ),
            "routes": sorted([r.model, r.entity, list(r.through), r.as_role] for r in self.routes),
        }
        name = package.package or _last_part(self.root)
        settings = [
            name,
            package.warehouse,
            package.schema_,
            package.timezone,
            package.week_start,
            package.fill.empty_periods,
            package.fill.snapshot_gaps,
        ]
        whole = {
            "package": settings,
            "graph": graph,
            "models": models,
            "measures": measures,
            "metrics": metrics,
        }
        if package.loads is not None:  # where the days are kept, never the days themselves
            whole["loads"] = package.loads.model_dump(by_alias=True, exclude_none=True)
        # Include only declarations. Packages without metadata keep their existing revisions.
        metadata: dict[str, dict[str, str]] = {}

        def declaration(path: str, value: OwnerFields) -> None:
            fields = value.model_dump(
                include={"business_owner", "technical_owner", "label"}, exclude_none=True
            )
            if fields:
                metadata[path] = fields

        declaration("package", package)
        for model in self.models.values():
            if model.spec is not None:
                declaration(f"models/{model.name}", model.spec)
                for name, measure in model.spec.measures.items():
                    if isinstance(measure, MeasureLong):
                        declaration(f"measures/{name}", measure)
        for name, metric in self.metrics.items():
            if isinstance(metric.entry, MetricLong):
                declaration(f"metrics/{name}", metric.entry)
        if metadata:
            whole["metadata"] = metadata
        return json.dumps(whole, sort_keys=True, separators=(",", ":"), default=str)
