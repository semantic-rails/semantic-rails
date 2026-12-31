# Semantic Rails

Semantic Rails is an open-source, agent-first semantic layer, licensed Apache-2.0.
You describe your warehouse tables once, in a few small YAML files: the entities, the links
between them, and measures and metrics written as one line each. Agents then ask questions as
one JSON call, by name, and get governed SQL, the rows, and a statement of what was counted, by
which way and over which days. A question the definitions cannot answer correctly is refused,
with the call that would work.

- No SQL in a package or a call: every definition is one line of a small, closed grammar.
- Supports Snowflake, BigQuery, Databricks, PostgreSQL, ClickHouse, DuckDB, MotherDuck and Athena.
  DuckLake is experimental (see [Warehouses](#warehouses)). DuckDB needs nothing else installed.
- No telemetry and no update checks. The engine connects only to the warehouse a package names
  (for DuckLake, DuckDB may download its `ducklake` extension).

On GitHub, this page and the linked docs follow `main`, which can be ahead of the
[latest release](https://github.com/semantic-rails/semantic-rails/releases/latest).
[`changelog.d/`](https://github.com/semantic-rails/semantic-rails/tree/main/changelog.d) lists what is not released yet.

## Install

Python 3.11 or newer.

```bash
pip install semantic-rails
```

That is all DuckDB, MotherDuck and DuckLake need. Any other warehouse needs its extra:

```bash
pip install 'semantic-rails[postgres]'
```

The extras are `postgres`, `clickhouse`, `snowflake`, `snowflake-adbc`, `bigquery`, `databricks`,
`athena` and `all`. For Snowflake install `snowflake`. `snowflake-adbc` is a second, experimental
connector that a package has to
[ask for](https://github.com/semantic-rails/semantic-rails/blob/main/docs/PACKAGE_AUTHORING.md#packageyml),
and it also needs Snowflake's native ADBC driver, installed separately.

From a source checkout, with [uv](https://docs.astral.sh/uv/):

```bash
uv sync
uv run semantic-rails --help
```

## A package

A package is one folder of YAML files:

```text
package.yml        warehouse, schema, connection, time settings
graph.yml          entities, the links between them, routes
models/<name>.yml  one warehouse table: keys, clocks, dimensions, measures
metrics/*.yml      formulas over measures
```

```yaml
# models/email_sends.yml
table: email_sends
keys:
  sender_user_id: foreign user
  campaign_id: foreign campaign
clocks: [sent_at]
dimensions: [status]
measures:
  emails_sent: count()
  emails_delivered: count() where status = 'delivered'
  sending_accounts: count_distinct(account)
```

[`examples/pigeon`](https://github.com/semantic-rails/semantic-rails/tree/main/examples/pigeon) is a complete package. [Writing a
package](https://github.com/semantic-rails/semantic-rails/blob/main/docs/PACKAGE_AUTHORING.md) teaches every key and the whole grammar.

## A call

```json
{"metrics": ["emails_sent", {"per_account": "emails_sent / sending_accounts"}],
 "by": ["account.plan"],
 "time": {"from": "2026-01", "to": "2026-03", "grain": "month"}}
```

The reply says `defined` (every column is a governed definition), `composed` (built in this call
from governed parts), `more_than_one_meaning`, `not_available` (with the reason and what to send
instead), `invalid_request` (each fault and its fix) or `failed` (the warehouse's own error). See
[the query call](https://github.com/semantic-rails/semantic-rails/blob/main/docs/QUERY_CALL.md).

## Try it

The example package is in this repository, so start from a checkout. One script writes its six
tables, a few rows each, into a small DuckDB file beside the package:

```bash
git clone https://github.com/semantic-rails/semantic-rails
cd semantic-rails
uv sync
uv run python examples/pigeon_data.py
```

```bash
uv run semantic-rails check --path examples/pigeon
uv run semantic-rails catalog --path examples/pigeon --search email
uv run semantic-rails values --path examples/pigeon account.plan
uv run semantic-rails query --path examples/pigeon --query-json '{"metrics": ["emails_sent", "delivery_rate"], "time": {"from": "2026-01", "to": "2026-03", "grain": "month"}}'
uv run semantic-rails query --path examples/pigeon --dry-run --sql --query-json '{"metrics": ["delivery_rate"], "by": ["account.plan"]}'
uv run semantic-rails export-contract --path examples/pigeon --output contract.json
uv run semantic-rails mcp stdio --path examples/pigeon
```

`check` reads the package and tests its claims on the rows, `catalog` and `values` list what a
call may name, the first `query` answers with rows and the second (`--dry-run`) builds its SQL and
runs nothing. `check --static`, `catalog`, `query --dry-run` and `export-contract` need no
warehouse at all.

## The command line

| Command | Does |
|---|---|
| `query --query-json '<call>'` or `@file` | answers one call; `--dry-run` builds the SQL and runs nothing; `--timeout-s`, `--query-tag`, `--sql`, `--verbose`, `--json` |
| `catalog [NAME]` | lists the names a call may use; `--search`, `--kind`, `--json` |
| `values NAME` | lists the values of one attribute from the warehouse; `--search`, `--limit`, `--offset`, `--json` |
| `check` | every load finding, then the package's claims tested on the rows; `--static` skips the warehouse; `--only`, `--model`, `--full`, `--counts-only`, `--timeout`, `--max-rows`, `--json`; `--against` compares with a baseline package folder, also on each `--call`; `--suggest-links` proposes links; `--cache-dir`, `--snapshot-id` and `--recheck` reuse or refresh earlier checks |
| `export <folder> --query-json @call.json --out features.parquet` | writes a governed dataset and prints its row count, size and checksum. Options include `--format`, `--max-rows`, `--timeout`, and `--json`. |
| `export-contract` | prints the dbt and SQLMesh contract (v1 JSON); `--format validation` (the default) or `metrics` (the version 2 metric document), `--output`, `--json` |
| `mcp stdio` | serves the Query MCP over stdio; `--typed`, `--timeout-s`, `--query-tag`, `--export-dir` |

Every command takes `--path <package folder>`, or runs in the package folder. Exit codes: 0 for an
answer or a check with no failure; 1 for any other verdict, a failed check or a package error; 2
when the warehouse is needed and cannot be reached.

The command line passes no connection of its own: it reads the `connection:` map of
`package.yml` (Pigeon's names the DuckDB file above), with each secret read from an environment
variable:

```yaml
# package.yml
package: pigeon
warehouse: postgres
schema: pigeon
connection:
  host: db.internal
  database: pigeon
  user_env: PIGEON_PG_USER
  password_env: PIGEON_PG_PASSWORD
```

## The two MCP servers

- **The Query server** (`semantic-rails-query-mcp --path <package>`, or `semantic-rails mcp stdio`)
  offers `catalog`, `values` and `query` by default. With `--typed`, a reply is one line of text and
  the typed result as `structuredContent`: for a program, or for an app that gives its model
  `structuredContent`. An app that gives its model only the text sees the verdict and no rows.
  On Linux and macOS, `--export-dir <directory>` adds `export_dataset` for local files. It requires
  an existing directory that the filesystem can address through an open handle. The tool returns
  the file path, checksum, columns and up to five preview rows. A call names the file,
  with the ending `.csv` or `.parquet` or with none. It can replace a `.csv` or `.parquet` file in
  that directory, but no other, and it writes none into the package folder.
  Up to four calls run together, each sending its warehouse statements one after another; more
  wait their turn, and their timeout starts when they run. DuckLake and MotherDuck calls, and
  those of an embedder's executor, run one at a time.
- **The Architect server** (`semantic-rails-architect-mcp --workspace-root <folder>`) builds and
  checks packages: `guide`, `create_project`, `project_status`, `write_files`, `list_tables`,
  `profile_table`, `solve_links`, `check` and `query`. See [the Architect MCP](https://github.com/semantic-rails/semantic-rails/blob/main/docs/ARCHITECT_MCP.md).

An MCP client starts a server from its own configuration file. In the common `mcpServers` form:

```json
{"mcpServers": {
  "pigeon": {
    "command": "semantic-rails-query-mcp",
    "args": ["--path", "<absolute path of the package folder>"]
  }
}}
```

## From Python

```python
from semantic_rails import load_package, query, render_text

package = load_package("examples/pigeon")
result = query(package, {"metrics": ["emails_sent"], "by": ["account.plan"]})
print(render_text(result))
```

The public names are `load_package`, `check_package`, `catalog`, `values`, `query`,
`export`, `render_text`, `export_contract`, `profile`, and their types. A loaded package holds no connection
and may serve many callers at once; each call that needs the warehouse takes `connection=`, a map
of options. Functions that accept a `SqlExecutor` can also use an object that runs SQL.
`export`, `query`, `catalog` and `values` also take `caller_view=`,
which limits what one caller may see: hidden names and row conditions
([the query call](https://github.com/semantic-rails/semantic-rails/blob/main/docs/QUERY_CALL.md#the-arguments-of-query-beside-the-call) states what it
holds and its limits).

`export(package, call, "features.parquet")` streams the governed rows to a file and returns an
`ExportReport`. It exports every matching row unless the call sets `limit` or you pass `max_rows=`.
CSV uses UTF-8 with a header and empty fields for SQL NULL. DuckDB writes Parquet natively, an integer sum as a 38-digit decimal.
For Parquet on other warehouses, install `pyarrow`. A refusal or a dry run leaves the destination untouched.

## Warehouses

| `warehouse:` | Status |
|---|---|
| `duckdb`, `postgres`, `clickhouse` | **Supported.** Tested on every code change, on DuckDB, PostgreSQL 16 and ClickHouse 24.8. |
| `snowflake`, `bigquery`, `databricks`, `athena`, `motherduck` | **Supported.** Verified live on real accounts before each release: every kind of statement the engine writes runs there, and its answers are checked. On Snowflake this covers the standard connector (the `snowflake` extra). |
| `ducklake`, and `snowflake` through the `snowflake-adbc` extra | **Experimental.** Tested offline only. Run `semantic-rails check` on your package and compare a few answers by hand before you rely on one. |

Every connection but Athena's binds caller row conditions as statement parameters. An injected executor can opt in with `supports_parameters = True`.
The engine refuses a row condition before execution when the selected connection cannot bind it.

## Docs

- [Writing a package](https://github.com/semantic-rails/semantic-rails/blob/main/docs/PACKAGE_AUTHORING.md): the files, every key, the grammar, load findings.
- [The query call](https://github.com/semantic-rails/semantic-rails/blob/main/docs/QUERY_CALL.md): the call's keys, the reply, refusals.
- [The Architect MCP](https://github.com/semantic-rails/semantic-rails/blob/main/docs/ARCHITECT_MCP.md): building a package with an agent.
- [Public contracts](https://github.com/semantic-rails/semantic-rails/blob/main/docs/CONTRACTS.md): the v1 contract JSON for dbt and SQLMesh.
- [Changelog](https://github.com/semantic-rails/semantic-rails/blob/main/CHANGELOG.md): what each release changed.

## Support, security and license

See [SUPPORT.md](https://github.com/semantic-rails/semantic-rails/blob/main/SUPPORT.md), [CONTRIBUTING.md](https://github.com/semantic-rails/semantic-rails/blob/main/CONTRIBUTING.md),
[CODE_OF_CONDUCT.md](https://github.com/semantic-rails/semantic-rails/blob/main/CODE_OF_CONDUCT.md) and [SECURITY.md](https://github.com/semantic-rails/semantic-rails/blob/main/SECURITY.md). Semantic Rails is
licensed under Apache 2.0; see [LICENSE](https://github.com/semantic-rails/semantic-rails/blob/main/LICENSE).
