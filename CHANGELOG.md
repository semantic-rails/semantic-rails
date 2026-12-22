# Changelog

All notable changes to this project are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

Pending changes live as fragments in [`changelog.d/`](changelog.d/) until the next release.

## 0.4.2 — 2026-12-12 — Verified relationships, window totals, and distinct lookups

### Added

- The Architect can inventory keys and dates with `list_tables(keys_only=true)` and test
  candidate entity groups with `solve_links`. A live check offers scoped link suggestions
  for isolated and entityless models. The server tracks untested tables across batches
  and tests exact duplicate rows as possible lookups. Pair cardinality uses complete tuples
  and reports excluded rows separately. All suggestions require author review.
  Check summaries show warnings for links and foreign keys with no matches among
  populated keys before other warnings.
- Search permitted physical and derived column names in `catalog`. Exact lookups can show
  the measure definition.
- Match conversion events on several keys with `per user + account`. Each base event counts
  once, including those without a match.
- Declare model coverage for freshness reporting and period filling. Per-period statistics
  include zero-valued periods according to the measure's empty policy and the query's fill
  policy. Use a replayable `now()` in row expressions and read opening and closing values
  from a single daily level.
- The Query MCP accepts a connection factory for Python embedders.
- Lookup models can use `distinct` to keep each combination of physical columns once.
  Live checks test the projected rows for conflicting keys. A separate model over the
  same table can still count every payment.
- Embedded DuckDB accepts `connection.memory_limit`. The Query MCP defaults to a 1 GB buffer
  ceiling per managed connection, configurable with `--duckdb-memory-limit`. A DuckDB
  allocation failure returns `failed` with the new `warehouse_error.kind`
  `memory_limit_exceeded`. A limited connection moves larger work to a private folder under
  the system temp directory, removed when the call ends.
- Omit a link's model in `graph.yml` when exactly one holds the required keys, or select
  it by filename. Use `->?` for an optional lookup that allows missing keys.
- List the columns that identify a row with `unique: [store_id, order_id]`. Package
  checks verify the combination.
- Live checks read current rows by default. Supply both `--cache-dir` and an immutable
  `--snapshot-id` to reuse successful whole-table key and relationship checks.

### Changed

- Exact-name catalog requests compute groupings only for the requested measure
  or metric inputs. Name suggestions skip grouping calculations.
- Large Query MCP text listings show names by kind, omission counts and a hint for requesting
  full detail. Exact catalog lookups and typed replies stay complete.
- When a connection sets both an option and its environment variable, a nonblank environment
  value now takes precedence. A blank or unset variable uses the written default.
- Managed Query MCP queries and value listings now have a 30-second default deadline for
  connection setup and statements. Dataset exports use the opening deadline and the connector's
  streaming timeout. Set `--timeout-s 0` to disable the default.
- The catalog offers numeric statistics on a `min` or `max` measure when its input is known
  to be numeric. For an untyped column, query and streaming export check its warehouse type.
  Supported numeric columns keep their calculations. Date and timestamp inputs receive a
  refusal, as does DuckDB `BIGNUM` arithmetic that could silently round wide integers.
- `rolling`, `running`, `ytd`, `qtd` and `mtd` sum each input before combining totals.
  A blank in one input no longer discards another input from the same period.
  A rate divides the two window totals. Earlier versions summed individual period rates.
  For products of measures or fixed offsets, apply the window to each additive total first.

### Fixed

- DuckDB checks repeated inputs to `any()` together when counting unmatched rows, keeping
  the original row counts and distinct missing keys while reducing memory use.
- Date extrema expose compatible operations. Package checks catch composite snapshot keys and
  incompatible comparisons. Query replies identify incomplete totals and truncated result pages.

## 0.4.1 — 2026-12-09 — Column comparisons, governed exports, and package verification

### Added

- Compare columns in row and result filters, measure conditions, and `if()` expressions.
  Both operands follow the same routing and visibility rules, and `a != b` keeps a row where
  either value is blank.
- Select and reorder answer columns with `show` and keep tied winners with a rank filter in `having`.
- Export governed rows to CSV or Parquet from Python, the CLI, or a Query MCP server started with
  `--export-dir`. Each completed export includes a checksum and row count.
- Query compositions can attach a measure at a parent grouping or overall, and rank grouped
  results. A call with parent values only groups the rows a listing of the same `by` reads.
  Listings can filter by entity cohorts, sort on unprojected keys, and preserve repeated
  observations with `distinct: false`. Null predicates accept upper- and lowercase keywords.
- A `sum`, `last` or `first` measure can set `empty: zero` or `empty: blank` to say what it reads
  where no row matched. `0` is read only where no row matched: rows whose values are all blank
  still read blank.
- DuckDB packages can name their database file through `connection.path_env`, an environment
  variable read when a call connects.
- Packages, models, measures, and metrics can declare business and technical owners, and measures
  and metrics a display `label`: each one line of at most 200 characters. The catalog, query
  definitions, and package checks carry the resolved owners, and the catalog's text shows a
  label. Each of these keys is written in a reply only when it has a value, so a reply for a
  package that declares none is, key for key, the reply 0.4.0 gave.
- Package checks report declared key and bridge cardinalities and catalog reachability.
  Opt in to advisory key discovery with `--suggest-links`. Use `semantic-rails check --against`
  to review caller changes, proposed route pins and optional same-snapshot endpoint counts.
- The Architect check reports models with no entity keys and can suggest advisory column pairs
  for an author to review. Focus on a source column and page through candidates with match counts.
- ClickHouse accepts parameterized caller row conditions for queries and value listings.
  Injected executors that support parameters can use their package's SQL dialect for these calls.

### Changed

- Minimum dependency versions rise to the ones the release is tested with: `anyio` 4.16.0 and
  `pyparsing` 3.3.3, and in the extras `clickhouse-connect` 1.14.0 and `pyathena` 4.4.0.

### Fixed

- Dated lookups count overlapping versions once per affected row and full composite key.
  Lookup counts also resolve derived key columns.
- DuckDB handles long filter conjunctions: a `WHERE` of more than 256 conditions is written as
  `CASE` arms there, and a narrower one is the `AND` it was. Result column types scale to wider
  queries.
- The loader reports an informational finding when a composite key repeats a column.
  Existing declarations continue to load and use the column order as written.
- A total whose window starts after the last day of data now identifies the window in
  `time.partial_periods` and names that last day in the text reply.
- Two snapshot measures of one table with different `gaps:` settings each keep their own when one
  call reads both. Before, the first measure's setting was used for both.

## 0.4.0 — 2026-12-08 — A new engine: YAML packages, one JSON call, typed answers

**Upgrading from 0.3.8:** 0.4.0 is a new engine, and nothing written for 0.3 runs on it
unchanged. A 0.3 package does not load and no command converts one: rewrite it in the new format
([Writing a package](docs/PACKAGE_AUTHORING.md)). A 0.3 call is answered `invalid_request`: send
the new call ([the query call](docs/QUERY_CALL.md)). The HTTP server, the natural-language
planner, the REPL and most command-line commands are removed; the command line, the two MCP
servers over stdio and eight Python functions remain. To stay on the 0.3 engine, pin
`semantic-rails<0.4`.

### Added

- A call with `metrics` left out or `[]` and at least one `by` entry lists the distinct values of
  its `by` entries (an entity alone: its keys), verdict `defined`, as a `SELECT DISTINCT` on
  DuckDB, PostgreSQL and ClickHouse. `where`, `order`, `limit` and `offset` apply; the rows come
  from the one table that reaches every name the call writes, and are exactly the groups a count
  of that table's rows would show when that count's measure pins no clock (a snapshot table lists
  every day's rows), under a caller's view too. Names no table reaches are `no_route`; a name that
  table reaches two ways with no route is `more_than_one_meaning`; names more than one table
  could list are `unsupported`; and `time`, `having`, `for` and `any()` are refused, since nothing
  counts the rows. A dated attribute is read at that table's only clock, as of now when it has
  none or, unless it is a snapshot table, when it lists the members of the attribute's entity,
  and is `unsupported` when it has several and the attribute would be read at a row's clock, or
  when that table is itself dated and the entry reads its own entity back from its rows (a column
  of its own lists every version's value); `time.measures` says which in one entry with
  `measure: ""`. A call with neither a metric nor a `by` entry is `invalid_request` at
  `metrics`. See [listings with no metric](docs/QUERY_CALL.md#listings-with-no-metric).
- A composition in `metrics` may name a new name given earlier in the same list; it is read as if
  written out, under every rule a formula has, and stays `composed`, with the written-out formula
  in `composed_columns`. A composition that names itself or one given later, a filter on one that
  names no measure or metric, and chained compositions that hold more than 2,000 terms in all,
  written out, are `invalid_request`; a new name that `graph.yml` disallows for an entity is
  `not_available`, `forbidden_by_rule`. See
  [compositions that build on each other](docs/QUERY_CALL.md#compositions-that-build-on-each-other).
- `query`, `catalog` and `values` take a `caller_view` that limits what one caller may see:
  `hidden_names`, row conditions by entity whose values are bound as statement parameters, whether
  shared tables are accepted, and whether the caller sees SQL. A hidden name is `not_available`,
  `not_permitted`, in every spelling a call can write: an entity alone, as any step of a chain
  (`customer.store`) and through each of its roles; a `derived:` column that reads a hidden column
  is hidden with it; a call by time whose measure a hidden clock dates is refused, and so is a
  snapshot measure with no time; and where a statement of an answer reads a column a hidden name
  stands for, the reply's SQL and lineage are withheld. A view never fails open: a `hidden_names`
  entry the package does not define is `invalid_request` at `caller_view.hidden_names`, a table
  that cannot reach a filtered entity is refused, and every statement is checked against the view
  before it is sent. A condition tested through a dated table is tested at the row's own moment in
  the package's `timezone`. Three limits in 0.4.0: a row condition relies on the keys the package
  declares (`check` fails `key_unique` where the data breaks one); overlapping versions on an
  entity whose only table is dated count a row once for each (`check` reports `valid_overlaps`);
  and ClickHouse binds no parameter, so a call under a row condition is `unsupported` there. See
  [the arguments of `query()`](docs/QUERY_CALL.md#the-arguments-of-query-beside-the-call).

### Changed

- **Breaking:** 0.4.0 is a new engine. A package is one folder of small YAML files
  (`package.yml`, `graph.yml`, `models/`, `metrics/`) in which every definition is one line of a
  small, closed grammar, with no SQL. An agent asks one JSON call by name (`metrics`, `by`,
  `where`, `for`, `having`, `time`, `order`, `limit`, `offset`, `dry_run`) and gets the SQL, the
  rows and a verdict: `defined`, `composed`, `more_than_one_meaning`, `not_available`,
  `invalid_request` or `failed`. See [Writing a package](docs/PACKAGE_AUTHORING.md) and
  [the query call](docs/QUERY_CALL.md).
- **Breaking:** A 0.3 package does not load as it stands: rewrite it in the new format. Its
  `policies.yml`, segments, examples and `caveats.yml` are refused as `file_not_read`, a `tests/`
  folder is noted and not read, and each key the new format dropped is `unknown_key`, with the
  keys accepted there. A 0.3 call is answered `invalid_request`, naming each key a call does
  not have.
- **Breaking:** The Python facade is `load_package`, `check_package`, `catalog`, `values`,
  `query`, `render_text`, `export_contract` and `profile`, with their types. The 0.3 engine's
  modules are removed with it.
- **Breaking:** The Query MCP server has three tools, `catalog`, `values` and `query`, and its
  own program, `semantic-rails-query-mcp --path <package>` (`semantic-rails mcp stdio` serves
  the same). The Architect MCP server (`semantic-rails-architect-mcp --workspace-root <folder>`)
  has eight: `guide`, `create_project`, `project_status`, `write_files`, `list_tables`,
  `profile_table`, `check` and `query`. Both serve over stdio only: the Architect's Streamable
  HTTP transport and the `server` install extra are removed. See
  [the Architect MCP](docs/ARCHITECT_MCP.md).

### Removed

- **Breaking:** Package caveats are removed: no reply carries a caveat warning, a package's
  `caveats.yml` is refused at load as `file_not_read`, and the `caveat_applies` package-test
  kind is gone with package tests.
- **Breaking:** The command line has six commands: `query`, `catalog`, `values` (in place of
  `valid-values`), `check`, `export-contract` and `mcp stdio`, plus `--version`. Each takes the
  package folder with `--path`, or runs in it. Removed: `init`, `setup`, `debug`, `doctor`, the
  `profile` and `project` commands, `packages`, `ls`, `discover`, `inspect`, `compile`,
  `validate`, `validate-config`, `parse-config`, `build-package`, `test-package`,
  `diff-package`, `impact-report`, `promote-package`, `build-options`, `run-examples`,
  `segment-validate`, `segment-explain`, `segment-preview`, and `mcp setup`, `mcp doctor` and
  `mcp client-config`. Removed options: choosing a package by name, the environment and audience
  options, `catalog`'s tag filter, and `check`'s package tests, comparison with a base revision
  and artifact output.
- The bundled `jaffle_shop` and `tpch_sf1_showcase` sample packages and the two example package
  files that came with them are removed; [`examples/pigeon`](examples/pigeon) is the example
  package.
- **Breaking:** The HTTP server is removed: the `semantic-rails serve` command, the ASGI app
  (`semantic_rails.asgi:app`), the `/api/v1/*` routes, the Streamable HTTP `/mcp` endpoint, the
  `SEMANTIC_RAILS_API_KEYS` / `SEMANTIC_RAILS_API_KEY_FILE` key check, the `Dockerfile` and
  `docker-compose.yml` that ran it, the shipped `http_api.v1.openapi.json` contract and the
  `semantic_rails.embedding` module. Use the command line, the MCP servers over stdio or the
  Python functions of `semantic_rails`.
- **Breaking:** The natural-language planner is removed: the `semantic-rails ask` and
  `semantic-rails plan` commands, the query MCP's `plan` tool and the HTTP `POST /api/v1/plan`
  route are gone, with the question classifier and its `OUT_OF_SCOPE` refusal. An agent finds
  names with `catalog` and `values` and sends the call itself with `query`.
- The interactive REPL is gone: the `semantic-rails repl` command, its home screen and its
  `author` wizards. Author a package by writing its YAML files or through the Architect MCP. The
  `repl` install extra is gone, and the `all` extra no longer installs questionary or rich.
- **Breaking:** The `AMBIGUOUS_PATH` refusal and its route groups are removed. A call that reads
  more than one way is the verdict `more_than_one_meaning`: nothing runs, `options` lists each
  reading as one thing to send, and `routing` lists the ways. See
  [what comes back](docs/QUERY_CALL.md#what-comes-back).
- **Breaking:** Package upgrade and Apache Ossie interchange are removed: the
  `semantic-rails project upgrade`, `semantic-rails export --format ossie` and
  `semantic-rails import --from ossie` commands and the Architect MCP's `upgrade_project` tool
  are gone. 0.4.0 reads and writes no Ossie document. A package in an earlier form does not
  load: each key the new format dropped is `unknown_key`, with the keys accepted there; rewrite
  it by hand. `semantic-rails export-contract` remains.

## Earlier releases

For releases before 0.4.0, see the [changelog at v0.4.2](https://github.com/semantic-rails/semantic-rails/blob/v0.4.2/CHANGELOG.md).
