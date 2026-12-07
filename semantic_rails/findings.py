"""semantic_rails.findings: the finding, the YAML reader and its line map, the translator.

An `ArgumentInvalid` finding has `file` and `line` null, so `Finding.file` may be null; a fault
of a call inside a tests/ file is one `invalid_request`. This module imports only `shapes.py`,
so the accepted keys of each place are a table here, kept in step with the
file models of `package_files.py`.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from semantic_rails.shapes import Shape


class Finding(Shape):
    code: str  # a finding code, or one of
    # check_package's own findings: the warning column_never_read,
    # and derived_shadows_column
    severity: Literal["error", "warning", "info"]  # info: tests_not_read only
    file: str | None  # the path inside the package; null on an ArgumentInvalid finding
    line: int | None  # 1-based; null for a finding about a whole file or folder
    problem: str  # what is wrong, one or two plain sentences
    fix: str  # the accepted form, as a line to write


Loc = tuple[str | int, ...]  # a path into one document: keys and list indexes, as Pydantic's loc


@dataclass(frozen=True)
class LineMap:
    # path -> the 1-based line where that key or list item is written; () -> 1
    lines: Mapping[Loc, int]

    def line(self, loc: Loc) -> int:  # the line of the longest leading part of loc the map holds
        for end in range(len(loc), -1, -1):
            found = self.lines.get(tuple(loc[:end]))
            if found is not None:
                return found
        return 1


@dataclass(frozen=True)
class YamlText:
    file: str
    data: Any  # maps, lists and scalars as YAML reads them; None when the text is not YAML
    lines: LineMap
    findings: tuple[Finding, ...]  # repeated_key, and yaml_unreadable for text that is not YAML


class UntranslatedError(RuntimeError):
    type: str  # the Pydantic error type that has no entry
    loc: Loc

    def __init__(self, type: str, loc: Loc) -> None:  # noqa: A002 - the field's own name
        # The message names the type and the place only: never Pydantic's sentence.
        super().__init__(f"no entry for the error type {type} at {_dotted(loc) or 'the document'}")
        self.type = type
        self.loc = tuple(loc)


class ArgumentInvalid(ValueError):
    findings: list[Finding]  # one per fault of the argument: code unknown_key or bad_value,
    # severity error, file and line null; no finding echoes a value

    def __init__(self, findings: list[Finding]) -> None:
        # The message is the findings' own problems, which name the argument and the key and never
        # a value, so str(error) echoes no value either.
        super().__init__(" ".join(finding.problem for finding in findings))
        self.findings = list(findings)


def error(code: str, file: str | None, line: int | None, problem: str, fix: str) -> Finding:
    """A finding of severity error: the common case, written once."""
    return Finding(code=code, severity="error", file=file, line=line, problem=problem, fix=fix)


# ---------------------------------------------------------------- the reader
class _Unreadable(Exception):
    def __init__(self, line: int | None) -> None:
        super().__init__(line)
        self.line = line


# Where a key repeated after removing the spaces around an arrow or a plus is still a repeat
# (repeated_key): graph.yml's links and routes, and the
# columns of a model's key lines.
_SPACED = re.compile(r"\s*(<->|->|\+)\s*")


def _normalised_places(file: str) -> frozenset[Loc]:
    if file == "graph.yml":
        return frozenset({("links",), ("routes",)})
    if file.startswith("models/"):
        return frozenset({("keys",)})
    return frozenset()


# package.yml's keys whose values a fix may repeat: none can hold a secret
_PLAIN_PACKAGE_KEYS = frozenset(
    {"package", "warehouse", "schema", "timezone", "week_start", "fill"}
)


class _Builder:
    """Builds the data and the line map from the composed nodes, refusing a repeated key."""

    def __init__(self, file: str, text: str) -> None:
        self.file = file
        self.text_lines = text.splitlines()
        self.lines: dict[Loc, int] = {(): 1}
        self.findings: list[Finding] = []
        self.constructor = yaml.constructor.SafeConstructor()
        self.open: set[int] = set()  # nodes on the path being built: an alias back to one is a loop
        self.normalised = _normalised_places(file)

    def build(self, node: yaml.Node, loc: Loc) -> Any:
        if id(node) in self.open:
            raise _Unreadable(node.start_mark.line + 1)
        if isinstance(node, yaml.ScalarNode):
            return self.scalar(node)
        self.open.add(id(node))
        try:
            if isinstance(node, yaml.SequenceNode):
                items = []
                for index, item in enumerate(node.value):
                    self.lines.setdefault((*loc, index), item.start_mark.line + 1)
                    items.append(self.build(item, (*loc, index)))
                return items
            if isinstance(node, yaml.MappingNode):
                return self.mapping(node, loc)
            raise _Unreadable(node.start_mark.line + 1)
        finally:
            self.open.discard(id(node))

    def mapping(self, node: yaml.MappingNode, loc: Loc) -> dict[Any, Any]:
        data: dict[Any, Any] = {}
        first_line: dict[Any, int] = {}
        first_form: dict[Any, str] = {}
        for key_node, value_node in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                raise _Unreadable(key_node.start_mark.line + 1)
            key = self.scalar(key_node)
            try:
                hash(key)
            except TypeError:
                raise _Unreadable(key_node.start_mark.line + 1) from None
            line = key_node.start_mark.line + 1
            same = (
                _SPACED.sub(r"\1", key) if isinstance(key, str) and loc in self.normalised else key
            )
            if same in first_line:
                first = first_line[same]
                self.findings.append(
                    error(
                        "repeated_key",
                        self.file,
                        line,
                        f"The key {key} is written twice in one map; line {first} writes it first.",
                        f"keep one: {first_form[same]} (line {first}), and remove this line",
                    )
                )
                continue
            first_line[same] = line
            first_form[same] = self.form(key_node, value_node, loc)
            self.lines[(*loc, key)] = line
            data[key] = self.build(value_node, (*loc, key))
        return data

    def form(self, key_node: yaml.ScalarNode, value_node: yaml.Node, loc: Loc) -> str:
        """A key and its value as written, when they share one line; a key whose value is a block,
        with the lines under it; else, or where the value may be a secret, the key alone."""
        start, key_end, end = key_node.start_mark, key_node.end_mark, value_node.end_mark
        written = self.text_lines[start.line] if start.line < len(self.text_lines) else ""
        key_text = (
            written[start.column : key_end.column] if key_end.line == start.line else ""
        ) or str(key_node.value)
        if self.may_hold_secret(loc, key_node.value):
            return key_text
        if end.line == start.line and end.index > key_end.index:
            return written[start.column : end.column].rstrip() or key_text
        if end.line > start.line:
            return f"{key_text}: (the lines under it)"
        return key_text

    def may_hold_secret(self, loc: Loc, key: Any) -> bool:
        """Whether a value may be a secret, so a fix never repeats it:
        in package.yml, anything but its plain settings and fill:."""
        if self.file.rsplit("/", 1)[-1] != "package.yml":
            return False
        return not (loc == ("fill",) or (loc == () and key in _PLAIN_PACKAGE_KEYS))

    def scalar(self, node: yaml.ScalarNode) -> Any:
        try:
            return self.constructor.construct_object(node, deep=True)
        except Exception:  # a tag YAML's safe reader does not know, or a value it cannot build
            raise _Unreadable(node.start_mark.line + 1) from None


_NOT_TEXT = re.compile("[\ud800-\udfff]")  # a lone surrogate: a byte that was not UTF-8


# Texts already read, with what they read as: a package is loaded many times with most of its
# files unchanged, and composing YAML is the dearest part of a load. Bounded in number and in
# size of text; oldest out first. Threads share it, under `_READ_LOCK`.
_READ: dict[tuple[str, str], YamlText] = {}
_READ_LOCK = threading.Lock()
_READ_MOST = 512
_READ_LONGEST = 200_000  # characters: a longer text is read every time


def read_yaml_text(text: str, *, file: str) -> YamlText:
    """One file's text as data, its line map and the reader's findings.
    Pure, and raises nothing: a text that is not YAML is the finding `yaml_unreadable`. A text read
    before gives the same result again, its maps and lists fresh copies, so a caller that changes
    them changes nothing a later read returns."""
    key = (text, file)
    with _READ_LOCK:
        read = _READ.get(key)
    if read is None:
        read = _read_yaml_text(text, file)
        if len(text) <= _READ_LONGEST:
            with _READ_LOCK:
                if key not in _READ and len(_READ) >= _READ_MOST:
                    del _READ[next(iter(_READ))]
                _READ[key] = read
    return YamlText(
        file=read.file,
        data=_copied(read.data),
        lines=LineMap(dict(read.lines.lines)),
        findings=read.findings,
    )


def _copied(value: Any) -> Any:
    """Maps and lists copied at every depth; a scalar YAML reads is never changed in place."""
    if type(value) is dict:
        return {key: _copied(item) for key, item in value.items()}
    if type(value) is list:
        return [_copied(item) for item in value]
    return value


def _read_yaml_text(text: str, file: str) -> YamlText:
    text = text.removeprefix("﻿")
    if _NOT_TEXT.search(text):  # bytes that are not UTF-8, kept by the folder reader
        return YamlText(
            file=file,
            data=None,
            lines=LineMap({(): 1}),
            findings=(
                error(
                    "yaml_unreadable",
                    file,
                    None,
                    "The file holds bytes that are not UTF-8 text.",
                    "save the file as UTF-8 text",
                ),
            ),
        )
    anchor = _first_anchor_line(text)
    if anchor is not None:
        return YamlText(
            file=file,
            data=None,
            lines=LineMap({(): 1}),
            findings=(
                error(
                    "yaml_unreadable",
                    file,
                    anchor,
                    "The file uses a YAML anchor, alias or merge key (&name, *name, <<), which a "
                    "package file does not take.",
                    "write the value out where it is used",
                ),
            ),
        )
    builder = _Builder(file, text)
    try:
        node = yaml.compose(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        data = None if node is None else builder.build(node, ())
    except _Unreadable as stop:
        return _unreadable(file, stop.line)
    except yaml.MarkedYAMLError as fault:
        mark = fault.problem_mark or fault.context_mark
        return _unreadable(file, None if mark is None else mark.line + 1)
    except (yaml.YAMLError, RecursionError, ValueError, TypeError, MemoryError):
        return _unreadable(file, None)
    return YamlText(
        file=file, data=data, lines=LineMap(dict(builder.lines)), findings=tuple(builder.findings)
    )


def _first_anchor_line(text: str) -> int | None:
    """The line of the first YAML anchor, alias or merge key (`&name`, `*name`, `<<`, `!!merge`), read from
    the text's tokens before anything is composed or expanded, or None. A
    text the scanner cannot read has none here: the reader then says what is wrong with it."""
    if not any(mark in text for mark in ("&", "*", "<<", "!")):
        return None  # none of the four can be written without one of these characters
    try:
        # libyaml's scanner where it is installed: PyYAML's own takes seconds on deep nesting
        tokens = yaml.scan(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        key_next = False
        handles = dict(_TAG_HANDLES)
        for token in tokens:
            if isinstance(token, yaml.DirectiveToken) and token.name == "TAG":
                handles[token.value[0]] = token.value[1]
            if isinstance(token, (yaml.AnchorToken, yaml.AliasToken)) or (
                key_next and _merge_key(token, handles)
            ):
                return int(token.start_mark.line) + 1
            key_next = isinstance(token, yaml.KeyToken)
    except (yaml.YAMLError, ValueError, RecursionError, MemoryError):
        return None
    return None


# YAML's two tag handles before any %TAG directive, and the merge key's tag (YAML 1.1).
_TAG_HANDLES = {"!": "!", "!!": "tag:yaml.org,2002:"}
_MERGE_TAG = "tag:yaml.org,2002:merge"


def _merge_key(token: object, handles: dict[str, str]) -> bool:
    """Whether a token that opens a mapping key makes it a merge key: a plain `<<`, or the merge
    tag however it is spelled (`!!merge`, `!<tag:yaml.org,2002:merge>`, a %TAG handle)."""
    if isinstance(token, yaml.ScalarToken):
        return bool(token.plain) and token.value == "<<"
    if isinstance(token, yaml.TagToken):
        handle, suffix = token.value
        return (suffix if handle is None else handles.get(handle, handle) + suffix) == _MERGE_TAG
    return False


def _unreadable(file: str, near: int | None) -> YamlText:
    where = f" It stops being YAML near line {near}." if near else ""
    finding = error(
        "yaml_unreadable",
        file,
        None,
        f"The file cannot be read as YAML.{where}",
        "write the file as YAML: keys and values separated by ': ', indented with spaces, never tabs, "
        "and every bracket and quote closed",
    )
    return YamlText(file=file, data=None, lines=LineMap({(): 1}), findings=(finding,))


# ---------------------------------------------------------------- the translator
# The accepted keys of each place, as the file models of package_files.py write them (by alias).
_KEYS: dict[str, tuple[str, ...]] = {
    "PackageFile": (
        "package",
        "warehouse",
        "schema",
        "timezone",
        "week_start",
        "connection",
        "fill",
    ),
    "Fill": ("empty_periods", "snapshot_gaps"),
    "GraphFile": ("entities", "links", "routes"),
    "EntityOptions": ("disallowed_names",),
    "LinkLong": ("model", "description"),
    "ModelFile": (
        "table",
        "derived",
        "keys",
        "clocks",
        "dimensions",
        "measures",
        "snapshot",
        "valid",
        "shared",
        "rollups",
        "description",
    ),
    "Snapshot": ("of", "every", "gaps"),
    "MeasureLong": ("is", "description", "internal", "allow", "gaps", "tags"),
    "Rollup": ("grain", "clock", "date", "keys", "dimensions", "measures"),
    "MetricLong": ("is", "description", "internal", "for", "tags"),
    "TestCase": ("call", "expect"),
    "TestExpect": ("verdict", "reason", "rows"),
}

# A 0.3.8 key names its 0.4.0 form.
_OLD_KEYS: dict[str, dict[str, str]] = {
    "ModelFile": {
        "times": "clocks: [<column>]",
        "entities": "keys: {<column>: <kind> <entity>}",
        "primary": "keys: {<column>: primary <entity>}",
        "foreign": "keys: {<column>: foreign <entity>}",
        "carries": "keys: {<column>: foreign <entity>}, with the entity's attributes listed on its own table",
        "describes": "keys: {<column>: unique <entity>}, with the attributes under dimensions",
        "bridge": "a line a <-> b: <model> under links: in graph.yml",
        "variants": "rollups: {<rollup table>: {grain, clock, date, measures}}",
    },
    "PackageFile": {"default_db": "connection: {path: <the database file>}"},
    "MeasureLong": {"expr": "is: <the one line>", "expression": "is: <the one line>"},
    "MetricLong": {"formula": "is: <the formula>", "expr": "is: <the formula>"},
}

_REQUIRED: dict[str, str] = {
    "table": "table: <the warehouse table's name>",
    "warehouse": "warehouse: <one of duckdb, snowflake, postgres, bigquery, databricks, motherduck, "
    "ducklake, athena, clickhouse>",
    "schema": "schema: <the schema the tables are in>",
    "is": "is: <the one line>",
    "model": "model: <the model that holds the link>",
    "grain": "grain: <day, week, month, quarter or year>",
    "clock": "clock: <the model's clock the rollup is dated by>",
    "date": "date: <the rollup table's date column>",
    "measures": "measures: {<measure>: <the rollup's column>}, at least one",
    "of": "of: <the entity this table holds a plain key of>",
    "every": "every: <the table's clock>",
    "call": "call: {metrics: [<measure or metric>], ...}",
    "expect": "expect: {verdict: <verdict>}",
    "verdict": "verdict: <defined, composed, more_than_one_meaning, not_available, invalid_request "
    "or failed>",
}

# The accepted shape of a value, by the place's kind and the field.
_SHAPES: dict[tuple[str, str], str] = {
    ("ModelFile", "dimensions"): "a list of column names, such as dimensions: [plan, region]; "
    "an expression is named under derived: first and listed by that name",
    ("ModelFile", "clocks"): "a list of time columns, such as clocks: [sent_at]",
    ("ModelFile", "valid"): "exactly two columns: valid: [valid_from, valid_to]",
    ("ModelFile", "snapshot"): "snapshot: {of: <entity>, every: <clock>}",
    (
        "ModelFile",
        "keys",
    ): "a map from column to key line, such as keys: {account_id: foreign account}",
    (
        "ModelFile",
        "derived",
    ): "a map from a new name to a row expression, such as derived: {cents: cost_usd * 100}",
    (
        "ModelFile",
        "measures",
    ): "a map from measure name to its one line, such as measures: {sent: count()}",
    (
        "ModelFile",
        "rollups",
    ): "a map from the rollup table's name to its grain, clock, date and measures",
    ("ModelFile", "shared"): "true or false",
    ("ModelFile", "table"): "the warehouse table's name, as text",
    ("MeasureLong", "allow"): "a list of operations, such as allow: [avg, max, previous]",
    ("MeasureLong", "tags"): "a list of tags, such as tags: [finance]",
    ("MeasureLong", "internal"): "true or false",
    ("MeasureLong", "is"): "the measure's one line, as text",
    ("MetricLong", "for"): "a list of for entries, such as for: [account with sms_sent > 1]",
    ("MetricLong", "tags"): "a list of tags, such as tags: [finance]",
    ("MetricLong", "internal"): "true or false",
    ("MetricLong", "is"): "the metric's formula, as text",
    (
        "GraphFile",
        "entities",
    ): "a list of entity names, such as entities: [account, user], or a map "
    "from entity name to its options, such as entities: {account: {}}",
    ("GraphFile", "links"): "a map, such as links: {user -> account: users}, never a list",
    (
        "GraphFile",
        "routes",
    ): "a map, such as routes: {email_sends -> account: through user}, never a list",
    ("EntityOptions", "disallowed_names"): "a list of names, such as disallowed_names: [caid]",
    (
        "PackageFile",
        "connection",
    ): "a map from connection option to value, such as connection: {path: pigeon.duckdb}",
    ("PackageFile", "fill"): "fill: {empty_periods: none, snapshot_gaps: none}",
    ("Rollup", "keys"): "a list of the model's key columns",
    ("Rollup", "dimensions"): "a list of the model's dimensions",
    ("Rollup", "measures"): "a map from measure to the rollup's column, at least one",
    ("TestExpect", "rows"): "a list of rows, each a map from column to a value",
}

# The union fields, by place: every accepted shape.
_UNION_SHAPES = {
    "measure": "a one-line measure, such as sent: count(), or a long form with is:",
    "metric": "a one-line formula, such as rate: a / b, or a long form with is:",
    "link": "the model that holds the link, such as user -> account: users, or a long form with model:",
    "entities": _SHAPES[("GraphFile", "entities")],
    "connection": "text, a whole number, or true or false",
    "cell": "text, a number, true or false, or null",
}

# The labels Pydantic adds to loc for a member of a union.
_LABELS = frozenset(
    {
        "str",
        "int",
        "float",
        "bool",
        "none",
        "MeasureLong",
        "MetricLong",
        "LinkLong",
        "list[constrained-str]",
        "dict[constrained-str,EntityOptions]",
    }
)

_TYPE_ERRORS = frozenset(
    {
        "string_type",
        "int_type",
        "float_type",
        "bool_type",
        "list_type",
        "dict_type",
        "model_type",
        "model_attributes_type",
        "none_required",
        "date_type",
        "datetime_type",
        "decimal_type",
    }
)
_TEXT_FIELDS = frozenset({"description"})
_NAME_RULE = "a name of lower-case letters, digits and _, starting with a letter, such as sms_sent"
_OPERATIONS = (
    "sum, avg, min, max, median, percentile, previous, ytd, qtd, mtd, running, rolling, share, "
    "conversion"
)


@dataclass(frozen=True)
class _Error:
    type: str
    loc: Loc  # with [key] and union labels dropped
    raw: Loc
    ctx: Mapping[str, Any]
    site: Loc | None  # the union field's own place, when the error came from a union member


def _dotted(loc: Loc) -> str:
    return ".".join(str(part) for part in loc)


def _cleaned(errors: list[dict[str, Any]]) -> list[_Error]:
    """Drop the [key] mark and each union label, noting the union's place."""
    raws = [tuple(e["loc"]) for e in errors]
    out: list[_Error] = []
    for e, raw in zip(errors, raws, strict=True):
        labels = set()
        for index, part in enumerate(raw):
            if part not in _LABELS:
                continue
            siblings = [
                other
                for other in raws
                if other is not raw
                and len(other) > index
                and other[:index] == raw[:index]
                and other[index] != part
                and other[index] in _LABELS
            ]
            if siblings:
                labels.add(index)
        site: Loc | None = None
        if labels:
            first = min(labels)
            site = tuple(p for p in raw[:first] if p != "[key]")
        loc = tuple(p for i, p in enumerate(raw) if i not in labels and p != "[key]")
        out.append(_Error(e["type"], loc, raw, e.get("ctx") or {}, site))
    return out


def _grouped(errors: list[_Error]) -> list[_Error]:
    """The errors of one union field at its own place are one finding; when any error of
    that union sits deeper, the errors at the field's own place are dropped."""
    out: list[_Error] = []
    done: set[Loc] = set()
    for e in errors:
        if e.site is None:
            out.append(e)
            continue
        group = [other for other in errors if other.site == e.site]
        deeper = [other for other in group if other.loc != e.site]
        if deeper:
            if e.loc != e.site:
                out.append(e)
        elif e.site not in done:
            done.add(e.site)
            out.append(_Error("union", e.site, e.raw, {}, e.site))
    return out


def _kind_at(title: str, parent: Loc) -> str | None:
    """The file model or nested model a place lies in, from the title and the path to it."""
    p = parent
    if title == "PackageFile":
        return {(): "PackageFile", ("fill",): "Fill"}.get(tuple(str(x) for x in p))
    if title == "GraphFile":
        if p == ():
            return "GraphFile"
        if len(p) == 2 and p[0] == "entities":
            return "EntityOptions"
        if len(p) == 2 and p[0] == "links":
            return "LinkLong"
        return None
    if title == "ModelFile":
        if p == ():
            return "ModelFile"
        if p == ("snapshot",):
            return "Snapshot"
        if len(p) == 2 and p[0] == "measures":
            return "MeasureLong"
        if len(p) == 2 and p[0] == "rollups":
            return "Rollup"
        return None
    if title == "MetricsFile":
        return "MetricLong" if len(p) == 1 else None
    if title == "TestsFile":
        if len(p) == 1:
            return "TestCase"
        if len(p) == 2 and p[1] == "expect":
            return "TestExpect"
        return None
    if title in _KEYS:  # a nested model validated on its own
        return title if p == () else None
    return None


def _union_kind(title: str, site: Loc) -> str:
    if title == "ModelFile" and len(site) == 2 and site[0] == "measures":
        return "measure"
    if title == "MetricsFile" and len(site) == 1:
        return "metric"
    if title == "GraphFile" and site == ("entities",):
        return "entities"
    if title == "GraphFile" and len(site) == 2 and site[0] == "links":
        return "link"
    if "rows" in site:
        return "cell"
    return "connection"


def translate_validation_error(
    error: ValidationError, *, file: str, lines: LineMap
) -> list[Finding]:
    """Each Pydantic error of a file model as a finding.
    Pydantic's sentence is never read; an error type with no entry raises UntranslatedError."""
    title = error.title
    errors = _grouped(
        _cleaned([dict(e) for e in error.errors(include_url=False, include_input=False)])
    )
    findings: list[Finding] = []
    tests_done: set[Loc] = set()
    for e in errors:
        if (
            title == "TestsFile"
            and len(e.loc) >= 2
            and e.loc[1] == "call"
            and (len(e.loc) > 2 or e.type != "missing")
        ):
            test = e.loc[:1]
            if test not in tests_done:  # one finding per test
                tests_done.add(test)
                findings.append(
                    error_finding(
                        "invalid_request",
                        file,
                        lines.line(test),
                        f"The call of the test {test[0]} cannot be read as a call.",
                        "write the call as query takes it: {metrics: [<measure or metric>], by: [...], "
                        'time: {from: "<period>", to: "<period>"}}, with each period in quotes',
                    )
                )
            continue
        findings.append(_translate(title, e, file, lines))
    return findings


def error_finding(code: str, file: str, line: int, problem: str, fix: str) -> Finding:
    return error(code, file, line, problem, fix)


def _translate(title: str, e: _Error, file: str, lines: LineMap) -> Finding:
    loc = e.loc
    where = _dotted(loc) or "the file"
    last = loc[-1] if loc else None
    parent = loc[:-1]
    if "problem" in e.ctx and "fix" in e.ctx and e.type not in _TYPE_ERRORS:
        # A custom error passes through, its code, problem and fix unchanged
        return error(e.type, file, lines.line(loc), str(e.ctx["problem"]), str(e.ctx["fix"]))
    if e.type == "union":
        shape = _UNION_SHAPES[_union_kind(title, loc)]
        return error(
            "bad_value", file, lines.line(loc), f"{where} is of none of its shapes.", shape
        )
    if e.type in ("extra_forbidden", "invalid_key"):
        kind = _kind_at(title, parent)
        key = str(last)
        if key == "additive" and kind in ("MeasureLong", "MetricLong"):
            return error(
                "additive_false_gone",
                file,
                lines.line(loc),
                f"{where}: additive is gone in 0.4.0; whether a measure may be added up follows "
                "from its function and from allow:.",
                "remove additive: and write allow: with the operations that stay allowed, leaving "
                "out sum, such as allow: [avg, max, previous]",
            )
        accepted = ", ".join(_KEYS.get(kind or "", ())) or "none"
        old = _OLD_KEYS.get(kind or "", {}).get(key)
        fix = f"write {old}" if old else f"the keys accepted here are: {accepted}"
        if old:
            fix += f" (the keys accepted here are: {accepted})"
        place = f"{_dotted(parent)}" if parent else "the top level of the file"
        return error("unknown_key", file, lines.line(loc), f"{key} is not a key of {place}.", fix)
    if e.type == "missing":
        key = str(last)
        place = _dotted(parent) or "the file"
        return error(
            "missing_key",
            file,
            lines.line(parent),
            f"{place} has no {key}:, which it needs.",
            f"add {_REQUIRED.get(key, key + ': <value>')}",
        )
    if e.type == "literal_error":
        accepted_values = re.findall(r"'([^']*)'", str(e.ctx.get("expected", "")))
        if len(loc) >= 2 and isinstance(last, int) and loc[-2] == "allow":
            return error(
                "allow_unknown",
                file,
                lines.line(loc),
                f"{_dotted(parent)} lists an entry that is not an operation.",
                f"list only operations: {_OPERATIONS}",
            )
        return error(
            "bad_value",
            file,
            lines.line(loc),
            f"{where} is not one of the values it takes.",
            f"write one of: {', '.join(accepted_values)}",
        )
    if e.type in ("string_too_long",) or (e.type in _TYPE_ERRORS and last in _TEXT_FIELDS):
        return error(
            "text_too_long",
            file,
            lines.line(loc),
            f"{where} is not one line of plain text of at most 500 characters.",
            "write one line of plain text, at most 500 characters",
        )
    if e.type == "string_pattern_mismatch" or (e.type == "string_type" and "[key]" in e.raw):
        # a list entry's place is its index, and a key YAML read as a date or a number is
        # Python's spelling of it: neither is the name the author wrote
        written = isinstance(last, str) and re.fullmatch(r"[^\s()']*", last) is not None
        place = _dotted(parent) or "the top level of the file"
        if written:
            problem = f"{last} breaks the rule for names."
        elif isinstance(last, int):
            problem = f"An entry of {place} breaks the rule for names."
        else:
            problem = f"A name under {place} is read as a date or a number, not a name."
        return error("bad_name", file, lines.line(loc), problem, _NAME_RULE)
    if e.type in ("too_short", "too_long"):
        if last == "valid":
            fix = "exactly two columns: valid: [valid_from, valid_to]"
        elif last == "measures":
            fix = "at least one measure: measures: {<measure>: <the rollup's column>}"
        else:
            fix = _shape(title, loc)
        return error(
            "bad_value", file, lines.line(loc), f"{where} has the wrong number of entries.", fix
        )
    if e.type in _TYPE_ERRORS:
        fix = _shape(title, loc)
        if e.type in ("date_type", "datetime_type") or (
            e.type == "string_type" and str(last) in ("from", "to", "through")
        ):
            fix += "; a date is put in quotes"
        return error(
            "bad_value", file, lines.line(loc), f"{where} is not of the shape it takes.", fix
        )
    raise UntranslatedError(e.type, e.raw)


def _shape(title: str, loc: Loc) -> str:
    """The accepted shape at a place, for bad_value."""
    if not loc:
        return {
            "MetricsFile": "a map from metric name to its formula, such as rate: a / b",
            "TestsFile": "a map from test name to its call and expect",
            "Connection": _SHAPES[("PackageFile", "connection")],
            "PackageFile": "a map of keys, such as warehouse: duckdb and schema: <schema>",
            "GraphFile": "a map of keys, such as entities: [<entity>]",
        }.get(title, "a map of keys, such as table: <name> in a model file")
    # an item of a list takes the list's own shape
    field_loc = loc[:-1] if isinstance(loc[-1], int) else loc
    if not field_loc:
        return "a map of keys"
    kind = _kind_at(title, field_loc[:-1])
    shape = _SHAPES.get((kind or "", str(field_loc[-1])))
    if shape:
        return shape
    if kind == "ModelFile" and len(loc) >= 2 and loc[0] == "derived":
        return _SHAPES[("ModelFile", "derived")]
    if title == "PackageFile" and loc[:1] == ("connection",):
        return _UNION_SHAPES["connection"]
    return "a value of the shape this key takes"
