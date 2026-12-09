"""The Architect MCP's eight tools, on the public boundary only.

Implements the eight tools and what each calls, the operator's `--counts-only`, `--timeout-s`
and `--query-tag` (which no tool takes), and the profiling tools' parameters and bounds, with these
budgets:

- `guide` returns shipped text; every other tool reads the package through `load_package`,
  `check_package`, `profile` or `query`, and replies with `render_text` of the typed result, which
  names files and warehouse tables, as a reply to a package author does. The Architect
  always replies in text.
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
- The operator's `--timeout-s` bounds `list_tables`, `profile_table` (per call) and `check` (per
  item) as well as `query`, 30 seconds when it is not given; `query` has no
  bound then.
- No reply points at `--json`: `list_tables` and `profile_table` reply
  within the profiling tools' 1,000 characters, `list_tables(table=...)`
  names every column with its type within 4,000, `profile_table` takes `columns` and otherwise
  names the columns it could not show; `check`, `project_status` and a write reply show the
  errors first and say how many findings are not shown (`_replies`).
- Not offered in 0.4.0: comparison with a base revision and package tests in `check`; `tests/`
  files in `write_files`; the Streamable HTTP transport.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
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
from semantic_rails.query_mcp._serve import Refused, Repeats, Reply, Tool, shown, text_of
from semantic_rails.query_mcp._tools import CALL_PROPERTIES, INCLUDE, repeat_refused

from ._cards import START, TOPICS
from ._dbt import DbtUnreadable, read_dbt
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
    "Builds and checks a semantic package in the workspace: YAML files, no SQL. Start with "
    "guide. Loop: create_project; list_tables and profile_table to see the data; write_files "
    "with whole files; check tests the files' claims on the rows; query tries a question. Every "
    "finding names its file, line and fix. project is the package folder, relative to the "
    "workspace."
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
    """The eight tools of the Architect MCP."""
    workspace = operator.workspace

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
        try:
            folder = project_folder(workspace, project, must_exist=False, new=True)
            dbt = (
                read_dbt(inside(workspace, arguments["from_dbt"], "from_dbt"))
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
        warehouse, schema = arguments["warehouse"], arguments["schema"]
        connection = arguments.get("connection") or {}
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
        return Reply(create_reply(head, report, dbt, _manifest_note(dbt, warehouse, schema)))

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
        listing = profile_of(folder, timeout_s=operator.bound_s)
        table = arguments.get("table")
        if table is None or listing.tables is None:
            return Reply(listing_reply(listing))
        kept = [entry for entry in listing.tables if entry.name == table]
        if not kept:
            return Reply(not_in_schema(table, listing, shown(table)), is_error=True)
        return Reply(table_reply(listing.model_copy(update={"tables": kept})))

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
            return Reply("Set suggest_links to true to use suggestion options.", is_error=True)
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
        return Reply(
            check_reply(
                report,
                again="call check again, or narrow it with only or models",
                suggestion_offset=arguments.get("suggestion_offset", 0),
            )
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

    return scrubbing(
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
                "The tables and views in the package's schema, with row estimates, declared keys "
                "and column types, from the warehouse's catalog; table gives one table's every "
                "column and type.",
                {
                    "type": "object",
                    "properties": {"project": PROJECT, "table": _TEXT},
                    "required": ["project"],
                    "additionalProperties": False,
                },
                run_list_tables,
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
                            "description": "Probe unbound columns for advisory primary/unique key links (default false).",
                        },
                        "source_column": {
                            "type": "string",
                            "minLength": 1,
                            "description": "Probe only this exact physical source column in the selected models",
                        },
                        "suggestion_pair_limit": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Maximum column pairs to probe for advisory links (default 256)",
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
        ]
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


def _manifest_note(dbt: Any, warehouse: str, schema: str) -> str:
    """What the dbt manifest names, when package.yml was given another warehouse or schema."""
    if dbt is None:
        return ""
    differs = [
        f"{word} {named}"
        for word, named, given in (
            ("warehouse", dbt.warehouse, warehouse),
            ("schema", dbt.schema, schema),
        )
        if named is not None and named != given
    ]
    if not differs:
        return ""
    return f"The dbt manifest names {' and '.join(differs)}; package.yml has what was sent."


def scrubbing(tools: list[Tool]) -> list[Tool]:
    """Every tool, its reply passed through `scrubbed`: no Architect reply points at `--json`."""

    def wrapped(
        run: Callable[[dict[str, Any], Repeats | None], Reply],
    ) -> Callable[[dict[str, Any], Repeats | None], Reply]:
        def run_scrubbed(arguments: dict[str, Any], repeats: Repeats | None) -> Reply:
            reply = run(arguments, repeats)
            return replace(reply, text=scrubbed(reply.text))

        return run_scrubbed

    return [replace(tool, run=wrapped(tool.run)) for tool in tools]
