"""semantic_rails.loader: the loader's two entry functions, the cross-file rules and the census.

Implements the four steps of a load (the reader, structure, grammar and one-file rules,
cross-file rules), the key lines, links and routes checked against the models, and the census,
which counts the plain ways with `routing.plain_ways`.

Steps R, S and G run in `findings.read_yaml_text` and the file models of `package_files.py`;
everything that needs more than one file is hand-written here, after every file has parsed. A
file that fails steps R to G is left out of the cross-file rules, and so is what reads it, so one
fault is not reported again as a fault of what depends on it.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, get_args

from pydantic import ValidationError

from semantic_rails.findings import Finding, LineMap, Loc, YamlText, error, read_yaml_text
from semantic_rails.findings import translate_validation_error as translate
from semantic_rails.grammar import (
    RESERVED,
    Arithmetic,
    Conversion,
    ForEntry,
    GrammarError,
    KeySpec,
    LinkKey,
    MeasureFacts,
    MeasureLine,
    MetricLine,
    NameRef,
    Negative,
    Reference,
    RouteKey,
    RouteValue,
    Share,
    Statistic,
    TimeFunction,
    _FormulaChecks,
    classify_measure,
    names_in,
    parse,
    print_tree,
)
from semantic_rails.package_files import (
    GraphFile,
    LinkLong,
    LoadContext,
    MeasureLong,
    MetricLong,
    MetricsFile,
    ModelFile,
    PackageFile,
    connection_issues,
    is_secret,
    measure_text,
    references_in,
)
from semantic_rails.package_model import (
    ClockDef,
    DerivedColumn,
    EntityDef,
    EntityGraph,
    KeyLine,
    LinkDef,
    LoadedPackage,
    LoadResult,
    MeasureDef,
    MetricDef,
    ModelDef,
    Package,
    RollupDef,
    RouteDef,
    SnapshotDef,
)
from semantic_rails.routing import EntityWay, plain_ways
from semantic_rails.shapes import Name

_MODEL_FILE = re.compile(r"models/([^/\\]+)\.yml")
_METRICS_FILE = re.compile(r"metrics/[^/\\]+\.yml")
_NAME = re.compile(get_args(Name)[1].pattern)  # the name rule

# What replaced a 0.3.8 file, where something did.
_REPLACED = {
    "policies.yml": "a caller's rules are the caller_view argument of each function, not a package file",
    "segments.yml": "write the condition as a for entry in a call, or in a metric's for:",
    "defaults.yml": "write the package's settings in package.yml",
    "package.yaml": "name the file package.yml",
}
_ONLY = (
    "remove it from the package folder; a package holds package.yml, graph.yml, models/*.yml, "
    "metrics/*.yml and tests/*.yml only"
)


def read_package_folder(path: str | Path) -> dict[str, str]:
    """Every file of the folder, by its path inside the package with forward slashes, as text.
    A file or folder whose name starts with a dot is the system's or an editor's, not the
    package's, and is not read. A byte that is not UTF-8 is kept as a lone surrogate, which the
    reader refuses as `yaml_unreadable`; nothing is replaced. A file or
    folder the process may not read is an `UnreadableText`, which the loader refuses the same
    way. `FileNotFoundError` when there is no folder at the path: an empty string,
    and a path the system refuses (too long, a null byte), are no folder; its message shows at
    most 200 characters of the path."""
    text = os.fspath(path)
    try:
        found = bool(text) and "\x00" not in text and os.path.isdir(text)
    except (OSError, ValueError):  # a path the system refuses
        found = False
    if not found:
        raise FileNotFoundError(f"no package folder at {shown_path(text)}")
    files: dict[str, str] = {}

    def unreadable(fault: OSError) -> None:
        where = os.path.relpath(fault.filename or text, text)
        # the folder itself: nothing in it, package.yml included, can be read
        files["package.yml" if where == "." else Path(where).as_posix()] = UnreadableText()

    for folder, inner, names in os.walk(text, onerror=unreadable):
        inner[:] = [name for name in inner if not name.startswith(".")]
        for name in names:
            item = Path(folder, name)
            relative = item.relative_to(text).as_posix()
            if name.startswith(".") or not item.is_file():
                continue
            try:
                files[relative] = item.read_text(encoding="utf-8", errors="surrogateescape")
            except OSError:
                files[relative] = UnreadableText()
    return dict(sorted(files.items()))


def read_package(path: str | Path) -> tuple[dict[str, str], str]:
    """The files of a package folder and its root, as the public functions read a path. No
    operating-system error leaves: with no folder at the path there is no
    file, which the loader reads as a package with no package.yml. The root is the resolved
    absolute path."""
    try:
        files = read_package_folder(path)
    except FileNotFoundError:
        files = {}
    return files, package_root(path)


def readable_folder(path: str | Path) -> bool:
    """Whether the path names a folder the process can list: not
    an empty string, a path the system refuses, a missing folder, a file, or a folder whose
    listing is refused."""
    text = os.fspath(path)
    try:
        if not text or "\x00" in text or not os.path.isdir(text):
            return False
        os.listdir(text)
    except (OSError, ValueError):
        return False
    return True


def package_root(path: str | Path) -> str:
    """The resolved absolute path of a package folder, for any path a
    caller may give: one the system refuses is kept as written."""
    text = os.fspath(path)
    try:
        return str(Path(text).resolve()) if text and "\x00" not in text else text
    except (OSError, ValueError, RuntimeError):
        return os.path.abspath(text)


def read_package_file(path: str | Path, file: str) -> str | None:
    """One file of a package folder, read as `read_package_folder` reads it; None when there is
    no folder at the path or no such file in it, an `UnreadableText` when the process may not
    read it. No operating-system error leaves."""
    folder = os.fspath(path)
    try:
        if not (folder and "\x00" not in folder and os.path.isdir(folder)):
            return None
        return Path(folder, file).read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return UnreadableText()


def shown_path(path: str) -> str:
    """A path as a message prints it: at most 200 characters, cut in the middle."""
    shown = path.replace("\x00", "\\x00")
    return shown if len(shown) <= 200 else f"{shown[:98]}...{shown[-99:]}"


def folder_name(root: str) -> str:
    """The folder's own name, as a report names a package that did not load: at most 200
    characters of it."""
    return shown_path(_last_part(root))


class UnreadableText(str):
    """The text of a file or folder the process may not read (its permissions): empty, and
    refused by the loader as `yaml_unreadable`."""


def read_package_yaml(text: str, *, file: str) -> YamlText:
    """One package file read by `findings.read_yaml_text`, which refuses a YAML anchor, alias or
    merge key on the file's tokens; a file the process may not read is
    `yaml_unreadable`."""
    if isinstance(text, UnreadableText):
        return _unreadable_file(file)
    return read_yaml_text(text, file=file)


def _unreadable_file(file: str) -> YamlText:
    folder = "." not in file.rsplit("/", 1)[-1]
    what = "folder" if folder else "file"
    finding = error(
        "yaml_unreadable",
        file,
        None,
        f"The {what} cannot be read: the process that runs the engine may not read it.",
        f"let that process read the {what}, or take it out of the package folder",
    )
    return YamlText(file=file, data=None, lines=LineMap({(): 1}), findings=(finding,))


def load_package_texts(files: Mapping[str, str], *, root: str = "package") -> LoadResult:
    """The four steps of a load on texts held in memory. Pure; never
    raises, whatever the texts hold."""
    return _Load(files, root).run()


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


class _Load:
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
        findings = tuple(sorted(self.findings, key=lambda f: (f.file or "", f.line or 0)))
        if any(f.severity == "error" for f in findings) or self.package is None:
            return LoadResult(loaded=None, package=None, findings=findings)
        digest = hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()
        loaded = self.loaded(digest[:12], digest)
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
                tests_seen = True  # band 1 does not read tests/, so it need not be readable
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
            replaced = _REPLACED.get(path)
            if path.startswith("examples/"):
                replaced = "write a worked call as a test in tests/*.yml (band 2)"
            self.add(
                "file_not_read",
                path,
                None,
                f"{path or 'A file with no name'} is not one of the files a package holds, so it is not read.",
                replaced or _ONLY,
            )
        if tests_seen:
            # band 1 notes the folder and does not read it
            self.findings.append(
                Finding(
                    code="tests_not_read",
                    severity="info",
                    file="tests",
                    line=None,
                    problem="The tests folder is not read by this loader; its tests do not run on load.",
                    fix="nothing to change: the package loads, and check_package(run_tests=True) runs the "
                    "tests when band 2 reads them",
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
        self.package_ok = self.package is not None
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
        self.bad_routes = bad
        return graph

    def entity_names(self) -> list[str]:
        if self.graph is None:
            return []
        return list(self.graph.entities)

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

    # ------------------------------------------------------------ the models' definitions
    def build_models(self) -> None:
        warehouse = self.package.warehouse if self.package is not None else None
        for model in self.models.values():
            spec = model.spec
            if spec is None:
                continue
            lines = model.text.lines
            keys = []
            for raw, value in spec.keys.items():
                columns = parse(raw, "key_columns")
                key = parse(value, "key_line")
                assert isinstance(columns, tuple) and isinstance(key, KeySpec)
                keys.append(
                    KeyLine(columns, key.kind, key.entity, key.role, lines.line(("keys", raw)))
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
                keys=tuple(keys),
                derived=MappingProxyType(derived),
                clocks=clocks,
                dimensions=tuple(spec.dimensions),
                measures=tuple(spec.measures),
                snapshot=snapshot,
                valid=None if spec.valid is None else (spec.valid[0], spec.valid[1]),
                shared=spec.shared,
                rollups=MappingProxyType(rollups),
                description=spec.description,
            )
            has_primary = any(key.kind == "primary" for key in keys)
            for name, entry in spec.measures.items():
                tree = parse(measure_text(entry), "measure_line", warehouse=warehouse)
                assert isinstance(tree, MeasureLine)
                long = entry if isinstance(entry, MeasureLong) else None
                allow = None if long is None or long.allow is None else tuple(long.allow)
                governance = classify_measure(
                    tree, on_snapshot=snapshot is not None, has_primary_key=has_primary, allow=allow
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

    def defs(self) -> list[ModelDef]:
        return [m.defn for m in self.models.values() if m.defn is not None]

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
            connection=None if connection is None else MappingProxyType(dict(connection)),
            graph=graph,
            models=MappingProxyType({m.name: m for m in sorted(self.defs(), key=lambda m: m.file)}),
            measures=MappingProxyType(dict(self.measures)),
            metrics=MappingProxyType(dict(self.metric_defs)),
        )

    # ------------------------------------------------------------ routes
    def check_routes(self, package: LoadedPackage) -> None:
        graph = self.graph
        if graph is None or self.graph_text is None:
            return
        listed = self.entity_names()
        self.refused_routes(package, listed)
        seen: set[tuple[str, str]] = set()
        for raw, value in graph.routes.items():
            line = self.graph_text.lines.line(("routes", raw))
            key = parse(raw, "route_key")
            way = parse(value, "route_value")
            assert isinstance(key, RouteKey) and isinstance(way, RouteValue)
            if key.model not in self.models:
                self.add(
                    "route_left_not_model",
                    "graph.yml",
                    line,
                    f"The route starts from {key.model}, which is not a model; a route is keyed by a model "
                    "and an entity.",
                    "write a model on the left, such as "
                    + "; or ".join(
                        f"{m} -> {key.entity}" for m in self.models_of(key.model, key.entity)
                    ),
                )
                continue
            self.routes_written.add((key.model, key.entity))
            model = package.models.get(key.model)
            if model is None or key.entity not in listed:
                if key.entity not in listed:
                    self.add(
                        "unknown_entity",
                        "graph.yml",
                        line,
                        f"The route names the entity {key.entity}, which graph.yml does not list.",
                        f"name one of the entities graph.yml lists: {', '.join(listed)}",
                    )
                continue
            own = [k for k in model.keys if k.entity == key.entity and k.role is None]
            if own:
                self.add(
                    "route_over_own_key",
                    "graph.yml",
                    line,
                    f"{key.model} holds a plain key of {key.entity}, so it reaches it by its own key and no "
                    "route can change that.",
                    f"give the copied key a role in {model.file}: {' + '.join(own[0].columns)}: "
                    f"{own[0].kind} {key.entity} as <role>, and remove this line",
                )
                continue
            candidates = route_ways(package, key.model, key.entity)
            matches = [c for c in candidates if c == (way.through, way.as_role)]
            if len(matches) != 1:
                if not matches and self.links_dropped:
                    continue  # the way may be over a link whose model's own findings say why
                written = [route_line(key.model, key.entity, c) for c in candidates]
                self.add(
                    "route_not_one_way",
                    "graph.yml",
                    line,
                    f"The route matches {'no' if not matches else 'more than one'} way from {key.model} to "
                    f"{key.entity}.",
                    "write one of: " + "; ".join(written)
                    if written
                    else f"{key.model} has no way to {key.entity}; add a key line or a link that gives one",
                )
                continue
            if (key.model, key.entity) in seen:
                continue
            seen.add((key.model, key.entity))
            self.routes.append(RouteDef(key.model, key.entity, way.through, way.as_role, line))

    def refused_routes(self, package: LoadedPackage, listed: list[str]) -> None:
        """A routes line the grammar refused still says which pair the author meant to settle;
        a route_names_any finding on it names that pair's plain ways."""
        assert self.graph_text is not None
        for raw in self.bad_routes:
            try:
                key = parse(raw, "route_key")
            except GrammarError:
                # a key the grammar refuses, such as users => account, still names its pair when it
                # holds two names, so the census adds no second finding for it
                names = re.findall(r"[A-Za-z_]\w*", raw)
                if len(names) == 2:
                    self.routes_written.add((names[0], names[1]))
                continue
            assert isinstance(key, RouteKey)
            self.routes_written.add((key.model, key.entity))
            if key.model not in package.models or key.entity not in listed:
                continue
            ways = plain_ways(package, key.model, key.entity)
            if not ways:
                continue
            line = self.graph_text.lines.line(("routes", raw))
            fix = "write one plain way: " + "; or ".join(
                _route_text(key.model, key.entity, way) for way in ways
            )
            self.findings = [
                f.model_copy(update={"fix": fix})
                if f.code == "route_names_any" and f.file == "graph.yml" and f.line == line
                else f
                for f in self.findings
            ]

    def models_of(self, written: str, entity: str) -> list[str]:
        """The models a route's left side may mean when it names `written`, which is no model: the
        models that hold it as primary, else unique, else plainly; with none, every model. A model
        that holds a plain key of the route's entity is left out: its route would be
        route_over_own_key."""
        open_models = [
            m for m in self.defs() if not any(k.entity == entity and k.role is None for k in m.keys)
        ]
        for kinds in (("primary",), ("unique",), ("primary", "unique", "foreign")):
            held = sorted(
                m.name
                for m in open_models
                if any(k.entity == written and k.role is None and k.kind in kinds for k in m.keys)
            )
            if held:
                return held
        return sorted(m.name for m in open_models)[:3] or ["<model>"]

    def route_for(self, model: str, entity: str) -> RouteDef | None:
        return next((r for r in self.routes if r.model == model and r.entity == entity), None)

    # ------------------------------------------------------------ borrowed clocks
    def check_clocks(self, package: LoadedPackage) -> None:
        if not self.graph_ok:
            return
        for model in self.models.values():
            m = model.defn
            if m is None:
                continue
            for index, clock in enumerate(m.clocks):
                if clock.borrowed is None:
                    continue
                line = model.text.lines.line(("clocks", index))
                chain = tuple(step.name for step in clock.borrowed.steps[:-1])
                column = clock.borrowed.steps[-1].name
                self.borrowed_clock(package, m, line, chain, column)

    def borrowed_clock(
        self,
        package: LoadedPackage,
        model: ModelDef,
        line: int,
        chain: tuple[str, ...],
        column: str,
    ) -> None:
        written = ".".join((*chain, column))
        entity = chain[-1]
        if entity not in package.graph.entities:
            self.add(
                "borrowed_clock_no_way",
                model.file,
                line,
                f"The clock {written} names {entity}, which graph.yml does not list.",
                f"name an entity graph.yml lists: {', '.join(package.graph.entities)}",
            )
            return
        ways = plain_ways(package, model.name, entity)
        if len(chain) > 1:
            ways = tuple(w for w in ways if tuple(h.name for h in w.hops) == chain)
        if not ways:
            self.add(
                "borrowed_clock_no_way",
                model.file,
                line,
                f"{model.name} reaches {entity} by no plain way, so it cannot borrow the clock {written}.",
                f"add a key line of {chain[0]} to {model.file}, or a link in graph.yml that gives "
                f"{model.name} a plain way to {entity}",
            )
            return
        if len(ways) > 1 and len(chain) == 1 and self.route_for(model.name, entity) is None:
            each = [f"{'.'.join(h.name for h in way.hops)}.{column}" for way in ways]
            self.add(
                "borrowed_clock_several_ways",
                model.file,
                line,
                f"{model.name} reaches {entity} by more than one plain way, so {written} could be any of them.",
                "write the clock with its way: " + ", or ".join(each),
            )
            return
        owner = package.graph.entities[entity].primary_model
        table = package.models.get(owner) if owner else None
        if table is None:
            self.add(
                "borrowed_clock_not_listed",
                model.file,
                line,
                f"{entity} has no primary table, so no table lists the clock {column} for it.",
                f"borrow a clock of a table that holds {entity} as primary",
            )
            return
        own = [c.name for c in table.clocks if c.borrowed is None]
        if column in own:
            return
        borrowed = [
            c.name for c in table.clocks if c.borrowed is not None and c.name.endswith("." + column)
        ]
        if borrowed:
            self.add(
                "borrowed_clock_borrowed",
                model.file,
                line,
                f"{table.name} lists {column} only as a clock it borrows ({borrowed[0]}); a borrowed clock is "
                "never borrowed again.",
                f"write the chain through to the table that owns it: {'.'.join(chain)}.{borrowed[0]}",
            )
            return
        self.add(
            "borrowed_clock_not_listed",
            model.file,
            line,
            f"{table.name}, the table of {entity}, does not list {column} under clocks.",
            f"borrow one of {table.name}'s clocks: "
            + (
                ", ".join(f"{'.'.join(chain)}.{c}" for c in own)
                if own
                else "none; it lists no clock"
            )
            + (f" ({', '.join(own)})" if own else ""),
        )

    # ------------------------------------------------------------ metrics
    def check_metrics(self) -> None:
        formulas = {name: m.line_tree.formula for name, m in self.metrics.items()}
        facts = self.facts()
        cycles: dict[frozenset[str], tuple[str, ...]] = {}
        clean: list[str] = []  # the metrics that reach no loop, each after those it reads
        for name, metric in self.metrics.items():
            self.metric_defs[name] = MetricDef(
                name=name,
                tree=metric.line_tree.formula,
                text=print_tree(metric.line_tree.formula),
                unit=metric.line_tree.unit,
                for_=metric.for_,
                internal=metric.entry.internal if isinstance(metric.entry, MetricLong) else False,
                description=metric.entry.description
                if isinstance(metric.entry, MetricLong)
                else None,
                tags=tuple(metric.entry.tags) if isinstance(metric.entry, MetricLong) else (),
                file=metric.file,
                line=metric.line,
            )
            found = _first_loop(formulas[name], formulas, clean)
            if found is not None:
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
        self.reads = _MetricReads(formulas, set(self.measures), clean)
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
                measure.internal,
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
            if name in columns:
                on_table = [n for n, d in self.measures.items() if d.model == columns[name].name]
                self.add(
                    "raw_column",
                    metric.file,
                    metric.line,
                    f"{metric.name} reads {name}, a column; a formula reads measures and metrics.",
                    f"name a measure of {columns[name].name}: {', '.join(on_table)}"
                    if on_table
                    else f"define a measure on {name} in {columns[name].file}, and name it here",
                )
            else:
                known = [*self.measures, *self.metrics]
                close = difflib.get_close_matches(name, known, n=3)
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
            refusal = checks.check(NameRef(entry.measure))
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
            if entity is None:
                continue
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

    # ------------------------------------------------------------ the census
    def census(self, package: LoadedPackage) -> None:
        if not self.graph_ok:
            return
        listed = set(package.graph.entities)
        for name, measure in self.measures.items():
            for entity in _bare_entities(measure.tree, listed):
                ways = plain_ways(package, measure.model, entity)
                if self.chosen(package, measure.model, entity) or len(ways) <= 1:
                    continue
                self.warn(
                    "route_needed",
                    measure.file,
                    measure.line,
                    f"{name} counts {entity}, which {measure.model} reaches by more than one plain way, and "
                    "no routes line says which one the business means; a call that asks for it is refused.",
                    "add one line under routes: in graph.yml: "
                    + "; or ".join(_route_text(measure.model, entity, w) for w in ways),
                )
        for metric in self.metrics.values():
            if metric.name in self.reads_cycle or any(
                f.file == metric.file and f.line == metric.line and f.severity == "error"
                for f in self.findings
            ):
                continue
            for model, entity in self.metric_needs(metric, package):
                self.metric_way(metric, package, model, entity)

    def chosen(self, package: LoadedPackage, model: str, entity: str) -> bool:
        defn = package.models.get(model)
        if defn is None:
            return True
        if any(k.entity == entity and k.role is None for k in defn.keys):
            return True
        return (model, entity) in self.routes_written

    def metric_needs(self, metric: _Metric, package: LoadedPackage) -> list[tuple[str, str]]:
        """Each (model, entity) the metric's reading must reach by one way."""
        assert self.reads is not None
        reads = self.reads
        listed = set(package.graph.entities)
        needs: dict[tuple[str, str], None] = {}
        whole = reads.measures_of(metric.line_tree.formula)
        for name in whole:
            for entity in _bare_entities(self.measures[name].tree, listed):
                needs.setdefault((self.measures[name].model, entity))
        for name, entity in reads.scoped(metric.line_tree.formula, listed):
            needs.setdefault((self.measures[name].model, entity))
        for entry in metric.for_:
            if entry.entity not in listed:
                continue
            for name in whole:
                needs.setdefault((self.measures[name].model, entry.entity))
            for name in (
                [entry.measure]
                if entry.measure in self.measures
                else reads.measures_of(NameRef(entry.measure))
            ):
                needs.setdefault((self.measures[name].model, entry.entity))
        return list(needs)

    def metric_way(self, metric: _Metric, package: LoadedPackage, model: str, entity: str) -> None:
        if self.chosen(package, model, entity):
            return
        ways = plain_ways(package, model, entity)
        if len(ways) == 1:
            return
        if ways:
            self.add(
                "route_needed",
                metric.file,
                metric.line,
                f"{metric.name} reads {model} by {entity}, which {model} reaches by more than one plain way, "
                "and no routes line says which one the business means.",
                "add one line under routes: in graph.yml: "
                + "; or ".join(_route_text(model, entity, w) for w in ways),
            )
            return
        readings = [c for c in route_ways(package, model, entity) if c[1] is not None]
        self.add(
            "no_way",
            metric.file,
            metric.line,
            f"{metric.name} reads {model} by {entity}, which {model} reaches by no way.",
            "add one line under routes: in graph.yml: "
            + "; or ".join(route_line(model, entity, c) for c in readings)
            if readings
            else f"add a key line of {entity} to {model}, or a link in graph.yml that gives {model} a way "
            f"to {entity}",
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
                [lk.source, lk.target, lk.arrow, lk.model, lk.description] for lk in self.links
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
        return json.dumps(whole, sort_keys=True, separators=(",", ":"), default=str)


# ---------------------------------------------------------------- helpers
# The G-step codes that read another key of a model file: when step S refused that key, they are
# not reported from the rest of the file, since the key they read is not there to read.
_READS_ALSO: dict[str, tuple[str, ...]] = {
    "keys": (
        "snapshot_of_not_held",
        "count_distinct_key_column",
        "count_distinct_undeclared_column",
        "rollup_not_in_model",
        "primary_with_valid",
        "two_plain_keys",
        "allow_cannot_widen",
    ),
    "clocks": ("unknown_clock", "snapshot_every_not_clock"),
    "dimensions": ("count_distinct_undeclared_column", "rollup_not_in_model"),
    "derived": (
        "derived_not_allowed_here",
        "count_distinct_undeclared_column",
        "rollup_not_in_model",
        "measure_where_reads_other_table",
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
    "valid": ("primary_with_valid", "derived_not_allowed_here"),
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


def _last_part(root: str) -> str:
    parts = [p for p in re.split(r"[\\/]", root) if p]
    return parts[-1] if parts else "package"


def _for_entry(text: str, warehouse: str | None) -> ForEntry:
    entry = parse(text, "for_entry", warehouse=warehouse)
    assert isinstance(entry, ForEntry)
    return entry


class _MetricReads:
    """What each metric reads, worked out once per metric from its own formula and what the
    metrics it names read: the measures under a formula in order of first
    use (as `names_in(formula, metrics)` lists them), the (measure, entity) pairs its `per`,
    `across`, bracketed `where` and conversion `per` reach, and the first time
    function that wraps another beyond what `previous` may. `order` lists the metrics that reach
    no loop, each after those it reads, so nothing recurses through a chain of metrics."""

    def __init__(self, formulas: Mapping[str, Any], measures: set[str], order: list[str]):
        self.formulas = formulas
        self.measures = measures
        self._measures: dict[str, list[str]] = {}
        self._scoped: dict[tuple[str, frozenset[str]], list[tuple[str, str]]] = {}
        self._depth: dict[str, int] = {}
        self._nested: dict[str, str | None] = {}
        self.order = order
        self._scoped_for: set[frozenset[str]] = set()
        for name in order:
            self._measures[name] = self.measures_of(formulas[name])
            self._depth[name] = self.time_depth(formulas[name])
            self._nested[name] = self.nested_time(formulas[name])

    def measures_of(self, node: Any) -> list[str]:
        out: dict[str, None] = {}
        for name in names_in(node):
            if name in self.measures:
                out.setdefault(name)
            elif name in self._measures:
                out.update(dict.fromkeys(self._measures[name]))
            elif name in self.formulas:  # a metric not yet worked out: read it whole
                out.update(
                    dict.fromkeys(n for n in names_in(node, self.formulas) if n in self.measures)
                )
                break
        return list(out)

    def scoped(self, formula: Any, listed: set[str]) -> list[tuple[str, str]]:
        """The (measure, entity) pairs the formula's nodes reach, metrics opened, in pre-order.
        The first time a set of entities is asked, every metric's pairs are worked out for it in
        `order`, inner metrics first, so the walk never recurses through a chain of metrics."""
        frozen = frozenset(listed)
        if frozen not in self._scoped_for:
            self._scoped_for.add(frozen)
            for name in self.order:
                self._scoped[(name, frozen)] = self._scoped_of(self.formulas[name], listed)
        return self._scoped_of(formula, listed)

    def _scoped_of(self, formula: Any, listed: set[str]) -> list[tuple[str, str]]:
        out: dict[tuple[str, str], None] = {}
        for node in _formula_nodes(formula):
            refs: list[tuple[Reference, Any]] = []
            if isinstance(node, Statistic) and isinstance(node.per, Reference):
                refs.append((node.per, node.input))
            elif isinstance(node, Share) and node.across is not None:
                refs.append((node.across, node.input))
            elif isinstance(node, NameRef) and node.where is not None:
                refs += [(ref, node) for ref in references_in(node.where)]
            elif isinstance(node, Conversion) and node.per in listed:
                for operand in (node.base, node.converted):
                    for name in self.measures_of(NameRef(operand)):
                        out.setdefault((name, node.per))
            for ref, scope in refs:
                first = ref.steps[0].name
                if first in listed and not ref.steps[0].any:
                    for name in self.measures_of(scope):
                        out.setdefault((name, first))
            if isinstance(node, NameRef) and node.name in self.formulas:
                key = (node.name, frozenset(listed))
                if key not in self._scoped:  # a metric that reads a loop: never asked
                    self._scoped[key] = self._scoped_of(self.formulas[node.name], listed)
                out.update(dict.fromkeys(self._scoped[key]))
        return list(out)

    def time_depth(self, node: Any) -> int:
        """How many time functions sit inside one another at the deepest point, metrics opened."""
        deepest = 0
        stack = [(node, 0)]
        while stack:
            item, above = stack.pop()
            if isinstance(item, TimeFunction):
                above += 1
                deepest = max(deepest, above)
            if isinstance(item, NameRef) and item.name in self.formulas:
                inner = self._depth.get(item.name)
                if inner is None:  # a metric not yet worked out: open it
                    stack.append((self.formulas[item.name], above))
                else:
                    deepest = max(deepest, above + inner)
            elif isinstance(item, Statistic | TimeFunction | Share):
                stack.append((item.input, above))
            elif isinstance(item, Arithmetic):
                stack += [(item.right, above), (item.left, above)]
            elif isinstance(item, Negative):
                stack.append((item.operand, above))
        return deepest

    def nested_time(self, formula: Any) -> str | None:
        """The first time function, in pre-order with metrics opened, that wraps another (or,
        for previous, wraps one that wraps another): its function's name, or None."""
        for node in _formula_nodes(formula):
            if isinstance(node, TimeFunction):
                if self.time_depth(node.input) > (1 if node.function == "previous" else 0):
                    return node.function
            elif isinstance(node, NameRef) and node.name in self.formulas:
                if node.name not in self._nested:
                    self._nested[node.name] = self.nested_time(self.formulas[node.name])
                if self._nested[node.name] is not None:
                    return self._nested[node.name]
        return None


def _first_loop(
    formula: Any, formulas: Mapping[str, Any], clean: list[str]
) -> tuple[str, ...] | None:
    """The first loop of metrics the formula reaches, as `names_in(formula, formulas)` finds it
    (the names from the first that comes back), or None. Walked with no recursion; a metric
    found to reach no loop is added to `clean`, after every metric it reads, and is not walked
    again by a later call."""
    done = set(clean)
    path: list[str] = []
    on_path: set[str] = set()
    stack: list[tuple[Iterator[str], str | None]] = [(iter(names_in(formula)), None)]
    while stack:
        names, owner = stack[-1]
        name = next(names, None)
        if name is None:
            stack.pop()
            if owner is not None:
                on_path.discard(path.pop())
                done.add(owner)
                clean.append(owner)
            continue
        if name not in formulas or name in done:
            continue
        if name in on_path:
            return (*path[path.index(name) :], name)
        path.append(name)
        on_path.add(name)
        stack.append((iter(names_in(formulas[name])), name))
    return None


def _formula_nodes(node: Any, metrics: Mapping[str, Any] | None = None) -> Iterator[Any]:
    """Every node of a formula, the root first; with `metrics`, a metric's name is followed by its
    own formula's nodes, each metric once (a metric in a cycle too). Walked with no recursion, so a
    metric chain of any depth is read."""
    opened: set[str] = set()
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        if isinstance(item, Statistic | TimeFunction | Share):
            stack.append(item.input)
        elif isinstance(item, Arithmetic):
            stack += [item.right, item.left]
        elif isinstance(item, Negative):
            stack.append(item.operand)
        elif isinstance(item, MetricLine):
            stack.append(item.formula)
        elif (
            isinstance(item, NameRef)
            and metrics is not None
            and item.name in metrics
            and item.name not in opened
        ):
            opened.add(item.name)
            stack.append(metrics[item.name])


def _bare_entities(tree: MeasureLine, entities: set[str]) -> list[str]:
    """The entities a measure names bare, as count_distinct(account) does."""
    if tree.function == "count_distinct" and isinstance(tree.argument, Reference):
        steps = tree.argument.steps
        if len(steps) == 1 and not steps[0].any and steps[0].name in entities:
            return [steps[0].name]
    return []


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


def _route_text(model: str, entity: str, way: EntityWay) -> str:
    return route_line(model, entity, (tuple(h.name for h in way.hops[:-1]), None))


def route_line(model: str, entity: str, way: tuple[tuple[str, ...], str | None]) -> str:
    through, role = way
    value = " ".join(
        part
        for part in (
            f"through {'.'.join(through)}" if through else "",
            f"as {role}" if role else "",
        )
        if part
    )
    return f"{model} -> {entity}: {value}"


def route_ways(
    package: LoadedPackage, model: str, entity: str
) -> list[tuple[tuple[str, ...], str | None]]:
    """Every way a routes line may name from a model to an entity, as (through, as_role): the plain
    ways, a way that starts from one of the model's role keys, and a way whose last step lands on
    the entity by a role key. Never an any() reading."""
    defn = package.models.get(model)
    if defn is None:
        return []
    found: dict[tuple[tuple[str, ...], str | None], None] = {}
    held = {k.entity for k in defn.keys if k.role is None}
    for key in defn.keys:
        if key.entity == entity and key.role is not None:
            found.setdefault(((), key.role))
    starts = [(k.role or k.entity, k.entity) for k in defn.keys]
    for name, start in starts:
        stack: list[tuple[str, tuple[str, ...], frozenset[str]]] = [
            (start, (name,), frozenset({start}))
        ]
        while stack:
            at, names, passed = stack.pop()
            if at == entity:
                found.setdefault((names[:-1], None))
                continue
            for owner in package.models.values():
                if owner.name == model:
                    continue  # the model's own role keys are the readings found above
                for key in owner.keys:
                    if (
                        key.role is not None
                        and key.entity == entity
                        and any(
                            k.entity == at and k.kind in ("primary", "unique") and k.role is None
                            for k in owner.keys
                        )
                    ):
                        found.setdefault((names, key.role))
            for link in package.graph.links:
                if link.arrow != "->":
                    continue
                if link.source == at:
                    nxt = link.target
                elif link.target == at and link.cardinality == "one_to_one":
                    nxt = link.source
                else:
                    continue
                if nxt in passed or (nxt in held and nxt != entity):
                    continue
                stack.append((nxt, (*names, nxt), passed | {nxt}))
    return sorted(found, key=lambda way: (way[0], way[1] or ""))


def static_identity(files: Mapping[str, str]) -> tuple[str | None, str | None]:
    """package: and warehouse: as package.yml writes them, for a check report of a package that did
    not load; None for each that cannot be read."""
    text = files.get("package.yml")
    data = read_package_yaml(text, file="package.yml").data if text is not None else None
    if not isinstance(data, dict):
        return None, None
    name, warehouse = data.get("package"), data.get("warehouse")
    return (
        name if isinstance(name, str) else None,
        warehouse if isinstance(warehouse, str) else None,
    )


def _plain_unique(key: KeyLine) -> bool:
    """A side table's own key line: a lookup lands on it."""
    return key.kind == "unique" and key.role is None


def _meet(one: KeyLine, other: KeyLine) -> bool:
    """Two lines of one entity that a call can join: one of them is a side table's own line,
    which the other is looked up in."""
    return _plain_unique(one) or _plain_unique(other)


__all__ = [
    "UnreadableText",
    "folder_name",
    "load_package_texts",
    "read_package",
    "package_root",
    "read_package_file",
    "read_package_folder",
    "read_package_yaml",
    "readable_folder",
    "shown_path",
    "static_identity",
]
