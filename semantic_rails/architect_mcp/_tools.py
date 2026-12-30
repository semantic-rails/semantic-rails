"""The Architect MCP's nine tools, for package authors.

Implements the nine tools and what each calls, the operator's `--counts-only`, `--timeout-s`
and `--query-tag` (which no tool takes), and the profiling tools' parameters and bounds, with these
budgets:

- All replies are text. The guide is shipped text. Inventory and candidate link checks read
  the warehouse through the profiler. Other tools use the package functions.
- `write_files` writes in one transaction, then loads the whole package and replies with every
  finding in at most 1,000 characters, errors first; nothing it wrote is echoed.
- `create_project` writes the starter package, `package.yml` and a `graph.yml` with no entities,
  then a static check; with `from_dbt` it also replies with what it read from the dbt project and
  writes no model file, within 4,000 characters.
  `project`, `warehouse` and `schema` are required: `package.yml` needs both.
- `query` is the Query server's `query`, in text, with the same optional `include`; a failed
  preview always shows the compiled SQL and the warehouse's own error.
- Every tool but `query` refuses a key it does not take (a key is never
  accepted and ignored); `query` holds a call to its `project` and `include`
  only and hands the rest to `query()`, which refuses an unknown key with its fix. A
  parameter sent as null is left out.
- The operator's `--timeout-s` bounds `list_tables`, `solve_links`, `profile_table` (per call) and `check` (per
  item) as well as `query`, 30 seconds when it is not given; `query` has no
  bound then.
- Every tool's DuckDB connections have the operator's `--duckdb-memory-limit`, 1 GB when it is not
  given, and a private folder to spill to, as the Query server's have (`Managed`).
- No reply points at `--json`: `list_tables` and `profile_table` reply
  within 1,000 characters by default. A key inventory pages by table. `list_tables(table=...)`
  names every column with its type within 4,000, `profile_table` takes `columns` and otherwise
  names the columns it could not show; `check`, `project_status` and a write reply show the
  errors first and say how many findings are not shown (`_replies`).
- Not offered in 0.4.0: comparison with a base revision and package tests in `check`; `tests/`
  files in `write_files`; the Streamable HTTP transport.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from semantic_rails import (
    ArgumentInvalid,
    CheckReport,
    Profile,
    check_package,
    load_package,
    profile,
    query,
)
from semantic_rails._connection_adapters import SharedFiles
from semantic_rails._connection_deadline import Managed, deadline_scope
from semantic_rails.query_mcp._serve import Refused, Repeats, Reply, Tool, shown, text_of
from semantic_rails.query_mcp._tools import CALL_PROPERTIES, INCLUDE, repeat_refused

from ._cards import START, TOPICS
from ._dbt import DbtUnreadable, package_home, read_dbt
from ._files import (
    PathRefused,
    descriptions,
    holds_package_files,
    inside,
    package_files,
    project_folder,
    read_files,
    write_transaction,
)
from ._links import Coverage, gap_reply, inventory, scoped_links
from ._replies import (
    CHECK_BUDGET,
    PROFILE_BUDGET,
    bounded,
    check_reply,
    create_reply,
    listing_reply,
    narrowed,
    not_in_schema,
    profile_reply,
    scrubbed,
    table_reply,
    write_reply,
)

INSTRUCTIONS = (
    "Build a semantic package in YAML, without SQL. Start with guide. After create_project, "
    "use list_tables(keys_only=true) and solve_links for all plausible entity groups. "
    "Review, write_files, then check with project alone. Revisit gaps before testing with query. "
    "project is the package folder relative to the workspace."
)


WAREHOUSES = [
    "duckdb",
    "snowflake",
    "postgres",
    "bigquery",
    "databricks",
    "motherduck",
    "ducklake",
    "athena",
    "clickhouse",
]
CHECKS = [
    "columns_exist",
    "key_types",
    "key_unique",
    "link_orphans",
    "key_orphans",
    "route_divergence",
    "snapshot_grain",
    "snapshot_gaps",
    "valid_overlaps",
    "load_dates",
]
DEFAULT_BOUND_S = 30.0  # a profile's or a check item's bound with no --timeout-s
_NAME = re.compile(r"[a-z][a-z0-9_]*")
# A connection key that names a secret: written as a value it is a load error,
# so create_project refuses it before anything is written.
_SECRET = re.compile(r"password|passphrase|secret|token|private_key|api_key|credential")


@dataclass(frozen=True)
class Operator:
    """What the operator set at start: never an agent's."""

    workspace: Path
    counts_only: bool
    timeout_s: float | None
    query_tag: str | None
    duckdb_limit: int = 10**9
    files: SharedFiles = field(default_factory=SharedFiles, repr=False, compare=False)

    @property
    def bound_s(self) -> float:
        """The bound of a profile (per call) and of a check (per item): `--timeout-s`, else 30
        seconds."""
        return self.timeout_s if self.timeout_s is not None else DEFAULT_BOUND_S


PROJECT = {"type": "string", "description": "The package folder, relative to the workspace"}
_TEXT = {"type": "string"}
_PATHS = {"type": "array", "items": _TEXT}
_SCAN = {
    "full": {"type": "boolean", "description": "Read whole tables above max_rows; default false"},
    "counts_only": {"type": "boolean", "description": "Counts only, no values; default false"},
    "max_rows": {"type": "integer", "minimum": 1, "description": "Rows read before sampling"},
}
_COLUMNS = {**_PATHS, "description": "Profile and show only these columns"}


def show_report(report: CheckReport) -> str:
    """A package that does not load, as this server shows it to its author (the
    errors first, never a pointer at `--json`)."""
    return check_reply(report, again="call project_status again")


def tools(operator: Operator) -> list[Tool]:
    """The nine tools of the Architect MCP."""
    workspace = operator.workspace
    history: dict[Path, Coverage] = {}

    def counts_only(arguments: dict[str, Any]) -> bool:
        """Forced on by the operator's `--counts-only`."""
        return operator.counts_only or bool(arguments.get("counts_only", False))

    def run_guide(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        topic = arguments.get("topic")
        return Reply(START if topic is None else TOPICS[topic])

    def run_create_project(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        project = arguments["project"]
        warehouse, schema = arguments["warehouse"], arguments["schema"]
        connection = arguments.get("connection") or {}
        try:
            folder = project_folder(workspace, project, must_exist=False, new=True)
            dbt = (
                read_dbt(
                    inside(workspace, arguments["from_dbt"], "from_dbt"),
                    package_home(warehouse, schema, connection),
                )
                if arguments.get("from_dbt")
                else None
            )
        except (PathRefused, DbtUnreadable) as problem:
            return Reply(str(problem), is_error=True)
        if holds_package_files(folder):
            return Reply(
                f"{shown(project)} already holds package files; read them with project_status "
                "and change them with write_files.",
                is_error=True,
            )
        secrets = sorted(
            key
            for key in connection
            if _SECRET.search(key.lower()) and not key.endswith(("_env", "_file"))
        )
        if secrets:
            return Reply(
                f"connection.{shown(secrets[0])} is a secret, which package.yml never holds as a "
                f"value; name the environment variable that holds it: {shown(secrets[0])}_env. "
                "Nothing was written.",
                is_error=True,
            )
        name = folder.name
        package: dict[str, Any] = {"package": name} if _NAME.fullmatch(name) else {}
        package.update({"warehouse": warehouse, "schema": schema})
        if connection:
            package["connection"] = connection
        files = [
            {"path": "package.yml", "text": yaml.safe_dump(package, sort_keys=False)},
            {"path": "graph.yml", "text": "entities: []\n"},
        ]
        try:
            write_transaction(folder, files, [])
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        report = check_package(folder, live=False)
        head = f"Wrote package.yml and graph.yml in {shown(project)}."
        note = _manifest_note(dbt, warehouse)
        return Reply(create_reply(head, report, dbt, note, schema))

    def run_project_status(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        try:
            folder = project_folder(workspace, arguments["project"])
            texts = read_files(folder, arguments.get("read", []))
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        files = package_files(folder)
        lines = [f"{arguments['project']}: {len(files)} files: {', '.join(files)}."]
        report = check_package(folder, live=False)
        # the file list and the check share the check's bound, so the reply stays near 2,000
        budget = max(CHECK_BUDGET - len(lines[0]) - 1, CHECK_BUDGET // 2)
        lines.append(check_reply(report, again="call project_status again", budget=budget))
        notes = descriptions(folder)
        if notes:
            lines.append("Descriptions:\n" + "\n".join(f"  {note}" for note in notes))
        for path, text in texts:
            lines.append(f"--- {path}\n{text.rstrip()}")
        return Reply("\n".join(lines))

    def run_write_files(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        files, delete = arguments.get("files", []), arguments.get("delete", [])
        if not files and not delete:
            return Reply("Send files to write or paths to delete.", is_error=True)
        # A folder whose package.yml is gone takes one back in a write.
        writes_package = any(entry["path"].strip() == "package.yml" for entry in files)
        try:
            folder = project_folder(workspace, arguments["project"], must_exist=not writes_package)
            if not folder.is_dir():
                raise PathRefused(
                    f"project {shown(arguments['project'])} is not a folder; create it with "
                    "create_project."
                )
            done = write_transaction(folder, files, delete)
        except PathRefused as problem:
            return Reply(f"Nothing was written: {problem}", is_error=True)
        report = check_package(folder, live=False)
        head = f"Wrote {done.written} files, deleted {done.deleted}."
        return Reply(write_reply(head, report))

    def run_list_tables(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        try:
            folder = project_folder(workspace, arguments["project"])
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        if arguments.get("keys_only"):
            if "table" in arguments:
                return Reply("Use keys_only without table.", is_error=True)
            return inventory(folder, arguments, operator.bound_s, solve=False)
        if "offset" in arguments:
            return Reply("Use offset with keys_only.", is_error=True)
        listing = profile_of(folder, timeout_s=operator.bound_s)
        table = arguments.get("table")
        if table is None or listing.tables is None:
            return Reply(listing_reply(listing))
        kept = [entry for entry in listing.tables if entry.name == table]
        if not kept:
            return Reply(not_in_schema(table, listing, shown(table)), is_error=True)
        return Reply(table_reply(listing.model_copy(update={"tables": kept})))

    def run_solve_links(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        try:
            folder = project_folder(workspace, arguments["project"])
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        return inventory(folder, arguments, operator.bound_s, solve=True, history=history)

    def run_profile_table(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        try:
            folder = project_folder(workspace, arguments["project"])
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        table = arguments["table"]
        found = profile_of(
            folder,
            table,
            full=arguments.get("full", False),
            counts_only=counts_only(arguments),
            max_rows=arguments.get("max_rows", 1_000_000),
            timeout_s=operator.bound_s,
        )
        if found.status == "failed":  # a table the schema does not hold
            listing = profile_of(folder, timeout_s=operator.bound_s)
            if listing.tables is not None and table not in [e.name for e in listing.tables]:
                return Reply(not_in_schema(table, listing, shown(table)), is_error=True)
        asked = arguments.get("columns")  # an empty list asks for no narrowing: left out
        if asked and found.columns is not None:
            held = [column.name for column in found.columns]
            unknown = [name for name in asked if name not in held]
            if unknown:
                return Reply(
                    not_a_column(unknown, held, shown(table), found.schema_), is_error=True
                )
            found = narrowed(found, asked)
        return Reply(profile_reply(found))

    def run_check(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        refused = repeat_refused(repeats, typed=False)
        if refused is not None:
            return refused
        try:
            folder = project_folder(workspace, arguments["project"])
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        discover = arguments.get("suggest_links", False)
        if (
            not discover
            and {"source_column", "suggestion_pair_limit", "suggestion_offset"} & arguments.keys()
        ):
            return Reply(
                "Omit suggestion options for automatic scoped checks. Set suggest_links to true for custom probes.",
                is_error=True,
            )
        report = check_package(
            folder,
            only=arguments.get("only"),
            suggest_links=arguments.get("suggestion_pair_limit", discover),
            source_column=arguments.get("source_column"),
            models=arguments.get("models"),
            full=arguments.get("full", False),
            counts_only=counts_only(arguments),
            max_rows=arguments.get("max_rows", 1_000_000),
            timeout_s=operator.bound_s,
        )
        if not {"only", "models", "suggest_links"} & arguments.keys():
            report = scoped_links(folder, report, operator.bound_s, arguments)
        # Names come from the static report, even when optional warehouse probes are off.
        gap = ""
        reach = report.static.reachability
        if reach and not {"only", "models"} & arguments.keys():
            names = sorted(set(reach.isolated_models + reach.entityless_models))
            if names:
                gap = "\n" + gap_reply(folder, names, history.get(folder))
        return Reply(
            check_reply(
                report,
                again="call check again, or narrow it with only or models",
                suggestion_offset=arguments.get("suggestion_offset", 0),
                budget=CHECK_BUDGET - len(gap),
            )
            + gap
        )

    def run_query(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
        try:
            folder = project_folder(workspace, arguments["project"])
        except PathRefused as problem:
            return Reply(str(problem), is_error=True)
        twice = [key for key in ("project", "include") if repeats and key in repeats.places]
        if twice:
            return Reply(f"{', '.join(twice)} is sent twice; send it once.", is_error=True)
        own = ("project", "include")
        call: Any = (
            {key: value for key, value in arguments.items() if key not in own}
            if repeats is None
            else repeats.text(leave_out=own)
        )
        result = query(
            load_package(folder),
            call,
            timeout_s=operator.timeout_s,
            query_tag=operator.query_tag,
        )
        include = set(arguments.get("include", []))
        if result.verdict == "failed":  # the SQL beside the warehouse's own error
            include.add("sql")
        return Reply(text_of(result, sorted(include)))

    return finished(
        [
            Tool(
                "guide",
                "How to write a package: guide() gives the start card and the loop; "
                "guide(topic) one topic in full, with examples that load.",
                {
                    "type": "object",
                    "properties": {"topic": {"enum": list(TOPICS)}},
                    "additionalProperties": False,
                },
                run_guide,
            ),
            Tool(
                "create_project",
                "Writes package.yml and an empty graph.yml, then checks them; "
                "from_dbt (a manifest.json) also lists each dbt model's table, columns and tests. "
                "postgres connection: host_env, port, database, user_env, password_env "
                '(all: guide("files")). '
                "Without one, list_tables, profile_table and check read nothing.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "warehouse": {"enum": WAREHOUSES},
                        "schema": {**_TEXT, "description": "The warehouse schema of the tables"},
                        "connection": {
                            "type": "object",
                            "additionalProperties": {"type": ["string", "integer", "boolean"]},
                            "description": "Options that are not secret; a secret as <name>_env",
                        },
                        "from_dbt": {**_TEXT, "description": "Path to a dbt target/manifest.json"},
                    },
                    "required": ["project", "warehouse", "schema"],
                    "additionalProperties": False,
                },
                run_create_project,
            ),
            Tool(
                "project_status",
                "The package's files, revision and every load finding, with each model's and "
                "link's description; read returns the text of the files named.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "read": {**_PATHS, "description": "Files to return: models/users.yml"},
                    },
                    "required": ["project"],
                    "additionalProperties": False,
                },
                run_project_status,
            ),
            Tool(
                "write_files",
                "Write, replace or delete package files in one go (whole files), then load the "
                "package and list every finding with its file, line and fix.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "files": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "path": {
                                        **_TEXT,
                                        "description": "models/<name>.yml and the like",
                                    },
                                    "text": {**_TEXT, "description": "The whole file"},
                                },
                                "required": ["path", "text"],
                                "additionalProperties": False,
                            },
                        },
                        "delete": {**_PATHS, "description": "Files to remove"},
                    },
                    "required": ["project"],
                    "additionalProperties": False,
                },
                run_write_files,
            ),
            Tool(
                "list_tables",
                "Use keys_only for a schema-wide key inventory. Otherwise list tables, declared keys "
                "and column types, from the warehouse's catalog; table gives one table's every "
                "column and type.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "table": _TEXT,
                        "keys_only": {
                            "type": "boolean",
                            "description": "List candidate keys, dates, types and available row counts across the schema",
                        },
                        "offset": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Continue a keys_only inventory at this table offset",
                        },
                    },
                    "required": ["project"],
                    "additionalProperties": False,
                },
                run_list_tables,
            ),
            Tool(
                "solve_links",
                "Check candidate entity keys together, before writing YAML. Report uniqueness, coverage in both directions, fanout, pair cardinality and competing paths. Counts only. Changes no files.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "entities": {
                            "type": "object",
                            "description": "Entity groups, e.g. order: [orders.(shop + id), items.(shop + oid)]",
                            "additionalProperties": {**_PATHS, "minItems": 1},
                        },
                        "candidates": {
                            "type": "array",
                            "description": "Explicit directed pairs, including suspected non-unique targets",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "from": _TEXT,
                                    "from_cols": _PATHS,
                                    "to": _TEXT,
                                    "to_cols": _PATHS,
                                },
                                "required": ["from", "from_cols", "to", "to_cols"],
                                "additionalProperties": False,
                            },
                        },
                        "full": _SCAN["full"],
                        "max_rows": _SCAN["max_rows"],
                    },
                    "required": ["project"],
                    "additionalProperties": False,
                },
                run_solve_links,
            ),
            Tool(
                "profile_table",
                "Profile one table: rows, unique columns, blanks, every value of a column with at "
                "most 8, smallest and largest text, date ranges, and whether it is a snapshot. "
                "columns narrows it to the columns named.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "table": _TEXT,
                        "columns": _COLUMNS,
                        **_SCAN,
                    },
                    "required": ["project", "table"],
                    "additionalProperties": False,
                },
                run_profile_table,
            ),
            Tool(
                "check",
                "Test the files' claims against the rows: keys unique, links and keys without "
                "orphans, routes that agree, snapshot grain and gaps, column types.",
                {
                    "type": "object",
                    "properties": {
                        "project": PROJECT,
                        "only": {"type": "array", "items": {"enum": CHECKS}},
                        "models": {**_PATHS, "description": "Model names; default every model"},
                        "suggest_links": {
                            "type": "boolean",
                            "description": "Probe unbound keys. Default scopes probes to isolated or entityless models.",
                        },
                        "source_column": {
                            "type": "string",
                            "minLength": 1,
                            "description": "Probe only this exact physical source column in the selected models",
                        },
                        "suggestion_pair_limit": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Only with suggest_links=true. Pairs to probe (default 256)",
                        },
                        "suggestion_offset": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Start the advisory candidate list at this offset (default 0)",
                        },
                        **_SCAN,
                    },
                    "required": ["project"],
                    "additionalProperties": False,
                },
                run_check,
            ),
            Tool(
                "query",
                "Ask a question of the package as the Query server answers it, in text: the "
                "verdict, rows and the way used; dry_run and a failed run show the SQL. "
                "guide('query').",
                {
                    "type": "object",
                    "properties": {"project": PROJECT, **CALL_PROPERTIES, "include": INCLUDE},
                    "required": ["project"],
                },
                run_query,
                holds={
                    "type": "object",
                    "properties": {"project": PROJECT, "include": INCLUDE},
                    "required": ["project"],
                },
            ),
        ],
        Managed(operator.duckdb_limit, operator.files),
    )


def profile_of(folder: Path, table: str | None = None, **bounds: Any) -> Profile:
    """`profile`, with a package.yml that cannot be read answered by the package's own findings:
    `profile` raises ValueError for it, which is the author's to fix, not
    an engine fault."""
    try:
        return profile(folder, table, **bounds)
    except ArgumentInvalid:
        raise
    except ValueError:
        report = check_package(folder, live=False)
        if not any(finding.severity == "error" for finding in report.static.findings):
            raise
        raise Refused(show_report(report), "package_invalid") from None


def not_a_column(unknown: list[str], held: list[str], table: str, schema: str) -> str:
    """The reply to `columns` naming a column the table does not hold."""
    names = ", ".join(shown(name) for name in unknown[:3])
    head = f"{table} in {schema} has no column {names}; nothing is shown."
    return scrubbed(table_columns_line(head, held))


def table_columns_line(head: str, held: list[str]) -> str:
    return bounded(head, "Its columns: ", held, "Send columns from these.", PROFILE_BUDGET)


def _manifest_note(dbt: Any, warehouse: str) -> str:
    """What the dbt manifest names, when package.yml was given another warehouse, or a schema that
    none of dbt's tables is in."""
    if dbt is None:
        return ""
    differs = []
    if dbt.warehouse not in (None, warehouse):
        differs.append(f"warehouse {dbt.warehouse}")
    if dbt.schema is not None:
        differs.append(f"schema {dbt.schema}")
    if not differs:
        return ""
    return f"The dbt manifest names {' and '.join(differs)}; package.yml has what was sent."


def finished(tools: list[Tool], managed: Managed) -> list[Tool]:
    """Every tool, run with its DuckDB connections held to the operator's memory ceiling, and its
    reply passed through `scrubbed`: no Architect reply points at `--json`."""

    def wrapped(
        run: Callable[[dict[str, Any], Repeats | None], Reply],
    ) -> Callable[[dict[str, Any], Repeats | None], Reply]:
        def run_managed(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
            with deadline_scope(None, managed):  # the tools set their own time limits
                reply = run(arguments, repeats)
            return replace(reply, text=scrubbed(reply.text))

        return run_managed

    return [replace(tool, run=wrapped(tool.run)) for tool in tools]
