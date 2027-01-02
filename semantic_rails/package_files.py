"""semantic_rails.package_files: the five package file models, and the grammar step of the load.

The models hold the keys of each file. Pydantic checks the structure, and the validators here read
each one-line string with the grammar (`grammar.parse`) and check the rules that read several keys
of one file. Each validator raises Pydantic custom errors whose type is the issue's code, with the
problem and the fix in the context; the translator passes them through. A validator never lets a
`GrammarError` reach Pydantic.

The validators of `ModelFile`, `GraphFile` and `MetricsFile` read an optional validation context
(`LoadContext`): the package's warehouse, so a call the warehouse cannot take is `bad_call`, and the
names of the entities and roles, which `count_distinct` may count. Without it, the checks that need
it are not made.
"""

from __future__ import annotations

import datetime as dt
import re
import zoneinfo
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    RootModel,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError

from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.grammar import (
    RESERVED,
    And,
    Arithmetic,
    CallNode,
    Comparison,
    GrammarError,
    If,
    InList,
    IsNull,
    KeySpec,
    MeasureLine,
    Negative,
    Not,
    Or,
    Reference,
    TextMatch,
    _walk,
    classify_measure,
    parse,
    print_tree,
)
from semantic_rails.shapes import (
    ColumnName,
    Empty,
    Gaps,
    Grain,
    Name,
    OneLine,
    Operation,
    StrictShape,
    Warehouse,
)
from semantic_rails.sql_identifiers import holds_a_variable, names_a_file

Loc = tuple[str | int, ...]
_COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Issue:
    """One G-step fault, before it is raised as a Pydantic custom error."""

    code: str
    loc: Loc
    problem: str
    fix: str


@dataclass(frozen=True)
class LoadContext:
    """What the loader knows of the other files when it validates one."""

    warehouse: str | None = None
    entities: frozenset[str] | None = None  # graph.yml's entities; None: not known
    roles: frozenset[str] = frozenset()  # every role name any model's key lines give
    # graph.yml's disallowed_names, each in lower case, to the entity it names
    disallowed: tuple[tuple[str, str], ...] = ()


def _context(info: ValidationInfo) -> LoadContext:
    context = info.context
    return context if isinstance(context, LoadContext) else LoadContext()


def _raise(title: str, issues: list[Issue]) -> None:
    if not issues:
        return
    details = [
        InitErrorDetails(
            type=PydanticCustomError(
                issue.code, "{problem}", {"problem": issue.problem, "fix": issue.fix}
            ),
            loc=issue.loc,
            input=None,
        )
        for issue in issues
    ]
    raise ValidationError.from_exception_data(title, details)


# A metric that is a distinct count and nothing else
_WHOLE_DISTINCT = re.compile(r"count_distinct\s*\(([^()]*)\)(\s+as\s+\w+)?")


def _grammar_issue(fault: GrammarError, loc: Loc) -> Issue:
    return Issue(fault.code, loc, fault.problem, fault.fix)


def _one_line(value: str) -> str:
    """description: one line; a line break is text_too_long."""
    if "\n" in value or "\r" in value:
        raise PydanticCustomError(
            "text_too_long",
            "{problem}",
            {
                "problem": "The text holds a line break; it is one line of plain text.",
                "fix": "write one line of plain text, at most 500 characters",
            },
        )
    return value


Text = Annotated[OneLine, AfterValidator(_one_line)]

_NOT_IN_A_WAREHOUSE_NAME = re.compile(r'["\x00-\x1f\x7f-\x9f]')


def _warehouse_name(value: str, info: ValidationInfo) -> str:
    """`table:` and `schema:` are names: empty, a line break or another
    control character, a double quote, an empty dotted part, more than 255 characters in one
    dotted part, or a part the warehouse reads as a variable is `bad_value`. Anything else is
    taken as written, and the renderer quotes it."""
    key = info.field_name or "table"
    key = "schema" if key == "schema_" else key
    warehouse = info.data.get("warehouse") or _context(info).warehouse
    fix = f"write {key}: as the warehouse names it, such as {key}: " + (
        "analytics" if key == "schema" else "email_sends"
    )
    if holds_a_variable(value, warehouse):
        problem = f"{key} holds ${{, and Databricks reads ${{...}} in a statement as a variable."
        fix = f"give the {key} a name without ${{ in the warehouse" + (
            "" if key == "schema" else ", or name a view that reads it"
        )
    elif not value or _NOT_IN_A_WAREHOUSE_NAME.search(value):
        problem = f"{key} is empty, or holds a control character or a double quote."
    elif any(len(part) > 255 for part in value.split(".")):
        problem = f"{key} has a dotted part longer than 255 characters."
    elif not all(value.split(".")):  # x., .x, a..b: an empty part is no name either
        problem = f"{key} has an empty dotted part."
    else:
        return value
    raise PydanticCustomError("bad_value", "{problem}", {"problem": problem, "fix": fix})


_A_VIEW = (
    "create a view in the database that reads the file, or the table of that name, and "
    "write table: with the view's name, such as table: email_sends"
)


def _like_a_file(key: str) -> str:
    return f"{key} is written like a file's name or an address, not a {key} of the database."


def _held_by_the_database(value: str, info: ValidationInfo) -> str:
    """A name that DuckDB would read as a file or an address is `bad_value` on DuckDB."""
    of_schema = info.field_name in ("schema", "schema_")
    runs_on = info.data.get("warehouse", _context(info).warehouse)
    if not names_a_file(f"{value}." if of_schema else value, runs_on):
        return value
    said = {
        "problem": _like_a_file("schema" if of_schema else "table"),
        "fix": "write schema: as the warehouse names it, such as schema: analytics"
        if of_schema
        else _A_VIEW,
    }
    raise PydanticCustomError("bad_value", "{problem}", said)


WarehouseName = Annotated[
    str, AfterValidator(_warehouse_name), AfterValidator(_held_by_the_database)
]


# ---------------------------------------------------------------- package.yml
class Fill(StrictShape):  # package.yml, fill:
    empty_periods: Literal["none", "zero"] = "none"
    snapshot_gaps: Gaps = "none"


class Loads(StrictShape):  # package.yml, loads:
    """The warehouse table that says which days each model's table holds: one row per table."""

    table: WarehouseName  # a table or a view
    name: ColumnName  # the column that holds a model's `table:`, as the model writes it
    from_: ColumnName | None = Field(default=None, alias="from")  # DATE: the first covered day
    through: ColumnName  # DATE: the last complete day


class Connection(RootModel[dict[str, str | int | bool]]):
    """package.yml, connection:, and the connection= argument.
    A map from option name to value. Which names are accepted depends on the warehouse,
    so its keys are checked by a validator against that warehouse's option list, not by fields.
    The argument takes the same keys as package.yml's map and, only in the argument, a literal
    value for each secret: for every <name>_env key it also accepts <name> (password, token, ...).
    The refusal of a secret written as a value belongs to package.yml only (on PackageFile):
    the connection= argument may carry one, such as a short-lived token.
    Neither takes schema (the top-level key of package.yml only) or statement_timeout_seconds
    (timeout_s is the one spelling). A relative DuckDB path in package.yml is relative to the
    package folder."""

    model_config = ConfigDict(frozen=True, strict=True)


# The most characters an owner or a label holds: it is copied into every catalog entry and
# every definition a reply lists.
METADATA_TEXT_LENGTH = 200


def valid_metadata_text(value: str) -> bool:
    return bool(value.strip()) and value.isprintable() and len(value) <= METADATA_TEXT_LENGTH


def _metadata_text(value: str, info: ValidationInfo) -> str:
    if not valid_metadata_text(value):
        raise PydanticCustomError(
            "bad_value",
            "{problem}",
            {
                "problem": (
                    f"{info.field_name} must contain nonblank, printable text of at most "
                    f"{METADATA_TEXT_LENGTH} characters."
                ),
                "fix": "write a short string on one line, or omit the field",
            },
        )
    return value


MetadataText = Annotated[str, AfterValidator(_metadata_text)]


class OwnerFields(StrictShape):
    business_owner: MetadataText | None = None
    technical_owner: MetadataText | None = None


@cache
def _iana_zones() -> dict[str, str]:
    """Each zone of the IANA list, aliases included, by its name in lower case."""
    return {name.lower(): name for name in zoneinfo.available_timezones()}


class PackageFile(OwnerFields):  # package.yml
    package: Name | None = None  # default: the folder's name
    warehouse: Warehouse
    schema_: WarehouseName = Field(alias="schema")  # a name
    timezone: str = "UTC"  # validator: an IANA zone, else bad_value
    week_start: Literal["monday", "sunday"] = "monday"
    connection: Connection | None = (
        None  # validator: keys against warehouse; a secret as a value is
    )
    # unknown_key, its fix naming <key>_env
    fill: Fill = Fill()
    loads: Loads | None = None

    @field_validator("timezone")
    @classmethod
    def _iana_zone(cls, value: str) -> str:
        # Against the list, not by loading the zone: that reads a file, so whether another case
        # loads depends on the machine's file system, and warehouses differ on it too.
        exact = _iana_zones().get(value.lower())
        if exact == value:
            return value
        if exact is None:
            problem = "timezone is not a time zone of the IANA list."
            fix = "write an IANA zone, such as timezone: UTC or timezone: America/Denver"
        else:
            problem = f"timezone is not written as the IANA list writes it: {exact}."
            fix = f"write timezone: {exact}"
        raise PydanticCustomError("bad_value", "{problem}", {"problem": problem, "fix": fix})

    @model_validator(mode="after")
    def _loads_table(self) -> PackageFile:
        # `_held_by_the_database` reads this name too, where the warehouse is not known yet
        if self.loads is not None and names_a_file(self.loads.table, self.warehouse):
            issue = Issue("bad_value", ("loads", "table"), _like_a_file("table"), _A_VIEW)
            _raise("PackageFile", [issue])
        return self

    @model_validator(mode="after")
    def _connection_keys(self) -> PackageFile:
        if self.connection is not None:
            _raise("PackageFile", list(_connection_issues(self.warehouse, self.connection.root)))
        return self


def _connection_issues(warehouse: str, connection: dict[str, str | int | bool]) -> Iterator[Issue]:
    from semantic_rails._arguments import (  # it imports this module
        package_keys,
        takes_value,
        type_words,
    )

    accepted = package_keys(warehouse)
    listed = ", ".join(accepted)
    for key, value in connection.items():
        loc: Loc = ("connection", key)
        if key in accepted:
            if not takes_value(key, value):  # each key takes one type
                yield Issue(
                    "bad_value",
                    loc,
                    f"connection.{key} is not a value of the type it takes.",
                    f"give connection.{key} as {type_words(key)}",
                )
            continue
        if f"{key}_env" in accepted:
            # a secret written as a value: never echoed
            yield Issue(
                "unknown_key",
                loc,
                f"connection.{key} writes a secret's value in package.yml, which never holds one.",
                f"write {key}_env: <the name of the environment variable that holds it>",
            )
            continue
        if is_secret(key):
            # a secret written as a value, on a warehouse that takes no such secret: the fix still
            # names the <key>_env form, and this warehouse's options
            yield Issue(
                "unknown_key",
                loc,
                f"connection.{key} writes a secret's value in package.yml, which never holds one.",
                f"remove {key}: a secret is named by its environment variable, as {key}_env, on a "
                f"warehouse that takes one; {warehouse} takes {listed}",
            )
            continue
        yield Issue(
            "unknown_key",
            loc,
            f"connection.{key} is not a connection option of {warehouse}.",
            f"use the options {warehouse} takes in package.yml: {listed}",
        )


def is_secret(key: str) -> bool:
    """Whether a connection: key written with a value is a secret's value: some warehouse takes
    <key>_env, and none takes <key> plainly."""
    from semantic_rails._arguments import package_keys  # it imports this module

    taken = {k for warehouse in get_args(Warehouse) for k in package_keys(warehouse)}
    return f"{key}_env" in taken and key not in taken


def connection_issues(warehouse: str, connection: dict[Any, Any]) -> list[Issue]:
    """The faults of package.yml's connection: map for a warehouse, as issues."""
    return list(_connection_issues(warehouse, connection))


# ---------------------------------------------------------------- graph.yml
class EntityOptions(StrictShape):  # graph.yml, an entity's options
    disallowed_names: list[str] = []


class LinkLong(StrictShape):  # graph.yml, a link's long form
    model: str
    description: Text | None = None


class GraphFile(StrictShape):  # graph.yml
    entities: list[Name] | dict[Name, EntityOptions] = []
    links: dict[str, str | LinkLong | None] = {}  # missing value infers the model from its keys
    routes: dict[str, str] = {}  # key: "<model> -> <entity>"; value: "through ..." or "as ..."

    @model_validator(mode="after")
    def _graph_lines(self) -> GraphFile:
        issues: list[Issue] = []
        names = list(self.entities) if isinstance(self.entities, dict) else self.entities
        for index, name in enumerate(names):
            if name in RESERVED:
                loc: Loc = (
                    ("entities", name) if isinstance(self.entities, dict) else ("entities", index)
                )
                issues.append(_reserved(name, "an entity", loc, f"{name}_entity"))
        for key in self.links:
            try:
                parse(key, "link_key")
            except GrammarError as fault:
                issues.append(_grammar_issue(fault, ("links", key)))
        for key, value in self.routes.items():
            for text, form in ((key, "route_key"), (value, "route_value")):
                try:
                    parse(text, form)  # type: ignore[arg-type]
                except GrammarError as fault:
                    issues.append(_grammar_issue(fault, ("routes", key)))
        _raise("GraphFile", issues)
        return self


def _reserved(name: str, what: str, loc: Loc, other: str) -> Issue:
    return Issue(
        "reserved_word",
        loc,
        f"{name} is a word of the grammar and cannot be the name of {what}.",
        f"give it another name, such as {other}",
    )


# ---------------------------------------------------------------- a model file
class Snapshot(StrictShape):  # a model's snapshot:
    of: Name | None = None
    every: ColumnName
    gaps: Gaps | None = None


class MeasureLong(OwnerFields):  # a measure's long form
    is_: str = Field(alias="is")  # the one line
    label: MetadataText | None = None
    description: Text | None = None
    internal: bool = False
    allow: list[Operation] | None = None  # narrows only
    gaps: Gaps | None = None  # only on a measure of a snapshot table
    empty: Empty | None = None  # only on a sum, last or first measure
    tags: list[Name] = []  # shown with the measure's catalog entry


class Rollup(StrictShape):  # one entry of a model's rollups:; used by no call in 0.4.0
    grain: Grain
    clock: str
    date: str
    keys: list[str] = []
    dimensions: list[str] = []
    measures: Annotated[dict[Name, str], Field(min_length=1)]


ColumnList = Annotated[list[ColumnName], Field(min_length=1)]


class ModelFile(OwnerFields):  # models/<name>.yml
    table: WarehouseName  # a name
    as_of: dt.date | Literal["loads"] | None = None  # "loads": read from package.yml's loads:
    unique: ColumnList = []
    distinct: ColumnList = []
    derived: dict[Name, str] = {}  # new column -> row value (validator: parse row_value)
    keys: dict[str, str] = {}  # column(s) -> "<kind> <entity>[ as <role>]"; each column of
    # the key is a ColumnName, checked
    # by the key-line validator, since a key may be "a + b"
    clocks: list[str] = []  # a ColumnName, or a borrowed clock <chain>.<ColumnName>
    dimensions: list[ColumnName] = []
    measures: dict[Name, str | MeasureLong] = {}
    snapshot: Snapshot | None = None
    valid: Annotated[list[ColumnName], Field(min_length=2, max_length=2)] | None = None
    shared: bool = False
    rollups: dict[str, Rollup] = {}  # key: the rollup table's own name; used by no call yet
    description: Text | None = None

    @field_validator("as_of", mode="before")
    @classmethod
    def coverage_day(cls, value: object) -> dt.date | Literal["loads"] | None:
        if value is None or type(value) is dt.date:
            return value
        if value == "loads":
            return "loads"
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            try:
                return dt.date.fromisoformat(value)
            except ValueError:
                pass
        raise PydanticCustomError(
            "bad_value",
            "{problem}",
            {
                "problem": "as_of needs a calendar date, or the word loads.",
                "fix": "write the last covered day as YYYY-MM-DD, such as 2026-01-31, or "
                "as_of: loads to read it from the loads: table of package.yml",
            },
        )

    @model_validator(mode="after")
    def _one_file_rules(self, info: ValidationInfo) -> ModelFile:
        _raise("ModelFile", ModelRules(self, _context(info)).run())
        return self


def measure_text(entry: str | MeasureLong) -> str:
    return entry if isinstance(entry, str) else entry.is_


def references_in(node: Any) -> Iterator[Reference]:
    """Every Reference of a row value or a condition, in order."""
    if isinstance(node, Reference):
        yield node
    elif isinstance(node, CallNode):
        for arg in node.args:
            yield from references_in(arg)
    elif isinstance(node, If):
        yield from references_in(node.condition)
        yield from references_in(node.then)
        yield from references_in(node.otherwise)
    elif isinstance(node, Arithmetic):
        yield from references_in(node.left)
        yield from references_in(node.right)
    elif isinstance(node, Negative):
        yield from references_in(node.operand)
    elif isinstance(node, Comparison | InList | IsNull | TextMatch):
        yield node.name
        if isinstance(node, Comparison) and isinstance(node.value, Reference):
            yield node.value
    elif isinstance(node, And | Or):
        for part in node.args:
            yield from references_in(part)
    elif isinstance(node, Not):
        yield from references_in(node.arg)


def columns_read(node: Any) -> list[str]:
    """The one-step names a row value reads, each once, in order."""
    out: dict[str, None] = {}
    for ref in references_in(node):
        if len(ref.steps) == 1:
            out.setdefault(ref.steps[0].name)
    return list(out)


def is_rename(tree: Any) -> bool:
    """A derived value that is only a column name is a rename."""
    return isinstance(tree, Reference) and len(tree.steps) == 1 and not tree.steps[0].any


@dataclass(frozen=True)
class KeyRead:
    raw: str  # the key as written
    columns: tuple[str, ...]
    spec: KeySpec


def _key_in_a_where(target: str, keys: list[KeyRead]) -> str:
    """What a where tests in place of the entity or role that these keys carry."""
    if len(keys) > 1:
        meant = " or ".join(f"{key.raw} (the {key.spec.role})" for key in keys)
        return f"the key of the role meant, in place of {target}: {meant}"
    columns = keys[0].columns
    if len(columns) == 1:
        return f"{columns[0]} in place of {target}"
    present = " and ".join(f"{column} is not null" for column in columns)
    blank = " or ".join(f"{column} is null" for column in columns)
    return (
        f"test each column of the key in place of {target}, such as ({present}) for a row with a "
        f"key, or ({blank}) for a row without one"
    )


class ModelRules:
    """The grammar step of one model file: every one-line string read by the grammar, and the rules
    that read several keys of the file."""

    def __init__(self, model: ModelFile, context: LoadContext) -> None:
        self.m = model
        self.context = context
        self.issues: list[Issue] = []
        self.expressions: dict[str, Any] = {}  # derived names that are expressions -> tree
        self.derived_trees: dict[str, Any] = {}
        self.keys: list[KeyRead] = []
        self.own_clocks: list[str] = []

    def add(self, code: str, loc: Loc, problem: str, fix: str) -> None:
        self.issues.append(Issue(code, loc, problem, fix))

    def run(self) -> list[Issue]:
        self.derived()
        self.key_lines()
        self.clocks()
        self.dimensions()
        if self.m.distinct:
            self.projection()
        self.valid()
        self.snapshot()
        governance = self.measures()
        self.rollups(governance)
        return self.issues

    def projection(self) -> None:
        """Every local value must still be readable from the projected tuple."""
        m = self.m
        if m.measures or m.valid or m.snapshot or m.rollups:
            self.add(
                "bad_value",
                ("distinct",),
                "A distinct lookup cannot have measures, valid, snapshot or rollups.",
                "keep those in a separate model over the original table",
            )
        held = set(m.distinct)
        dialect = dialect_for_warehouse(self.context.warehouse or "")
        names = held if dialect.quoted_identifiers_case_sensitive else {c.lower() for c in held}
        if len(names) != len(m.distinct) or names.intersection(m.derived):
            self.add(
                "bad_value",
                ("distinct",),
                "distinct needs different physical columns.",
                "list each real column once, before applying derived expressions",
            )
        needed = {*m.unique, *m.dimensions, *self.own_clocks}
        for key in self.keys:
            needed.update(key.columns)
        for name, tree in self.derived_trees.items():
            if any(isinstance(node, CallNode) and node.name == "now" for node in _walk(tree)):
                self.add(
                    "bad_value",
                    ("derived", name),
                    "A distinct lookup cannot depend on now().",
                    "use a value determined by the projected columns",
                )
            needed.update(columns_read(tree))
        missing = needed - m.derived.keys() - held
        if missing:
            self.add(
                "bad_value",
                ("distinct",),
                f"distinct leaves out required columns: {', '.join(sorted(missing))}.",
                "include every physical column the model reads",
            )

    # derived:
    def derived(self) -> None:
        for name, text in self.m.derived.items():
            loc: Loc = ("derived", name)
            if name in RESERVED:
                self.issues.append(_reserved(name, "a derived column", loc, f"{name}_value"))
                continue
            try:
                tree = parse(text, "row_value", warehouse=self.context.warehouse)
            except GrammarError as fault:
                self.issues.append(_grammar_issue(fault, loc))
                continue
            self.derived_trees[name] = tree
            if not is_rename(tree):
                self.expressions[name] = tree
        for name, tree in self.derived_trees.items():
            read = [column for column in columns_read(tree) if column in self.m.derived]
            if not read:
                continue
            real = [
                column
                for other in read
                if other in self.derived_trees
                for column in columns_read(self.derived_trees[other])
                if column not in self.m.derived
            ]
            fix = (
                f"read the table's own columns in {name}: {', '.join(dict.fromkeys(real))}"
                if real
                else f"read the table's own columns in {name}, never a derived name"
            )
            self.add(
                "derived_reads_derived",
                ("derived", name),
                f"{name} reads the derived column {', '.join(read)}; a derived value reads real columns only.",
                fix,
            )

    def real_column_hint(self, name: str) -> str:
        tree = self.expressions.get(name)
        read = (
            [c for c in columns_read(tree) if c not in self.m.derived] if tree is not None else []
        )
        return (
            f"a real column, such as {', '.join(read)}, which {name} reads"
            if read
            else "a real column"
        )

    # keys:
    def key_lines(self) -> None:
        if len(set(self.m.unique)) != len(self.m.unique):
            self.add(
                "bad_key_line",
                ("unique",),
                "The row key repeats a column.",
                "list each column once",
            )
        for raw, value in self.m.keys.items():
            loc: Loc = ("keys", raw)
            try:
                columns = parse(raw, "key_columns", warehouse=self.context.warehouse)
                spec = parse(value, "key_line")
            except GrammarError as fault:
                self.issues.append(_grammar_issue(fault, loc))
                continue
            assert isinstance(columns, tuple) and isinstance(spec, KeySpec)
            if spec.kind == "primary" and spec.role is not None:
                self.add(
                    "role_on_primary",
                    loc,
                    f"{raw} is a primary key with the role {spec.role}; a role is never on a primary key.",
                    f"{raw}: primary {spec.entity}; or {raw}: foreign {spec.entity} as {spec.role}; "
                    f"or {raw}: unique {spec.entity} as {spec.role}",
                )
                continue
            self.keys.append(KeyRead(raw, columns, spec))
        plain: dict[str, KeyRead] = {}
        for key in self.keys:
            if key.spec.role is not None:
                continue
            first = plain.get(key.spec.entity)
            if first is None:
                plain[key.spec.entity] = key
                continue
            self.add(
                "two_plain_keys",
                ("keys", key.raw),
                f"{key.raw} is a second plain key of {key.spec.entity} in this table, beside {first.raw}.",
                f"{key.raw}: {key.spec.kind} {key.spec.entity} as <role>, a role naming what this key means",
            )
        if self.m.valid is not None:
            for key in self.keys:
                if key.spec.kind == "primary":
                    self.add(
                        "primary_with_valid",
                        ("valid",),
                        f"{key.raw} is a primary key on a table with valid:, whose rows are versions.",
                        f"{key.raw}: unique {key.spec.entity}",
                    )

    def plain_entities(self) -> list[str]:
        return list(dict.fromkeys(k.spec.entity for k in self.keys if k.spec.role is None))

    # clocks:
    def clocks(self) -> None:
        for index, clock in enumerate(self.m.clocks):
            loc: Loc = ("clocks", index)
            if "." in clock or "(" in clock:
                try:
                    ref = parse(clock, "reference")
                except GrammarError as fault:
                    self.issues.append(_grammar_issue(fault, loc))
                    continue
                assert isinstance(ref, Reference)
                if any(step.any for step in ref.steps) or not _COLUMN.fullmatch(ref.steps[-1].name):
                    self.add(
                        "bad_value",
                        loc,
                        f"{clock} is not a clock: a column, or a chain to an entity and its clock.",
                        "write a column, such as sent_at, or <entity>.<clock>, such as order.ordered_at",
                    )
                continue
            if not _COLUMN.fullmatch(clock):
                self.add(
                    "bad_value",
                    loc,
                    "A clock is not a column name.",
                    "write a column, such as sent_at, or <entity>.<clock>, such as order.ordered_at",
                )
            elif clock in RESERVED:
                quoted = clock.upper() if self.context.warehouse == "snowflake" else clock
                self.add(
                    "reserved_word",
                    loc,
                    f"{clock} is a word of the grammar and cannot be listed as a clock.",
                    f"give the column another name first: derived: {{{clock}_at: '\"{quoted}\"'}}, "
                    f"and list {clock}_at",
                )
            elif clock in self.expressions:
                self.add(
                    "derived_not_allowed_here",
                    loc,
                    f"{clock} is a derived expression; a clock is a real column of the table.",
                    f"list {self.real_column_hint(clock)}, or build a view",
                )
            else:
                self.own_clocks.append(clock)

    def dimensions(self) -> None:
        for index, column in enumerate(self.m.dimensions):
            if column in RESERVED:
                quoted = column.upper() if self.context.warehouse == "snowflake" else column
                self.add(
                    "reserved_word",
                    ("dimensions", index),
                    f"{column} is a word of the grammar and cannot be listed as a dimension.",
                    f"give the column another name first: derived: {{{column}_value: '\"{quoted}\"'}}, "
                    f"and list {column}_value",
                )

    def valid(self) -> None:
        for index, column in enumerate(self.m.valid or []):
            if column in self.expressions:
                self.add(
                    "derived_not_allowed_here",
                    ("valid", index),
                    f"{column} is a derived expression; valid: lists real columns.",
                    f"list {self.real_column_hint(column)}, or build a view",
                )

    def snapshot(self) -> None:
        snapshot = self.m.snapshot
        if snapshot is None:
            return
        plain = self.plain_entities()
        # with no key line read, the plain keys are not known
        if snapshot.of is not None and (self.keys or not self.m.keys) and snapshot.of not in plain:
            self.add(
                "snapshot_of_not_held",
                ("snapshot", "of"),
                f"snapshot.of names {snapshot.of}, which this table holds no plain key of.",
                f"of: one of the entities this table holds a plain key of: {', '.join(plain) or 'none'}",
            )
        for key in self.keys:
            if key.spec.entity == snapshot.of and key.spec.role is None and len(key.columns) > 1:
                self.add(
                    "snapshot_composite_key",
                    ("snapshot", "of"),
                    f"Snapshot member {snapshot.of} uses the composite key {key.raw}.",
                    "use one column that uniquely identifies each member as the snapshot entity key",
                )
        clocks = ", ".join(self.own_clocks) or "none; list one under clocks:"
        if snapshot.every in self.expressions:
            self.add(
                "derived_not_allowed_here",
                ("snapshot", "every"),
                f"snapshot.every names the derived expression {snapshot.every}; it is a real column.",
                f"every: one of this table's own clocks: {clocks}",
            )
        elif snapshot.every not in self.own_clocks:
            self.add(
                "snapshot_every_not_clock",
                ("snapshot", "every"),
                f"snapshot.every names {snapshot.every}, which this table's clocks: do not list.",
                f"every: one of this table's own clocks: {clocks}",
            )

    # measures:
    def measures(self) -> dict[str, str]:
        governance: dict[str, str] = {}
        has_primary = any(k.spec.kind == "primary" for k in self.keys)
        snapshot = self.m.snapshot
        clock_names = list(self.m.clocks)
        for name, entry in self.m.measures.items():
            loc: Loc = ("measures", name)
            if name in RESERVED:
                self.issues.append(_reserved(name, "a measure", loc, f"{name}_count"))
                continue
            # the measure line's own faults sit on the line that writes it: is: in the long form
            at: Loc = (*loc, "is") if isinstance(entry, MeasureLong) else loc
            try:
                line = parse(measure_text(entry), "measure_line", warehouse=self.context.warehouse)
            except GrammarError as fault:
                self.issues.append(_grammar_issue(fault, at))
                continue
            assert isinstance(line, MeasureLine)
            allow = entry.allow if isinstance(entry, MeasureLong) else None
            try:
                measure_class = classify_measure(
                    line,
                    on_snapshot=snapshot is not None,
                    has_primary_key=has_primary,
                    allow=allow,
                    derived=self.derived_trees,
                    clocks=clock_names,
                ).measure_class
                governance[name] = measure_class
            except GrammarError as fault:
                self.issues.append(self.classify_issue(name, line, fault, at))
            if isinstance(entry, MeasureLong) and entry.gaps is not None and snapshot is None:
                self.add(
                    "gaps_not_snapshot",
                    (*loc, "gaps"),
                    f"{name} sets gaps:, which is only for a measure of a snapshot table.",
                    "remove gaps:",
                )
            summable = line.function in ("sum", "last", "first")
            if isinstance(entry, MeasureLong) and entry.empty is not None and not summable:
                reads = "0" if line.function.startswith("count") else "blank"
                self.add(
                    "empty_not_summable",
                    (*loc, "empty"),
                    f"{name} sets empty:, which is only for a sum(), last() or first() measure; "
                    f"{line.function}() always reads {reads} where no row matched.",
                    "remove empty:",
                )
            if line.by is not None:
                pinned = print_tree(line.by)
                if pinned not in clock_names:
                    self.add(
                        "unknown_clock",
                        at,
                        f"{name} is pinned by {pinned}, which this table's clocks: do not list.",
                        f"by one of this table's clocks: {', '.join(clock_names) or 'none; list one under clocks:'}",
                    )
            for ref in references_in(line.where):
                if len(ref.steps) > 1 or any(step.any for step in ref.steps):
                    self.add(
                        "measure_where_reads_other_table",
                        at,
                        f"The where of {name} reads {print_tree(ref)}, which is not a column of this table.",
                        "a measure's where reads this table's columns only; filter on another table with a "
                        "for entry, in a call or in a metric's for:, such as for: [<entity> with "
                        "(<measure> where ...) > 0]",
                    )
                    break
            self.where_names_entity(name, at, line)
            if line.function == "count_distinct" and isinstance(line.argument, Reference):
                self.count_distinct(name, at, line.argument)
        return governance

    def where_names_entity(self, name: str, loc: Loc, line: MeasureLine) -> None:
        """A measure's where reads columns, so the name of an entity or a role this table holds a
        key of is refused, unless the file also names a column that way, whatever its case."""
        m = self.m
        if len(self.derived_trees) < len(m.derived):
            return  # a derived line that could not be read may name the column
        listed = [*m.dimensions, *m.derived, *m.clocks, *m.unique, *(m.valid or [])]
        listed += [column for key in self.keys for column in key.columns]
        listed += [column for tree in self.derived_trees.values() for column in columns_read(tree)]
        columns = {column.lower() for column in listed}
        for target in columns_read(line.where):
            if target.lower() in columns:
                continue
            roles = [key for key in self.keys if key.spec.role == target]
            held = roles or [key for key in self.keys if key.spec.entity == target]
            if not held:
                continue
            plain = [key for key in held if key.spec.role is None]
            self.add(
                "measure_where_names_entity",
                loc,
                f"The where of {name} names the {'role' if roles else 'entity'} {target}; it reads "
                "columns of this table only.",
                f"{_key_in_a_where(target, plain or held)}; or, if the table has a column {target}, "
                "list it under dimensions:",
            )

    def classify_issue(self, name: str, line: MeasureLine, fault: GrammarError, at: Loc) -> Issue:
        loc: Loc = ("measures", name)
        argument = print_tree(line.argument) if line.argument is not None else ""
        unit = f" as {line.unit}" if line.unit else ""
        of = self.m.snapshot.of if self.m.snapshot is not None else None
        if fault.code == "snapshot_sum":
            return Issue(fault.code, at, fault.problem, f"{name}: last({argument}){unit}")
        if fault.code == "snapshot_bare_statistic":
            fix = (
                f"{name}: last({argument}){unit}, or {name}: first({argument}){unit}; for an average, "
                f"a metric avg({name} per day)" + (f" or avg({name} per {of})" if of else "")
            )
            return Issue(fault.code, at, fault.problem, fix)
        if fault.code == "snapshot_count":
            fix = (
                f"{name}: count_distinct({of})"
                if of
                else "read the level with first(column) or last(column)"
            )
            return Issue(fault.code, at, fault.problem, fix)
        if fault.code == "allow_cannot_widen":
            return Issue(fault.code, (*loc, "allow"), fault.problem, fault.fix)
        return _grammar_issue(fault, at)

    def count_distinct(self, name: str, loc: Loc, argument: Reference) -> None:
        disallowed = dict(self.context.disallowed)
        for step in argument.steps:
            entity = disallowed.get(step.name.lower())
            if entity is not None and step.name != entity:
                self.add(
                    "disallowed_name",
                    loc,
                    f"{name} counts {step.name}, which graph.yml disallows as a name of the entity "
                    f"{entity}.",
                    f"{name}: count_distinct({print_tree(argument).replace(step.name, entity, 1)})",
                )
                return
        if len(argument.steps) != 1:
            return  # a chain: a prefix pins the way
        target = argument.steps[0].name
        carried = [key.spec.role or key.spec.entity for key in self.keys if target in key.columns]
        if target in carried:
            return  # the column has the name of what it carries, which is what the line counts
        if carried:
            self.add(
                "count_distinct_key_column",
                loc,
                f"{name} counts the key column {target}; a distinct count names the entity it carries.",
                f"{name}: count_distinct({carried[0]})",
            )
            return
        if target in self.m.dimensions or target in self.m.derived:
            return
        roles = {k.spec.role for k in self.keys if k.spec.role} | set(self.context.roles)
        if self.context.entities is None or target in self.context.entities or target in roles:
            return
        self.add(
            "count_distinct_undeclared_column",
            loc,
            f"{name} counts {target}, which is not a dimension of this table, nor an entity or a role.",
            f"list {target} under dimensions: of this table, or name the entity to count: "
            "count_distinct(<entity>)",
        )

    # rollups: (read and checked; no call uses one in 0.4.0)
    def rollups(self, governance: dict[str, str]) -> None:
        key_columns = [column for key in self.keys for column in key.columns]
        for rollup, entry in self.m.rollups.items():
            loc: Loc = ("rollups", rollup)
            if entry.clock not in self.own_clocks:
                self.add(
                    "unknown_clock",
                    (*loc, "clock"),
                    f"The rollup {rollup} is dated by {entry.clock}, which this table's clocks: do not list.",
                    f"clock: one of this table's clocks: {', '.join(self.own_clocks) or 'none'}",
                )
            for index, column in enumerate(entry.keys):
                if column in self.expressions:
                    self.add(
                        "derived_not_allowed_here",
                        (*loc, "keys", index),
                        f"The rollup {rollup} keys on the derived expression {column}.",
                        "a real key column of this table, or a view",
                    )
                elif column not in key_columns:
                    self.add(
                        "rollup_not_in_model",
                        (*loc, "keys", index),
                        f"The rollup {rollup} keys on {column}, which is not a key column of this model.",
                        f"keys: from this model's key columns: {', '.join(key_columns) or 'none'}",
                    )
            for index, column in enumerate(entry.dimensions):
                if column in self.expressions:
                    self.add(
                        "derived_not_allowed_here",
                        (*loc, "dimensions", index),
                        f"The rollup {rollup} lists the derived expression {column}.",
                        "a real column of this table, or a view",
                    )
                elif column not in self.m.dimensions:
                    self.add(
                        "rollup_not_in_model",
                        (*loc, "dimensions", index),
                        f"The rollup {rollup} lists {column}, which is not a dimension of this model.",
                        f"dimensions: from this model's dimensions: {', '.join(self.m.dimensions) or 'none'}",
                    )
            for measure in entry.measures:
                if measure not in self.m.measures:
                    self.add(
                        "rollup_not_in_model",
                        (*loc, "measures", measure),
                        f"The rollup {rollup} stores {measure}, which is not a measure of this model.",
                        f"measures: from this model's measures: {', '.join(self.m.measures) or 'none'}",
                    )
                elif governance.get(measure) not in (None, "event_count", "additive_flow"):
                    self.add(
                        "rollup_measure_not_summable",
                        (*loc, "measures", measure),
                        f"The rollup {rollup} stores {measure}, a {governance[measure]} measure; a rollup "
                        "stores event counts and additive flows only.",
                        f"remove {measure} from the rollup; it is {governance[measure]}",
                    )


# ---------------------------------------------------------------- a metrics file
class MetricLong(OwnerFields):  # a metric's long form
    is_: str = Field(alias="is")
    label: MetadataText | None = None
    description: Text | None = None
    internal: bool = False
    for_: list[str] = Field(default=[], alias="for")
    tags: list[Name] = []  # shown with the metric's catalog entry


class MetricsFile(RootModel[dict[Name, str | MetricLong]]):
    """metrics/*.yml: a map from metric name to a one-line formula or a long form. No header line."""

    model_config = ConfigDict(frozen=True, strict=True)

    @model_validator(mode="before")
    @classmethod
    def _no_header(cls, data: Any) -> Any:
        if (
            isinstance(data, dict)
            and isinstance(data.get("metrics"), dict)
            and "is" not in data["metrics"]
        ):
            _raise(
                "MetricsFile",
                [
                    Issue(
                        "bad_value",
                        ("metrics",),
                        "The file starts with a metrics: header line; a metrics file has none.",
                        "write each metric at the top level of the file, such as "
                        "delivery_rate: emails_delivered / emails_sent as percent",
                    )
                ],
            )
        return data

    @model_validator(mode="after")
    def _metric_lines(self, info: ValidationInfo) -> MetricsFile:
        warehouse = _context(info).warehouse
        issues: list[Issue] = []
        for name, entry in self.root.items():
            loc: Loc = (name,)
            if name in RESERVED:
                issues.append(_reserved(name, "a metric", loc, f"{name}_value"))
                continue
            text = entry if isinstance(entry, str) else entry.is_
            try:
                parse(text, "metric_line", warehouse=warehouse)
            except GrammarError as fault:
                at = loc if isinstance(entry, str) else (name, "is")
                whole = _WHOLE_DISTINCT.fullmatch(text.strip())
                if fault.code == "unknown_function" and whole:
                    # the fix is the measure line to write in the model
                    issues.append(
                        Issue(
                            fault.code,
                            at,
                            fault.problem,
                            f"write the measure line {name}: count_distinct({whole.group(1).strip()})"
                            f"{' as ' + whole.group(2).split()[-1] if whole.group(2) else ''} "
                            "under measures: in the model whose table holds "
                            f"{whole.group(1).strip()}, and remove this metric",
                        )
                    )
                else:
                    issues.append(_grammar_issue(fault, at))
            if isinstance(entry, MetricLong):
                for index, written in enumerate(entry.for_):
                    try:
                        parse(written, "for_entry", warehouse=warehouse)
                    except GrammarError as fault:
                        issues.append(_grammar_issue(fault, (name, "for", index)))
        _raise("MetricsFile", issues)
        return self
