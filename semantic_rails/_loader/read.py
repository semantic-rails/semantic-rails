"""Package discovery and structural validation of each file."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, get_args

from pydantic import ValidationError

from semantic_rails._loader.files import (
    UnreadableText,
    _last_part,
    _unreadable_file,
    read_package_yaml,
    shown_path,
)
from semantic_rails._loader.state import _LoadState, _Metric, _Model
from semantic_rails.findings import Finding, YamlText, error, read_yaml_text
from semantic_rails.findings import translate_validation_error as translate
from semantic_rails.grammar import RESERVED, ForEntry, GrammarError, KeySpec, MetricLine, parse
from semantic_rails.package_files import (
    GraphFile,
    LoadContext,
    MetricsFile,
    ModelFile,
    PackageFile,
    connection_issues,
    is_secret,
)
from semantic_rails.shapes import Name

_MODEL_FILE = re.compile(r"models/([^/\\]+)\.yml")


_METRICS_FILE = re.compile(r"metrics/[^/\\]+\.yml")


_NAME = re.compile(get_args(Name)[1].pattern)  # the name rule


_ONLY = (
    "remove it from the package folder; a package holds package.yml, graph.yml, models/*.yml "
    "and metrics/*.yml only"
)


# ---------------------------------------------------------------- helpers
# The G-step codes that read another key of a model file: when step S refused that key, they are
# not reported from the rest of the file, since the key they read is not there to read.
_READS_ALSO: dict[str, tuple[str, ...]] = {
    "keys": (
        "snapshot_of_not_held",
        "snapshot_composite_key",
        "count_distinct_key_column",
        "count_distinct_undeclared_column",
        "rollup_not_in_model",
        "primary_with_valid",
        "two_plain_keys",
        "allow_cannot_widen",
    ),
    "clocks": ("unknown_clock", "snapshot_every_not_clock", "measure_where_names_entity"),
    "dimensions": (
        "count_distinct_undeclared_column",
        "measure_where_names_entity",
        "rollup_not_in_model",
    ),
    "derived": (
        "derived_not_allowed_here",
        "count_distinct_undeclared_column",
        "rollup_not_in_model",
        "measure_where_reads_other_table",
        "measure_where_names_entity",
    ),
    "snapshot": (
        "last_needs_snapshot",
        "gaps_not_snapshot",
        "snapshot_sum",
        "snapshot_bare_statistic",
        "snapshot_count",
        "allow_cannot_widen",
    ),
    "measures": ("rollup_not_in_model", "rollup_measure_not_summable"),
    "unique": ("measure_where_names_entity",),
    "valid": ("primary_with_valid", "derived_not_allowed_here", "measure_where_names_entity"),
}


def _route_reads(key: Any, value: Any) -> bool:
    """Whether the grammar reads a routes line, key and value."""
    if not isinstance(key, str) or not isinstance(value, str):
        return False
    try:
        parse(key, "route_key")
        parse(value, "route_value")
    except GrammarError:
        return False
    return True


def _for_entry(text: str, warehouse: str | None) -> ForEntry:
    entry = parse(text, "for_entry", warehouse=warehouse)
    assert isinstance(entry, ForEntry)
    return entry


class _ReadFiles(_LoadState):
    # ------------------------------------------------------------ step R: the folder scan
    def scan(self) -> None:
        tests_seen = False
        database = self.database_files()
        for path in sorted(self.files):
            text = self.files[path]
            if path in ("package.yml", "graph.yml"):
                continue
            if path in database:
                continue  # the warehouse's own file, named by connection.path
            if isinstance(text, UnreadableText) and (path == "tests" or path.startswith("tests/")):
                tests_seen = True  # 0.4.0 does not read tests/, so it need not be readable
                continue
            if isinstance(text, UnreadableText) and not (
                _MODEL_FILE.fullmatch(path) or _METRICS_FILE.fullmatch(path)
            ):
                self.findings.extend(_unreadable_file(path).findings)
                continue
            model = _MODEL_FILE.fullmatch(path)
            if model:
                self.model_name(model.group(1), path)
                self.models[model.group(1)] = _Model(
                    model.group(1), path, read_package_yaml(text, file=path)
                )
                continue
            if _METRICS_FILE.fullmatch(path):
                self.metric_texts.append(read_package_yaml(text, file=path))
                continue
            if path.startswith("tests/") and path.endswith(".yml"):
                tests_seen = True
                continue
            self.add(
                "file_not_read",
                path,
                None,
                f"{path or 'A file with no name'} is not one of the files a package holds, so it is not read.",
                _ONLY,
            )
        if tests_seen:
            # the folder is noted and not read
            self.findings.append(
                Finding(
                    code="tests_not_read",
                    severity="info",
                    file="tests",
                    line=None,
                    problem="The tests folder is not read by this loader; its tests do not run on load.",
                    fix="nothing to change: the package loads; 0.4.0 runs no package tests",
                )
            )

    def database_files(self) -> set[str]:
        """The DuckDB file package.yml's `connection:` map names by `path`, and its `.wal`, when it
        sits in the package folder (a relative path is
        relative to the package folder). Read from the text alone: nothing is opened."""
        text = self.files.get("package.yml")
        data = read_package_yaml(text, file="package.yml").data if text is not None else None
        connection = data.get("connection") if isinstance(data, dict) else None
        path = connection.get("path") if isinstance(connection, dict) else None
        if not isinstance(path, str) or not path or "\x00" in path:
            return set()
        try:  # the folders resolved, so one reached through a link is the same folder; the file
            # as written (a link in the folder is the file named) and the file it reads, if a link
            root = os.path.realpath(self.root)
            folder, name = os.path.split(os.path.join(root, path))
            if name in ("", ".", ".."):  # it names a folder, not a file
                return set()
            named = os.path.join(os.path.realpath(folder), name)
            places = {os.path.relpath(place, root) for place in (named, os.path.realpath(named))}
        except (OSError, ValueError):
            return set()
        inside = {
            written
            for place in places
            if not (
                (written := Path(place).as_posix()) in (".", "..")
                or written.startswith("../")
                or os.path.isabs(written)
            )
        }
        # a file the loader reads as the package's own stays one, whatever the map names
        return {
            file
            for written in inside
            for file in (written, f"{written}.wal")
            if not (
                file in ("package.yml", "graph.yml")
                or _MODEL_FILE.fullmatch(file)
                or _METRICS_FILE.fullmatch(file)
            )
        }

    def folder_name_rule(self) -> None:
        """A package name taken from the folder, when `package:` is left out, is held to the rule
        for a written name."""
        if self.package is None or self.package.package is not None:
            return
        name = _last_part(self.root)
        written_line = 1
        if name in RESERVED:
            self.add(
                "reserved_word",
                "package.yml",
                written_line,
                f"The package takes its name from its folder, {shown_path(name)}, which is a "
                "word of the grammar.",
                "write package: <name> in package.yml, such as package: shop",
            )
        elif not _NAME.fullmatch(name):
            self.add(
                "bad_name",
                "package.yml",
                written_line,
                f"The package takes its name from its folder, {shown_path(name)}, which breaks "
                "the rule for names.",
                "write package: <name> in package.yml: lower-case letters, digits and _, starting "
                "with a letter, such as package: shop",
            )

    def model_name(self, name: str, path: str) -> None:
        """A model's name is its file's name, and an author invents it."""
        if name in RESERVED:
            self.add(
                "reserved_word",
                path,
                None,
                f"The model {name} has a word of the grammar for its name.",
                f"rename the file, such as models/{name}_table.yml",
            )
        elif not _NAME.fullmatch(name):
            self.add(
                "bad_name",
                path,
                None,
                f"The model {name}, named by its file, breaks the rule for names.",
                "rename the file to a name of lower-case letters, digits and _, starting with a "
                "letter, such as models/email_sends.yml",
            )

    def validate(self, model: Any, text: YamlText, context: LoadContext | None = None) -> Any:
        """Step S and G of one file: its findings, or the validated file model."""
        self.findings.extend(text.findings)
        if any(f.code == "yaml_unreadable" for f in text.findings):
            return None
        try:
            value = model.model_validate(text.data, context=context)
        except ValidationError as fault:
            found = translate(fault, file=text.file, lines=text.lines)
            self.findings.extend(found)
            self.findings.extend(self.rest_of_file(model, text, fault, found, context))
            return None
        return None if text.findings else value

    def rest_of_file(
        self,
        model: Any,
        text: YamlText,
        fault: ValidationError,
        found: list[Finding],
        context: LoadContext | None,
    ) -> list[Finding]:
        """Every finding in one reply: when step S refuses part of a file, the
        G-step rules still run on the rest of it. The places S refused are taken out, and the
        file is validated again; only what that finds that was not found already is added."""
        data = text.data
        if not isinstance(data, dict):
            return []
        trimmed = {
            key: (dict(value) if isinstance(value, dict) else value) for key, value in data.items()
        }
        dropped: set[Any] = set()
        for detail in fault.errors(include_url=False, include_input=False):
            loc = tuple(part for part in detail["loc"] if part != "[key]")
            if not loc or loc[0] not in trimmed:
                continue
            dropped.add(loc[0])
            nested = trimmed[loc[0]]
            if (
                model is ModelFile
                and loc[0] in ("measures", "derived", "keys", "rollups")
                and len(loc) > 1
            ):
                if isinstance(nested, dict):
                    nested.pop(loc[1], None)
                continue
            trimmed.pop(loc[0], None)
        if model is ModelFile:
            trimmed.setdefault("table", "")
        if model is PackageFile:
            return self.package_secrets(data, text, found)
        more_g = self.listed_links(data, text) if model is GraphFile else []
        try:
            model.model_validate(trimmed, context=context)
        except ValidationError as again:
            more = translate(again, file=text.file, lines=text.lines)
            seen = {(f.code, f.line) for f in found}
            hidden = {code for key in dropped for code in _READS_ALSO.get(key, ())}
            return more_g + [
                f for f in more if (f.code, f.line) not in seen and f.code not in hidden
            ]
        return more_g

    @staticmethod
    def listed_links(data: dict[Any, Any], text: YamlText) -> list[Finding]:
        """links: written as a list is bad_value at step S; the link keys inside its items are
        still read by the grammar, so their faults come in the same reply."""
        links = data.get("links")
        if not isinstance(links, list):
            return []
        out: list[Finding] = []
        for index, item in enumerate(links):
            if not isinstance(item, dict):
                continue
            for key in item:
                if not isinstance(key, str):
                    continue
                try:
                    parse(key, "link_key")
                except GrammarError as fault:
                    line = text.lines.line(("links", index, key))
                    out.append(error(fault.code, text.file, line, fault.problem, fault.fix))
        return out

    def package_secrets(
        self, data: dict[Any, Any], text: YamlText, found: list[Finding]
    ) -> list[Finding]:
        """The faults of connection: when another key of package.yml failed step S: checked
        against the warehouse when it reads; else a secret written as a value, a key whose
        <key>_env some warehouse takes and none takes plainly."""
        from semantic_rails.shapes import Warehouse

        connection = data.get("connection")
        if not isinstance(connection, dict):
            return []
        seen = {f.line for f in found}
        warehouse = data.get("warehouse")
        if isinstance(warehouse, str) and warehouse in get_args(Warehouse):
            # the warehouse reads, so the map's keys are checked against it as the file model's
            # validator would have, had another key not failed
            return [
                error(issue.code, text.file, line, issue.problem, issue.fix)
                for issue in connection_issues(
                    warehouse, {k: v for k, v in connection.items() if isinstance(k, str)}
                )
                if (line := text.lines.line(issue.loc)) not in seen
            ]
        out = []
        for key in connection:
            line = text.lines.line(("connection", key))
            if isinstance(key, str) and is_secret(key) and line not in seen:
                out.append(
                    error(
                        "unknown_key",
                        text.file,
                        line,
                        f"connection.{key} writes a secret's value in package.yml, which never holds one.",
                        f"write {key}_env: <the name of the environment variable that holds it>",
                    )
                )
        return out

    # ------------------------------------------------------------ package.yml and graph.yml
    def read_package(self) -> None:
        if "package.yml" not in self.files:
            self.add(
                "missing_key",
                "package.yml",
                1,
                "The package has no package.yml.",
                "add package.yml with warehouse: <warehouse> and schema: <schema>",
            )
            return
        self.package_text = read_package_yaml(self.files["package.yml"], file="package.yml")
        self.package = self.validate(PackageFile, self.package_text)
        self.folder_name_rule()

    def read_graph(self) -> None:
        if "graph.yml" not in self.files:
            self.graph_text = read_yaml_text("", file="graph.yml")
            self.graph = GraphFile()
            self.graph_ok = True
            return
        self.graph_text = read_package_yaml(self.files["graph.yml"], file="graph.yml")
        self.graph = self.validate(GraphFile, self.graph_text) or self.graph_without_bad_routes()
        self.graph_ok = self.graph is not None

    def graph_without_bad_routes(self) -> GraphFile | None:
        """graph.yml with its unreadable routes lines left out, when they are its only fault: a
        route line's own finding is reported, and the cross-file rules still run on the rest, so
        every finding comes in one reply."""
        text = self.graph_text
        data = text.data if text is not None else None
        if text is None or text.findings or not isinstance(data, dict):
            return None
        routes = data.get("routes")
        if not isinstance(routes, dict):
            return None
        bad = {key: value for key, value in routes.items() if not _route_reads(key, value)}
        if not bad:
            return None
        kept = {key: value for key, value in routes.items() if key not in bad}
        try:
            graph = GraphFile.model_validate({**data, "routes": kept})
        except ValidationError:
            return None
        # A key that is not text names no pair of a model and an entity.
        self.bad_routes = {key: value for key, value in bad.items() if isinstance(key, str)}
        return graph

    # ------------------------------------------------------------ models and metrics, steps S and G
    def read_models(self) -> None:
        roles: set[str] = set()
        for model in self.models.values():
            data = model.text.data
            keys = data.get("keys") if isinstance(data, dict) else None
            if isinstance(keys, dict):
                for value in keys.values():
                    try:
                        spec = parse(value, "key_line") if isinstance(value, str) else None
                    except GrammarError:
                        continue
                    if isinstance(spec, KeySpec) and spec.role:
                        roles.add(spec.role)
        warehouse = self.package.warehouse if self.package is not None else None
        entities = frozenset(self.entity_names()) if self.graph_ok else None
        options = (
            self.graph.entities
            if self.graph is not None and isinstance(self.graph.entities, dict)
            else {}
        )
        disallowed = tuple(
            (written.lower(), entity)
            for entity, option in options.items()
            if option is not None
            for written in option.disallowed_names
        )
        context = LoadContext(
            warehouse=warehouse,
            entities=entities,
            roles=frozenset(roles),
            disallowed=disallowed,
        )
        for model in self.models.values():
            model.spec = self.validate(ModelFile, model.text, context)
            if model.spec is None:
                data = model.text.data
                measures = data.get("measures") if isinstance(data, dict) else None
                if isinstance(measures, dict):
                    self.failed_names.update(str(name) for name in measures)

    def read_metrics(self) -> None:
        warehouse = self.package.warehouse if self.package is not None else None
        for text in self.metric_texts:
            spec = self.validate(MetricsFile, text, LoadContext(warehouse=warehouse))
            if spec is None:
                if isinstance(text.data, dict):
                    self.failed_names.update(str(name) for name in text.data)
                continue
            self.metric_files[text.file] = spec
            for name, entry in spec.root.items():
                written = entry if isinstance(entry, str) else entry.is_
                line_tree = parse(written, "metric_line", warehouse=warehouse)
                assert isinstance(line_tree, MetricLine)
                fors = (
                    ()
                    if isinstance(entry, str)
                    else tuple(_for_entry(item, warehouse) for item in entry.for_)
                )
                metric = _Metric(name, text.file, text.lines.line((name,)), entry, line_tree, fors)
                if name not in self.metrics:
                    self.metrics[name] = metric
                else:
                    self.twice(
                        name,
                        (self.metrics[name].file, self.metrics[name].line),
                        (text.file, metric.line),
                    )
