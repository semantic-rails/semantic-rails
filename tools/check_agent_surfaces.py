"""The build check of what an agent reads from the two MCP servers: sizes, examples, held-out words.

Implements the build check of the two servers' surfaces, with their budgets, as decided for 0.4.0:

- Each server is started over stdio, as a client starts it, and its `initialize` and `tools/list`
  replies are measured: the whole listing "as Codex shows it" (per tool: its description, two new
  lines, the server instructions, `\\n\\nexec tool declaration:\\n```ts\\n`, the tool's TypeScript
  declaration and the closing fence; the renderer the 0.3.8 listing was measured with, calibrated to
  within one character) against 10,000 characters for the Query MCP and 30,000 for the Architect
  MCP; the instructions against 400, each tool description against 300 and each parameter
  description against 80.
- The Architect's start card (at most 1,500 characters, listing every topic) and every topic card
  (at most 4,000) are asked for through `guide`. Every fenced example on every card is run: a YAML
  block whose first line names a package file (`# models/x.yml`) is written beside Pigeon's own
  files and must load with no error; a JSON block is a call that Pigeon must answer, as a dry run
  (`defined` or `composed`; a function not built yet in this engine is reported as such, not as a
  failure).
- Replies with a bound are asked for on a scratch warehouse that holds a table of 40 columns: a
  write reply (at most 1,000 characters), `create_project` from a dbt manifest of 300 models (at
  most 4,000), `list_tables` with `table` (every column with its type, at most 4,000) and without
  (at most 1,000), and `profile_table` (at most 1,000). No reply may point at `--json`.
- No held-out word is in the tree, in either listing, or on any card. The held-out words are the
  names of a dataset the surfaces must not be written to. They are kept outside the repository:
  the check reads them from the file the variable `SEMANTIC_RAILS_HELD_OUT_WORDS` names (the first
  line a prefix of values, then one name a line). With no file it says so and leaves these
  measures out.
- The public documents (`README.md`, `AGENTS.md`, `CONTRIBUTING.md`, `docs/`, `examples/`): every
  fenced example of `README.md`, `docs/` and `examples/` is loaded, run or parsed (YAML package
  files are loaded beside Pigeon; a call is run on Pigeon as a dry run; a tool call is checked
  against the live server's schema and run where it needs no warehouse; Python is run beside
  `pigeon.duckdb`, a DuckDB file of Pigeon's tables that the check builds, and each `QueryResult`
  or `Values` it leaves is compared with what the text around it says; a command line is parsed by
  the program it names and run where it needs no warehouse or reads Pigeon's own DuckDB file,
  which the check builds with `examples/pigeon_data.py`). An example that
  needs a function not built at this commit is named as waiting, never skipped. Every example
  package under `examples/` loads with no finding. The public files hold no
  held-out word, no word that points outside the repository (a decision cited by number, a part or
  section of a design document cited by number, a reviewer, a trial, a path on someone's machine),
  no command the command line no longer has, and no link to a file that is not there.
- No file of the tree, code, tests and workflows included, names a path on someone's machine or
  cites a decision by its number.

Run it from the repository root with the project's Python: `uv run python tools/check_agent_surfaces.py`.
`--docs` runs only the public documents' part. It prints one line per measure and exits 1 when any
fails. `main()` returns the same code, for a test to call.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WAIT_S = 120

QUERY_LISTING = 10_000
ARCHITECT_LISTING = 30_000
INSTRUCTIONS = 400
DESCRIPTION = 300
PARAMETER = 80
START_CARD = 1_500
TOPIC_CARD = 4_000
WRITE_REPLY = 1_000
PROFILE_REPLY = 1_000
TABLE_REPLY = 4_000
CREATE_REPLY = 4_000
GLUE = 36  # "\n\n" + "\n\nexec tool declaration:\n```ts\n" + "\n```"

# The held-out words are not in the tree in any form: the file this variable names holds them. Its
# first line is matched as written (a prefix of values); the others as whole names, any letter case.
_HELD_FILE = "SEMANTIC_RAILS_HELD_OUT_WORDS"

# Pigeon, the worked example package, whose names the cards use.
PIGEON = {
    "package.yml": (
        "package: pigeon\nwarehouse: duckdb\nschema: pigeon\ntimezone: UTC\nweek_start: monday\n"
        "fill:\n  empty_periods: none\n  snapshot_gaps: none\n"
    ),
    "graph.yml": (
        "entities: [account, user, campaign]\nlinks:\n  user -> account: users\n"
        "  campaign -> account: campaigns\nroutes:\n  email_sends -> account: through user\n"
    ),
    "metrics/balances.yml": (
        "avg_account_balance: avg(credit_balance per account)\navg_daily_balance:\n"
        "  is: avg(credit_balance per day)\n"
        "  description: The average day's total credit balance across all accounts.\n"
    ),
    "metrics/emails.yml": "delivery_rate: emails_delivered / emails_sent as percent\n",
    "models/accounts.yml": (
        "table: accounts\nkeys:\n  account_id: primary account\n"
        "  owner_user_id: foreign user as owner\n  billing_user_id: foreign user as billing\n"
        "clocks: [created_at]\ndimensions: [account_name, plan, region]\n"
        "measures:\n  accounts: count()\n"
    ),
    "models/campaigns.yml": (
        "table: campaigns\nkeys:\n  campaign_id: primary campaign\n  account_id: foreign account\n"
        "dimensions: [campaign_name, channel]\n"
    ),
    "models/credit_balances_daily.yml": (
        "table: credit_balances_daily\nkeys:\n  account_id: foreign account\n"
        "clocks: [balance_date]\nsnapshot: {of: account, every: balance_date}\n"
        "measures:\n  credit_balance: last(balance_usd) as usd\n"
    ),
    "models/email_sends.yml": (
        "table: email_sends\nkeys:\n  sender_user_id: foreign user\n  campaign_id: foreign campaign\n"
        "clocks: [sent_at]\ndimensions: [status]\nmeasures:\n  emails_sent: count()\n"
        "  emails_delivered: count() where status = 'delivered'\n"
        "  sending_accounts: count_distinct(account)\n"
    ),
    "models/sms_sends.yml": (
        "table: sms_sends\nkeys:\n  account_id: foreign account\nclocks: [sent_at]\n"
        "dimensions: [segments]\nmeasures:\n  sms_sent: count()\n  sms_cost: sum(cost_usd) as usd\n"
    ),
    "models/users.yml": (
        "table: users\nkeys:\n  user_id: primary user\n  account_id: foreign account\n"
        "clocks: [created_at]\ndimensions: [country, role]\nmeasures:\n  users: count()\n"
    ),
}


# ---------------------------------------------------------------- results


@dataclass
class Results:
    lines: list[str] = field(default_factory=list)
    failed: int = 0
    waiting: list[str] = field(default_factory=list)

    def measure(self, label: str, ok: bool, detail: str = "") -> None:
        self.failed += 0 if ok else 1
        self.lines.append(f"{'ok  ' if ok else 'FAIL'} {label}{': ' + detail if detail else ''}")

    def note(self, text: str) -> None:
        self.lines.append(f"     {text}")

    def wait(self, label: str, detail: str) -> None:
        """An example that needs what is not built at this commit: named, not failed."""
        self.waiting.append(label)
        self.lines.append(f"wait {label}: {detail}")


def held_out() -> tuple[str, list[str]]:
    # The prefix of values and the names, or neither when no file of held-out words is given.
    path = os.environ.get(_HELD_FILE)
    if not path:
        return "", []
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    words = [line.strip() for line in lines if line.strip()]
    return (words[0], words[1:]) if words else ("", [])


def held_out_in(text: str) -> list[str]:
    """The held-out words in `text`."""
    prefix, names = held_out()
    found = [prefix] if prefix and prefix in text else []
    return found + [
        w for w in names if re.search(rf"(?<![A-Za-z0-9_]){w}(?![A-Za-z0-9_])", text, re.I)
    ]


# ---------------------------------------------------------------- an MCP client over stdio


class Client:
    def __init__(self, argv: list[str], cwd: Path) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=cwd,
            env=env,
            bufsize=1,
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.proc.stdin is not None
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.lines.get(timeout=WAIT_S)
            if line is None:
                raise RuntimeError(f"the server closed its output (exit {self.proc.poll()})")
            reply = json.loads(line)
            if reply.get("id") == self.next_id:
                return reply

    def start(self) -> dict[str, Any]:
        init = self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "check-agent-surfaces", "version": "0"},
            },
        )
        assert self.proc.stdin is not None
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        self.proc.stdin.flush()
        return dict(init["result"])

    def tools(self) -> list[dict[str, Any]]:
        return list(self.request("tools/list")["result"]["tools"])

    def text(self, name: str, arguments: dict[str, Any]) -> str:
        result = self.request("tools/call", {"name": name, "arguments": arguments})["result"]
        return "".join(c.get("text", "") for c in result["content"] if c.get("type") == "text")

    def close(self) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ---------------------------------------------------------------- the listing, as Codex shows it


def ts_type(schema: Any, defs: dict[str, Any]) -> str:
    if not isinstance(schema, dict) or not schema:
        return "unknown"
    if "$ref" in schema:
        return ts_type(defs.get(schema["$ref"].split("/")[-1], {}), defs)
    if "enum" in schema:
        return " | ".join(json.dumps(v) for v in schema["enum"])
    if "const" in schema:
        return json.dumps(schema["const"])
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return " | ".join(ts_type(s, defs) for s in schema[key])
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(ts_type({**schema, "type": one}, defs) for one in kind)
    simple = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean"}
    if kind in simple:
        return simple[kind]
    if kind == "null":
        return "null"
    if kind == "array":
        return f"Array<{ts_type(schema.get('items', {}), defs)}>"
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if not props:
            return "{ [key: string]: unknown; }"
        required = set(schema.get("required") or [])
        inner = " ".join(
            f"{n}{'' if n in required else '?'}: {ts_type(s, defs)};"
            for n, s in sorted(props.items())
        )
        extra = " [key: string]: unknown;" if schema.get("additionalProperties") else ""
        return "{ " + inner + extra + " }"
    return "unknown"


def ts_declaration(prefix: str, name: str, schema: dict[str, Any]) -> str:
    defs = schema.get("$defs") or {}
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    head = f"declare const tools: {{ {prefix}{name}(args: {{"
    tail = "}): Promise<CallToolResult<unknown>>; };"
    if not any(isinstance(p, dict) and p.get("description") for p in props.values()):
        body = " ".join(
            f"{k}{'' if k in required else '?'}: {ts_type(v, defs)};"
            for k, v in sorted(props.items())
        )
        return f"{head} {body} {tail}"
    lines = []
    for k, v in sorted(props.items()):
        if isinstance(v, dict) and v.get("description"):
            lines.append(f"  // {v['description']}")
        lines.append(f"  {k}{'' if k in required else '?'}: {ts_type(v, defs)};")
    return head + "\n" + "\n".join(lines) + "\n" + tail


def parameter_descriptions(schema: Any) -> list[str]:
    found: list[str] = []
    if isinstance(schema, dict):
        for value in schema.get("properties", {}).values():
            if isinstance(value, dict) and isinstance(value.get("description"), str):
                found.append(value["description"])
            found.extend(parameter_descriptions(value))
        for key in ("items", "additionalProperties"):
            found.extend(parameter_descriptions(schema.get(key)))
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(key, []):
                found.extend(parameter_descriptions(sub))
    return found


def check_listing(
    results: Results,
    title: str,
    init: dict[str, Any],
    tools: list[dict[str, Any]],
    prefix: str,
    limit: int,
) -> str:
    """Measure one server's listing; return its whole text, for the word check."""
    instructions = init.get("instructions") or ""
    results.measure(
        f"{title} instructions",
        len(instructions) <= INSTRUCTIONS,
        f"{len(instructions)} of {INSTRUCTIONS}",
    )
    total = 0
    texts = [instructions]
    for tool in tools:
        description = tool.get("description") or ""
        declaration = ts_declaration(prefix, tool["name"], tool["inputSchema"])
        total += len(description) + len(instructions) + len(declaration) + GLUE
        results.measure(
            f"{title} {tool['name']} description",
            len(description) <= DESCRIPTION,
            f"{len(description)} of {DESCRIPTION}",
        )
        params = parameter_descriptions(tool["inputSchema"])
        longest = max((len(p) for p in params), default=0)
        results.measure(
            f"{title} {tool['name']} parameter descriptions",
            longest <= PARAMETER,
            f"longest {longest} of {PARAMETER}",
        )
        texts += [description, declaration]
    results.measure(f"{title} listing as Codex shows it", total <= limit, f"{total:,} of {limit:,}")
    return "\n".join(texts)


# ---------------------------------------------------------------- the cards and their examples


FENCE = re.compile(r"```(yaml|json)\n(.*?)```", re.S)


def write_package(folder: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def run_example(kind: str, text: str, work: Path, number: int) -> tuple[bool, str]:
    """Load a YAML example beside Pigeon, or run a JSON call on Pigeon as a dry run."""
    from semantic_rails import PackageInvalid, load_package, query

    folder = work / f"example_{number}"
    write_package(folder, PIGEON)
    if kind == "yaml":
        first, _, body = text.partition("\n")
        path = first.removeprefix("#").strip()
        if not first.startswith("#") or not re.fullmatch(
            r"package\.yml|graph\.yml|(models|metrics)/\w+\.yml", path
        ):
            return False, "a YAML example's first line names no package file (# models/x.yml)"
        write_package(folder, {path: body})
        try:
            loaded = load_package(folder)
        except PackageInvalid as invalid:
            codes = [
                f"{f.code} line {f.line}"
                for f in invalid.report.static.findings
                if f.severity == "error"
            ]
            return False, f"{path} does not load: {codes}"
        warnings = [f.code for f in loaded.findings]
        return True, f"{path} loads" + (f" (warnings {warnings})" if warnings else "")
    try:
        call = json.loads(text)
    except ValueError:
        return False, "a JSON example is not one JSON object"
    try:
        result = query(load_package(folder), call, dry_run=True)
    except NotImplementedError as missing:
        return (
            True,
            f"a call; {type(missing).__name__}: the dry run is not built in this engine yet",
        )
    answered = result.verdict in ("defined", "composed")
    return answered, f"a call, dry run: {result.verdict}" + (
        "" if answered else f" {result.reason}"
    )


def check_cards(
    results: Results, architect: Client, tools: list[dict[str, Any]], work: Path
) -> str:
    start = architect.text("guide", {})
    results.measure("start card", len(start) <= START_CARD, f"{len(start)} of {START_CARD}")
    guide = next(tool for tool in tools if tool["name"] == "guide")
    topics = guide["inputSchema"]["properties"]["topic"]["enum"]
    missing = [t for t in topics if not re.search(rf'guide\("{t}"\)', start)]
    results.measure(
        "start card lists every topic",
        not missing,
        f"missing {missing}" if missing else f"{len(topics)} topics",
    )
    texts = [start]
    number = 0
    for topic in topics:
        card = architect.text("guide", {"topic": topic})
        texts.append(card)
        results.measure(
            f"topic card {topic}", len(card) <= TOPIC_CARD, f"{len(card)} of {TOPIC_CARD}"
        )
        for kind, text in FENCE.findall(card):
            number += 1
            ok, detail = run_example(kind, text, work, number)
            results.measure(f"  {topic} example {number}", ok, detail)
    keywords = architect.text("guide", {"topic": "keywords"}) if "keywords" in topics else ""
    results.measure(
        "the keywords card is titled Keywords and grammar",
        keywords.splitlines()[:1] == ["Keywords and grammar"],
    )
    return "\n".join(texts)


# ---------------------------------------------------------------- replies with a bound


def wide_warehouse(path: Path) -> None:
    """A DuckDB file with Pigeon's schema name and one table of 40 columns."""
    import duckdb

    columns = ", ".join(
        f"c{n:02d}_{'label' if n % 3 else 'amount'} {'VARCHAR' if n % 3 else 'DOUBLE'}"
        for n in range(40)
    )
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA pigeon")
        con.execute(f"CREATE TABLE pigeon.wide_rows (row_id INTEGER, {columns})")
        values = ", ".join(f"'v{n}'" if n % 3 else f"{n}.5" for n in range(40))
        con.execute(f"INSERT INTO pigeon.wide_rows SELECT range, {values} FROM range(50)")


def dbt_manifest(models: int) -> dict[str, Any]:
    nodes: dict[str, Any] = {}
    for number in range(models):
        name = f"stg_part_{number:03d}"
        nodes[f"model.shop.{name}"] = {
            "resource_type": "model",
            "name": name,
            "alias": name,
            "database": "shop",
            "schema": "main",
            "columns": {c: {"name": c} for c in (f"part_{number:03d}_id", "label", "made_at")},
        }
    return {"metadata": {"project_name": "shop", "adapter_type": "duckdb"}, "nodes": nodes}


def check_replies(results: Results, work: Path) -> str:
    """Ask the replies that have a bound, on a scratch workspace; return their text."""
    workspace = work / "workspace"
    package = workspace / "pigeon"
    write_package(package, PIGEON)
    database = work / "wide.duckdb"
    wide_warehouse(database)
    (package / "package.yml").write_text(
        PIGEON["package.yml"] + f"connection:\n  path: {database}\n"
    )
    (workspace / "dbt" / "target").mkdir(parents=True)
    (workspace / "dbt" / "target" / "manifest.json").write_text(json.dumps(dbt_manifest(300)))
    architect = Client(
        [
            sys.executable,
            "-m",
            "semantic_rails.architect_mcp",
            "--workspace-root",
            str(workspace),
        ],
        work,
    )
    texts = []
    try:
        architect.start()
        broken = "".join(f"  m{n}: count(nope{n}\n" for n in range(40))
        asked: list[tuple[str, int, Callable[[], str]]] = [
            (
                "write reply with 40 faults",
                WRITE_REPLY,
                lambda: architect.text(
                    "write_files",
                    {
                        "project": "pigeon",
                        "files": [
                            {"path": "models/broken.yml", "text": f"table: t\nmeasures:\n{broken}"}
                        ],
                    },
                ),
            ),
            (
                "write reply that removes them",
                WRITE_REPLY,
                lambda: architect.text(
                    "write_files", {"project": "pigeon", "delete": ["models/broken.yml"]}
                ),
            ),
            (
                "create_project from 300 dbt models",
                CREATE_REPLY,
                lambda: architect.text(
                    "create_project",
                    {
                        "project": "shop",
                        "warehouse": "duckdb",
                        "schema": "main",
                        "from_dbt": "dbt/target/manifest.json",
                    },
                ),
            ),
            (
                "list_tables",
                PROFILE_REPLY,
                lambda: architect.text("list_tables", {"project": "pigeon"}),
            ),
            (
                "list_tables, a table of 41 columns",
                TABLE_REPLY,
                lambda: architect.text("list_tables", {"project": "pigeon", "table": "wide_rows"}),
            ),
            (
                "profile_table, a table of 41 columns",
                PROFILE_REPLY,
                lambda: architect.text(
                    "profile_table", {"project": "pigeon", "table": "wide_rows"}
                ),
            ),
        ]
        for label, budget, ask in asked:
            text = ask()
            texts.append(text)
            results.measure(
                label, len(text) <= budget and "--json" not in text, f"{len(text)} of {budget:,}"
            )
        every = all(f"c{n:02d}_" in texts[4] for n in range(40))
        results.measure("list_tables with table names every column with its type", every)
        results.measure("profile_table names the columns it did not show", "columns: [" in texts[5])
        results.measure(
            "create_project says how many models are not shown", "not shown" in texts[2]
        )
    finally:
        architect.close()
    return "\n".join(texts)


# ---------------------------------------------------------------- the tree


def tree_files() -> list[Path]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode()
    return [ROOT / name for name in listed.split("\0") if name and (ROOT / name).is_file()]


def check_tree(results: Results) -> None:
    hits = []
    for path in tree_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        words = held_out_in(text)
        if words:
            hits.append(f"{path.relative_to(ROOT)} ({len(words)} words)")
    results.measure("no held-out word in the tree", not hits, f"{len(hits)} files" if hits else "")
    for hit in hits:
        results.note(hit)


# What no file of the tree holds, code, tests and workflows included: a path on someone's
# machine, or a decision cited by its number.
_OUTSIDE = re.compile(r"/Users/[A-Za-z]|/home/[a-z]+/|\brulings?\b|\bdecision \d+\b", re.I)


def check_tree_points_nowhere_outside(results: Results) -> None:
    hits = []
    for path in tree_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if _OUTSIDE.search(line):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{number}")
    results.measure(
        "no file of the tree names a path on someone's machine or cites a decision by number",
        not hits,
        f"{len(hits)} lines" if hits else "",
    )
    for hit in hits[:20]:
        results.note(hit)


# ---------------------------------------------------------------- the public documents

PUBLIC = ("README.md", "AGENTS.md", "CONTRIBUTING.md", "docs", "examples")
# Words that point outside the repository: no public file may cite a decision by its number or a
# part or section of a design document by its number, or name a reviewer, a trial or a path on
# someone's machine.
_PRIVATE = [
    re.compile(p, re.I)
    for p in (
        r"\brulings?\b",
        r"\breviewers?\b",
        r"\btrials?\b",
        r"\bpart \d+\b",
        r"\bsection \d",
        r"/Users/",
    )
]
# The commands, programs and flags the command line no longer has.
_REMOVED = [
    re.compile(p)
    for p in (
        r"semantic-rails\s+(init|setup|debug|doctor|profile|project|packages|ls|discover|inspect"
        r"|compile|validate|validate-config|parse-config|build-package|test-package|diff-package"
        r"|impact-report|promote-package|build-options|run-examples|segment-[a-z]+|valid-values"
        r"|tables|profile-table)\b",
        r"semantic-rails\s+mcp\s+(setup|doctor|client-config)\b",
        r"semantic-rails\s+values\b[^\n`]*\s--dimension\b",
        r"semantic-rails\s+catalog\b[^\n`]*\s--tag\b",
        r"semantic-rails\s+check\b[^\n`]*\s--(compare-to|base-ref|tests|artifact)\b",
        r"semantic-rails\b[^\n`]*\s--(package|environment|audience)\b",
        r"--environment\b",
        r"--audience\b",
        r"semantic-rails-architect-mcp-new",
    )
]
_ALLOWED_HELD_OUT = "composite_key"  # a known false hit of the substring search
_CALL_KEYS = {
    "show",
    "distinct",
    "metrics",
    "by",
    "where",
    "for",
    "having",
    "time",
    "order",
    "limit",
    "offset",
    "dry_run",
}
# The keys of a 0.3.8 call: an object with one of them is run as a call, so the engine refuses it.
_OLD_CALL_KEYS = {"select", "group_by", "filters", "order_by", "time_range", "measures"}
_FINDING_KEYS = {"severity", "file", "line", "code", "problem", "fix"}
_ARCHITECT_TOOLS = {"guide", "create_project", "project_status", "write_files", "list_tables"}
_ARCHITECT_TOOLS |= {"profile_table", "check", "query"}
_QUERY_TOOLS = {"catalog", "values", "query"}
_SERVER_FLAGS = {  # flag -> takes a value
    "semantic-rails-query-mcp": {
        "--path": 1,
        "--typed": 0,
        "--timeout-s": 1,
        "--query-tag": 1,
        "--export-dir": 1,
    },
    "semantic-rails-architect-mcp": {
        "--workspace-root": 1,
        "--counts-only": 0,
        "--timeout-s": 1,
        "--query-tag": 1,
    },
}
# Examples that need a function not built at this commit: each a pattern of the example's text and
# what it needs, named as waiting until the piece that builds it is merged. None at this commit.
_WAITS: tuple[tuple[re.Pattern[str], str], ...] = ()
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_REPOSITORY = "https://github.com/semantic-rails/semantic-rails/"
FENCE_ANY = re.compile(r"^```([\w-]*)[^\n]*\n(.*?)^```", re.S | re.M)


def public_files() -> list[Path]:
    """The public files."""
    found = []
    for path in tree_files():
        rel = path.relative_to(ROOT).as_posix()
        if any(rel == top or rel.startswith(top + "/") for top in PUBLIC):
            found.append(path)
    return found


def text_faults(text: str) -> list[str]:
    """Held-out words, private words and removed commands in one public file's text."""
    prefix, names = held_out()
    cleaned = re.sub(_ALLOWED_HELD_OUT, "", text, flags=re.I)
    faults = [prefix] if prefix and prefix in cleaned else []
    faults += [w for w in names if w.lower() in cleaned.lower()]
    faults += [m.group(0) for p in _PRIVATE for m in p.finditer(text)]
    faults += [m.group(0) for p in _REMOVED for m in p.finditer(text)]
    return faults


def waits_on(text: str) -> str | None:
    return next((what for pattern, what in _WAITS if pattern.search(text)), None)


def _refuse_twice(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    repeated = {k for k in keys if keys.count(k) > 1}
    if repeated:
        raise ValueError(f"a key written twice: {sorted(repeated)}")
    return dict(pairs)


def pigeon_warehouse(path: Path) -> None:
    """A DuckDB file of `examples/pigeon`'s tables, in schema `pigeon`, written by the script a
    reader is given for it (`examples/pigeon_data.py`), so the check runs the examples on the rows
    a reader has."""
    spec = importlib.util.spec_from_file_location("pigeon_data", ROOT / "examples/pigeon_data.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build(path)


@dataclass
class DocRun:
    """What the examples of the documents run against: Pigeon, and both servers on a workspace."""

    work: Path
    architect: Client | None = None
    query_server: Client | None = None
    schemas: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    shell: Path | None = None

    def start(self) -> None:
        workspace = self.work / "docs-workspace"
        write_package(workspace / "pigeon", PIGEON)
        self.architect = Client(
            [
                sys.executable,
                "-m",
                "semantic_rails.architect_mcp",
                "--workspace-root",
                str(workspace),
            ],
            self.work,
        )
        self.query_server = Client(
            [sys.executable, "-m", "semantic_rails.query_mcp", "--path", str(workspace / "pigeon")],
            self.work,
        )
        for name, client in (("architect", self.architect), ("query", self.query_server)):
            client.start()
            for tool in client.tools():
                self.schemas[(name, tool["name"])] = tool["inputSchema"]
        # Commands run in a folder of their own that holds a copy of the repository's examples,
        # so a command that writes a file writes it there.
        self.shell = self.work / "docs-shell"
        self.shell.mkdir()
        shutil.copytree(
            ROOT / "examples", self.shell / "examples", ignore=shutil.ignore_patterns("*.duckdb")
        )
        # Pigeon's tables, as the script a reader is given writes them: beside the package, where
        # its own `connection:` reads them, and as the `pigeon.duckdb` a Python example names.
        pigeon_warehouse(self.shell / "examples" / "pigeon" / "pigeon.duckdb")
        pigeon_warehouse(self.shell / "pigeon.duckdb")

    def close(self) -> None:
        for client in (self.architect, self.query_server):
            if client is not None:
                client.close()


def run_yaml(text: str, work: Path, number: int) -> tuple[bool, str]:
    """A block of package files, `---` between them, each headed `# <path>`: loaded beside Pigeon."""
    from semantic_rails import PackageInvalid, load_package

    folder = work / f"doc_example_{number}"
    write_package(folder, PIGEON)
    paths = []
    for part in re.split(r"(?m)^---\n", text):
        first, _, body = part.partition("\n")
        path = first.removeprefix("#").strip()
        if not first.startswith("#") or not re.fullmatch(
            r"package\.yml|graph\.yml|(models|metrics)/\w+\.yml", path
        ):
            return False, "a YAML example's first line names no package file (# models/x.yml)"
        write_package(folder, {path: body})
        paths.append(path)
    try:
        loaded = load_package(folder)
    except PackageInvalid as invalid:
        codes = [
            f"{f.file}:{f.line} {f.code}"
            for f in invalid.report.static.findings
            if f.severity == "error"
        ]
        return False, f"{', '.join(paths)} does not load: {codes}"
    warnings = [f.code for f in loaded.findings]
    return True, f"{', '.join(paths)} loads" + (f" (warnings {warnings})" if warnings else "")


def run_json(text: str, after: str, run: DocRun, number: int) -> tuple[bool, str]:
    """A call (run on Pigeon as a dry run), a tool call, a client config or a load finding. Any
    other JSON fails: an example the check cannot run must not reach a document unrun."""
    try:
        value = json.loads(text, object_pairs_hook=_refuse_twice)
    except ValueError as error:
        return False, f"not JSON: {error}"
    if not isinstance(value, dict):
        return False, "JSON that is not an object: none of the shapes the check runs"
    keys = set(value)
    if "mcpServers" in value:
        return run_client_config(value["mcpServers"])
    if keys == {"name", "arguments"}:
        return run_tool_call(value["name"], value["arguments"], run, number)
    if keys & (_CALL_KEYS | _OLD_CALL_KEYS):
        return run_call(value, after)
    if {"severity", "code"} <= keys <= _FINDING_KEYS:
        return run_finding(value)
    return False, f"JSON with keys {sorted(keys)}: none of the shapes the check runs"


def run_finding(finding: dict[str, Any]) -> tuple[bool, str]:
    """A load finding as a document shows it: a severity the loader gives, and every key a
    string or a line number."""
    if finding["severity"] not in ("error", "warning", "info"):
        return False, f"a finding of severity {finding['severity']!r}"
    if not all(isinstance(v, int if k == "line" else str) for k, v in finding.items()):
        return False, "a finding with a value of the wrong type"
    return True, f"a load finding, {finding['severity']} {finding['code']}"


def run_call(call: dict[str, Any], after: str) -> tuple[bool, str]:
    from semantic_rails import load_package, query

    folder = Path(tempfile.mkdtemp(prefix="doc-call-"))
    try:
        write_package(folder, PIGEON)
        result = query(load_package(folder), call, dry_run=True)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    said = result.verdict in ("defined", "composed") or (
        result.reason is not None and f"`{result.reason}`" in after
    )
    return said, f"a call, dry run: {result.verdict}" + (
        f" {result.reason}" if result.reason else ""
    )


def run_client_config(servers: Any) -> tuple[bool, str]:
    if not isinstance(servers, dict) or not servers:
        return False, "mcpServers names no server"
    for name, entry in servers.items():
        command = entry.get("command") if isinstance(entry, dict) else None
        ok, detail = server_flags(command, list(entry.get("args", [])) if command else [])
        if not ok:
            return False, f"{name}: {detail}"
    return True, f"a client config for {', '.join(servers)}"


def server_flags(program: str | None, args: list[str]) -> tuple[bool, str]:
    flags = _SERVER_FLAGS.get(program or "")
    if flags is None:
        return False, f"{program} is not one of the programs {sorted(_SERVER_FLAGS)}"
    rest = list(args)
    while rest:
        flag = rest.pop(0)
        if flag not in flags:
            return False, f"{program} has no flag {flag}"
        if flags[flag]:
            if not rest:
                return False, f"{program} {flag} needs a value"
            rest.pop(0)
    return True, f"{program} {' '.join(args)}".strip()


def run_tool_call(name: str, arguments: Any, run: DocRun, number: int) -> tuple[bool, str]:
    """Checked against the live server's input schema; run where it needs no warehouse."""
    import jsonschema

    server = "architect" if name in _ARCHITECT_TOOLS else "query"
    if name in _QUERY_TOOLS and not (isinstance(arguments, dict) and "project" in arguments):
        server = "query"
    schema = run.schemas.get((server, name))
    if schema is None:
        return False, f"no tool {name} on either server"
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(arguments))
    if errors:
        return False, f"{name}: {errors[0].message}"
    client = run.architect if server == "architect" else run.query_server
    assert client is not None
    if name == "create_project" and "from_dbt" not in arguments:
        fresh = run.work / f"docs-new-{number}"
        fresh.mkdir()
        client = Client(
            [
                sys.executable,
                "-m",
                "semantic_rails.architect_mcp",
                "--workspace-root",
                str(fresh),
            ],
            run.work,
        )
        client.start()
        try:
            reply = client.request("tools/call", {"name": name, "arguments": arguments})
        finally:
            client.close()
    elif name in {"guide", "project_status", "write_files", "query", "catalog"}:
        reply = client.request("tools/call", {"name": name, "arguments": arguments})
    else:
        return True, f"{server} tool {name}, arguments match its schema (it needs a warehouse)"
    result = reply.get("result") or {}
    if "error" in reply or result.get("isError"):
        text = "".join(c.get("text", "") for c in result.get("content", []))
        return False, f"{name} answered an error: {(reply.get('error') or text)!s:.160}"
    return True, f"{server} tool {name}, run"


# Runs an example file as `__main__` in the folder the examples run in, then writes the typed
# results it left in its names (`QueryResult`, `Values`) as JSON, for their shape to be compared.
_RUN_EXAMPLE = """
import json, runpy, sys
example, out = sys.argv[1], sys.argv[2]
sys.argv = [example]
names = runpy.run_path(example, run_name="__main__")
from semantic_rails import QueryResult, Values
shapes = [
    {"name": k, "type": type(v).__name__, "dump": v.model_dump(mode="json")}
    for k, v in names.items() if isinstance(v, (QueryResult, Values))
]
with open(out, "w", encoding="utf-8") as f:
    json.dump(shapes, f)
"""


def run_python(text: str, around: str, run: DocRun, number: int) -> tuple[bool, str]:
    """Run as written, in a folder that sees `examples/` and holds `pigeon.duckdb`; then each
    typed result it leaves is compared with what the text around the example says of it."""
    try:
        compile(text, "<example>", "exec")
    except SyntaxError as error:
        return False, f"not Python: {error}"
    assert run.shell is not None
    example = run.work / f"doc_example_{number}.py"
    shapes = run.work / f"doc_example_{number}.json"
    example.write_text(text, encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-c", _RUN_EXAMPLE, str(example), str(shapes)],
        cwd=run.shell,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=WAIT_S,
    )
    if done.returncode:
        return False, f"Python exits {done.returncode}: {done.stderr.strip().splitlines()[-1:]}"
    said = []
    for shape in json.loads(shapes.read_text(encoding="utf-8")):
        fault = shape_fault(shape["type"], shape["dump"], around)
        if fault:
            return False, f"Python, run; {shape['name']} is not what the text says: {fault}"
        said.append(f"{shape['name']} {shape_summary(shape['type'], shape['dump'])}")
    printed = done.stdout.strip().splitlines()
    return True, "Python, run" + (f"; {', '.join(said)}" if said else "") + (
        f"; it printed: {printed[-1][:120]}" if printed else ""
    )


def shape_fault(kind: str, dump: dict[str, Any], around: str) -> str | None:
    """What a typed result of an example does that the text around it does not say, or None.

    A `QueryResult` answers: `defined` or `composed`, and unless it is a dry run at least one
    row, each row one value per column. Every example's query runs beside the check's own
    warehouse, so a refusal, a connection failure or a timeout is a fault, whatever the text
    around it names. A `Values` is a page whose every field the text names, each value a `value`
    and a `count`, sorted by value, within its `total`; a refusal or a warehouse error only when
    the text names its code or kind."""
    named = set(re.findall(r"`([^`\n]+)`", around))
    if kind == "QueryResult":
        if dump["verdict"] not in ("defined", "composed"):
            word = (dump.get("warehouse_error") or {}).get("kind") or dump.get("reason")
            return f"{dump['verdict']}{f' ({word})' if word else ''}, not an answer"
        if dump["dry_run"]:
            return None
        rows, columns = dump["rows"], dump["columns"]
        if not isinstance(rows, list) or not rows or any(len(row) != len(columns) for row in rows):
            return f"{dump['verdict']} with rows {rows!r:.80} for {len(columns)} columns"
        return None
    if kind == "Values":
        unsaid = sorted(set(dump) - named)
        if unsaid:
            return f"fields the text does not name: {unsaid}"
        stopped = dump["refusal"] or dump["warehouse_error"]
        if stopped:
            word = stopped.get("code") or stopped.get("kind")
            return None if word in named and not dump["values"] else f"{word} not in the text"
        listed = dump["values"]
        if any(set(entry) != {"value", "count"} for entry in listed):
            return "a value that is not {value, count}"
        if [e["value"] for e in listed] != sorted(e["value"] for e in listed):
            return "values not sorted by value"
        if not listed or dump["total"] < dump["offset"] + len(listed):
            return f"{len(listed)} values on the page, total {dump['total']}"
        return None
    return f"a result of type {kind} the check does not compare"


def shape_summary(kind: str, dump: dict[str, Any]) -> str:
    if kind == "QueryResult":
        rows = dump["rows"]
        return dump["verdict"] + (f" with {len(rows)} rows" if isinstance(rows, list) else "")
    return f"{dump['name']}: {len(dump['values'])} values of {dump['total']}"


def shell_lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\\\n", " ").splitlines() if line.strip()]


def run_shell(text: str, run: DocRun) -> tuple[bool, str]:
    """Each command line: parsed by the program it names; run where it needs no warehouse."""
    from semantic_rails.cli._new_engine import _parser

    done = []
    for line in shell_lines(text):
        words = shlex.split(line.removeprefix("$ ").removeprefix("uv run "))
        program = words[0] if words else ""
        if program in _SERVER_FLAGS:
            ok, detail = server_flags(program, words[1:])
            if not ok:
                return False, detail
            done.append(f"{program} parsed")
        elif program == "semantic-rails":
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    args = _parser().parse_args(words[1:])
            except SystemExit as stop:
                if stop.code not in (0, None):
                    return False, f"the command line refuses: {line}"
                done.append("--help")
                continue
            done.append(run_command(args, words, run))
            if done[-1].startswith("FAIL"):
                return False, done[-1]
        elif re.match(r"(uv )?(pip|uv pip|tool) install|uv add", line):
            if re.search(r"\.whl|\s\.(/|\s|$)|<the wheel file>", line):
                done.append("install from a wheel file")
                continue
            fault = index_install_fault(words)
            if fault:
                return False, f"{fault}: {line}"
            done.append("install of semantic-rails")
    return True, "; ".join(done) or "no command"


def index_install_fault(words: list[str]) -> str | None:
    """An install line that fetches from an index installs this project and nothing else, with
    only extras `pyproject.toml` declares."""
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = set(project.get("optional-dependencies", {}))
    packages = [w for w in words[1:] if w not in ("pip", "install", "tool", "add") and w[0] != "-"]
    for package in packages:
        match = re.fullmatch(r"semantic-rails(?:\[([a-z-]+(?:,[a-z-]+)*)\])?", package)
        if match is None:
            return "an install line that fetches another project from an index"
        unknown = set((match.group(1) or "").split(",")) - extras - {""}
        if unknown:
            return f"an install line with an extra the project does not declare ({sorted(unknown)})"
    return None if packages else "an install line that names nothing"


def run_command(args: Any, words: list[str], run: DocRun) -> str:
    """Run a command that needs no warehouse, or that reads Pigeon's own DuckDB file; name any
    other (one that serves, one on a package of the reader's) as parsed."""
    needs_none = (
        args.command in ("catalog", "export-contract")
        or (args.command == "check" and args.static)
        or (args.command == "query" and args.dry_run)
    )
    on_pigeon = args.command in ("check", "query", "values") and args.path == "examples/pigeon"
    if not (needs_none or on_pigeon):
        return f"{args.command} parsed (it needs a warehouse or serves)"
    done = subprocess.run(
        [sys.executable, "-m", "semantic_rails.cli", *words[1:]],
        cwd=run.shell,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=WAIT_S,
    )
    if done.returncode:
        return f"FAIL {' '.join(words[:3])} exits {done.returncode}: {done.stderr.strip()[:160]}"
    return f"{args.command} run"


def check_doc_examples(results: Results, files: list[Path], run: DocRun) -> None:
    number = 0
    for path in files:
        if path.suffix != ".md":
            continue
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        fences = list(FENCE_ANY.finditer(text))
        for index, match in enumerate(fences):
            kind, body = match.group(1).lower(), match.group(2)
            line = text.count("\n", 0, match.start()) + 1
            if kind == "":
                results.measure(f"{rel}:{line}", False, "a fence with no language: say what it is")
                continue
            if kind == "text":
                results.measure(f"{rel}:{line} text", True, "a sketch, read by people: not run")
                continue
            number += 1
            label = f"{rel}:{line} {kind}"
            after = text[match.end() : match.end() + 400]
            if kind == "yaml":
                ok, detail = run_yaml(body, run.work, number)
            elif kind == "json":
                ok, detail = run_json(body, after, run, number)
            elif kind == "python":
                waiting = waits_on(body)
                if waiting:
                    try:
                        compile(body, "<example>", "exec")
                    except SyntaxError as error:
                        results.measure(label, False, f"not Python: {error}")
                        continue
                    results.wait(label, f"parsed; it needs {waiting}, not built at this commit")
                    continue
                ok, detail = run_python(body, around(text, fences, index), run, number)
            elif kind in ("bash", "sh", "shell", "console"):
                ok, detail = run_shell(body, run)
                waiting = waits_on(body)
                if ok and waiting:
                    results.wait(label, f"{detail}; it needs {waiting}, not built at this commit")
                    continue
            else:
                ok, detail = False, f"a fence of kind {kind} that the check cannot run"
            results.measure(label, ok, detail)


def around(text: str, fences: list[re.Match[str]], index: int) -> str:
    """The prose of an example's own section on both sides of it, up to the nearest fence or
    heading: what the document says of the example."""
    start = fences[index - 1].end() if index else 0
    end = fences[index + 1].start() if index + 1 < len(fences) else len(text)
    before = re.split(r"(?m)^#", text[start : fences[index].start()])[-1]
    after = re.split(r"(?m)^#", text[fences[index].end() : end])[0]
    return before + after


def check_example_packages(results: Results) -> None:
    from semantic_rails import PackageInvalid, load_package

    folders = sorted({p.parent for p in (ROOT / "examples").rglob("package.yml")})
    for folder in folders:
        rel = folder.relative_to(ROOT).as_posix()
        try:
            findings = [f"{f.file}:{f.line} {f.code}" for f in load_package(folder).findings]
        except PackageInvalid as invalid:
            findings = [f"{f.file}:{f.line} {f.code}" for f in invalid.report.static.findings]
        results.measure(
            f"example package {rel} loads with no finding", not findings, ", ".join(findings)
        )


def check_links(results: Results, files: list[Path]) -> None:
    broken = []
    for path in files:
        if path.suffix != ".md":
            continue
        rel = path.relative_to(ROOT).as_posix()
        for target in _LINK.findall(path.read_text(encoding="utf-8")):
            local = target.split("#", 1)[0]
            # a link to this repository's main branch (README.md is also the page on PyPI, where
            # a relative link leads nowhere) is held to the tree like a local one
            if local.startswith(_REPOSITORY):
                kind, _, inside = local.removeprefix(_REPOSITORY).partition("/main/")
                if kind in ("blob", "tree") and not (ROOT / inside).exists():
                    broken.append(f"{rel} -> {target}")
                continue
            if not local or re.match(r"[a-z]+:", local) or (path.parent / local).exists():
                continue
            broken.append(f"{rel} -> {target}")
    results.measure(
        "every link of the public documents into the repository leads to a file", not broken
    )
    for link in broken:
        results.note(link)


def check_docs(results: Results, work: Path) -> None:
    files = public_files()
    hits = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        faults = text_faults(text)
        if faults:
            hits.append(f"{path.relative_to(ROOT).as_posix()}: {sorted(set(faults))}")
    held = "held-out word, " if any(held_out()) else ""
    results.measure(
        f"no {held}private word or removed command in a public file",
        not hits,
        f"{len(hits)} files" if hits else f"{len(files)} files",
    )
    for hit in hits:
        results.note(hit)
    check_links(results, files)
    check_example_packages(results)
    run = DocRun(work)
    try:
        run.start()
        check_doc_examples(results, files, run)
    finally:
        run.close()


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    results = Results()
    work = Path(tempfile.mkdtemp(prefix="agent-surfaces-"))
    docs_only = "--docs" in (sys.argv[1:] if argv is None else argv)
    try:
        sys.path.insert(0, str(ROOT))
        if docs_only:
            check_docs(results, work)
            return report(results)
        pigeon = work / "pigeon"
        write_package(pigeon, PIGEON)
        query_server = Client(
            [sys.executable, "-m", "semantic_rails.query_mcp", "--path", str(pigeon)], work
        )
        architect = Client(
            [
                sys.executable,
                "-m",
                "semantic_rails.architect_mcp",
                "--workspace-root",
                str(work),
            ],
            work,
        )
        try:
            init = query_server.start()
            query_text = check_listing(
                results, "Query MCP", init, query_server.tools(), "mcp__query__", QUERY_LISTING
            )
            init = architect.start()
            tools = architect.tools()
            architect_text = check_listing(
                results, "Architect MCP", init, tools, "mcp__architect__", ARCHITECT_LISTING
            )
            cards = check_cards(results, architect, tools, work)
        finally:
            query_server.close()
            architect.close()
        replies = check_replies(results, work)
        if any(held_out()):
            for label, text in (
                ("the Query listing", query_text),
                ("the Architect listing", architect_text),
                ("the cards", cards),
                ("the bounded replies", replies),
            ):
                words = held_out_in(text)
                results.measure(
                    f"no held-out word in {label}",
                    not words,
                    f"{len(words)} found" if words else "",
                )
            check_tree(results)
        else:
            results.note(
                f"no file of held-out words given ({_HELD_FILE}): those measures are left out"
            )
        check_tree_points_nowhere_outside(results)
        check_docs(results, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return report(results)


def report(results: Results) -> int:
    print("\n".join(results.lines))
    if results.waiting:
        print(f"\n{len(results.waiting)} named and not failed (waiting on a later piece):")
        for label in results.waiting:
            print(f"  {label}")
    print(f"\n{results.failed} failed" if results.failed else "\nevery measure holds")
    return 1 if results.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
