# Changelog

All notable changes to this project are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

Pending changes live as fragments in [`changelog.d/`](changelog.d/) until the next release.

## 0.4.3 — 2026-12-23 — Hosted warehouses, row-level isolation, and resilient query checks

### Added

- **Stealth hiding in `CallerView`:** Pass `hidden_as="not_defined"` so `query`, `values`,
  `catalog`, and `export` report hidden names as undefined rather than `not_permitted` (the
  default).
- **Table lineage in `catalog()`:** Call `catalog(package, tables_read=True)` to return the
  tables and columns each entry reads under the active `caller_view`, without opening a warehouse
  connection.
- **Query execution visibility:**
  - Every query reply now includes `statement_sent` (`true` when SQL reached the warehouse,
    `false` for dry runs and static refusals). Post-execution refusal messages no longer claim
    "nothing was run".
  - Engine-opened connections tag each statement with a trailing purpose comment (such as
    `/* semantic-rails: unmatched */`) for warehouse query-history attribution; `sql`, `sql_also`,
    and custom executors stay untagged, and `query_tag` works as before.
  - `render_text(..., include=["sql"])`, the Query MCP's `include: ["sql"]`, and `query --sql`
    now display side-check statements from `sql_also` with purpose headings.
  - [`docs/QUERY_CALL.md`](docs/QUERY_CALL.md) documents every statement a call may issue and
    when each is skipped.

### Changed

- **Concurrent Query MCP:** The Query MCP now runs up to four queries concurrently instead of
  serially, sharing DuckDB file connections within each call's `--duckdb-memory-limit`.
  DuckLake, MotherDuck, custom connection-factory executors, and Architect MCP calls remain
  serial.
- **Resilient side checks:** If a companion check (such as totals or unmatched-row counts)
  times out or runs out of memory, the query still returns its rows. Unmeasured checks report
  `null` and are listed with reasons in the new `not_measured` key (`[]` when complete).
  Side checks share a dedicated time budget (10s or the main query's duration, capped by
  `timeout_s`; 20s on Athena), running unmatched-row counts first.
- **Fewer warehouse round trips:** Managed connections now set session time zone and statement
  timeout once per call rather than wrapping every statement, cutting a five-statement PostgreSQL
  call from 94 round trips to 34 (with similar reductions on Snowflake and Databricks).
- **Skip redundant column summaries:** Single-page grouped queries and untimed listings on
  DuckDB, DuckLake, PostgreSQL, and ClickHouse compute `column_summaries` from the returned rows
  instead of issuing a second query.
- **Smarter clock selection under `caller_view`:** When visibility rules leave only one permitted
  clock on a multi-clock measure, queries use it automatically without prompting for `time.clock`.

### Removed

- Dropped the unused `confine_to` option from the DuckDB and DuckLake adapters.

### Fixed

- **BigQuery:**
  - Fixed catalog discovery (`check`, `profile`, and authoring tools) to scope queries to the
    package's dataset, and fixed hyphenated project IDs (`schema: my-project.my_dataset`).
  - Made `DATETIME` and `TIMESTAMP` clocks interoperable (partition pruning preserved), fixed
    `TIMESTAMP` clocks in conversions, period comparisons, period fills, and `date_add`, and
    fixed `DATE` clocks in data-through and `valid:` lookups.
  - Fixed column-comparison type checks (avoiding unsupported outer joins) and column-summary
    medians (replacing unsupported `TRY_CAST`/`DOUBLE` syntax).
- **Snowflake:**
  - Fixed catalog discovery quoting so `check`, `profile`, and authoring tools read Snowflake
    table columns.
  - Managed connections now set `WEEK_START = 1` (preventing account defaults from shifting weekly
    grains), and the standard connector now runs in the package's `timezone` to match ADBC
    (which can change `TIMESTAMP_LTZ` results in UTC packages and `date_diff`/text casts).
  - Fixed UTC `TIMESTAMP_TZ` day bucketing so window filters and period buckets align.
  - Fixed `TRY_CAST` errors in column-summary medians, added required `ORDER BY` for
    `check --against`, and removed stale `statement_timeout_seconds` from mixed-driver errors.
- **Databricks & Athena:**
  - Enforced UTC sessions on Databricks and BigQuery jobs so warehouse defaults never skew
    `TIMESTAMP`/`DATETIME` periods.
  - Fixed Athena to honor non-UTC package time zones for periods and midnight window boundaries,
    and sped up short-query polling (starting at 0.2s with backoff to 1s).
  - Quoted warehouse-reserved identifiers (e.g., `hash`, `window`, `groups`, `first`, `table`)
    on BigQuery, Databricks, and Athena, and fixed date/timestamp column summaries on Databricks
    and Athena.
- **Cross-warehouse time zones & `date_diff`:**
  - **Answer change in non-UTC packages:** On Snowflake, BigQuery, Databricks, and Athena, date
    clocks (plus snapshots, data-through, and `valid:` dates) now stay on their own calendar day
    instead of shifting from midnight UTC, and zoned timestamps now convert to the package time
    zone by instant.
  - `date_diff` between columns now evaluates zoned timestamps in the package time zone on every
    warehouse.
  - Enforced exact IANA `timezone` spelling across all platforms (catching lowercase names like
    `america/denver` on case-insensitive macOS file systems).
- **PostgreSQL types & error handling:**
  - **Answer change for `money` columns:** `money` values now return decimals (`5.00`) instead of
    integer cents (`500`) across `query`, `values`, `export`, and summaries; prior results over
    `money` columns should be re-read. Sums (with totals) and medians on `money` and `interval`
    columns now work; unsupported `money` operations (averages, shares, mixed arithmetic) return
    actionable errors.
  - Added support for `jsonb`, `inet`, `cidr`, `macaddr`, and `macaddr8` values, unsigned `oid`
    values (`>= 2^31`) with medians, and empty `"char"` strings. Unsupported types (arrays,
    ranges, composites, `regproc`, and grouped/sorted `json`) now return actionable cast advice
    instead of raw driver errors.
  - Populated `warehouse_error.code` with PostgreSQL SQLSTATEs on row-read errors, and kept
    connections alive after refused statements so subsequent checks still run on the same
    snapshot.
- **MotherDuck:** Queries, `check`, and `profile` now consistently target the configured database
  instead of falling back to the account default.
- **DuckDB memory & wide tables:**
  - Architect MCP now enforces the same 1 GB default `--duckdb-memory-limit` and private temp
    spill directory as Query MCP (clamping higher `package.yml` limits).
  - Out-of-memory errors now report `memory_limit_exceeded` and point directly to `memory_limit`
    and `--duckdb-memory-limit` (or low disk space).
  - Wide-table `profile` calls now batch columns automatically to avoid OOM errors.
- **Balances, snapshots & unmatched-row counts:**
  - Made `gaps: carry_forward` deterministic across `any()` groups and duplicate-day rows,
    matching `gaps: none`.
  - Fixed `unmatched` row counts for filtered/windowed balances, `any()` over dated tables
    (avoiding false `two_versions`), and colliding entity/chain names (e.g., `user.account` vs.
    `user_account`).
  - Reduced memory use and runtime for `unmatched` counts and `snapshot_gaps` checks, and fixed
    orderless `ROW_NUMBER()` windows rejected by Snowflake and Databricks (#688).
- **Query validation, SQL & tooling:**
  - Mismatched literal comparisons (e.g., `frame_size < 56` on a text column) now return
    `invalid_request` with the expected literal on DuckDB, PostgreSQL, and ClickHouse (fixing
    ClickHouse error-code capture and >128 KiB row-conditioned SQL).
  - Improved validation errors for constant-only metrics, `table.column` formulas, `having`
    suggestions, example-package hints, and `internal: true` names (now consistently `not_defined`,
    and reusable as new composition names under `caller_view`).
  - Fixed duplicate `result` CTE names in ranked `having` + `show` queries, colliding `any()`
    member tables (`tags` and `tags_2`), and executor column-name mapping for BigQuery dots and
    PostgreSQL >63-byte identifiers.
  - Cancelling an MCP tool call no longer crashes either MCP server.
  - `create_project(from_dbt=...)` now qualifies tables outside the package's schema and lists
    in-schema tables first.

### Security

- **Row-level isolation:** Under caller row conditions, replies no longer depend on hidden rows.
  Expressions that can fail (casts, arithmetic, totals, time truncation) are pre-evaluated across
  visible rows (`computed_values`), and comparisons validate column, parameter, and literal types
  up front (`comparison_types`). Joins on computed or mismatched keys, row conditions on
  `derived:` columns, and mismatched parameters or literals are refused before reading rows. On
  ClickHouse, visible rows are isolated first in `WITH <table>_shown`. See
  [`docs/QUERY_CALL.md`](docs/QUERY_CALL.md).
- **Consistent hiding under `caller_view`:** Hidden columns, entities, clocks, `derived:`
  columns, and `snapshot:` tables (when their `every` clock is hidden) are consistently withheld
  across formulas, `time.clock` suggestions, `any()` column names, and `same_as_metric` metadata.

## 0.4.2 — 2026-12-12 — Verified relationships, window totals, and distinct lookups

### Added

- **Architect link discovery & verification:** Inventory keys and dates with
  `list_tables(keys_only=true)`, test candidate entity groups with `solve_links`, and get scoped
  live-check link suggestions (including exact-duplicate lookups). Check summaries now surface
  zero-match links and foreign keys first.
- **Distinct lookups & concise graph links:** Mark lookup models `distinct` to deduplicate
  projected rows (with conflict checks), declare composite row keys with `unique: [...]`, omit
  unambiguous model names in `graph.yml`, and use `->?` for optional lookups.
- **Richer analytics:** Support multi-key conversions (`per user + account`), model coverage for
  freshness and period filling, replayable `now()` in row expressions, and opening/closing values
  from a single daily level.
- **Column search in `catalog`:** Search permitted physical and derived column names, and inspect
  full measure definitions on exact lookups.
- **DuckDB memory limits & embedder support:** Configure buffer limits via
  `connection.memory_limit` or Query MCP's `--duckdb-memory-limit` (1 GB default, spilling to a
  private temp folder and returning `memory_limit_exceeded` on OOM). Query MCP also accepts a
  Python connection factory.
- **Cached live checks:** Reuse successful whole-table key and relationship checks with
  `--cache-dir` and an immutable `--snapshot-id`.

### Changed

- **Window functions aggregate before combining:** `rolling`, `running`, `ytd`, `qtd`, and `mtd`
  now sum each input over the window before combining, so rates divide window totals instead of
  summing period rates, and blanks in one input no longer drop another.
- **Query MCP 30s default timeout:** Managed Query MCP queries and value listings now default to
  a 30-second deadline (pass `--timeout-s 0` to disable).
- **Environment variables take precedence:** Nonblank connection environment variables now
  override written defaults in `package.yml`.
- **Faster, cleaner `catalog` output:** Exact lookups skip unrelated grouping calculations, and
  large Query MCP text listings show compact summaries with omission counts.
- **Safer numeric stats on `min`/`max`:** Only numeric inputs expose numeric statistics; date,
  timestamp, and lossy DuckDB `BIGNUM` arithmetic are refused.

### Fixed

- Reduced DuckDB memory usage when counting unmatched rows across repeated `any()` inputs.
- Fixed date extrema operations, added checks for composite snapshot keys and incompatible
  comparisons, and flagged incomplete totals and truncated result pages in query replies.

## 0.4.1 — 2026-12-09 — Column comparisons, governed exports, and package verification

### Added

- **Column-to-column comparisons:** Compare columns directly in filters, measure conditions, and
  `if()` expressions, with full routing/visibility checks and blank-safe `!=`.
- **Governed dataset exports:** Export rows to CSV or Parquet with checksums and row counts from
  Python, the CLI, or Query MCP (`--export-dir`).
- **Richer queries & formatting:** Reorder or select output columns with `show`, keep tied
  winners via rank filters in `having`, attach parent-grain or overall measures in compositions,
  and filter listings by entity cohorts, sort on unprojected keys, or keep repeated rows with
  `distinct: false`.
- **Explicit empty-period handling:** Set `empty: zero` or `empty: blank` on `sum`, `last`, and
  `first` measures (returning `0` only when no row matched, never for all-null values).
- **Metadata & governance:** Declare business/technical `owners` and display `label` on packages,
  models, measures, and metrics; configure DuckDB file paths via `connection.path_env`; and use
  parameterized caller row conditions on ClickHouse and custom executors.
- **Package diffing & link checks:** Compare caller impact with `semantic-rails check --against`,
  inspect key/bridge cardinalities and reachability, and opt in to advisory link suggestions with
  `--suggest-links` (and Architect column-pair discovery for entityless models).

### Changed

- Raised minimum dependency versions to `anyio>=4.16.0`, `pyparsing>=3.3.3`,
  `clickhouse-connect>=1.14.0`, and `pyathena>=4.4.0`.

### Fixed

- Fixed DuckDB queries with >256 `WHERE` conditions (rewriting to `CASE`) and wider result types.
- Fixed overlapping dated-lookup counts, derived composite key resolution, `time.partial_periods`
  for windows past data coverage, and independent `gaps:` settings on multi-measure snapshot calls.
- Added an informational loader finding when a composite key repeats a column.

## 0.4.0 — 2026-12-08 — A new engine: YAML packages, one JSON call, typed answers

> **Upgrading from 0.3.x:** 0.4.0 is a clean-slate engine rewrite. 0.3 packages and calls do not
> run unchanged: rewrite packages in the new YAML format
> ([Writing a package](docs/PACKAGE_AUTHORING.md)) and send the new JSON call
> ([The query call](docs/QUERY_CALL.md)). To stay on 0.3, pin `semantic-rails<0.4`.

### Added

- **Declarative YAML packages & single JSON query call:** Define packages in small YAML files
  (`package.yml`, `graph.yml`, `models/`, `metrics/`) using a closed, SQL-free grammar. Query
  with one JSON call (`metrics`, `by`, `where`, `for`, `having`, `time`, `order`, `limit`,
  `offset`, `dry_run`) and receive SQL, rows, and a typed verdict (`defined`, `composed`,
  `more_than_one_meaning`, `not_available`, `invalid_request`, or `failed`).
- **Metric-free listings:** Omit `metrics` (or pass `[]`) with `by` to list distinct entity or
  attribute values (`SELECT DISTINCT`) with `where`, `order`, `limit`, `offset`, and `caller_view`
  support. See [listings with no metric](docs/QUERY_CALL.md#listings-with-no-metric).
- **Chained in-call compositions:** Reference newly composed metrics defined earlier in the same
  `metrics` list, subject to package rules and a 2,000-term expansion cap. See
  [compositions that build on each other](docs/QUERY_CALL.md#compositions-that-build-on-each-other).
- **Caller-scoped governance (`caller_view`):** Restrict `query`, `catalog`, and `values` per
  caller with `hidden_names`, parameterized entity row conditions, shared-table controls, and SQL
  redaction. Views fail closed and evaluate dated conditions at each row's timestamp. See
  [the arguments of `query()`](docs/QUERY_CALL.md#the-arguments-of-query-beside-the-call).

### Changed

- **Breaking — Focused Python API:** Replaced the 0.3 internals with eight public functions:
  `load_package`, `check_package`, `catalog`, `values`, `query`, `render_text`,
  `export_contract`, and `profile`.
- **Breaking — Stdio-only MCP servers:** Shipped dedicated `semantic-rails-query-mcp` (`catalog`,
  `values`, `query`) and `semantic-rails-architect-mcp` (`guide`, `create_project`,
  `project_status`, `write_files`, `list_tables`, `profile_table`, `check`, `query`) over stdio.
  Removed Streamable HTTP transport and the `server` extra. See
  [the Architect MCP](docs/ARCHITECT_MCP.md).
- **Breaking — Strict 0.4 package validation:** 0.3 files (`policies.yml`, `caveats.yml`,
  segments, examples) are rejected as `file_not_read`, `tests/` is ignored, and removed keys
  report `unknown_key`.

### Removed

- **Breaking — HTTP server & embedding server:** Removed `semantic-rails serve`, ASGI routes,
  HTTP `/mcp`, API-key auth, `Dockerfile`/`docker-compose.yml`, OpenAPI schema, and
  `semantic_rails.embedding`.
- **Breaking — Natural-language planner & REPL:** Removed `ask`, `plan`, the MCP `plan` tool,
  `OUT_OF_SCOPE` classification, `semantic-rails repl`, and the `repl` extra. Agents now discover
  fields with `catalog`/`values` and issue structured calls directly.
- **Breaking — Streamlined CLI:** Replaced the legacy command set with six commands (`query`,
  `catalog`, `values`, `check`, `export-contract`, `mcp stdio`, plus `--version`).
- **Breaking — Legacy features:** Removed package caveats and package tests, `AMBIGUOUS_PATH`
  route groups (replaced by `more_than_one_meaning` with runnable `options`), Apache Ossie
  import/export and project upgrade commands, and the `jaffle_shop`/`tpch_sf1_showcase` sample
  packages (replaced by [`examples/pigeon`](examples/pigeon)).

## Earlier releases

For releases before 0.4.0, see the [changelog at v0.4.2](https://github.com/semantic-rails/semantic-rails/blob/v0.4.2/CHANGELOG.md).
