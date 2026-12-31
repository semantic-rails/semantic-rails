# The Architect MCP server

The Architect server builds and checks a semantic package in a workspace folder: YAML files, no
SQL. An agent learns the format from its `guide` tool, looks at the warehouse with `list_tables`
and `profile_table`, writes whole files with `write_files`, tests their claims on the rows with
`check`, and tries questions with `query`. The format itself is in
[writing a package](PACKAGE_AUTHORING.md); the call in [the query call](QUERY_CALL.md).

## Starting it

```bash
semantic-rails-architect-mcp --workspace-root ./workspace --counts-only --timeout-s 60 --query-tag architect
```

- `--workspace-root`: the folder the server may write packages in (default: the folder it starts
  in). Every `project` argument is a package folder inside it, and a dbt project `create_project`
  reads must be inside it too.
- `--counts-only`: never show values in profiles and checks, whatever a call asks. The operator
  decides this, not the agent.
- `--timeout-s`: bounds each profile, each check item and each query (default 30 seconds for
  profiles and checks; no bound for a query without it).
- `--duckdb-memory-limit`: the most buffer memory of a DuckDB connection, for every tool (default
  1 GB). It works as [the Query server's](QUERY_CALL.md#catalog-and-values) does: a smaller `memory_limit`
  in `package.yml` still applies, a larger one is held to the server's, and larger work goes to a
  private folder on disk. A check that runs out of memory is `failed` and says so; the others keep
  their results. Neither server limits a DuckLake connection: it has DuckDB's default, most of the
  machine's memory.
- `--query-tag`: tags every warehouse statement of a query.

It serves over stdio; an MCP client starts it from its own configuration file, in the common
`mcpServers` form as `"command": "semantic-rails-architect-mcp"` with
`"args": ["--workspace-root", "<absolute path of the workspace>"]`. The connection comes from each
package's `package.yml` ([its options](PACKAGE_AUTHORING.md#packageyml); secrets as `*_env`
variables), read when a tool needs the warehouse: set those variables in the environment the
client starts the server with.

## The nine tools

| Tool | Beyond its listing |
|---|---|
| `guide` | topics `files`, `models`, `graph`, `metrics`, `keywords`, `check`, `query` |
| `create_project` | writes no model file; the `from_dbt` tests are uniqueness, not-null and relationship; it lists the tables in the package's `schema` first, by their bare names, and any other with its schema, as `table:` writes them; a reply that does not fit says how many models are not shown and how to read the rest |
| `project_status` | reads no rows: its findings are a static check's, errors first, cut to fit beside the file list; `read` takes package files only |
| `check` | the items of `guide("check")`, each pointing at the line that makes the claim, and the findings of the files, such as [`stranded_sibling_dimensions`](PACKAGE_AUTHORING.md#model-files). An unfiltered check probes up to eight pairs for isolated or entityless models. Set `suggest_links: false` to skip or `true` for broader discovery. Large replies retain catalog reachability and the strongest candidates. Warnings where no populated key matched come before other warnings |
| `query` | the Query server's call, key for key; `include` (`definitions`, `lineage`, `sql`) adds those sections to the text |
| `list_tables` | `keys_only: true` lists candidate keys, dates and types across the schema. DuckDB base tables have counts. A question mark means unknown. Use the returned offset for another page |
| `profile_table` | inspect the selected columns of one table |
| `solve_links` | test groups of ordered keys and individual pairs. Returns counts only and never edits files |
| `write_files` | replace whole files, then check the package |

### Build from a schema

1. Start with `list_tables(keys_only=true)`. Check uncertain columns with `profile_table`.
2. Group plausible keys by entity. Use the same order for every compound key.
3. Test the groups together using `solve_links`. For example, send
   `{"project":".","entities":{"order":["orders.(shop_id + id)","items.(shop_id + order_id)"],"shop":["shops.id","orders.shop_id"]}}`.
   For a directed test use `{"project":".","candidates":[{"from":"orders","from_cols":["shop_id"],"to":"shops","to_cols":["id"]}]}`.
4. Review coverage and competing paths. Write approved YAML and run `check`. For gaps,
   inspect the untested tables, repeat `solve_links` on plausible groups and check the revisions.
5. Smoke-test totals, repeated associations and parents without children with `query`.

A group tests each distinct endpoint once for uniqueness, then compares members to each
unique target. Counts separate null, single, multiple and missing matches. Partial reverse
coverage can mean a parent has no children. It cannot excuse multiple parents for one child.
Cardinality uses distinct source tuples with every component of both keys present.
`pairs` reports distinct pairs over complete rows. `null_rows` counts excluded rows once,
even if both sides have missing components. `NO_PAIRS` means no complete pair was observed.
Repeated pairs do not establish physical uniqueness.
When a group has no unique target, the solver can test a lookup after collapsing exact
duplicate rows across all columns. This extra probe skips tables whose row count times
column count exceeds the single-column read budget (`max_rows`, even with `full`).
The requested key checks still run. This is a separate candidate. Preserve the raw facts,
review the lookup grain and verify `key_unique` on the authored `distinct:` model.

Candidate isolation and entity coverage describe this batch. The server remembers which tables
it profiled and compared for this project during the session. It never reuses a previous
uniqueness or match result. Shared column names are unverified prompts for another pass.
Review their business meaning before probing. The package check reports the
actual model graph. A partial read or an exhausted budget leaves
evidence incomplete. Narrow a batch above 512 endpoints or 512 comparisons.

To inspect one unbound column, call `check` with
`{"project": ".", "models": ["shipments"], "source_column": "pickup_depot_code", "suggest_links": true}`.
Use the column’s exact warehouse spelling. Only comparisons for that source consume the pair
budget. Each proposal names the target entity and counts source rows with a null key, zero
matches, one match or multiple matches. Competing entities are marked
ambiguous. For more candidates, repeat the call with the `suggestion_offset` shown in the reply.
If the probe cap interrupted discovery, use `suggestion_pair_limit` to examine more pairs.

`write_files` writes files whole, in one transaction, then loads the whole package; `delete`
(`["metrics/old.yml"]`) removes files in the same transaction, and a file that is not there stops
the whole write. Nothing is echoed; the reply is at most 1,000 characters and lists every finding
as file, line, problem and fix, or says the package loads. Only `package.yml`, `graph.yml`,
`models/*.yml` and `metrics/*.yml` are package files.

Ordinary `list_tables` and `profile_table` calls without `keys_only`

- Read-only, with no temporary table. Each reply is at most 1,000 characters (`list_tables` with a
  `table`, 4,000): its first line says what was read, how many statements and seconds; its last
  line is a plain verdict.
- Above `max_rows` (default 1,000,000) a table is read as a sample, and the first line says so. A
  sample never reports a column as unique: it says `NOT MEASURED` and names `full: true`.
- Past the timeout the reply says `STOPPED` and what is known.
- Their short value lists and smallest and largest text show a key whose values carry a prefix
  before its key line is written. Nothing under `counts_only`.

## What the replies promise

- Every finding names its file, line, problem and fix; nothing the agent wrote is echoed, but a
  reply names package files and warehouse tables, its subject.
- A reply that does not fit its bound says how to get the rest through the tools.
- A package that does not load is answered with its check report, so the next step is always a
  file to fix.

## The Query server, for the agent that asks questions

Once a package checks clean, the agent that asks questions uses the Query server (see the
top-level [README](../README.md)), which shows SQL only on a dry run or when `include` asks.
`--typed` adds the typed result as `structuredContent` beside a one-line text; without it a reply
is the rendered text alone. Start it with `--typed` only for a client that reads
`structuredContent`: the one line holds the verdict, and no row, reason or fix.
`--timeout-s` and `--query-tag` are the operator's, never the agent's.
