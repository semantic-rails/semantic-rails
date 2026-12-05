# Package Authoring

Semantic Rails packages are authored as a directory of YAML files. The authoring
contract is the v1 contract — `schema_version: 1`, with the loader normalizing the
ergonomic surface into the runtime `PackageConfig`.

This guide is the canonical narrative and per-attribute authoring reference for
the public engine.

## Measures vs metrics — the conceptual split

Before any syntax: understand the two layers.

**Measures are primitives.** A measure is a columnar fact (a sum, a count, a
count-distinct) that the API can query flexibly — by any reachable entity, time
grain, dimension breakdown, or aggregation function within the measure's allowed
set. Measures are the building blocks. ARR is a measure: sum of monthly ARR
contributions, queryable by customer, by segment, by month.

**Metrics are governed access patterns.** A metric is a named, stable contract
that codifies a specific use of one or more measures — with conditions, filters,
time alignment, or composition (ratio, cumulative, derived). Metrics exist for
governance and clarity. NRR is a metric: `(start_arr + expansion_arr − churn_arr)
/ start_arr` with specific cohort and time-alignment conditions.

Implications:

- Not every measure needs a metric. Many measures are queryable as primitives.
- The catalog lists `measures` and `metrics` as distinct surfaces. Both are
  queryable; only metrics carry stable governance.
- Measures do not auto-publish to metrics. If you want a measure exposed as a
  governed metric, write it explicitly in the `metrics:` block.

## Quickstart: `init` a directory package

The fastest way to a working package from a pip install is the split-layout
scaffold:

```bash
semantic-rails init my_pkg --yes
semantic-rails project status --path ./my_pkg
semantic-rails project validate --path ./my_pkg
semantic-rails repl --path ./my_pkg
semantic-rails ask --path ./my_pkg "total amount by event type" --run
semantic-rails mcp setup --path ./my_pkg
```

From a source checkout, prefix the same commands with `uv run`.

Inside the REPL, `author` is the guided package-management entry point:

```text
semantic-rails [my_pkg] › author
  1. Model/entity — connect a table and define its business grain
  2. Dimension — something people group or filter by
  3. Time — when an event or state occurred
  4. Measure — a primitive count, sum, or aggregatable fact
  5. Metric — a stable governed KPI built from measures or metrics
  6. Segment — a reusable entity cohort
  7. Calendar — the date spine rolling, prior-period and growth metrics need
```

Use `author metric` (or any other kind) to skip the first menu. The flow lists
valid package objects where a reference is required, recommends the common
choice, shows the target file and YAML before writing, calls out exact or
similar existing definitions as soon as you name the object (choosing other
wording asks for the key and label again), and defaults every create/update
confirmation to No. Press Ctrl-C, or type `cancel` at a text prompt or list, to
stop without writing (in an arrow-key list, `cancel` picks an option containing it,
such as "Cancelled orders"). In arrow-key pickers a suggested default is a
placeholder: typing replaces it. Managing an existing object starts every prompt at its saved
value, even a value the menu does not otherwise list, so pressing Enter
throughout leaves it as it was. Changing a measure's default aggregation warns
and names the metrics whose numbers change. Successful edits are parse-validated
and can be restored with `undo` during the same REPL session. A failed parse
restores the original files automatically.

`author model` lists the tables in the package's DuckDB file. When the seed files
changed after that file was built, it prints the `STALE_SEED_DATABASE` warning and
its rebuild command first. It refuses a new typed name that is neither a table in
that file nor a relation pipeline. It doesn't pre-tick `_cents` columns as money
amounts: as currency they would print cents as dollars. Publish them in dollars
with a measure such as `amount_cents / 100.0`.

Rolling windows, prior periods and growth fill empty periods from the engine's
implicit Gregorian calendar ([Fill and the calendar](QUERY_CALL.md#time-windows-in-depth)), whether or
not the package authors a calendar; ClickHouse has none, so it refuses them.
`author metric` offers these metrics only once the package has a calendar. A
calendar is a model whose graph entity has `kind: time`: one row per day in a
`date_day` column, plus `week_start`, `month_start`, `quarter_start` and
`year_start` date columns (see `models/core/calendar.yml` in the bundled package).
`author calendar` writes it from your date-spine table. Its columns are ordinary
dimensions: an authored default calendar's `date_day` and `week_start` to
`year_start` columns are not used for bucketing, so weeks are ISO Monday weeks
even if its `week_start` names Sundays.

Fiscal and other non-default calendars (a `calendar_id` other than `default`) are
not supported in this release. A call cannot name a calendar (`time.calendar_id` is
refused), and a `grain` on a clock whose model is bound to one refuses with
`REWRITE_NOT_SUPPORTED` (`details.reason: calendar_not_supported_yet`); authored fiscal
calendars return in a later release.

`validate` is intentionally the safe, parse-only check. `validate runtime`,
`validate examples`, `validate tests`, and `validate full` may query or refresh
the configured warehouse, so the REPL describes that operational boundary and
asks before continuing.

`init <name>` writes a **directory package**: `package.yml`, `graph.yml`,
`models/`, `metrics/`, `examples/`, `tests/`, and starter CSV data. Directory
packages are loaded by pointing `--path` at the directory:

```bash
semantic-rails catalog --path ./my_pkg --view summary
semantic-rails plan --path ./my_pkg --intent "monthly revenue"
semantic-rails mcp setup --path ./my_pkg
semantic-rails serve --path ./my_pkg --host 127.0.0.1 --port 8091
```

Architect MCP and the REPL use the same workspace-scoped model, metric, and
segment upsert service. Architect MCP can run the workflow from an MCP client;
the REPL gives terminal users the same parse-safe mutations with interactive
choice guidance and previews. The CLI `init` path remains the deterministic
terminal baseline for scaffolding a public release.

Optional local defaults are separate from package authoring. If you want the
human-facing CLI to use this package when you omit `--path`, run:

```bash
semantic-rails profile init --package-path ./my_pkg
semantic-rails profile show
```

This writes `~/.semantic_rails/profiles.yml` (or
`$SEMANTIC_RAILS_HOME/profiles.yml`). Treat it like a dbt profile: useful for a
developer machine, not checked into the package, not a secret store, and not
hosted control-plane configuration.

Without `--package` or `--path`, a command uses the package directory it runs in
(or a parent), then this profile. With neither, at an interactive terminal, `repl`
and bare `semantic-rails` open a home screen, and `ask`, `ls` and `project` offer
the bundled `jaffle_shop` sample package (default No); everything else stops and
lists how to choose a package. Scripts that want the sample pass
`--package jaffle_shop`.

The home screen, also the REPL's `home` command, offers:

- **Open**: a package found in or below the working directory (a bounded scan that
  skips hidden, build and dependency folders), or any folder by path.
- **Create**: the starter package `init` writes, in a new folder.
- **Import a dbt project**: pick models from a dbt-duckdb project's `target/`
  (after `dbt build` and `dbt docs generate`). It creates a package over DuckDB data
  that dbt builds (`seed: {kind: external}`) and imports the models as
  `import_dbt_project` does (see [ARCHITECT_MCP.md](ARCHITECT_MCP.md#dbt-projects)).
  Point the dbt profile's `path` at the package's `data/<package_id>.duckdb`. A
  failed or cancelled import keeps nothing.
- **Try the bundled sample**, labelled as sample data.

`validate-config` and `project validate` write a `.compiled/manifest.json` next
to the package. The manifest holds `package_id`, a content `fingerprint` of the
source, and pre-rendered catalog variants the runtime can serve without
recompiling; a stale fingerprint falls back to live compute. Pass `--no-manifest`
to `validate-config` to skip writing it.

Single-file packages are loaded by pointing `--path` at the **file**, not the
directory. They can still have sibling `examples/` and `tests/` directories next
to the `package.yml`; `run-examples`, `test-package`, and `check` pick them up
from the file's parent directory, and `build-package` bundles them plus the
referenced seed SQL.

Two rules apply to directory packages:

1. `graph.yml` and `models/` are required — a directory source without them is
   rejected.
2. `package.id` must equal the directory name (`configs/semantic_rails/shop/`
   must declare `package.id: shop`); validation fails on a mismatch.

## Directory layout

```
configs/semantic_rails/<package>/    # directory name must match package.id
  package.yml          # identity, warehouse, connection, seeds, defaults
  graph.yml            # canonical entities and explicit relationships
  defaults.yml         # optional — package-wide defaults, instead of package.yml `defaults:`
  policies.yml         # optional — visibility / access / release labels
  caveats.yml          # optional — advisory interpretation context
  models/              # one file per warehouse table or mart
    <model>.yml
  metrics/             # optional — governed access patterns
    <metric>.yml
  segments/            # optional — entity-bounded membership filters
    <segment>.yml
  examples/            # optional — runnable example queries
    <example>.yml
  tests/               # optional — package-local regression tests
    <test>.yml
```

The loader merges every YAML file under `models/**`, `relations/**`, `metrics/**`
and `segments/**` into a single `PackageConfig`. At the root it reads only
`package.yml`, the block files `defaults.yml`, `graph.yml`, `relations.yml`,
`metrics.yml`, `segments.yml`, `policies.yml` and `caveats.yml`, and those four
directories; the package tools read `examples/` and `tests/`. Loading refuses any
other root YAML file or root directory holding YAML (a `policies/` directory, a
`notes.yml`, a `defaults.yaml`), because its contents would be silently ignored;
write tests and examples as files under `tests/` and `examples/`, not in a root
`tests.yml` or `examples.yml`. A name that starts with `_` or `.` stays ignored.

The loader doesn't follow directory symlinks, so loading refuses one anywhere in the
package that could hide package input (a `policies -> ../shared/policies` link, a symlinked
`models/` or `models/core/`) unless its root name starts with `_` or `.`. A link could hide
input when it is or sits under `models/`, `relations/`, `metrics/`, `segments/`,
`examples/` or `tests/`, or when its target holds a `.yml` or `.yaml` file, a directory
symlink or a directory it can't read. Copy the directory or link its files instead: a file
symlink is read like any other file. A link to a folder of data files only, such as
`data -> ../shared/data` holding the warehouse file or seeds, loads, and Architect writes
and `semantic-rails project upgrade` leave it in place.

Each block and each object is read from one place. Loading refuses a block declared
both in `package.yml` and in its own file (a `defaults:` block beside `defaults.yml`),
and an object id defined twice (a model in `package.yml` `models:` and in a file under
`models/`, or in two files), instead of letting one replace the other.

## What the loader does for you

Setting `package.namespace` (or letting it default to `package.id`) buys you a lot
of YAML you never have to write. The contract leans hard on this — author the
business meaning; the loader fills in identifiers and traversal.

| Authored | Auto-derived |
|---|---|
| `package.namespace + key` | `id`, `name` for every object |
| `graph.entities.<x>.key` | Key dimensions on every model that exposes the entity |
| `model.entities:` block with FK references | Default `RelationshipConfig` between every co-declared pair |
| `model.entities.<primary>.key` matches `model.grain` | Primary entity (no marker needed) |
| `times:` block on a model | Backing date/timestamp dimension |
| `accumulation: { kind: flow }` | `default_aggregation = sum` and the allowed-aggregation set |
| `model.variants:` rollup entries | Exact `AggregateRelationConfig` rows the planner can route to |

If you need to override a derived ID (typically because external systems hard-code
a public reference), use the `as:` escape hatch.

### Derived-ID grammar

Knowing the grammar lets you predict every queryable ID before running `catalog`
(`<ns>` is `package.namespace`):

| Kind | Grammar | Example (starter package, `namespace: mypkg`) |
|---|---|---|
| Entity | `entity.<ns>_<entity_key>` | `entity.mypkg_order` |
| Dimension | `dimension.<ns>_<entity>_<dimension_key>` | `dimension.mypkg_order_channel` |
| Temporal role | `temporal_role.<ns>_<entity>_<time_key>` | `temporal_role.mypkg_order_ordered_at` |
| Measure | `measure.<ns>.<measure_key>` | `measure.mypkg.order_count` |
| Metric | `metric.<ns>.<metric_key>` | `metric.mypkg.revenue_usd` |

Notes:

- Measures and metrics use a **dot** between namespace and key; entities,
  dimensions, and temporal roles use underscores throughout.
- Dimension and temporal-role ids use the **entity** name, not the model id: the
  `orders` model's entity is `order`, so its `channel` dimension is
  `dimension.mypkg_order_channel`, not `dimension.mypkg_orders_channel`.
- Auto-created key dimensions collapse a duplicated entity prefix: the
  `customer` entity's `customer_id` key column becomes
  `dimension.mypkg_customer_id`, not `dimension.mypkg_customer_customer_id`.
  An FK column on another model keeps its full name:
  `dimension.mypkg_order_customer_id`.
- Dimensions auto-created from `times:` blocks use the backing column name
  (`dimension.mypkg_order_ordered_at`).
- `as:` overrides any of these (jaffle's `temporal_role.jaffle_order_time` is an
  `as:` override of the derived `temporal_role.jaffle_order_ordered_at`).

## Minimal example

A working `shop` package with one entity, one model, one measure, and one metric:

```yaml
# package.yml
schema_version: 1

package:
  id: shop
  namespace: shop
  warehouse: duckdb
  default_db: data/shop.duckdb
  seed: { kind: sql_script, source: data/seed.sql }
```

```yaml
# graph.yml
graph:
  entities:
    order:
      label: Order
      key: [order_id]                 # always a list; validation refuses a scalar
      model: orders                   # which model declares this entity as primary
      disallowed_names: [ord_id, orderid]
    customer:
      label: Customer
      key: [customer_id]
      model: customers                # see customers model below
      disallowed_names: [cust_id, custid, customerid]
```

```yaml
# models/orders.yml
model:
  id: orders
  label: Orders
  relation: shop_order
  # The graph's `model:` pointer marks this model as primary for `order`;
  # the order key keys its rows.

  entities:
    order: {}                         # primary (rows keyed by graph's order.key)
    customer: {}                      # FK reference; column = graph's customer_id

  times:
    ordered_at:
      label: Order time
      column: ordered_at
      kind: timestamp
      class: event_time
      supported_grains: [day, week, month, quarter, year]
      default: true

  dimensions:
    status:
      label: Order Status
      kind: categorical

  measures:
    order_count:
      label: Order Count
      kind: entity_count
      entity_key: order_id            # the key COLUMN, not the entity name
      accumulation: { kind: event }
      value_type: count

    revenue_usd:
      label: Revenue (USD)
      kind: aggregate
      expr: amount_usd
      default_agg: sum
      accumulation: { kind: flow }
      value_type: currency
```

```yaml
# models/customers.yml — every graph entity needs a model: pointer
model:
  id: customers
  label: Customers
  relation: shop_customer

  entities:
    customer: {}                      # primary (grain = graph's customer.key)

  times:
    signed_up_at:
      label: Signup time
      column: signed_up_at
      kind: timestamp
      class: event_time
      supported_grains: [day, week, month, quarter, year]
      default: true

  measures:
    customer_count:
      label: Customer Count
      kind: entity_count
      entity_key: customer_id         # the key COLUMN, not the entity name
      accumulation: { kind: event }
      value_type: count
```

```yaml
# metrics/revenue.yml
metrics:
  revenue_usd:
    label: Revenue (USD)
    description: Total revenue. Codified for stable reference.
    kind: aggregate
    measure: revenue_usd
    value_type: currency
```

This package compiles to:

- One entity (`order`) plus the `customer` reference (FK).
- One model with a primary entity, one time role, one categorical dimension,
  two measures.
- One metric (`metric.shop.revenue_usd`) — the `order_count` measure is
  queryable directly as a primitive without a corresponding metric.

## `package.yml`

Declares identity and runtime targets.

```yaml
schema_version: 1

package:
  id: shop
  namespace: shop
  warehouse: duckdb               # or snowflake
  default_db: data/shop.duckdb    # required for duckdb
  seed: { kind: sql_script, source: data/seed.sql }

defaults:
  dimension: { groupable: true, filterable: true }   # filterable: false refuses it in every
                                                      # caller's filter (POLICY_DENIED)
  time:
    timezone: UTC
    supported_grains: [day, week, month, quarter, year]
```

`default_db`, a seed's `source` and its `post_sql` are paths relative to the package directory,
and stay inside it: an absolute path or a `..` segment fails to load with `INVALID_CONFIG`.
One exception: the `default_db` of a `seed.kind: external` package inside a dbt project (a
directory above it holds `dbt_project.yml`) may use `..` to name a file inside that dbt
project, such as the DuckDB file `dbt build` writes at the dbt root. An operator can allow
other paths with `SEMANTIC_RAILS_ALLOW_EXTERNAL_PACKAGE_PATHS=1`; see
[Deployment](DEPLOYMENT.md).

Every package is checked with one set of authoring rules when it loads, in every layout;
see [Refused legacy forms](#refused-legacy-forms) for the shapes earlier releases accepted.

`defaults.observation_scope` sets where a sum or count is judged to have data, so that a
group with no rows reads `0` rather than `NULL`. `dataset` (the default) judges it across the
measure's own rows under its authored conditions and the caller's row filters: if store 5 sold
no apples, "apples at store 5" reads `0`, as in a breakdown by store. `query` judges it inside
each query's filters, so the same question reads `NULL` with `NO_DATA_IN_SCOPE`; experiments
that must not mistake a filtered-out population for zero want it. A query's own
`observation_scope` overrides it, and any other value is `INVALID_CONFIG`. See
[Empty groups](QUERY_CALL.md#empty-groups-null-or-0).

### DuckDB seeds and externally built databases

`seed.kind` says who builds the file at `default_db`:

- `sql_script` (a SQL file) or `csv_dir_duckdb` (a directory of CSVs plus
  optional `post_sql`): the runtime builds the database only when the file is
  missing. It records package provenance and a content hash of the seed files
  inside the new file. When those files change later, queries and runtime
  validation return a `STALE_SEED_DATABASE` warning with the command that
  deletes the file; the next run rebuilds it from the current seed. If warehouse
  execution fails on that stale database, the same warning and command are
  included in the error's `details.warnings`. Publication is
  atomic and never overwrites a file another process created in the meantime.
  If the filesystem cannot publish without an overwrite (for example one
  without hard links on POSIX), creation fails with `INVALID_CONFIG`; build the
  database explicitly on a supported filesystem before starting the runtime.
- `external`: another tool (for example `dbt build` with dbt-duckdb) builds and
  owns the file. It takes no `source` or `post_sql`, and the runtime only reads
  the file: a missing file is an `INVALID_CONFIG` error.

```yaml
package:
  warehouse: duckdb
  default_db: data/warehouse.duckdb   # the file dbt-duckdb writes
  seed: { kind: external }
```

Relations may be schema-qualified (`relation: main_marts.fct_orders`). The
validation probe checks the relations the package reads, including views and
stored sources of relation pipelines. If an existing database lacks any of
these relations, the runtime raises `INVALID_CONFIG` with
`details.missing_relations` and leaves the file intact, regardless of its seed
provenance. Have the owner (such as dbt) build the missing relations. For a
disposable database generated from this package's seed, stop its users, back
up any data you need, and explicitly remove the database file before
restarting so bootstrap can create a fresh one. The former
`SEMANTIC_RAILS_ALLOW_DB_RESEED` setting does not enable automatic replacement.

The operator-invoked `seed_db` and CSV loader helpers still replace an existing
file, but refuse to publish while its `.wal` recovery log exists. Close and
checkpoint the database before invoking either helper. Keep other writers
stopped through publication: the WAL check cannot prevent a writer from
creating a new log immediately after it runs.

SQL seed sources and CSV `post_sql` files accept LF or CRLF line endings.
If a statement in either file fails, the build raises `INVALID_CONFIG` with
`details.reason: seed_failed`, the SQL path (`file`), its one-based
`statement_number`, its first nonblank line (`statement_first_line`), and the
database's message (`database_message`). These diagnostics describe the
package author's seed SQL, rather than a rendered query. Runtime queries and
runtime validation probes preserve them. The failed build never publishes its
temporary database or replaces an existing database.
CRLF bytes inside string literals are preserved as authored, without normalization to LF.
A bare carriage return refuses the script before any of its statements execute
with `INVALID_CONFIG`, `details.reason: bare_carriage_return_sql_script` and
`details.file` naming the SQL file. Save the file with LF or CRLF and retry.

### `package.environments` and governance `meta:`

```yaml
package:
  environments: [development, staging, production]
```

`package.environments` declares the environment names the package recognizes.
`promote-package --environment <name>` rejects undeclared environments with
`INVALID_CONFIG` (`details.allowed_environments`). Every governed runtime request
with a nonempty environment must name a declared environment;
otherwise it is refused with `INVALID_QUERY` before evaluating policies or caveats.
The error names the declared environments in its message and
`details.allowed_environments`, including an empty list when none are declared.
Omitting the request environment preserves the existing scoping behavior.
Policies that declare `environments:` only fire when the request environment
matches one of them, except that `visible_only` restrictions also remain in force
when the request environment is absent. A policy or caveat whose `environments:`
names an environment the package doesn't declare (`prod` in a package declaring
`production`), or that declares
`environments:` in a package declaring none, fails to load with `INVALID_CONFIG`,
because it would never apply. `validate-config` warns (advisory) when a package
omits the block.

Measures and curated metrics also accept a `meta:` block that drives advisory
governance warnings:

```yaml
meta:
  owner_team: finance_analytics
  review_priority: high
  change_risk: medium
```

The promotion check (`promote-package`, Architect `promotion_check`) lists each public measure or
curated metric that omits `meta.owner_team`, `meta.review_priority`, or `meta.change_risk` as a
`REVIEW_METADATA_MISSING` advisory. It never blocks, and parse and validate don't report it, so
a new package's first warnings are the ones that change answers. Filling them in gives
reviewers an owner and a blast-radius signal for every governed object.

To give every measure the same three fields once, write them under `defaults.measure.meta`;
a measure with no `meta:` of its own takes them, and one with its own `meta:` replaces the
default whole (it doesn't merge key by key):

```yaml
# package.yml (or defaults.yml)
defaults:
  measure:
    meta: {owner_team: analytics, review_priority: low, change_risk: low}
```

For Snowflake-backed packages, replace `seed` with `connection`:

```yaml
package:
  id: shop_prod
  namespace: shop
  warehouse: snowflake
  connection:
    kind: snowflake_native
    name: prod_native
    options:
      account_env: SNOWFLAKE_ACCOUNT
      user_env: SNOWFLAKE_USER
      password_env: SNOWFLAKE_PASSWORD
      warehouse: COMPUTE_WH
      query_tag: semantic-rails
```

Three connection kinds are supported:

- `snowflake_adbc` — opt-in Arrow connector with password or PKCS #8 key-pair
  authentication, bound row-filter parameters and exact decimal results. See
  [installation and connection options](ADDING_A_DIALECT.md#experimental-snowflake-profile).
- `snowflake_cli` — uses a configured Snow CLI profile by name.
- `snowflake_native` — direct connector via env-var indirection (account, user,
  password, etc. read from environment variables).

Literal secrets in YAML are rejected.

For `snowflake_adbc`, driver names, shared-library paths and manifests belong to
the runtime operator's environment; package options selecting them are rejected
with `INVALID_CONFIG`. Temporal values with nonzero sub-microsecond precision
refuse with `RESULT_VALUE_UNSUPPORTED`; out-of-range nanosecond timestamps refuse
with `QUERY_EXECUTION_ERROR`.
Out-of-range timestamps such as `9999-12-31` refuse; cast those columns to
`TIMESTAMP_*(6)` or `DATE` in the model.
With `use_high_precision=true`, scale-0 `NUMBER` columns come back typed `decimal`, except
counts (a count, a row count such as `expr: 1`, and running totals of them), which come back as
integers; a sum of a stored count column stays `decimal`
([result values](QUERY_CALL.md#result-values)).
Account and user may be literals (`account`, `user`) or env-indirected
(`account_env`, `user_env`); the optional key passphrase may use
`private_key_passphrase_env` or `private_key_passphrase_file`.
Passphrase files preserve whitespace except for one optional trailing LF (`\n`)
or CRLF (`\r\n`); other `*_file` secrets still strip surrounding whitespace.
Package loading checks both locators, exactly one password or key source, and a
key source when a passphrase is authored, without reading credentials;
`connection.name` is refused for this kind.

### Native adapter timeouts

Postgres, ClickHouse, Databricks, Snowflake native, BigQuery, and Athena
connections accept `connect_timeout_seconds` and `read_timeout_seconds` in
`package.connection.options`. Both must be positive integers. The defaults are
10 seconds for connecting and 65 seconds for network reads or query waiting.
Set a larger read timeout when queries normally take longer. Postgres and
Snowflake native also accept `statement_timeout_seconds`; server statement
limits remain opt-in. An explicit `"0"` preserves the server default on
Postgres and disables the session limit on Snowflake, as before. Without an
authored positive Postgres limit or any Snowflake limit, role/user/account
defaults are preserved.
An explicit statement timeout raises the default read timeout to at least five
seconds beyond it. Snowflake named profiles retain their inherited login,
network/socket and session settings unless the package explicitly overrides
numeric timeout options. With a named profile, a nonempty authored `query_tag`
is refused with `INVALID_CONFIG` before connecting; configure `QUERY_TAG` in
the named profile instead. Inherited `QUERY_TAG` and `TIMEZONE` remain intact
when a numeric timeout is overridden. Direct connections still pass authored
tags through the connector's `session_parameters`.

The drivers apply these limits differently: ClickHouse bounds connection and
HTTP send/receive time; Snowflake bounds login, network, and socket operations;
BigQuery bounds query submission and result waiting; Athena bounds API calls
and query polling. Databricks exposes one socket timeout for connection and
reads, so the larger configured value applies to both. Postgres uses libpq's
connection timeout and TCP keepalives; libpq has no separate socket read
deadline, and healthy queries without an authored server timeout can continue.
These network limits apply per driver operation/attempt; driver retries and
Databricks polling can extend total elapsed time. MotherDuck and Snowflake CLI
are outside these client-wait defaults.

Per-request `limits.statement_timeout_ms` (the Python `limits=` argument beside the
call) sets each supported warehouse's
statement deadline. ClickHouse, Databricks, Snowflake native, BigQuery and
Athena client waits accommodate a longer request with a five-second margin.
BigQuery sets a server job deadline to the read wait when no request limit is
supplied and attempts cancellation if result waiting times out. Athena cancels
an unfinished query before returning its polling timeout; its request limit
remains best-effort, with the client polling margin and workgroup server limits.

### Snowflake certificate revocation checks

`snowflake_native` connections check Snowflake's TLS certificates against the
certificate authority's revocation lists (CRLs). The default,
`cert_revocation_check_mode: advisory`, refuses a revoked certificate but still
connects when a revocation list cannot be fetched, so a revocation-server
outage does not stop queries. Set `enabled` to refuse a connection whenever
revocation cannot be confirmed, or `disabled` to turn the check off; any other
value fails validation. Certificate and hostname validation apply in every
mode. A named profile that sets `cert_revocation_check_mode` keeps it unless
the package sets the option. Revocation lists are cached in memory, not on
disk, so a read-only home directory does not affect connections. The
connector applies the most recent connection's mode to the whole Python
process; see [docs/EMBEDDING.md](EMBEDDING.md#snowflake-revocation-mode-is-process-wide)
when one process serves several packages. `snowflake_cli` follows the Snow
CLI's own configuration.

### Secrets

**Secrets must come from process environment or an external secret store. Package
YAML must never contain literal credentials.** This is a hard contract enforced
by the loader.

The runtime rejects literal `password`, `token`, and `private_key` values inside
`package.connection.options` for `snowflake_native` and raises
`INVALID_CONFIG`. The allowed pattern is env-var indirection:

```yaml
package:
  connection:
    kind: snowflake_native
    options:
      account_env: SNOWFLAKE_ACCOUNT       # name of the env var, NOT the value
      user_env: SNOWFLAKE_USER
      password_env: SNOWFLAKE_PASSWORD
      private_key_file: /run/secrets/snowflake_pk  # file path is OK; literal key text is not
      private_key_passphrase_env: SNOWFLAKE_PK_PASS
      query_tag: semantic-rails
```

`snowflake_cli` resolves credentials through the operator's Snow CLI profile
(see `snow connection list`); package YAML never sees the secret material.

DuckDB packages have no credential surface — the connection is a local file
path. The `seed.source` and `package.default_db` paths are not secrets but
should be treated as deployment-private if they point at hydrated production
data.

This contract matters because package YAML is the unit of authoring artifact —
it is shared in pull requests, committed to git, screenshotted in demos, and
mounted into containers. Anything written there is effectively public.
Centralizing secret material in the process environment (or a mounted secret
store) keeps the YAML authoring surface trustworthy.

Hosted deployments will typically inject secrets via:

- Kubernetes secrets mounted as env vars or files
- AWS Secrets Manager / GCP Secret Manager loaded at startup
- HashiCorp Vault sidecars
- Cloud-provider IAM (e.g. Snowflake OAuth with a workload identity token)

The runtime does not care which — it only reads the env vars named by
`*_env` options or the files named by `*_file` options at connection time.

## `policies.yml`

`policies.yml` is the governance surface: a list of `semantic_policies:` rows,
each with an `id`, a `kind`, and (except for `package_release` and `row_filter`)
the `object_ids` it governs. Six kinds exist, each driving a different runtime
behavior:

Policy kinds and actions are a closed list in both default and strict validation.
Unknown kinds or unsupported actions fail to load with `INVALID_CONFIG`; a policy
constructed directly in Python is checked again before query binding and cache
lookup, and during policy evaluation. Release labels belong in `label`.

| Kind | Allowed action |
| --- | --- |
| `package_release` | omitted or `label` |
| `object_visibility` | `hidden`, `visible_only` (required) |
| `object_access` | `deny`, `withhold_values` (required) |
| `protected_object` | omitted or `protected` |
| `metric_constraint` | omitted or `constrain` |
| `row_filter` | omitted |

Every row is flat. Common keys are `id`, `kind`, `object_ids`, `audiences`,
`environments`, `roles`, `action`, and `rationale`. Row filters omit `object_ids`
and `action`, even when empty. Each kind also accepts only:

| Kind | Additional keys |
| --- | --- |
| `package_release` | `label` |
| `object_visibility`, `protected_object` | none |
| `object_access` | `max_rank` |
| `metric_constraint` | `required_group_by`, `allowed_group_by`, `required_where`, `allowed_where`, `allow_metric_filters`, `allowed_metric_filter_entities`, `allowed_metric_filter_metrics`, `allowed_temporal_roles` |
| `row_filter` | `dimension`, `attribute`, `type`, `unless_roles`, `shared` |

Unknown keys, nested `config:`, and `visibility`, `rule`, or `description` aliases
are refused with `INVALID_CONFIG`, including policies built in Python. Use
`semantic-rails project upgrade` to rewrite them: the `policy-flat` alias rewrite and
the `policy-redact-deny` action rewrite are `translated` rules for forms this engine
refuses, so `--write` applies them with the package's other legacy forms. Nested scope or
identity fields, disagreeing alias values, and action rewrites that would change release
labels are stops with no choices. Nested row filters remain refused and need a flat row authored by hand. Action text is trimmed and lowercased;
kind names must match exactly.

- **`package_release`** — labels the package's release status. `label`
  (e.g. `stable`, `preview`) surfaces in the package manifest and discovery
  metadata; it gates nothing by itself.
- **`object_visibility`** — `action: hidden` hides the listed objects, and everything
  computed from them, from the scoped audiences/environments/roles. `action: visible_only`
  does the opposite: it hides them from every context it does not name; see
  [Objects visible only to named roles](#objects-visible-only-to-named-roles). Both actions
  take a non-empty `object_ids` (an empty list fails to load with `INVALID_CONFIG`), and to
  a caller they hide, a hidden object is exactly an object the package doesn't have; see
  [What a caller sees of a hidden object](#what-a-caller-sees-of-a-hidden-object).
- **`object_access`** — enforced at query time. `action: deny` refuses the
  query with a structured policy error. `redact` never masked values; it refused
  like `deny`. Refusals and inspect now name `deny`. An `aggregate_if` reads every
  dimension declared over the columns in its condition or value, including on
  the measure's own entity, as a `where` filter or `group_by` on them does. A
  matching `deny` or `hidden` object policy on any such dimension
  refuses the query with `POLICY_DENIED` before SQL is rendered. A declared measure
  whose expression compares a column with a filter word or a text word also depends on
  the dimensions over that column. A matching `deny` refuses the measure and any metric
  that reads it, including when the measure uses a rollup. Own-entity
  columns with no declared dimension remain allowed. While any `object_access`
  or `object_visibility` policy is declared, it may not read another entity's column
  that no dimension declares (`POLICY_DENIED`, reason `column_without_dimension`).
  `action: withhold_values` lets the scoped caller rank by a metric or measure without
  seeing its values ("the 3 biggest accounts in EMEA"); see below. A `deny` or
  `withhold_values` policy covers the measure or metric it lists, not the columns that
  measure reads: an `aggregate_if` over such a column still answers, though a raw-column
  refusal's hint never offers that aggregate to a caller the policy names (unless the measure
  is also hidden from them: the hint then reads as if the package didn't have it). To keep a
  column from a caller, declare a dimension over it and put a `deny` or `hidden` policy on that
  dimension, as above.
- **`protected_object`** — pins an object as protected in the named
  environments; `promote-package` and `impact-report` treat changes to
  protected objects as release-gated.
- **`metric_constraint`** — enforced at query time for scoped callers. It
  restricts how governed metrics or measures may be cut by `group_by`,
  `where`, temporal role, `having` and entity filters.
  **Under every metric constraint, a call reads a governed number only in these shapes.**
  Each select item and predicate input that reads a measure or metric the constraint governs
  (directly, through a metric, through a predicate inside it, or through an
  `aggregate_if` over a column a governed measure reads) must be one of:
  - the measure or metric by id, a measure with its own statistic;
  - an `aggregate` (or `semi_additive`) whose `filter` uses only dimensions the
    constraint's `allowed_where` lists, with no window and no predicate;
  - an `aggregate_if` whose condition reads only listed dimensions' columns
    (comparisons, `in`, `and`, `or`, `not`) and whose value is nothing (a count), the column
    each governing measure is with no expression around it, or, when each governing
    measure counts, a one-column key it counts; `count_distinct` counts only a whole
    one-column key;
  - a `ratio`, or `arithmetic` (`+ - * /`), of these and numbers.

  A constraint with no `allowed_where` (with `allow_metric_filters: false`, or only
  grouping and `required_where` keys) lists no dimension, so a call reads its numbers only
  by id, in an unfiltered `aggregate`, in an `aggregate_if` with no condition, and in
  ratios and arithmetic of these; its `where` is free as before. A condition inside an
  expression never uses a dimension that declares `unknown_values`, whatever the operator,
  since it reads the raw column: filter by that dimension in `where`, which reads its
  unknown values. `having` and entity filters read only a measure or metric the constraint
  governs, by id with its declared statistic; with a `limit` or a row cap (`max_rows`, which
  every MCP `execute` run passes), `order_by` names only a measure or metric by id with its
  declared statistic, a dimension or the period; a predicate inside another predicate's
  input reads only such an id; and `where` uses only listed dimensions. A joined call with
  any part under a metric constraint keeps every part's keys (`keep: all`), and under a
  limit or a row cap it ranks only by a key or by a measure or metric by id in a part with
  no `where` of its own. Two output names of a constrained call (select aliases, `group_by`
  ids, the period, and a joined call's keys and part items) never differ only in case: a
  warehouse that reads quoted names in any case would order, filter or show one by the
  other. Anything else is refused with
  `POLICY_DENIED` and a `disallowed_expression` violation that names the part and these
  shapes: a measure with another statistic, `case`, `nullif`, `coalesce` and other calls,
  `share`, `total`, `rolling`,
  `cumulative` and other window kinds, `scoped_aggregate`, `having` on an inline
  aggregate or another measure, a count of a column that is no key, a sum of a 0/1 flag
  under a count, and a sum of `order_total_cents` under revenue, which divides it. When a
  filter inside an expression also uses a field the constraint doesn't list, the refusal
  names that field instead (the checks below). A caller no constraint applies to reads
  calls as before.
  A package metric's own `filter:` is the package author's governed definition and is
  trusted: `allowed_where` checks, and `required_where` looks for, only the conditions the
  caller adds (its `where`, the conditions in its entity filters, and the filters inside
  its inline kinds, all checked when the call is bound). The same holds for cuts:
  `allow_metric_filters: false`, `allowed_metric_filter_entities` and
  `allowed_metric_filter_metrics` count only the cuts the caller adds, never the
  metric's own filter, so a plain select of a filtered package metric passes them
  while the caller's `having` or entity filter on it is still refused. To keep a
  caller away from a metric, deny the metric (`object_access`).
  `allowed_metric_filter_entities` and `allowed_metric_filter_metrics` apply
  to compiler-resolved cuts the caller adds: in `having`, in entity filters, and inside
  the call's own select expressions, including aggregate filters and scoped predicates.
  Measures, columns and dimensions count as their owning entities; referenced recipes
  count even when nested. The outer query's grouping, where, time axis and
  attachment joins are excluded from these filter dependency sets. Constant
  cuts have no object reads; unresolved cut bindings are refused under these
  allowlists. A cut in `having` or an entity filter counts for every governed object in
  the query. A cut inside a select expression counts only for the
  measures and recipes whose values it filters, so an unfiltered governed
  measure may sit beside a separately filtered one. When a cut has no single
  owner, or the governed object is read inside a cut, every cut in the query
  counts. `allow_metric_filters: false` refuses any cut that counts for the
  governed object.
  A filter the caller writes inside an expression (an aggregate's or
  `semi_additive` expression's `filter`, a scoped aggregate's `where`, an
  `aggregate_if` condition or a filter in its value (below), at any depth in `select`,
  predicate inputs included)
  is checked like a `where` filter when it
  counts for the governed object, by the same leaf rule: its field, read by the
  id a name or alias binds to, must be in `allowed_where` (a violation carries
  `"source": "inline_expression"`), and it always counts as a metric filter. It
  never satisfies `required_where`, which requires an outer `where` filter with
  the same word and, when the spec names them, the same values: a spec without an
  `op` is met only by `is` (a `not`, range, text word or `missing` on the field
  never meets it). An entity filter (`{entity, having, over}`) or a scoped
  aggregate's predicate takes its aggregate over the entity's rows, outside the
  outer `where`, so a governed object with `required_where` read there is refused
  (`required_where_outside_entity_filter`).
  Fields nested under an aggregate-filter `expression`, a scoped aggregate's
  `predicates[].input`, a metric predicate, `having`, an entity filter, or a conversion
  operand count for every governed object in the query. This conservative rule
  can refuse a nested filter even when it affects only a sibling expression.
  Direct leaf filters retain the leaf rule above. A caller-created aggregate
  inherits every applicable constraint on any measure reading one of its source
  columns, whether the column appears in its value or condition, and at any depth: one
  an entity filter reads inside another entity filter inherits them as one in `select`
  does, and its value is a filter there (below). Matching uses
  the relation and column SQL actually reads, including measure relation overrides,
  joined columns, lookup sources and entities sharing a relation name. Identifier
  case and quoting differences count as the same source, and only the last part of
  a qualified relation name is matched. This conservatively inherits constraints
  across same-named tables in different schemas. On a relation with a constrained
  count measure (`kind: entity_count` or default aggregation `count`/`count_distinct`),
  a caller-created aggregate runs only as `sum`, `min` or `max` of one column; every
  other form (a count, `avg`, another aggregation, or a literal, arithmetic, call or
  `case` value) follows the count measure's constraints. A column whose values happen
  to be constant cannot be told apart from a count, so constrain a measure reading it
  to govern it too. An `aggregate_if` reads columns in its condition and its value,
  and under `allowed_where` each read below counts as a filter field:
  - **A condition**, and each `case` condition in the value: each column counts as the
    dimensions over it, so a condition on a field the policy doesn't list is refused
    under either a package-wide or an inherited measure constraint.
  - **A column the value computes with** (arithmetic or a call, 0 for every customer
    but one) counts as the dimensions over it, on its entity or, when it declares none,
    on another entity over the same relation, named in full (a dimension over
    `live.orders` allows nothing on `archive.orders`). With revenue limited to store
    filters, a `sum` of `case when customer_id = '…' then order_total_cents else 0 end`
    by store is refused as its condition form is: "measure.jaffle.revenue_usd can't be
    filtered by dimension.jaffle_order_customer_id inside an expression".
  - **A column the value returns as it is** (the whole value, or what a `case` branch
    returns) is what is aggregated, as a measure's column is, and counts as no filter.
  - **A count of a column.** A `count`, `count_distinct` or `avg` of a returned column
    counts only the rows where it has a value, so the column counts as a filter unless
    it is its entity's key or the column the governed measure itself aggregates with no
    expression around it (each governed measure over the aggregate, when several are).
    A measure over `coalesce(customer_id, 'guest')` counts the orders with no customer
    id, and revenue's `order_total_cents / 100.0` is an expression too, so neither
    exempts a column; declare a measure for a count you want callers to read. A
    `count_distinct` is exempt only for a whole one-column key: the order's customer id
    counts as a filter even under a constraint on the ordering-customer count, and so does
    the order id on order lines keyed by order and item, which has fewer values than rows.
  - **A spelling.** A column meets a dimension only when the SQL reads it as that
    dimension, with the dimension's unknown values: spelled as the dimension spells it
    or, for a name the SQL leaves unquoted, in another ASCII case (every warehouse but
    ClickHouse). It then meets every dimension over the same warehouse column. A quoted
    name in another case, `"CUSTOMER REF"` for a dimension over `"Customer Ref"`, reads
    as a column no dimension declares, even on a warehouse that reads both spellings as
    one column.
  - **A column no dimension declares** is named `<entity>.<column>` and no policy can
    allow it: listing that name allows nothing, even when a dimension's id reads the
    same. Any use of it inside an expression other than returning it as it is is
    refused, ordinary arithmetic included: `sum(order_total_cents / 100.0)` and a
    net-of-tax `sum(order_total_cents - tax_paid_cents)`. The refusal says the package
    author can declare a dimension over the column and list it in `allowed_where` if the
    role may use it, and lists only the dimensions that can allow a filter there.

  Each aggregate is held only by the constraints on the measures that govern it. Two
  averages that answer alone also answer side by side, under one constraint or one each,
  and another aggregate's condition beside a governed one counts for it only when it cuts
  the whole query (in `having`, say). Inside one select item it counts for every aggregate
  the item shows, since it can decide whether a value appears: with revenue limited to
  store filters, `case when <count of large orders> > 0 then <order total> end` by store
  is refused, as are `nullif` and a division by such a count. Once an `aggregate_if`'s
  value decides what else appears (beside another aggregate in its select item, in
  `having` or in a predicate's input), each column it aggregates counts as a filter too,
  but a key it counts: `case when max(is_large_order) = true then <revenue> end` is
  refused. The same aggregates as separate select items answer, and a measure in place of
  the `aggregate_if` reads no column. A caller no constraint applies to reads such
  columns as before. A constraint with `allowed_group_by` but no `allowed_where` names no
  field to refuse here, and its allow-list (above) lists no dimension, so a condition or a
  value that picks rows is refused there as a shape. Its condition and value
  also count as a metric filter, and only outer `where` filters satisfy `required_where`. Constraints on unrelated
  columns do not govern it, except through that count rule. A column aggregate has
  no declared clock and continues to refuse a query time axis; declare a measure to
  aggregate by time.
  `allowed_temporal_roles` checks the query axis and the governed object's
  effective bucket and ordering roles, including expression roles and overrides.
  Grouping by a role's dimension remains subject to `allowed_group_by`.
- **`row_filter`** — limits the rows a caller can see to one customer, region or other
  principal, by comparing a `dimension` with a trusted request `attribute` that the
  embedding host supplies (see [EMBEDDING.md](EMBEDDING.md)). The compiler compares
  `<column> = ?` and the runtime binds the attribute's value as a parameter; values never
  enter SQL text. A list value (strings or integers, for example a manager's regions)
  compares `<column> IN (?, ?, …)` with one parameter per item, so the caller reads the
  rows of any of them; a statement over the warehouse's documented limit (Postgres: 65,535
  parameters in one statement; Snowflake: 200,000 values in one list) is refused before it
  runs. The dimension must be a plain `string`, `integer` or `boolean`
  column; an id-kind dimension needs `type:`, and a `boolean` filter takes one value. The
  policy takes no `object_ids`, `action` or operator. A request it applies to is denied
  (`POLICY_DENIED`) if the attribute is missing, of another type, or an empty list (a grant
  of nothing).

  A UUID column (an account or owner key) takes `type: uuid` on its id or categorical
  dimension. The attribute is a string holding a UUID: 32 hex digits in any case, hyphenated
  `8-4-4-4-12` or not, in braces or not. It binds as its lower-case hyphenated text, so
  `3F2504E0-4F89-11D3-9A0C-0305E82C3301` and `{3f2504e0-4f89-11d3-9a0c-0305e82c3301}` read
  the same rows. Any other value, another string included, is of another type: the request
  is denied (`POLICY_DENIED`, `attribute_type_mismatch`, naming the attribute, never its
  value) by `validate` and every other surface, before any SQL runs. Postgres compares
  `<column> = CAST(? AS UUID)`, so the column must be `uuid` there (a UUID kept as text takes
  `type: string`) and its index still serves the filter; DuckDB reads the value in the
  column's own type; on Snowflake, which has no UUID type, the column holds the lower-case
  hyphenated text.

  **What a filtered caller sees.** Each caller reads a *visible database*: the package's
  data with every row they can't see removed, and every answer (totals, groups, shares,
  distinct counts, `EXISTS` filters, windows, prior periods, coverage dates and
  `NO_DATA_YET`) is the answer an unfiltered caller would get on that data. A row is
  visible when it passes its relation's own filter and every *owner* on its route to the
  filtered model is visible. A model's owners are found through the package's own route to
  the filtered model (the route `resolve_path` picks for the package, never a query's
  route decision) when every hop of that route reaches at most one row (`many_to_one` or
  `one_to_one`) on a single-column key. With a filter on stores' region, an order belongs
  to its store and an order line to its order, so a West manager's revenue, order counts
  and line quantities count only West stores' orders, by store or in total, and a store
  with a hidden duplicate key still shows only the caller's copy. `validate` lists, per
  row filter, the models it *filters*, the models it *covers* through their owners, the
  ones it leaves *uncovered*, and the ones it can't trace (*unsupported*).

  - An order with no store (or a store id no store row has) has no visible owner, so it
    counts for no filtered caller; roles in `unless_roles` see it. Regions can therefore
    sum to less than the company total. To give such rows an owner, model one: an
    "Online" or "Unassigned" store row, and grant it to the callers who should see them.
  - A model no filter reaches (customers, when orders belong to stores) is reference data:
    filtered rows may look it up (revenue by customer segment answers), but a question
    that counts or lists it ("how many customers do we have?") is refused with
    `row_filter_uncovered_root`; ask about the rows the filter does reach instead
    ("customers who bought in my stores"). List such a model in the filter's `shared:`
    (entity ids) to let every caller the filter applies to read all of its rows. `shared`
    only loosens, and names only models the filter doesn't reach: a model it filters, covers
    or can't trace fails to load (`INVALID_CONFIG`).
  - A lookup into a filtered or covered model along a route that isn't how the walking
    model is owned (revenue by a customer's *home* store, when orders belong to the store
    they were placed in) is refused with `row_filter_route_not_owned`: visible orders would
    land under stores the caller can't see. Ask by the owner's route instead.
  - A model whose route to the filtered model is undecided, composite, crosses a
    `temporal_validity` relationship, or disagrees with its owner's route is refused under
    the filter (`row_filter_coverage_unsupported`); decide its route with a
    `graph.path_preferences` row or give it one owner. So is a relation read under two
    names, or by models that disagree on its owner.
  - Refused under a filter too (`row_filter_unsupported_query` unless noted): relation
    pipelines over a filtered or covered relation, relations no model reads, table
    functions other than the engine's day series, a `RIGHT` or `FULL` join beside a
    filtered relation, a load log the filter restricts (`row_filter_on_load_log`), and any
    row-level call other than `COALESCE`, `NULLIF`, `CONCAT`, `LOWER`, `UPPER`, `TRIM`,
    `REPLACE`, `LENGTH`, `ROUND`, `FLOOR`, `CEIL`, `DATE_TRUNC`, `DATE_PART`, `LEFT`,
    `RIGHT` and a `CAST` to text (`row_filter_fallible_expression`), whoever wrote it, since
    an error on a hidden row would tell something about it. Rollups are not routed to; the
    query reads its base relations. When a window returns no rows, the data coverage the
    answer reports is that of the caller's own visible rows.
  - A filtered or covered model's declared value `domain:` is withheld from every caller in
    the filter's scope, including those its `unless_roles` exempts: a value list (valid
    values, the inspect card, search) is read live, from the caller's own rows, so a West
    manager's store picker lists only West stores, and an exempt caller's lists every store.

  Every statement a filtered request runs is checked before it runs: each read of a
  filtered or covered relation must carry its visibility condition, and anything the check
  can't prove is refused, never run unfiltered. Such a policy loads for any warehouse, but
  only DuckDB, Postgres and Snowflake (through ADBC) execute these statements today; every
  other adapter refuses them. Known limitation in this release: on Snowflake, an optional
  (`LEFT`) lookup into a model a filter covers (refunds by their order's region, order lines
  by store) is refused, until its tests prove the subquery that condition needs there.
  Postgres finalizes the placeholders as `$1`, `$2`, … before execution and binds trusted
  values through ADBC.

  A measure's row arithmetic is computed in the same `SELECT` that checks its rows'
  visibility. DuckDB computes it only for visible rows, so a value that would overflow on a
  hidden row never changes a filtered answer; on Postgres and Snowflake the warehouse's plan
  decides the order inside that `SELECT`, so such an overflow, or a hidden text value the
  warehouse can't convert where a measure reads text as a number (`COALESCE(amount_text, 0)`),
  can refuse a filtered question with an execution error (it never returns a hidden value).

  A filter value on a model no filter reaches (`where` on a customer's segment, say) isn't
  checked against the data for a filtered caller, since listing that model is held: such a
  query gets no `FILTER_VALUE_NOT_FOUND` warning, where an unfiltered caller could.

  Known limitation: the SQL a row-filtered caller can see (`mode: sql`, `rendered_sql`)
  shows the names of the filter's tables and columns, and of the tables it reaches, never
  their values. A host that hides those from a caller should not grant that caller SQL
  output.
  An unscoped row filter applies to every request. A scoped one applies only
  when the request context carries the listed audience, environment or role,
  so a request without it is not filtered: scope by them only when the host
  always sets them from verified identity for end-user requests. `validate` warns
  about a filter scoped by `roles:`, since every other role reads every row. To
  let named roles read every row instead, list them in `unless_roles:` (for example
  `[auditor]`): a request is not filtered when the embedding host verified one of them
  for the caller (`TrustedAttributes(..., roles=...)`, see [EMBEDDING.md](EMBEDDING.md)),
  and every other request is filtered, or denied without the attribute. A role that a
  request header or the context's `roles` claims never exempts a request, so under the
  default header resolver `unless_roles` exempts no one. `unless_roles` is a non-empty
  list and shares no role with `roles:`. A policy of
  another kind that carries `attribute:`, or a kind that is a near miss of
  `row_filter` (`row-filter`, `row_filters`, ...), fails to load rather than
  being ignored.


Scoping works the same way as caveats: `audiences:`, `environments:`, and
`roles:` lists restrict when a policy applies, and an empty list means
"applies to every context". Role matching uses intersection with the
request's roles, so `roles: [sales, csm]` applies when either role is
present. The request's context never travels in the call: over HTTP and remote MCP it
comes from the caller's credentials, and a trusted local caller passes it as `context`
(Python `context={"environment": "production", "audience": "finance", "roles":
["sales"]}`, the CLI flags `--environment` / `--audience`, or `context:` in a package
example or test); see [Identity](QUERY_CALL.md#identity). A `rationale:` string is strongly encouraged — it is echoed in
policy-effect reports so the person whose query was denied learns why.

```yaml
semantic_policies:
  - id: policy.shop.deny_revenue_for_external
    kind: object_access
    object_ids: [measure.shop.revenue_usd]
    audiences: [external_partner]
    action: deny
    rationale: Raw revenue is sensitive; partner queries are refused.

  - id: policy.shop.sales_revenue_store_cuts
    kind: metric_constraint
    object_ids: [measure.shop.revenue_usd, metric.shop.cumulative_revenue]
    roles: [sales, csm]
    allowed_group_by: [dimension.shop_store_name]
    allowed_where: [dimension.shop_store_name]
    allowed_temporal_roles: [temporal_role.shop_order_ordered_at]
    allow_metric_filters: false
    rationale: Sales and CSM revenue access is limited to store-level cuts.

  - id: policy.shop.own_orders
    kind: row_filter
    dimension: dimension.shop_order_customer_id
    attribute: customer_id
    unless_roles: [auditor]
    rationale: Each customer sees only their own orders; auditors see every order.

  - id: policy.shop.own_region
    kind: row_filter
    dimension: dimension.shop_store_region
    attribute: region
    shared: [entity.shop_customer]
    rationale: Managers see their region's stores and the orders placed in them.
```

### Objects visible only to named roles

```yaml
semantic_policies:
  - id: policy.shop.revenue_finance_only
    kind: object_visibility
    action: visible_only
    object_ids: [metric.shop.revenue, measure.shop.revenue_usd]
    roles: [finance]
    rationale: Revenue is visible only to the finance role.
```

A `visible_only` policy is an allow-list: its objects are visible only to the contexts it
names, and hidden from everyone else, including a request with no roles at all. Use it for
a sensitive object that should stay hidden until someone is given access ("a support role
does not see revenue until it is named here"), where `hidden` would need to list every role
that must not see it.

- **Form.** `object_ids` (non-empty, each an existing object) and `roles`, `audiences` or
  both (at least one name). `environments` is optional; no other key is accepted. Anything
  else, including `action: visible` (no longer accepted), fails to load with
  `INVALID_CONFIG`. An engine release without `visible_only` refuses to load such a
  package, so a package using it never runs on an engine that would ignore it.
- **In force** when `environments` is empty, lists the request's environment, or the
  request carries no environment. A policy scoped to
  `development` does not restrict a declared `production` request.
- **Eligible** when the request has one of the listed `roles` (case-insensitive) if any
  are listed, and the listed audience if `audiences` are listed. No roles, or a role the
  policy doesn't list, is not eligible: a role the package never names grants nothing.
- **Several policies** on one object must all be met; adding a policy never widens access.
- **Everything computed from a restricted object is restricted too**, as with `hidden`:
  see below. The policy governs objects, not columns: list every measure that computes the
  sensitive value, since another measure over the same column (a filtered, windowed or
  rolled-up variant) is a separate object.
- `hidden`, `deny` and `withhold_values` still apply to eligible requests:
  explicit restrictions win.

### What a caller sees of a hidden object

A caller's requests read the package without the objects hidden from them (by `hidden`, or
by a `visible_only` policy they are not eligible for). Policy enforcement still reads the
whole package, so hiding an object never removes or changes a `deny`,
`withhold_values`, `metric_constraint` or `row_filter`.

- **Hidden with it:** a declared measure is hidden if its expression compares a column with a
  filter word or text word and reads the hidden dimension over that column, including on a
  rollup. So is every object that reads a hidden object (a metric over it, directly or
  through another metric, a filter or a metric filter; a segment whose basis metric,
  conditions or preview dimensions read it; a conversion metric whose dimension bindings
  name it), every object that names it in any of its fields (a value domain listing a hidden
  dimension, a relationship to a hidden entity, a time role over a hidden dimension, a
  metric listing it among its `preferred_companion_metrics`), and, while anything is hidden, every
  object whose dependencies cannot be resolved.
- **Exactly like an unknown id:** a request that names a hidden object, in any position and
  spelling, gets the response the package without it would give (usually
  `OBJECT_NOT_FOUND`). Discovery, `catalog`, `inspect` cards, `plan`, `build-options`,
  `valid-values` and diagnostic suggestions never list or name one. A label or alias that is
  ambiguous only because a hidden object shares it names the visible object.
- **Routes are never re-chosen per caller:** if the package's route between two visible
  entities goes through a hidden entity or relationship, that pair has no route for the
  caller (`PATH_NOT_FOUND`); an ambiguous pair offers only its visible routes.
- **Raw columns:** while anything is hidden from a caller, that caller cannot aggregate raw
  columns anywhere in a call, inside an entity filter included (`POLICY_DENIED`, naming
  nothing). A metric whose own definition aggregates raw columns still answers: the policies
  hold the metric and what its definition reads, and the same aggregate written in the call
  is the caller's.
- **Governance holds read the whole package:** a [building
  block](#building-block-measures) stays one when its metric is hidden, and `plan` still
  holds a draft over a measure that a metric narrows when that metric is hidden only because
  something it reads is hidden. The hold names nothing hidden.
- **A measure governed out of view is not answered raw:** when a metric the caller can't see
  filters a measure, every read of that measure (a select, `having`, an entity filter's
  threshold, a nested predicate) is refused with `POLICY_DENIED`, naming neither the metric
  nor what it filters, and `plan` holds a draft that reads it, with a hint to ask a package
  admin which metric answers it. A caller who sees every metric gets the raw number as before.
- **Authored text never names a hidden object.** A field of a visible object, or of the
  package, that names a hidden object (its id, or a name, label or alias no visible object
  shares) is shown without it, by what the field is: a text field (description, label,
  `currency`, `comparison_family`, `join_semantics`, a freshness note, a window's `semantics`)
  reads `""`; a list (aliases, topics, examples) or a mapping (`meta`, `operational`, extra
  `temporal_validity` keys) loses the items or entries that name one; a name is rebuilt from
  the object's id (a value's label from the value) and is never blank. Ids, references,
  numbers, flags, enums and physical names (`table`, `column`, `expr`) are shown as authored;
  they never name a hidden object, since an object that references one is hidden with it. A
  caveat that names a hidden object is left out whole. A policy that lists a hidden object,
  or whose words name one, is shown in a generic form: no `policy_id`, and its action's
  fixed text instead of the rationale.
- **Semantic structure survives.** Measure validity windows and external discontinuities
  keep their dates, magnitudes and cross-window policy. `mnpi` in `meta` must be `true` or
  `false` (any other value is `INVALID_CONFIG`), and it is always kept, so export warnings
  still apply. A caller's route decision is refused under a row filter on any package route
  for that pair, including routes hidden from them; time-filter refusals under a row filter
  read the whole package too, and either refusal discloses only policy ids visible in the
  caller's view.

The guarantee: a hidden object's id, names, aliases and authored text appear on no response
to the caller, over MCP, HTTP or the CLI; a reference to it gets the error a reference to an
absent object gets; and enforcement is unchanged. What it does not cover:

- Text that describes a hidden object without naming it. Don't paraphrase a sensitive object
  in another object's description.
- A hidden object's name that equals a visible object's id, name, label or alias, or a
  physical name (a table or column), is not treated as naming it.
- The refusals the design keeps on purpose, each of which says only that something is
  unavailable: a pair whose package route goes through a hidden object has no route, an
  ambiguous pair stays ambiguous among its visible routes, and raw-column aggregates are
  refused while anything is hidden.

### Ranking by withheld values

```yaml
semantic_policies:
  - id: policy.revenue_rank_only
    kind: object_access
    action: withhold_values
    object_ids: [metric.revenue]
    roles: [sales]
    max_rank: 10
```

A `withhold_values` policy answers one shape: a grouped query that selects the governed
metric or measure directly (no wrapper, aggregation or time-role override) and names it
first in `order_by`, then every group key (and the time bucket) in the same direction, with
a `limit` of at most `max_rank` (an integer from 1 to 100; default 10). When
`order_by` names only the metric, the engine adds the group keys. Dimension filters and
time windows work as usual. The response's `rows` hold the group keys only: the metric's
column is removed from `rows`, `column_types` and `output_columns`. A top-level `withheld`
lists the withheld objects, and one `VALUES_WITHHELD` warning says the rows are ordered by
them. Because ties are ordered by the keys in the rank's direction, ascending is the exact
reverse of descending, so flipping it cannot tell a tie from a strict order. Every order
key has a portable NULL indicator in that same direction: NULLs sort first on ascending
and last on descending, for both the ranked value and nullable group keys.

Every other use is refused with `POLICY_DENIED`, `details.withheld_objects`, a `reason`
and a recovery hint naming the accepted shape, on validate, compile, execute and MCP:
selecting it in any expression, metric or measure that reads it (ratios, arithmetic,
comparisons, prior period, rolling and other windows), ordering by such an expression, a
`where`, `having` or entity filter reading it, a segment defined on it, a
missing or larger `limit`, and other tie orders. Dependencies are the compiler's own, so a
derived metric cannot stand in for the withheld one. Compiled SQL still contains the
metric's expression; values come only from the warehouse and never appear in errors,
warnings or explain output. Data-dependent diagnostics exclude withheld outputs before
reading row values, including whether they are NULL; permitted outputs keep their
diagnostics. Any unresolved filter or threshold dependency refuses with reason
`withheld_unproven`. Resource-granted responses retain `withheld`, warnings naming only
granted objects, and the runtime's output descriptors after the withheld column is removed.
`valid-values` never anchors a live lookup on a withheld
measure, or on one a withheld metric reads. As with `deny`, a policy on a metric does not
govern its measures when they are selected directly: list them too. Nor does it govern the
columns its measures read; a policy on a dimension declared over a column keeps the column
(see [`object_access`](#policiesyml)).

The annotated policy example lives in
[configs/semantic_rails/jaffle_shop/policies.yml](../configs/semantic_rails/jaffle_shop/policies.yml);
the enforcement semantics are implemented in `semantic_rails/policies.py` and
surfaced per query under `policy_effects`.

## `caveats.yml`

`caveats.yml` lets package authors attach human-written context that should
surface only when a query is likely to need it. Caveats do not change SQL,
rows, discovery, or policy behavior; they append `SEMANTIC_CAVEAT_APPLIED`
warnings on `validate`, `compile`, and `query`.

```yaml
semantic_caveats:
  - id: caveat.shop.store_a_closed_feb_2016
    kind: business_event
    message: Store A was closed in Feb 2016; store comparisons need context.
    so_what: Leave Store A out of February 2016 comparisons, or say it was closed.
    owner: store_operations
    object_ids: [dimension.shop_store_name]
    entity_values:
      - entity: entity.shop_store
        dimension: dimension.shop_store_name
        value: Store A
    time:
      from: "2016-02-01"
      to: "2016-03-01"
    severity: warning
```

`message` states the fact; `so_what` (optional) says what the reader should do about it:
compare from another period, leave a slice out, or name the caveat beside the number.
`owner` (optional) names who to ask. The warning's `details` carry `so_what` at every
verbosity whenever the caveat sets it, so an agent reading the smallest answer (the query
MCP's default) still sees what to do; `owner` comes at the default `compact` verbosity and at
`full`. `minimal` keeps only the caveat's id, kind, match reasons, `agent_action` and
`so_what` beside its message. `so_what` must be a string; any other value is refused with
`INVALID_CONFIG` (`caveat '<id>' so_what must be a string`). A package test of kind
`caveat_applies` pins where a caveat reaches (see [package tests](#examples-and-tests)).

The only caveat kinds are `business_event`, `definition_change`, and
`data_quality`; use `time.at`, `time.from`/`time.to`, `entity_values`, and
`object_ids` for specificity instead of inventing new kinds.

`severity` separates two distinct agent actions. `info` means the numbers are
right but carry a definitional nuance worth repeating when narrating results
("MRR is not the same as revenue"). `warning` (the default) means the matched
window or slice itself is affected — partial operating periods, definition
changes mid-series, known data-quality gaps — so comparisons and trends built
on it can mislead. If a caveat only adds vocabulary or framing, set `info`
explicitly.

Matching is deliberately conservative; a caveat that does not fire is usually
hitting one of these rules:

- **Time-bound caveats need a query window.** A caveat with `time:` never
  fires on a query without an explicit time range or an inferable comparison
  window (`prior_period` with a known grain).
- **Broad scalar totals suppress short caveats.** On an ungrained,
  non-comparative, non-grouped scalar query, a point caveat is suppressed
  when the query spans 90 days or more, and a range caveat is suppressed when
  it covers less than 25% of the query window. A March soft-launch is not
  worth mentioning on a single full-year total; group by a time grain or by
  the affected dimension and it fires again.
- **Entity involvement alone never matches.** Listing an entity in
  `object_ids` fires only when the query exposes that entity through a
  grouped or filtered dimension. Entities that merely participate via measure
  internals or the join plan are ignored — otherwise every revenue query
  would carry every store caveat.
- **`entity_values` match the declared dimension only.** A caveat keyed to
  `dimension.shop_store_name` = "Store A" does not fire when the query
  filters the same store through a different dimension such as its ID.
  If a value is commonly reached through more than one dimension, declare
  one `entity_values` row per dimension.

## `graph.yml`

The graph is the canonical source for entity identity. It declares the entities
the package exposes, their key column names, and any non-default relationships
between them.

Each graph entity you author must have a key: `key:` on the entity, or the `expr:` of its
entry in its own model's `entities:` block. An explicit graph model binding makes that
entity the model's primary entity, regardless of the order of its `entities:` block. A
conflicting resolved `entity:` fails with `INVALID_CONFIG` naming both entities,
including for implicit bindings and bindings by model name. A
keyless entity cannot borrow a foreign entity's key: loading fails with
`INVALID_CONFIG` naming the entity and model before graph relationships are
translated. Each model can be the primary home of only one graph entity; a model that is
the home of none is a [row-grain model](#row-grain-models).

```yaml
graph:
  entities:
    order:
      label: Order
      key: [order_id]                           # a list, even for one column
      model: orders                             # the model that declares order as primary
      disallowed_names: [ord_id, orderid]      # anti-pattern guard
    customer:
      label: Customer
      key: [customer_id]
      model: customers
      display: name                             # the dimension that names one customer
      disallowed_names: [cust_id, custid, customerid]
    product:
      label: Product
      key: [product_id]
      model: products
    customer_history:
      label: Customer history
      key: [customer_id, valid_from]            # a composite key
      model: customer_history

  # Explicit relationships — only for pairs that need non-default rules.
  # Most relationships are inferred from model.entities: blocks.
  relationships:
    customer_history_x_customer:
      entities: [customer_history, customer]    # bidirectional pair
      cardinality: many_to_one                  # first→second (history is many; customer is one)
      safety: requires_rewrite
      temporal_validity:                        # <model relation name>.<column>
        valid_from: shop_customer_history.effective_from
        valid_to: shop_customer_history.effective_to
        # as_of: end_of_day                     # read at the end of the row's day (default: time)
```

The cardinality says whether the window's rows are versions of one row. Declare a history
whose rows can overlap at one time (an account with two owners at once) `many_to_many`: a time
then doesn't pick one row, its hop reads "any of" the rows, it is never a route default, and a
query that would count a row once per overlapping row is refused, unless the relationship
declares `safety: safe`, which asserts its versions never overlap. Any cardinality with a one
side reads the version valid at the time.

A query that joins into the table holding the window needs a `time`, so each row reads the
version valid at its time. Without one, a many-to-one hop into it is refused with
`FANOUT_UNSAFE`, naming the relationship and the entity, because joining every version would
count a row once per version. A hop out of that table (`customer_history → customer` here)
reads one version per row and needs no time. The validity predicate applies only when joining
into the versioned table: an outgoing lookup keeps the existing version's dimensions even
when the query clock is its `valid_to`, including a NULL end time on an open version.
`as_of` says when each row reads its version, on every hop into the history through that
relationship (any query, route or metric that enters the window by it). `time` (the default)
reads the version valid at the row's time. `end_of_day` reads the version in force at the end
of the row's day on the query's clock (the time role's `timezone`, the day `time.grain: day`
buckets the row in): one that starts before the next midnight and hasn't ended by it. Use it when
the history is written a moment after the row it describes, as billing writes a workspace's plan
seconds after the workspace: read at the row's own time, no version exists yet, so every new
workspace would read an empty Plan. The day's last version is the one read: a workspace that
signs up on Pro and moves to Builder the same day reads Builder, and one whose only version ends
that day reads none. Route readings and `NULL_PRESERVING_HISTORY` say "valid at the end of the
day". An unknown key is refused, and so is `as_of` with neither `valid_from` nor `valid_to`.
A validity window must declare both `valid_from` and `valid_to`, with a NULL value in the
`valid_to` column for a version that is still current.

A `many_to_many` history read at a query's time keeps its cardinality's rule: its versions
valid at one time can overlap, so a query that would count a row once per overlapping version
is refused. An explicit `safety: safe` on such a relationship states that its versions never
overlap: the engine then joins it as one version per row, and nothing checks the data at query
time, so where versions do overlap, a row counts once per overlapping version.

The end of the day is a wall-clock timestamp in the role's zone, compared with the validity
columns as the row's own time is:

- DuckDB, MotherDuck, DuckLake and Postgres: checked, for naive and zone-aware columns (the
  query runs in the role's zone, as above).
- Snowflake, Databricks, Athena and ClickHouse (not yet run on a live warehouse): the end of the
  day is naive, so it compares as intended with naive validity columns stored in the row clock's
  zone. A zone-aware validity column (Snowflake `TIMESTAMP_LTZ`/`TIMESTAMP_TZ`,
  Databricks `TIMESTAMP`) is compared in the session's zone, which can move the end of the day
  by the zones' offset: store naive timestamps and declare `column_timezone:`, as for bucketing.
- BigQuery: the end of the day is a `DATETIME`, which BigQuery won't compare with a `TIMESTAMP`
  validity column, so the query fails rather than answer. Use `DATETIME` validity columns there,
  or `as_of: time`.
A metric predicate is stricter: when the path from
its input to its entity, context or filters crosses a time-valid relationship in either
direction, it needs a time of its own (a contextual predicate takes the query's `time`).

Qualify the validity columns with the model's full `relation` name, including its schema or
catalog when present (for example, `analytics.shop_customer_history.effective_from`). The
relationship's declared window determines which side holds versions; schema qualification
does not make an outgoing lookup require a query time.

A row with no version valid at its time joins none, so a dimension read through the hop
into the window is empty for it. Each such dimension gets a `NULL_PRESERVING_HISTORY`
warning naming the hop (`details`: `use`, `dimension`, `entity` (the versioned entity),
`relationships`):

- **Grouped by it** (`use: grouping`): `validate` and `compile` say "Plan: the Billing version
  valid at each row's time; rows with none read an empty Plan." `execute` reads its own
  returned rows after policy withholding (never a second query): on a complete result,
  when a row has an empty value, the warning leads with
  how much of the answer is in that group ("2 of 2 new teams (100%) are in the empty Plan
  group: no Billing version was valid at their time, or it has no Plan"), adding
  `null_rows`, `rows` and, for each visible sum or count of the query's own rows, `measures:
  [{output, null_value, total}]`. If any grouping dimension's route has a many hop, or no
  suitable output remains visible, it uses row counts and omits `measures`. A complete
  answer (not truncated, no `limit`, no `having` or entity filter on aggregates) with no
  empty value carries no warning; any other answer keeps the compiled one.
- **Filtered by it** (`use: filter`): for a `where` condition that drops unknown rows
  (`is`, `gt`, `gte`, `lt`, `lte`, `contains`, `starts_with`, `ends_with`, `missing: false`),
  every stage says
  "Plan filter: rows with no Billing version valid at their time are left out by this filter."
  `not`, the `not_` text words and `missing: true` keep those rows and carry no such warning.
  Several such conditions on the same dimension produce one filter warning.

A path that only leaves the versioned table (`customer_history → customer` here) reads one
version per row and gets no warning. A version written moments after its event (a billing
row, a dbt snapshot) is the usual cause of an empty group.

### `display:` — the name of one row

`display:` names the dimension that names one row of the entity in an answer: a key of the
entity's own model's `dimensions:`, never its key. Anything else fails with `INVALID_CONFIG`.
`label` names the entity type and `key` identifies a row; `display` is what a person reads.

When a question groups by, lists or ranks an entity ("by customer", "which customers",
"top 5 customers by revenue"), `plan` groups by the entity's key and its `display` dimension,
so names that repeat stay separate rows. Without `display:`, it uses the entity's one dimension
whose own name names it ("Store name" for "store"), if exactly one does; otherwise the key
alone, with an assumption line saying so. A caller who can't see the display dimension gets
the same answer as a package without `display:`; the entity itself stays visible.

A text `display:` dimension also makes the entity's rows findable by name. When a question
names a row with capitalized or quoted words that match nothing in the catalog ("How many
orders did Acme place last month?", "What's Globex's MRR?"), `plan` looks the words up in the
display of each entity the question's measure reaches, under the caller's row filters. One
row whose display holds the words, as whole words in any case ("Acme" finds "Acme Data Co",
not "Acmeco"), is answered: the draft filters on that row's key and groups by its display, so
the answer names it. Several rows ask which one; none leaves the question held. Declare a
`domain:` instead for a short fixed list of values, which needs no lookup.

A call that groups by the `display` dimension itself groups by the entity's one-column key
too, just before the name, so two customers named Ann stay two rows; the answer carries the
key column and the assumption `GROUPED_BY_KEY {dimension, key, message}`. When the caller can't
see the key, the call groups by the name alone. A call grouped by an entity's key, when the
entity declares no `display:` and the call groups by none of its other dimensions, carries
`SHOWN_BY_KEY {entity, dimension, message}`: its rows show only the key.

### `disallowed_names:` — explicit anti-pattern guard

Author the names that should NEVER appear as a column, dimension, or measure on
any model. The validator rejects any model that introduces a name in the list and
points to the canonical entity column or the `expr:` escape hatch for intentional
renames. This replaces heuristic near-duplicate detection — explicit and
configurable.

### Bidirectional relationships

Each `relationships:` entry is an unordered pair of entities. Cardinality is
declared relative to that pair (`many_to_one` = first is many, second is one).
`rollup_safe.reverse: [count_distinct]` permits the population-count rewrite
when traversing from the second entity to the first. Measures aggregate at their
own model's row grain; parent-rollup declarations are not supported.
To migrate existing packages, delete `subject_entity` and `aggregation_entity`
lines from `defaults.measure` and individual measures, or let
[`semantic-rails project upgrade`](#upgrading-a-package) delete them. Defaults are checked once
per package, with an `INVALID_CONFIG` unknown-key error naming `defaults.measure`
and the refused key.
In `graph.relationships`, `rollup_safe` must be a mapping containing only `reverse`;
forward declarations, the former list form, and `rollup_safe_aggregations` in model
joins or relationship defaults fail loading with `INVALID_CONFIG` naming the authored location.
Model joins and `defaults.relationship` do not accept `rollup_safe` in any form;
declare reverse permissions in `graph.relationships` using `rollup_safe.reverse`.
A `rollup_safe` or `rollup_safe_aggregations` default is refused by key presence,
including `null`, even when the package has no relationships.
Authored model joins are checked before graph relationships override them;
removed keys are refused even when their value is `null`.

Every authored relationship must declare `entities: [source, target]` and attach
to graph models for both endpoints. An invalid or unattached entry fails loading
with `INVALID_CONFIG` naming the relationship; it is never silently omitted.

Most relationships are **inferred** from FK references in `model.entities:`
blocks. Author an explicit `graph.relationships:` entry only when you need a
non-default rule:

- Per-direction rollup safety
- SCD2 `temporal_validity:`
- Custom `cardinality:` override
- `allowed_directions:` restriction

Without `cardinality:`, a relationship infers it from keys, so it must join on the key. A side
is unique only when its columns hold its entity's whole key (in any order, extra columns
allowed) and that key is declared `primary` (the default) or `unique`. A `target:` off the
target entity's key fails loading with `INVALID_CONFIG` (declare `cardinality:`,
`many_to_many` when the values repeat); a `via:` on part of a composite source key, or on a key
declared `natural` or `foreign`, is a foreign key. Column names compare as written: a `via:` or
`target:` column that differs from a key column only in case fails loading, so spell it as the
key does. Join columns must have the same type on both sides: a warehouse that coerces text to
a number can match distinct keys, such as `'01'` and `'1'`.

The engine trusts the join columns as they are stored ([known
limitations](QUERY_CALL.md#known-limitations)):

- Joining columns of different types or collations (a text id to an integer key, or a
  case-insensitive collation) can match several parent rows, so totals can double. Keep join
  columns the same type.
- A child row whose parent id is missing from the parent table still counts in entity filters:
  the engine trusts the child's id.

### Two roles on one pair

An event has a buyer and a seller, both customers: two relationships between `event` and
`customer`, each on its own columns. Write the first as the model's foreign key and the second
as a named `graph.relationships` entry with its own `via`:

```yaml
# models/events.yml: the buyer, the model's foreign key (relationship.events_customer)
model:
  id: events
  relation: raw_events
  entities: {event: {}, customer: {expr: buyer_id}}
```

```yaml
# graph.yml: the seller, a second role (relationship.event_seller)
graph:
  relationships:
    event_seller:
      entities: [event, customer]
      cardinality: many_to_one
      via: [seller_id]
      target: [customer_id]
  path_preferences:       # what "an event's customer" means when a question doesn't say
    - source_entity: event
      target_entity: customer
      relationship_path: [relationship.events_customer]
```

Through Architect MCP, the same two writes are `upsert_relationship(from_entity: event,
to_entity: customer, columns: [buyer_id])`, then `upsert_relationship(from_entity: event,
to_entity: customer, columns: [seller_id], name: event_seller, keep_existing_routes: true)`,
which also records the buyer as the pair's default route. Without a row for the pair, a
question that reaches the customer is refused as `AMBIGUOUS_PATH` with both roles as options
(see [the route rule](#the-route-rule)); a query that means the seller names it in
[`routes`](QUERY_CALL.md#routes).

## Models

A model declares one warehouse table or mart, the entities it exposes, the
columns the planner can use, and the measures attached to its grain.

```yaml
# models/order_items.yml
model:
  id: order_items
  label: Order Items
  relation: shop_order_item
  # graph.entities.order_item.model: order_items marks this model as the
  # primary home of order_item.

  entities:
    order_item: {}                      # primary
    order: {}                           # FK reference
    product: {}                         # FK reference

  times:
    ordered_at:
      column: ordered_at
      kind: timestamp
      class: event_time
      supported_grains: [day, week, month, quarter, year]
      default: true

  dimensions:
    quantity:
      kind: integer
    item_status:
      kind: categorical

  measures:
    line_revenue_usd:
      label: Line Revenue (USD)
      kind: aggregate
      expr: line_total_cents / 100.0
      default_agg: sum
      accumulation: { kind: flow }
      value_type: currency

    item_count:
      label: Item Count
      kind: entity_count
      entity_key: order_item_id         # the key COLUMN, not the entity name
      accumulation: { kind: event }
      value_type: count
```

Freshness metadata (`freshness_source`, `freshness_sla_seconds`, `freshness_as_of`) is
declared on the model, or on one of its physical variants, never on its graph entity.

### `model.entities:` — explicit declaration of exposed entities

Required on every model. Lists which entities the model exposes. Defaults bind to
the entity's canonical column from `graph.entities.<x>.key:`. Override per entity
with `expr:` when the model's column name differs:

```yaml
model:
  id: order_renamed_columns
  relation: shop_order
  entities:
    order: { expr: ord_id }                  # primary, column renamed
    customer: { expr: cust_id }              # FK, column renamed
```

The **primary entity** of a model is the entity whose `graph.entities.<x>.model:`
names the model (the jaffle and tpch packages author it this way), and the model's rows
are keyed by that entity's canonical key, or its `expr:` override.

Without an explicit graph model binding, the loader resolves the primary from a graph
entity named like the model, with no explicit binding, when the block is empty or lists the
model's name. It back-fills implicit graph bindings from the resolved identity. Declaration
order never selects the primary: a model neither resolves is row grain, and two graph
entities bound to one model fail with `INVALID_CONFIG`. Two models claiming the same unbound
graph entity also fail with `INVALID_CONFIG` naming both models.

Rows finer than an entity are an entity of their own: several payments of one
order, or one snapshot of a repository per day. Key that entity by its rows
(`[order_id, payment_id]`, `[repo, snapshot_date]`), bind it to the model, and list
the parent entity in the model's `entities:` block so the relationship to it is
inferred. A model `grain:` is refused (see [Refused legacy forms](#refused-legacy-forms)).

### Row-grain models

A model that no graph entity is homed on has no key. Its rows declare no identity, which is
not a claim that the data has none: every stored row counts, duplicates included.

```yaml
model:                         # models/readings.yml: nothing in graph.entities names this model
  id: readings
  relation: device_readings
  entities: {device: {}}       # its parents only
  measures:
    reading_rows: {kind: aggregate, expr: {kind: literal, value: 1}, default_agg: sum,
      value_type: count}
    devices_reporting: {kind: entity_count, entity_key: device_id}   # its parents, not its rows
```

- A model is row grain when its `entities:` block lists only entities homed on other models,
  or is empty or names only the model while no graph entity has the model's name, or is absent
  and nothing binds the model. A block entry `graph.entities` doesn't declare stays
  `INVALID_CONFIG`, so a typo never reads as row grain.
- Its graph entity is named after the model (`entity.<namespace>_<model>`), so a
  `graph.relationships` row can name the model by its id, from its side: for a second role, or
  a validity window. A graph entity already holding that name is `INVALID_CONFIG`.
- Its joins to its parents are ordinary many-to-one joins. Its measures group by its own, its
  parents' and their parents' columns, beside other facts; a parent can be filtered or ranked by
  an aggregate of its rows (an entity filter on the parent, or a child group); its rows can be
  filtered by a parent's other children; and it can be a link table (`bridge: true`), whose
  duplicate rows count twice for its own measures and once for a parent's distinct count.
- No model can join to one of its rows by key. A relationship into it (another model's
  `entities:` entry or a `graph.relationships` row) is `INVALID_CONFIG`, and the message shows
  the row to write from its side instead. Its measures still group, filter and sit beside other
  facts as above.
- What has to tell its rows apart refuses with `ROW_GRAIN_UNSUPPORTED`, naming the model and the
  fix: segments, entity filters, per-entity values and distributions, conversions and anchored
  sets on it, lookups `via` it, and a sum, first or last of an `additive: false` measure on it.
  An `entity_count` without `entity_key` and a stock (`accumulation: stock`, whose series is the
  key minus the clock) are `INVALID_CONFIG`.
- `inspect` shows `"key": []` and its `key_note`: what it looks up, that no model can join to
  one of its rows by key, and what its measures still group and filter by. `discover` doesn't
  offer it as a grouping entity, and `semantic-rails project validate` lists it under "Row grain
  (no key)". Answers carry nothing new.

Declare a key, a graph entity homed on the model, when its rows have one. `kind: fact` is gone:
give such a model an entity keyed by its time column (a daily series keyed by `[date_day]`), or
leave it row grain.

### One row per key

A table whose rows repeat a key (a membership table, one row per person and department) has no
key of its own, so nothing can look up a person in it. Model the same relation twice: once with
`one_per_key: true`, read as one row per its entity's key, for what is fixed per person; and
once row grain, for what varies, with a foreign key on that same key.

```yaml
# graph.yml
entities:
  person: {key: [person_id], model: people}
# models/people.yml: one row per person, read from memberships
model:
  id: people
  relation: memberships
  one_per_key: true
  entities: {person: {}}
  dimensions:
    person_name: {kind: categorical}            # fixed per person
  measures:
    headcount: {kind: aggregate, expr: {kind: literal, value: 1}, value_type: count}
    salary: {kind: aggregate, expr: salary}
# models/memberships.yml: every stored row, as row grain
model:
  id: memberships
  relation: memberships
  entities: {person: {}}                        # on the person's own key: a link
  dimensions:
    department: {kind: categorical}             # can differ across a person's rows
```

- The loader reads the relation as `source → where every key column is set → group by the key`.
  Each other column is the key's one value: `{NULL, x}` reads `x`, and two values read NULL, so
  a measure column with two values in a key adds nothing (no pick, no double count). The data is
  the owner's to fix; nothing checks or warns at answer time. A row with no key is no entity,
  though the row-grain model still counts it.
- Lookups into the model are ordinary many-to-one joins (`entities: {person: {}}` on any other
  model), unique by construction. A lookup that finds no row reads NULL.
- The row-grain model over the same relation, with a foreign key on the one-per-key model's key,
  is its **link**. Its columns are reached from the person one to many; how groups across a link
  count is in [QUERY_CALL.md](QUERY_CALL.md#groups-across-a-link). "Headcount by department"
  counts each person once in every department they have a row in, and a person with no row
  there is the NULL group.
- The link is walked in reverse, from the person to their rows. A package whose
  `defaults.relationship.traversal` allows only `forward` refuses that walk with
  `PATH_NOT_FOUND`, naming the link; allow it with `allowed_directions: [forward, reverse]` on a
  `graph.relationships` row for the link (`entities: [memberships, person]`).
- Put each column on one model: on the one-per-key model when it is fixed per key, on the
  row-grain model when it can vary. A row filter on a one-per-key model's dimension and
  `variants:` on a one-per-key model are `INVALID_CONFIG` (a stored rollup isn't read one row per
  key). Its rows hold only the columns the package reads on it (its dimensions, measures and
  joins), so a measure on any model, or an `aggregate_if`, reading another column of the relation
  is refused with a hint to declare it. Its relation is read under a name starting
  `sr_one_per_key__` (`sr_one_per_key__shop_person` for `entity.shop_person`): once a package has
  a one-per-key model, a table, relation or pipeline string holding `sr_one_per_key` (in any
  case, padded or with other punctuation) is `INVALID_CONFIG`. On Postgres, a key with very many
  distinct values in a one-per-key column can fail the query (out of memory or array size)
  instead of reading NULL. `inspect` shows its `key_note`, and `semantic-rails project validate` lists it
  under "One row per key".

### `prefer_over:` — the canonical model of look-alikes

When validation names a group of [look-alike models](#look-alike-models), such as a table and its
history, list the others in the canonical model's `prefer_over:`, by model id. It says that
model answers their questions instead, so validation stops asking about the group:

```yaml
# models/rooms.yml: one row per room in use; rooms_hist holds one row per version
model:
  id: rooms
  relation: rooms
  entities: {room: {}}
  prefer_over: [rooms_hist]
```

- A group is decided when one model lists every other, directly or through another model's list
  (`rooms` lists `rooms_hist`, and `rooms_hist` lists `rooms_audit`). Until then the group's
  `LOOKALIKE_MODELS` warning stays.
- A model may list one no rule groups with it, when the author knows they hold the same things.
- Each id must be another model of the package, and the lists never run in a circle: one model of
  a group is the canonical one. Either mistake is `INVALID_CONFIG`, naming the unknown id with the
  closest model ids, or the circle (`rooms -> rooms_hist -> rooms`).
- `discover` keeps its match order, lists the canonical model's first row ahead of its
  look-alikes' rows, and marks each look-alike's card with `look_alike` (`history copy of
  <entity>` or `prefer <entity>`; see [MCP_INTERFACE.md](MCP_INTERFACE.md)).
- A caller who can't see a listed model reads the list without it, and hiding it never hides the
  model that lists it.
- `plan` and `execute` read the models as before: `prefer_over:` changes no answer.

### `distinct_from:` — models that only look alike

When validation groups models whose rows are different things, such as stores and the daily
inventory snapshots of each store, list one in the other's `distinct_from:`, by model id. It says
the two are no look-alikes, so validation stops asking about the pair:

```yaml
# models/stores.yml: one row per store; store_inventory_snapshots holds one row per store a day
model:
  id: stores
  relation: stores
  entities: {store: {}}
  distinct_from: [store_inventory_snapshots]
```

- Either model may list the other: one list sets the pair apart.
- The pair leaves its `same_rows` `LOOKALIKE_MODELS` group. A larger group keeps its other links:
  setting `rooms_hist` apart from `rooms` leaves `rooms` grouped with `rooms_audit`.
- A `same_count` group is separate. Two models that each publish a count under one label stay in
  one, set apart or not: an agent asked "how many rooms" still sees two "Rooms" counts over
  different rows, so label each count for the rows it counts, as the warning asks.
- `discover` marks neither as the other's look-alike, and a `PATH_NOT_FOUND` refusal or a
  measure's card never names a measure of one as the other's look-alike (see
  [MCP_INTERFACE.md](MCP_INTERFACE.md)).
- Each id must be another model of the package. A pair is never in both a `prefer_over:` and a
  `distinct_from:`, whichever model lists it in each, since a model answers only for its
  look-alikes. Either mistake is `INVALID_CONFIG`, naming the unknown id with the closest model
  ids, or both lists.
- A caller who can't see a listed model reads the list without it, and hiding it never hides the
  model that lists it.
- `plan` and `execute` read the models as before. The semantic fingerprint records the list; a
  package that declares none keeps its fingerprint.

### `bridge:` — link tables and junction tables

`bridge: true` on the entities block declares the model a link table: a route
may pass through its rows from one parent to another (a member's teams through
`member_events`) without a [`ROUTE_PASS_THROUGH`](#the-route-rule) warning. It
changes no route and no answer, and the package's semantic fingerprint records it.

Set `bridge: false` on the entities block when the model is a junction or partial
bridge that should not be auto-used as a multi-hop join path. The model then
synthesizes none of its `entities:` joins, so its own lookups to the entities it
lists are gone too: author a `graph.relationships` row for each one a question needs.

```yaml
model:
  id: customer_segment_membership
  relation: shop_customer_segment
  entities:
    bridge: false
    customer: {}
    segment: {}
```

Use cases: junction/mapping tables, denormalized snapshots that shouldn't be
joined to live data, partial bridges where the data isn't complete enough for
arbitrary multi-hop traversal.

### `times:` — temporal roles

Time is optional. A package without dates can omit every model's `times:` block.
Counts, sums, ratios, grouping, filters and lookups work without a time axis.
Calls that ask for time windows, grains, clock overrides,
prior-period or cumulative expressions are refused with
`INVALID_TEMPORAL_ROLE`: the package declares no time. Declare a `times:` entry
before requesting time analysis. On a package without time, every
natural-language plan with a draft returns `low_confidence`, retains its call
and adds the same `INVALID_TEMPORAL_ROLE` warning: "This package has no time; check
the question doesn't ask for a time breakdown or window." This includes plain
catalogue questions and catalogue labels or dimension values containing time words.
For example, "monthly item count for the monthly category" retains the category
filter, but needs review before execution.
Architect and CLI scaffolds accept a blank
`time_column` to generate a package, seed, examples and tests without dates.

The `times:` block key IS the temporal role. The backing date/timestamp dimension
is auto-created from `column:`. Mark at most one role per model with `default: true`;
the loader refuses multiple defaults with `INVALID_CONFIG`. This role supplies the model's
default clock and has `default_query_time_axis: true` in catalog output. Separate models
may have defaults on the same entity. `default_time` and `default_query_axis` are refused
with `INVALID_CONFIG`; the `time-default-axis` upgrade rule deletes the old axis hints.
`defaults.time.default` is also refused: declare the default on the model's role itself.

```yaml
times:
  ordered_at:
    label: Order time
    column: ordered_at
    kind: timestamp
    class: event_time                          # event_time | calendar_time | as_of_time | state_time
    supported_grains: [day, week, month, quarter, year]
    timezone: UTC
    default: true
```

`class:`, `supported_grains:`, and `default:` are load-bearing — the
planner uses them to decide alignment and pick implicit time axes.

A measure is timed by the roles in its own `times:` list, or, when it lists none, by its
model's `default: true` time. A measure with neither has no clock: it answers without `time`
or grouped by a plain date dimension, but a query that puts it on a time grain (for example
`time: {temporal_role: ..., grain: month}`) is refused with `INCOMPATIBLE_TEMPORAL_ROLE`. Mark
the role `default: true` or list it under the measure's `times:`. The refusal names the measure
and gives the line: for a role of its own model, mark it `default: true` or list it; for another
model's clock its rows reach by to-one links (a fact's day key into a calendar), `times:
[<that role>]` on the measure in its model (`details.declare` holds `model`, `measure` and
`times`); with no such route, link the model first. Validation warns `MEASURE_WITHOUT_TIME_ROLE`
for each measure with no time role whose rows reach a clock of its own model or a calendar (an
entity of `kind: time`, or named for a day, date, week, month or calendar, by its name or key),
naming the clocks, and
`promotion_check` lists it under `advisories`. When the refusal is for a
role a measure's `times:` doesn't list, its message and `details.measures` name the measure
(and the metric that reads it): list each role it can be read by there, as the model's time
keys or role ids (`times: [ordered_at, shipped_at]`).

`timezone:` (default `UTC`) is the zone the role answers in. Every grain's
buckets, and a query's `start`/`end` bounds, are in that zone:

- A naive `TIMESTAMP` or a `DATE` column is read as stored. If it stores
  another zone's clock, name that zone in `column_timezone:` (for example
  `column_timezone: UTC` with `timezone: America/New_York`), and the engine
  converts it.
- A zone-aware column (`TIMESTAMP WITH TIME ZONE`) holds instants. On DuckDB,
  MotherDuck, DuckLake and Postgres, each query runs with the session time zone
  set to its time role's zone (UTC for a query without one), and only for that
  query. So these columns bucket and filter in the role's zone whatever the
  server's or machine's default. Never set `column_timezone:` on a zone-aware column:
  the engine would read each instant as a wall-clock time in that zone and put it in
  the wrong day, for every measure on the clock. (MotherDuck
  gets the setting on its client connection; this hasn't been checked against
  the service.)
- Everything else zone-dependent in the query follows that zone too:
  - an authored `call` over a zone-aware value, such as `date_part('hour', …)`
    or a cast to `DATE`;
  - `now()` and `current_date`;
  - zone-aware values returned in rows, which are the same instants shown with
    that zone's offset.

  The rendered SQL doesn't show the zone. To reproduce an answer in a SQL
  console, set the session's `TimeZone` to it first.
- A query whose measures are bucketed on time roles in different zones runs in
  the zone of its `time.temporal_role`. It returns a `TIME_ZONE_NOT_APPLIED`
  warning that names the roles whose own zone it didn't use.
- The other warehouses don't do this yet, so there a zone-aware column follows
  the warehouse's own rules:
  - Snowflake `TIMESTAMP_LTZ` and Databricks `TIMESTAMP` use the session time zone.
  - Snowflake `TIMESTAMP_TZ` keeps each value's own offset.
  - Athena/Trino `timestamp with time zone` keeps each value's own zone.
  - ClickHouse `DateTime` uses the column's or the server's zone.
  - BigQuery buckets `DATETIME` values, so a `TIMESTAMP` column isn't bucketed in the role's zone.

  On those warehouses, store naive timestamps and declare their zone with
  `column_timezone:`. Until a clock in a zone other than UTC declares it, a window
  that ends at now (`this`, or `start` alone) is refused there: a plain and a
  zone-aware timestamp would need different cutoffs. Dated windows still answer. A
  BigQuery `TIMESTAMP` column holds instants: declare `column_timezone: UTC`, and the clock
  reads it in its own zone (`DATETIME(CAST(column AS TIMESTAMP), zone)`).

### Dimensions

Only behavioral dimensions are authored. Key dimensions auto-create from
`graph.entities.<x>.key`. Date/timestamp dimensions auto-create from `times:`
blocks.

```yaml
dimensions:
  status:
    label: Order Status
    kind: categorical
    domain: [placed, shipped, delivered, cancelled]

  is_promo:
    kind: boolean
```

`domain:` is a **list** of allowed values — scalars, or `{value, label}` entries
when you want display labels:

```yaml
domain:
  - value: jaffle
    label: Food
  - value: beverage
    label: Drink
```

Do not write the mapping form `domain: { values: [...] }` — the loader reads
`domain:` as a list, so a mapping silently degrades into its keys (a single
bogus `values` allowed-value).

Supported `kind:` values: `categorical`, `boolean`, `integer`, `continuous`,
`number`, `percent`, `currency`, `date`, `timestamp`. `kind: id` is no longer
authored — entity keys are auto-created from `graph.entities.<x>.key`.

NULL is always unknown. Normalise other unknown spellings to NULL in your
transformation layer when you can, and label empties that mean something (an
empty referrer may be "direct"). When the source writes an unknown as a value you
cannot change, declare it on that dimension:

```yaml
dimensions:
  country:
    kind: categorical
    unknown_values: ['', 'XX']   # read as unknown wherever the dimension is read
```

Grouping puts those rows in the unknown (`null`) group, `missing: true` matches
them, `not` keeps them (and the answer's `UNKNOWN_ROWS_KEPT` counts them), and a
call that writes one of them in `is` or `not` is refused with the `missing` form.
`unknown_values` is a non-empty list of strings or numbers on one dimension; it is
never a package default. A rollup is not read for a query on such a dimension.

### Measures

Each measure declares the explicit triple (`kind`, `accumulation`, `value_type`)
plus an aggregation expression.

```yaml
measures:
  revenue_usd:
    label: Revenue (USD)
    kind: aggregate
    expr: amount_usd                  # column or scalar expression
    default_agg: sum                  # default the API uses if no override
    rollup: additive                  # optional physical-variant routing hint
    additive: true                    # false: already aggregated, never summed (see below)
    accumulation: { kind: flow }
    value_type: currency
    disallowed_aggregations: [median] # subtract from accumulation-derived allowed set

  order_count:
    label: Order Count
    kind: entity_count
    entity_key: order_id              # the key COLUMN (graph.entities.order.key)
    accumulation: { kind: event }
    value_type: count

  active_subscribers:
    label: Active Subscribers
    kind: entity_count
    entity_key: customer_id           # the key COLUMN, not the entity name
    accumulation: { kind: stock, snapshot: end_of_period }
    value_type: count
```

An `aggregate` measure with `expr: 1` (or `"1"`), `default_agg: sum`,
`accumulation: { kind: flow }`, and `value_type: count` counts source rows. `expr:` is a
column or formula as text, a finite number, or an expression object (`{kind: literal, value:
1}`); anything else (`true`, a list, `.inf`, `.nan`) is refused at load, naming the model and
measure.
Package checks treat literal values as constants with no column dependencies;
columns inside compound expressions are still checked against the warehouse.

A NULL in a measure's column is an unknown amount: a period or window whose rows all hold NULL
reads `NULL` ([All NULL reads NULL](QUERY_CALL.md#empty-groups-null-or-0)), and so does a sum or
difference over it. Where the column's NULL means "none", say so in the measure: a shipping
refund leaves `goods_amount` NULL, so `expr: COALESCE(goods_amount, 0)` lets "trailing net
revenue" (revenue less goods refunded) read through the windows that hold only shipping
refunds. Put a `CASE` that keeps only some rows at the formula's root
(`CASE WHEN store_id = 'a' THEN amount * 1.1 END`), not below it.

`entity_key:` on `kind: entity_count` measures names the **key column** declared
in `graph.entities.<entity>.key` (e.g. `order_id`), not the entity name
(`order`). The loader treats the value as a literal column reference.

`accumulation:` is always object form: `{ kind: flow }`, `{ kind: event }`,
`{ kind: population }`, or `{ kind: stock, snapshot: end_of_period }`. The strict
enum is `{flow, stock, event, population}` — anything else is rejected.
`snapshot:` is `start_of_period` or `end_of_period` with `kind: stock` beside it, on a
measure or under `defaults.measure`, and because a measure's own `accumulation:` replaces
`defaults.measure.accumulation` whole, under such a default it names its own `kind:`, and a
stock its own `snapshot:` when the default sets one; anything else is refused at load.

A `stock` measure reads one value per series in each period, then adds up the series. A
series is the row key without the clock's column, so a snapshot table's entity key is the
series columns plus the snapshot time: `key: [store_id, date_day]` for inventory per store
per day, not a surrogate such as `inventory_row_id` that is unique per snapshot row, and the
series columns must not be unique per row themselves (`[inventory_row_id, date_day]` passes
the check below but still sums). Give the snapshot time `class: as_of_time`.

Which value a series gives depends on the clock the stock is read on:

- On an `as_of_time` clock (a snapshot table), an end-of-period stock is read on each
  period's **closing day**, the period's last day with a snapshot: the day bucket
  `time.grain: day` puts the snapshot in. With no time window or grain, it is the last day
  with a snapshot at all, and every statistic of the stock (`avg`, `median`, `percentile`,
  `min`, `max`) reads that day too, unless its key is the clock alone (one series: a
  statistic over its snapshots). A series with no snapshot that day is not counted: a series that
  stops is never carried forward from an earlier day. A row whose clock is NULL is never a
  snapshot, and rows of one series tied on its last clock value are all read, as the data
  holds them. Its own column and a read inside an entity filter or a metric predicate all
  choose this way. Two shapes are refused rather than risk another day:
  - a share of such a balance filtered by entity sets (a ratio whose numerator adds
    predicates to its denominator), with `REWRITE_NOT_SUPPORTED`, `details.reason:
    entity_set_ratio_closing_day`: ask for the part and the whole as separate measures;
  - on DuckDB, MotherDuck, DuckLake and Postgres, a read on a timestamp clock whose zone
    isn't the one the call runs in (UTC without a `time` block), with `MIXED_TIME_ROLES`,
    `details.reason: closing_day_zone`: give the call a window on the balance's own clock. A
    DATE clock never depends on the session's zone and is never refused.

  Every answer names the day each read used (`BALANCE_CLOSING_DAY`
  under `assumptions`, with `measure`, `outputs` (the columns it counts for; empty for the
  whole answer, `null` when the engine can't tell), `nested` (read inside an entity filter,
  predicate or branch), `closing_day`,
  the latest when there are several periods, and `periods`). When series seen earlier in a
  period had no snapshot on its closing day, the answer also carries the warning
  `BALANCE_SERIES_MISSING_ON_CLOSING_DAY` with their count (`details`: the same fields, with
  `closing_day` the latest such day, plus `checked`, `series`, `series_missing` and
  `periods_missing`). The engine can't tell a series that stopped, which is right to leave out, from one that takes
  its snapshots on other days (one store counted on the 5th, another on the 20th) or from a
  table that records only changes; those two are undercounted. Snapshot every series on the
  same days, or turn a table of changes into one row per series per day with a
  `state_as_of` relation pipeline step.
- On an `event_time` or `state_time` clock (a current-state table, one row per series), each
  series' last row in the period is read, as keyed, whatever its day.
- `snapshot: start_of_period` reads each series' first row in the period.

`plan` reads such a balance on one day of that clock: the last complete day when a question
names none ("What's our MRR?"), or the closing day of the period it names ("at the end of last
month"); see "How plan reads a balance" in [MCP_INTERFACE.md](MCP_INTERFACE.md#plan). A metric
that wraps a stock (`COALESCE(<filtered last_value>, 0)`, arithmetic over it, a scoped
aggregate) is answered only for complete days: `plan` holds a draft of it that reads today, or
an open window, with `stock_as_of_unrealized`. To have
every query read a balance per day, declare a `metric_constraint` on the stock with
`required_group_by: [<the clock's date dimension>]` (and `supported_grains: [day]` on the
clock if weeks or months are never meaningful). `plan` then reads the balance at day grain,
which meets the grouping, and asks which day for a question by week or month rather than
drafting against the policy. Under such a policy a measure that is no balance is read at day
grain when the question names one day, and otherwise `plan` asks which day or daily values
(`day_read_required`). A call that misses the day is refused naming the cut ("can only be read
by day: group by ..., or set time.grain to day."), with the fragment that meets it in the
hint's `patch.merge`.

The snapshot is chosen per series per period first. A grouped attribute stored on the
snapshot rows, such as an account's plan that changes mid-week, is read from that
snapshot, so the series counts once, under the value it holds that day, and the summed
grouped rows add up to the ungrouped total. A filter (a `where` item or a measure's own
`filter`) on such an attribute, including one reached through a key that changes between
a series' snapshots, reads the same snapshot: `plan = basic` is the basic row of the
by-plan breakdown, so it leaves out an account that moved from basic to pro on Thursday.
Stocks cannot use the row-based fan-out rewrites (including filter-only semi-joins) or
serve as the source of a `kind: lookup` measure. Child filter paths refuse with
`MIXED_GRAIN_INVALID`, and stock lookup sources refuse at package load with `INVALID_CONFIG`.
SQL lowering also refuses a supplied fan-out plan over a stock, and a supplied parent-lookup
plan whose source is a stock, with `REWRITE_NOT_SUPPORTED`, reason
`stock_requires_snapshot_selection`, if the plan bypasses those checks.
An attribute joined through the series key is constant for the series and keeps the same
answer. Only filters on the stock's clock (the same entity and column) or a calendar
(`kind: time`) dimension apply before the choice: with `snapshot_day <= Wednesday`, the
week reads Wednesday's snapshots. Other date or timestamp attributes refuse, as in
`group_by`, with `REWRITE_NOT_SUPPORTED`, reason `stock_filtered_by_date_attribute`, and
the dimension id; choosing between a time bound and a closing-snapshot attribute would
be ambiguous. This also applies to conditions inside entity filters. The
stock's own clock and calendar dimensions instead split the period: grouped by the
snapshot day, each day keeps its own snapshot. Ratios whose numerator alone has extra
conditions keep one snapshot per series per time bucket, so grouping one by the clock, a
calendar or another date or timestamp dimension refuses with `REWRITE_NOT_SUPPORTED`,
reason `entity_set_ratio_grouped_by_period`; choose the period with the time grain instead.

A stock that adds up its series (`last_value`, `first_value` or `sum`, and not
`additive: false`) and is grouped only by time reads 0 in a period that has snapshots
but none passing the filters, and NULL in a period with no snapshot at all. Its other
aggregations read NULL there, and grouped by an attribute, a group with no snapshot
passing the filters is left out.
An entity-set share using those snapshots (of a start-of-period stock, or one on a clock
that isn't as-of; an end-of-period balance's is refused, above) also keeps an observed period and reads 0
when every chosen snapshot fails its attribute filters; a kept zero denominator still
reads NULL. With `observation_scope: query`, unmatched periods have no data.

- Grouping a stock by a date or timestamp attribute that is neither its ordering clock
  nor a calendar dimension is refused with `REWRITE_NOT_SUPPORTED`, with
  `details.reason: stock_grouped_by_date_attribute` and the dimension id. Group by the
  stock's clock or a calendar dimension instead.

- A stock whose key doesn't contain its clock's column gets a
  `STOCK_SNAPSHOT_KEY_MISSING_CLOCK` parse warning: each key value counts as its own
  series, so two snapshots of one series in the same week are added together.
- If the key holds none of the stock's `as_of_time` clocks (in its `times:`), every query
  of the stock is refused with `INVALID_CONFIG`, whatever clock it's ordered by.
- Ordered by any other clock, a key that holds an as-of clock leaves it in the series, so
  each snapshot is its own series: those queries are refused too, with a
  `STOCK_SERIES_HOLDS_AS_OF_CLOCK` parse warning. Keep one as-of clock in the key and
  query the stock on it. An event-time column in the key, such as a cohort month, is part
  of the series and is fine on the as-of clock.
- A current-state table with one row per series (a customer's lifetime spend on the
  customers table) has the same shape and is right as keyed; the warning is expected there.
  Because the engine can't tell the two apart on an event- or state-time clock, each query,
  validate and compile answer from such a stock also carries the
  `STOCK_SNAPSHOT_KEY_MISSING_CLOCK` warning (`segment_preview` returns no warnings yet).

`additive: false` marks an `aggregate` measure whose values are already aggregated
and must never be added together: a vendor's pre-counted distinct values (daily unique
visitors, a page's unique visitors over 14 days) or a stored ratio. Three pages with 3,
2 and 2 unique visitors can have 4 distinct visitors between them, not 7.

- A query that would sum more than one of its rows into an output row is refused with
  `ROLLUP_UNSAFE` (`details.unsupported_construct: non_additive_sum`). A stock sums its
  series' last snapshots, so there each series must be one output row.
- An output row holds one row when every column of the row key (for a stock, the key
  without its clock) is grouped by, pinned by a top-level `is` condition with one value,
  or reached through the key of a many-to-one relationship on that column (when
  it's the only relationship between the two entities); a `date` clock also counts at
  `grain: day`. Entity filters, a metric's own filter and segment filters don't count.
  The refusal points to the measure's key or a finer grain.
- `avg`, `min`, `max`, `median` and `percentile` stay available (average daily unique
  visitors is a real question), and so does `prior_period`. Cumulative, rolling and
  period-to-date metrics, scoped aggregates and metric predicates over it are refused.
- On a [row-grain model](#row-grain-models) no row key can be fixed, so its `sum`, first and
  last refuse with `ROW_GRAIN_UNSUPPORTED`, and a `default_agg` of one of them (`sum` is the
  default) is refused at load: give it `default_agg: avg`, `min`, `max`, `median` or
  `percentile`.
- `project validate` probes such a measure grouped by those dimensions.
- It only applies to `kind: aggregate`: an `entity_count` is a distinct count the
  engine computes itself.

`default_agg:` (the new name for `agg_function:`) is the default aggregation the
API uses if the caller doesn't specify. The accumulation class drives the
default-allowed aggregation set; `disallowed_aggregations:` subtracts from it.

`rollup:` is optional and only affects physical-variant routing. Use
`rollup: additive` when the measure can be safely summed from a lower-grain
rollup, or `rollup: precomputed` when the variant stores the final value for
the requested grain. Unsupported or missing rollup semantics force the planner
back to the raw model relation.

#### Lookup measures

A lookup carries a parent's total onto each of its child rows: a coverage's premium on
every claim made against it. It takes exactly three keys:

```yaml
# models/claims.yml (claims and premiums both reference coverage)
measures:
  coverage_premium:
    kind: lookup
    from: premium_amount    # a measure on another model, totalled per `via` key
    via: coverage           # the parent entity
```

The loader copies `value_type` and `currency` from `from`. The value is one total
per parent, never re-aggregated, so it allows only `sum`, is `additive: false` and has
a flow accumulation. Authoring `expr`, an aggregation, `additive`, `accumulation`,
`value_type` or `currency` on a lookup is `INVALID_CONFIG`.

The invariant: a carried total appears at most once per output row's `via` key. It is
never added across two parents, or repeated over the child's own child rows.

- An output row must hold one parent: group by or pin (a one-value `is`) the `via` entity's key, or
  every column of the measure's own key. Anything coarser is refused with `ROLLUP_UNSAFE`
  (`details.construct: parent_lookup`), and `project validate` probes the measure grouped by
  the `via` key.
- Grouping or filtering by a child of the child (a claim's lines) is refused with
  `MIXED_GRAIN_INVALID`, and so is a filter on a dimension of the source model.
  Windows, distributions and metric predicates over a lookup are refused too.
- A NULL foreign key reads NULL. A parent with no source rows reads 0 when the source
  holds a value elsewhere in scope, and NULL (with `NO_DATA_IN_SCOPE`) when it holds
  none; an `avg`, `min` or `max` source reads NULL for it.
- The source is compiled as its own query, so its access policies apply. The lookup's
  direct relationship is also a bound dependency: denying it refuses
  validate, compile and query with `POLICY_DENIED` before rendering or execution. Under a row
  filter the source reads the caller's visible rows, as every read does.
- Time: the carried value is the parent's all-time total. A query's `where`, `time`
  window and buckets on the child's own clocks select child rows, and leave the value
  unchanged. Bucketing by the source's clock, prior-period, cumulative, rolling and
  period-to-date wrappers, and a clock override on a lookup are refused with
  `REWRITE_NOT_SUPPORTED` (`details.unsupported_construct: lookup_time`).

The load refuses a lookup with `INVALID_CONFIG`, naming the key at fault, when:

- `from` is a stock, an entity count, `additive: false` or another lookup;
- `via` is a time entity;
- `via` has a composite key, even when both relationships cover every key column;
- `via` isn't the target of exactly one direct, untimed many-to-one relationship
  covering its whole key, both from the child's entity and from the source's entity;
- a `graph.path_preferences` route for the child-to-`via` or source-to-`via` pair uses
  a path other than that direct relationship. A recorded direct route is allowed.

The guard also refuses a different resolved route with `ROLLUP_UNSAFE` if the configuration
bypasses these load checks. Lookup measures support only the direct relationships and a
single-column `via` key.

Each answer carries a `parent_lookup` rewrite step (`REWRITE_APPLIED`) naming `from`, `via`
and the relationships it used. Interchange export leaves lookups out as unsupported.

`clock_variants`, `comparison_peers` and `preferred_filter_ops` are unsupported authoring
keys and are refused with `INVALID_CONFIG`. Cards omit them.

## Metrics

Metrics codify governed access patterns. Each metric carries a `kind:` that
determines the required fields. Every metric also accepts `synonyms:`, a list of
other declared names, for example `synonyms: [signups, signed up, new signups]`.
Use `synonyms:` for object names; `aliases:` is an unknown metric key. These names
count toward planner selection and readiness. Multi-word synonyms match contiguous
phrases (regular plurals are allowed); their separate words do not consume an
unrelated phrase. Shared names need clarification, and `project validate` warns
with `SEMANTIC_TERM_COLLISION` once per collision.

### Common kinds — direct named fields

```yaml
metrics:
  # kind: aggregate — publish a measure
  revenue_usd:
    label: Revenue (USD)
    description: Total revenue. Codified for stable reference.
    kind: aggregate
    measure: revenue_usd
    value_type: currency

  # kind: ratio — direct numerator / denominator
  aov_usd:
    label: Average order value (USD)
    description: Revenue per order.
    kind: ratio
    numerator: revenue_usd
    denominator: order_count
    value_type: currency
    temporal_role: temporal_role.shop_order_ordered_at
    meta: { owner_team: finance_analytics, review_priority: high, change_risk: medium }

  # kind: cumulative — running total over time axis
  cumulative_revenue_usd:
    label: Cumulative Revenue (USD)
    kind: cumulative
    measure: revenue_usd
    value_type: currency
    temporal_role: temporal_role.shop_order_ordered_at
    meta: { owner_team: finance_analytics, review_priority: high, change_risk: medium }
```

A metric over time names its clock by [temporal role ID](#derived-id-grammar), not by
the model's time key: with `time: ordered_at`, validation passes but a query by month
fails with `INVALID_TEMPORAL_ROLE`. Give every measure and metric the governance
[`meta:`](#packageenvironments-and-governance-meta) block too, or `project validate`
warns. The exception is an `aggregate` or `semi_additive` metric named after the measure
it publishes, like `revenue_usd`, whose measure carries the `meta`. Other examples on
this page leave `meta` out for brevity.

In **direct named fields** (`measure:`, `numerator:`, `denominator:`), references
use package-relative keys (`revenue_usd`) — the loader resolves them. Inside an
**`expression:` AST** the rule differs: measure references must be fully
qualified (`measure: measure.shop.revenue_usd`); a package-relative measure key
there fails validation, even `--mode parse` ("metric … references unknown measure
'revenue_usd'; did you mean 'measure.shop.revenue_usd'?"). Metric references inside
an AST (`{kind: metric, metric: revenue_usd}`) still resolve package-relative.

Every authored metric needs an explicit, nonblank string `value_type:` in either a
directory or single-file package. `number` is valid when intentional, including on
ratio and derived metrics.

### Filtered aggregates — author via the `expression:` AST

`kind: aggregate` direct fields don't include a `filter:` parameter — the
direct surface only publishes a measure. To filter the aggregate (e.g.,
"orders by repeat customers only"), author the AST under `expression:`
with `kind: aggregate` and a nested `filter:` block. The loader keeps the
AST shape verbatim:

```yaml
metrics:
  repeat_customer_orders:
    label: Repeat customer orders
    description: Orders placed by customers who have more than one lifetime order.
    kind: aggregate
    value_type: count
    temporal_role: temporal_role.shop_order_ordered_at
    expression:
      kind: aggregate
      measure: measure.shop.order_count
      aggregation: count_distinct
      filter:
        all:
          - expression:
              kind: metric_predicate
              entity: entity.shop_customer
              scope_mode: entity_only
              input:
                measure: measure.shop.lifetime_order_count
              op: ">"
              value: 1
```

The buried `expression:` form is the canonical surface for filtered
aggregates. There is intentionally no top-level `filter:` direct field on
`kind: aggregate` — once a filter is involved, the metric needs the AST's
filter expression. Each `all:` item is either a dimension
condition with `field`, `op`, and `value`, or an `expression:` containing a
`metric_predicate`. All items are combined with AND. Other filter combinators,
including `any:`, are unsupported. A condition uses the call's [filter words](QUERY_CALL.md#filter-words)
(`is`, `not`, `gt`, `gte`, `lt`, `lte`, the text words, `missing`) and accepts their SQL
spellings (`=`, `!=`, `IN`, `NOT IN`, `>`, ...) with the same meaning: `not` and
`!=` keep rows whose value is unknown; add `missing: false` to leave them out.
A package `metric_predicate` states its scope with `scope_mode` where a call writes
`over`: `entity_only` is `all_time` (`window` with `time_alignment: query_window`),
`entity_period` is `period`, and `contextual` (the outer query's time bucket and grouped
entities) is for package metrics only.

### Building-block measures

A filtered metric is often the governed form of a measure that also counts rows the
package leaves out: `Active stores` keeps the retail stores of an `Active stores (all kinds)`
count. `plan` answers a question that names such a metric with the metric, and holds a draft
that reads the measure instead (see `governed_metric_unrealized` in
[MCP_INTERFACE.md](MCP_INTERFACE.md)). Author an unoffered measure with `publish: false`:

```yaml
measures:
  active_stores_all_kinds:
    label: Active stores (all kinds)
    kind: entity_count
    entity_key: store_id
    value_type: count
    publish: false        # answered through the metrics that filter it
```

A measure authored `publish: false` is not offered to agents: `discover` doesn't list it,
and `plan` doesn't answer with it unless `query.select` names it by id. When a metric
reads it through a filter, it is a building block. `plan` answers with the metric when it is
the only one that filters the measure or the question names it, and otherwise holds the
draft. `inspect` and a query call still take the measure by id. A measure never publishes a
metric of its own name, and `publish:` is `true` or `false` only. A metric that aggregates
the measure whole publishes it. `plan` also holds a draft over a published measure while a metric
filters its rows on a dimension of the measure's entity, such as a class; to count every row,
select the measure by id, or filter or group by that class dimension. A metric's narrowing
dimensions are those of the measure's entity it filters on. Only when it has none are they
the dimensions on entities reached through many-to-one or one-to-one relationships (for
example a team's class read from a daily team fact) that its aggregates of this measure filter on.

The metric `plan` answers with must be a governed form of the measure: one aggregate of it,
at the draft's aggregation, through a filter, either bare (as above) or as the first argument
of `COALESCE(<aggregate>, 0)`, the usual way to report a count as 0 rather than `NULL` for a
period without rows:

```yaml
metrics:
  calls:
    label: Calls
    kind: derived
    value_type: count
    temporal_role: temporal_role.crm_call_called_at
    expression:
      kind: call
      name: COALESCE
      args:
        - kind: aggregate
          measure: measure.crm.calls_all      # a publish: false building block
          aggregation: count_distinct
          filter:
            all:
              - {field: dimension.crm_account_segment, op: "=", value: customer}
        - {kind: literal, value: 0}
```

Any other wrapper, filler or argument is not a governed form, so `plan` keeps the measure
and holds the draft. The swap applies to every single-subject `plan` draft, from any pattern
or the catalog fallback, before validation and readiness, and only when the caller's
`query` has no `select`, the draft doesn't filter or group by a dimension the metric's
filter reads, and the draft has no time block (the metric is then read over all time) or one
on the metric's own clock. Readiness then decides the swapped draft like any other. A part of
a compound question ("calls and callers") and a semi-additive measure swap only to the bare
governed form, and a compound part only on the metric's own clock. For a semi-additive measure
that form is a plain aggregate with a `filter` (not a `scoped_aggregate`), the one form its
read day is shaped for.

### Long-tail kind — `derived` (expression AST)

For arbitrary formulas, `kind: derived` keeps the existing AST authoring path:

```yaml
metrics:
  margin_pct:
    label: Gross Margin (%)
    description: (revenue − cogs) / revenue
    kind: derived
    value_type: percent
    expression:
      kind: arithmetic
      op: divide
      left:
        kind: arithmetic
        op: subtract
        left:  { kind: metric, metric: revenue_usd }
        right: { kind: metric, metric: cogs_usd }
      right: { kind: metric, metric: revenue_usd }
```

### Per-kind authoring shape

| `kind:` | Direct named fields | Notes |
|---|---|---|
| `aggregate` | `measure: <key>` | publish a measure as a metric |
| `ratio` | `numerator: <key>`, `denominator: <key>` | a zero denominator reads `NULL` |
| `cumulative` | `measure: <key>`, optional `window:` | running total |
| `prior_period` | `measure: <key>`, `offset: {unit, value}` | the measure that many periods earlier (`offset: {unit: month, value: 1}`) |
| `period_to_date` | `measure: <key>`, `period:` | MTD / QTD / YTD |
| `rolling` | `measure: <key>`, `window:` | trailing window |
| `semi_additive` | `measure: <key>`, kind-specific options | applies measure's snapshot policy |
| `derived` | `expression: <AST>` | long-tail case; full AST |
| `conversion` | kind-specific options | event-pair conversion; converted events count within `window` of the base event, `base <= converted < base + window` |

The expression AST stays the runtime representation — the loader translates
direct named fields into the equivalent AST shape. You only write the AST for
`kind: derived` and `kind: conversion`.

### `as:` — preserve a public ID

The mapping key (e.g., `revenue_usd`) seeds the auto-derived ID
(`metric.shop.revenue_usd`). When external systems hard-code a different ID and
you don't want to break them while renaming the local key:

```yaml
metrics:
  revenue_usd:                            # new local key (clearer)
    as: metric.shop.gross_revenue_usd     # preserve the old ID external systems still call
    label: Revenue (USD)
    kind: aggregate
    measure: revenue_usd
    value_type: currency
```

`as:` works the same way on graph entities and relationships, dimensions, times,
measures, metrics and segments; `id:` on any of them is refused. A model's `id:` stays its
identity in a `model:` file.

`as:` does not cross namespaces — single-package authoring only. The validator
rejects `as:` whose namespace doesn't match `package.namespace` and warns when
`as:` produces an ID identical to the auto-derived one (use is unnecessary).

Model `relation`, dimension `kind`, time `class`, metric `temporal_role`, segment
`basis_metric`, and nested `accumulation.snapshot` are the canonical spellings.
`project upgrade` rewrites their aliases with the `authoring-aliases` rule;
conflicting spellings require an author decision. Alternate spellings are unknown
keys in both layouts, with `INVALID_CONFIG`. Retired `primitive`, parent-rollup,
relationship-weight, and `null_behavior` keys use the generic unknown-key errors
(`INVALID_EXPRESSION_KEY` for keys inside expressions).

## Refused legacy forms

Every package is checked with one set of authoring rules when it loads, in every layout, so
`validate-config`, `serve` and the MCP server refuse the same package. Earlier releases
accepted the forms below; each is refused with `INVALID_CONFIG` and one hint naming the current
form. Where a rule is named, `semantic-rails project upgrade` rewrites the form
([Upgrading a package](#upgrading-a-package)).

| Refused | Current form | Upgrade rule |
|---|---|---|
| `package.schema_strict` (either value) | Delete it: one set of rules applies to every package | `package-schema-strict` |
| A measure `publish:` mapping (`publish: {id: ..., label: ...}`) | Author the metric under `metrics:`; a measure never publishes one of its own name. `publish: false` still marks an [unoffered measure](#building-block-measures). A measure with no `publish:` key or with `publish: true` no longer publishes its metric either, and the upgrade can't detect it: [author those metrics by hand](#metrics-a-measure-published-implicitly) | `measure-auto-publish` |
| `id:` on a graph entity or relationship, dimension, time, measure, metric or segment | The key derives the id; `as:` only to keep a public id | `object-as` |
| A measure's `time:` | `times: [<role>]` | `measure-times` |
| A measure's `aggregation:` (never read) | `default_agg:` | |
| A dimension's `valid_values:` | `domain:` | |
| `freshness_source`, `freshness_sla_seconds` or `freshness_as_of` on a graph entity | The same keys on the entity's model | |
| `from_` or `label` in a measure's `validity_windows` or `external_discontinuities` row | `from`; `semantics` (validity window) or `what` (discontinuity) | |
| A model `grain:` | The bound entity's key keys the model's rows; rows finer than an entity are an [entity of their own](#graphyml) | `model-grain` |
| A model's singular `entity:` or `keys:` | Bind the model with `graph.entities.<x>.model` and list its entities under `entities:` | `model-primary-key` |
| A model `joins:` block | One `graph.relationships` row per join | `model-joins` |
| A model `id:` that differs from its key in a `models:` map | Delete it: the key is the model's id | |
| `topics:` on any object (model, graph entity, dimension, time, measure, metric or segment); `preferred_companion_metrics` on a measure | Delete them (`preferred_companion_metrics` stays on metrics) | |
| A measure without `kind:` | `kind: aggregate`, `entity_count` or `lookup` | |
| A metric with an absent, null or blank `value_type:` | Declare it; `number` is valid when intentional | |
| `relations:` in a directory package's `package.yml` | `relations.yml` or `relations/` | |
| A file under `models/` holding a `models:` map or a bare model; a file under `relations/`, `metrics/` or `segments/` holding a `relation:`, `metric:` or `segment:` wrapper or a bare spec | One model per file under `model:`; a `relations:`, `metrics:` or `segments:` map in the other three | |
| Expression `kind: binary` or `kind: measure_ref`; conversion `matching:`; `in`/`not_in` `left:` (in metrics, segments, measure `expr:`, relation steps and queries; relation steps refuse when the relation compiles) | `kind: arithmetic`, `kind: measure`, `matching_mode:`, `expr:` | `expression-arithmetic` |
| `relations:` as a list; relation-level `source:` or `date_spine:`; `cte:`; `output_columns:`; a step written as `{kind: ..., config: ...}` or as a bare string; an `unnest` step | A `relations:` map; each relation's `steps:` as one-key steps (`{source: <relation>}` first, `{date_spine: {...}}`); `output_name:`; `columns:`; `explode` | |
| A second spelling of a key a relation step reads: `table:`, `name:` or `value:` for `relation:` (`source`, joins, `union_all` branches, which also refuse `source:`); `value:` for `columns:` (`select`), `predicates:` (`where`) or `branches:` (`union_all`); `where:` in a `where` step; `group_by:` and `measures:` (`group_by`, `pre_aggregate` sides); an aggregate's `agg:` or `expression:`; `require_preaggregated:`; `date_lag` `value:`; `window` `columns:`; a window's `kind:` or `expression:`; `order_by` `column:`; `alias:`; `date_spine` `date_column:`; `state_as_of` `date_spine:`; `base_relation:`, `attributed_relation:`; an `attribution_join` key's `left:` or `right:`; `lookback` `max:`; a `union_all` branch's `select:` | The key the step reads, which the error names: `relation:`, `columns:`, `predicates:`, `branches:`, `dimensions:`, `aggregates:`, `function:`, `expr:`, `require_pre_aggregate:`, `max:`, `windows:`, `as:`, `column:`, `spine:`, `base:`, `attributed:`, `value:`. The short forms `{source: <relation>}`, `{where: [...]}` and `{union_all: [...]}` stay | |
| A graph relationship `cardinality:` written `N:1`, `1:N`, `1:1`, `M:N` or any other spelling | `many_to_one`, `one_to_many`, `one_to_one` or `many_to_many` | |
| Top-level `path_policy:` or `path_preferences:` | `graph.path_policy:` and `graph.path_preferences:` | |
| Sibling `snapshot_policy:` | Nested `accumulation: { kind: stock, snapshot: end_of_period }` | `authoring-aliases` |
| An `accumulation:` kind outside `{flow, stock, event, population}`, on a measure or under `defaults.measure` | One of those kinds | |
| A dimension or measure named in an entity's `disallowed_names:` | The canonical column, or an `expr:` rename | |

Warnings (advisory only):

- `as:` used where the resulting ID matches the auto-computed one (use is
  unnecessary).
- Package omits `package.environments`.
- A measure omits an explicit `default_temporal_role` while declaring
  compatible temporal roles.
- Entity pairs the package's own metrics, examples or tests walk have two or more
  routes and no recorded decision (`ROUTES_UNDECIDED`; see
  [the route census](#route-census-and-route-changes)).

### Metrics a measure published implicitly

In a package that did not set `schema_strict: true`, a measure with no `publish:` key or with
`publish: true` used to publish `metric.<namespace>.<measure>`. It no longer does: callers,
saved queries and metric references that name such an id fail with an unknown-object error.
`project upgrade` can't tell such a package from a current one and may report `up_to_date`, so
author a metric under `metrics:` for each such id still in use. For a `revenue` measure in the
`shop` namespace, this keeps `metric.shop.revenue`:

```yaml
metrics:
  revenue:                  # the key derives metric.shop.revenue
    label: Revenue
    kind: aggregate
    measure: revenue
    value_type: currency
```

## Path-finding behavior (entity hopping)

When a query asks for "X per Y" where X is a measure on one model and Y is a
dimension on a different entity, the planner walks the inferred entity graph for
the route to Y's entity. This is automatic — most packages never author join
paths, because most pairs have one route (see [the route rule](#the-route-rule)).

- "orders per customer": the orders model has both `order_id` (primary) and
  `customer_id` (FK). The planner uses that table directly.
- "items per customer": no single table has all three columns. The planner walks
  `order_item → order → customer` via inferred relationships.
- "items per customer" when the items table also carries `customer_id`: the direct
  relationship and `order_item → order → customer` are two routes that can name
  different customers. The item's own `customer_id` is its one direct key, so the
  planner uses it and the answer's `routes` names it (`basis: own_key`); a
  `graph.path_preferences` row records the other route when that is the meaning.
- "customers per store" in a package where a customer reaches a store through the
  stores they ordered at and through a preferred store: neither is the customer's own
  key, so the query is refused until a `graph.path_preferences` row records which one
  the package means.

A many-to-one or one-to-one hop never removes a measure's row. Whatever reads the
dimension it looks up (a grouping, a filter, the measure's own filter, an `aggregate_if`
condition or a measure expression), and whatever shape the query takes (pre-aggregated
before its joins, de-duplicated across a one-to-many hop, filtered with `EXISTS`, an
entity-set ratio, or dimensions alone), the hop is a left join. A row whose foreign key is
NULL or matches no row stays, with NULL for everything the hop looks up: it groups under
NULL, and grouped rows add up to the ungrouped total. A filter condition on such a
dimension treats the row as it treats a NULL value in the row itself, wherever the
condition is written: `missing: true` selects it, so "passengers excluding crew" through a
crew-roster lookup is `crew_role` with `missing: true`; `is` never matches it and `not`
keeps it.

When each hop reaches at most one row and the final many-to-one relationship is declared
from the preceding row to the entity, that row can supply the entity's key. Refunds reach their customer through their order, so grouping or
filtering by the customer key reads `orders.customer_id`, as orders do. A customer who hasn't
signed up keeps their refunds and orders under the same key. Their tier, region and name read
NULL. ClickHouse keeps the inner join to customers, which drops refunds without a matching
customer row.

Only these reads join a lookup with an inner join, so a row with no match is left out:

- a time role read through a lookup (a row with no time has no time bucket), and so any
  other read of the same hop;
- a metric predicate's own query, and its route to the entity it qualifies. Its set is
  matched on that entity and on the query's grouped (context) entities, so a row with none
  of them is not in the set;
- a conversion's converted events (their lookups and properties) and the dimensions a
  query's metric filter on the conversion is matched on. A conversion's base events are its
  rate's denominator, so they keep their rows, in a metric filter's own query too: an event
  with no match key or no constant-property row counts and converts nothing. Both sides
  match on the events' own key column (for example `sessions.customer_id` =
  `orders.customer_id`), so a customer the customers table doesn't hold yet still converts.
  On a dialect without outer lookup joins (ClickHouse), a conversion whose base events need
  a lookup is refused with `CONVERSION_NOT_SUPPORTED`;
- a dimension a rollup of the measure's model holds (below). That rule covers every
  dimension any rollup of the model holds, even at a grain the rollup can never answer,
  so those rows are dropped for that dimension however the query is grouped. A rollup of
  another model changes nothing: a rollup of the items holding the country keeps an order
  count's rows, even when the orders are counted from the items, and a query of
  dimensions alone reads no rollup;
- every hop on ClickHouse, where an unmatched outer-join column reads `''` or `0` unless
  it is `Nullable`, not NULL.

Hops that fan out are inner joins too. A distinct count read from a child model (a
`rollup_safe` reverse `count_distinct`) joins back to the counted entity with an inner join,
even when grouping only by a child's looked-up dimension and reading no parent dimension
or time axis. A child row whose parent has no record counts nothing; valid parents whose
child lookup finds no match still count under NULL. This shortcut requires exactly one
relationship between child and parent, on the counted path, and permits the forward lookup.
With multiple parent relationships or a reverse-only relationship, the query uses the
counted entity's own leaf instead. The lookups past that entity keep their rows.
Because of those inner reads, an `aggregate_if` condition that a row with no
match could satisfy (such as `IS NULL`) is refused.

Long chains are first-class: a measure can be grouped or filtered by a
dimension four relationships away (`line_item → order → customer → city →
region`), with each hop cardinality-checked. Every hop must be `N:1`/`1:1` in
the traversal direction (or carry a declared rewrite, e.g. `rollup_safe`
reverse aggregations or `temporal_validity`); anything else is a structured
refusal, never a silently fanned-out number. A positive child filter needs no
`rollup_safe` opt-in: it lowers to correlated `EXISTS` and keeps each parent row
once when at least one child matches. Non-temporal paths of declared `N:1`,
`1:N` and `1:1` hops may include a lookup before reaching children, and may
use an alternate parent key; all authored join columns participate in the
correlation. This supports parent counts and sums without multiplying their
values. A lookup-before-child or alternate-key path is the route the route
rule chose (below); a pair it can't decide is refused with `AMBIGUOUS_PATH`,
even when one route is shorter. This applies to query filters and
measure-bound filters, including beside a lookup. Unsafe, unknown-cardinality and temporal paths retain their refusals.
ClickHouse retains a deduplicated-parent leaf for servers without correlated
subqueries. Key-based descents retain their existing SQL shape, including
beside lookup selections, groupings and filters; those lookups remain inner
joins. It refuses paths that look up a parent before reaching children and
paths joined off the parent's declared key, including beside a lookup, with
`MIXED_GRAIN_INVALID`.

Grouping retains a narrower exception: a path that only goes down one-to-many hops before any lookup
(`order → order_item → product`), each hop joined on the declared key of its
one side, lets a distinct parent count be grouped by the far dimension; the entity's key is what
the engine de-duplicates on.
A call states which child rows its conditions mean with an entity filter in `where`
(`{entity, any | none}`, see [Entity filters](QUERY_CALL.md#entity-filters)); two or more
positive plain conditions on one child, or one `not` or `missing` one, are refused with
`AMBIGUOUS_CHILD_SCOPE` and a clarification. Its readings are entity filters, so it is
offered only when a filter on that child takes the plain conditions' own route; otherwise
the refusal is `MIXED_GRAIN_INVALID`,
naming the `graph.path_preferences` row that records that route. A
measure's own `filter` may cross a one-to-many hop with one positive condition;
negated ones stay refused because "has a non-matching child" and "has no matching
child" differ. A parent sum grouped by child dimensions, or a child value authored
at parent grain, stays `MIXED_GRAIN_INVALID`.

### `graph.path_policy:` — hop ceiling

Path enumeration is bounded at 4 relationships by default. Raising it is an
explicit author decision:

```yaml
# graph.yml
graph:
  path_policy:
    max_hops: 6        # 1–8; default 4
```

A query that needs a longer chain than the ceiling fails with
`PATH_NOT_FOUND` and `details.reason: hop_limit_exceeded` plus
`details.reachable_at_hops`, so "the chain exists but is too long" is
distinguishable from "no relationship chain exists at all".

### The route rule

When two routes reach the same entity (role-playing foreign keys are the
classic case: `order.ship_city_id` vs `order.customer → customer.city_id`),
the routes have different *meanings*, and which one a question means is a
business definition. The engine never guesses: the decision is recorded once
in the package, then every query uses it, and adding a route never silently
changes an existing answer. A route is chosen only by a recorded decision, the
start entity's own key, or, where no other rung decides, the one lookup among
the routes (rule 5). For each start entity and target entity, over
every route within the hop ceiling, in this order (a call's own
[`routes`](QUERY_CALL.md#routes) entry for exactly the
pair comes first, for that call only):

1. **Decided.** A `graph.path_preferences` row for exactly the pair (below)
   wins.
2. **The start's own key.** When exactly one route is a direct relationship
   from the start entity that reaches at most one row (many-to-one, or
   one-to-one: the start row holds the target's key), it is used, even where a
   row for another pair would point elsewhere. A loan that holds its own
   `district_id` reads that district, though the package records an account's
   district as its owner's. Two such keys to one entity (an origin and a
   destination) are not one: go on.
3. **Inherited.** Every row holds wherever a route walks its pair: a route
   that passes through a row's two entities by another part than the row's
   path is dropped. Walked the other way (from the row's target towards its
   source), the part must be the row's path reversed, when every hop of that
   path allows the reverse walk; otherwise the row says nothing about that
   direction. So a row for (account, district) also decides the district of a
   loan, a card or a transaction reached through its account, and the region
   beyond the district.
4. **Only route.** Exactly one route remains: it is used.
5. **Lookup default.** Two or more remain, and exactly one of them is a lookup:
   every hop reaches one row (a many-to-one or one-to-one hop, or a hop into a
   validity window, "the … valid at the time", of a relationship with a one
   side; a many-to-many relationship is never a lookup, since rows valid at the
   same time can overlap and each would count). It is used: a section's
   instructor, not any of its enrolled students. With two or more lookups,
   each entity's own key acts as a recorded row (rule 3): a route that walks an
   entity to another by another part than the first entity's one to-one
   relationship to it is dropped, and when exactly one lookup is left it is
   used (a seat's building is its room's building, not its room's floor's).
   Two keys to one entity (an origin and a destination) are no own key. A
   route reading "any of" rows is never chosen here, and this rule only
   answers pairs rules 1-4 refuse, so it never moves an answer. Every answer
   it gives discloses the reading (`routes[*].basis: default`, `by: lookup` or
   `own_keys`, and `meaning`) and the routes it was chosen over
   (`other_routes`, shortest first, ready to send as the call's `routes`; never
   executed), at every verbosity. A caller whose view hides every route it was
   chosen over gets the reading alone (`meaning`), with nothing about routes the
   caller can't see.
   Whether a hop reaches one row comes from the package (cardinality and
   validity windows), never from the query's time window.
6. Two or more remain: the query is refused with `AMBIGUOUS_PATH`, naming the
   remaining routes, whatever their lengths (equal or not) and whether they fan
   out.
7. The rows dropped every route: the query is refused with `PATH_NOT_FOUND`
   and `details.reason: excluded_by_decision`, naming the rows in
   `details.rows` (raise `max_hops` if a longer route follows them, or change
   the rows).

A lookup default is not a recorded decision: under a row filter, a model whose
route to the filtered model is a default among routes that could carry the
filter is refused, as it is while the pair is undecided. Record the route to
answer it under the filter. Hop count and weights never decide. Every path choice goes through this rule:
grouping, filters, a measure's own filter, metric predicates, time roles,
conversions, the direct read of a foreign key, an entity filter's `EXISTS`, the
distinct count read from a child's rows, and discovery, grain recovery,
catalog and error hints. A calendar dimension reached only through other
facts' rows is refused the same way, and its recovery hint points at
`time.grain` instead.

**Routes through another table's rows.** The one route a pair has (rules 3
and 4) can go down into a child table and back up to another parent: "the
Team of any of the Member's Member events", when members hold no team key.
A member with no event is then left out, and one with events in two teams
counts under both. Every response that reads such a route (`validate`,
`compile` and `execute`, at every verbosity, MCP included), and every validated
`plan` draft using it, carries a
`ROUTE_PASS_THROUGH` warning: the meaning, what it does to the count, and the
fixes. `details.route` and `details.meaning` give the route, `details.route_basis`
its resolution basis (`only_route` or `inherited`; `only_route` in a caller's view that keeps
one route),
`details.through` each crossed entity (`entity`, `enters_by`, `leaves_by`
relationship), and `details.fixes`:

- `declare_key`: declare the start's own key to the target (`columns`, the
  target's key); the message names the column when the start's model already
  reads one of that name;
- `declare_link_table`: `entities: {bridge: true}` on the crossed model;
- `record_route`: the `graph.path_preferences` row for the pair;
- `entity_filter`, when the query has conditions on the target: ask about the
  crossed rows themselves, an `any` [entity filter](QUERY_CALL.md#entity-filters) on
  the crossed entity carrying those conditions.

Three declarations allow the crossing, and then no warning is given: the
crossed model's `bridge: true`; a validity window on the crossed entity (a
history may be passed through); or a `graph.path_preferences` row whose path
walks the same two relationships in a row, in either order. A pair decided by
a row (the package's or the query's own) or by the start's own key never
warns, and neither does a descent alone or a lookup followed by a descent.
The warning changes no route and no number. A call of dimensions alone counts nothing, so a
[listing through such a route](QUERY_CALL.md#listings-through-one-to-many-routes) states
`LISTED_THROUGH` in its `assumptions` instead, and may walk any relationship either way.
The next release refuses a to-one lookup ("the T of an S") reachable only through child
rows, while existence and group questions through a `bridge: true` link table keep
answering; for each warning, declare the key in `entities:` or mark the link table now.

The refusal is a clarification: `details.reason` is `route_decision_required`,
and `details.clarification` asks which route the question means, in business
words built only from package labels:

```json
{"kind": "route", "apply": ["query", "package"],
 "question": "Which District does the question mean for an Account?",
 "options": [
   {"id": "branch_district", "meaning": "the District of the Account's Branch",
    "relationship_path": ["relationship.accounts_branch", "relationship.branches_district"],
    "decision": {"source_entity": "entity.bank_account", "target_entity": "entity.bank_district",
                 "relationship_path": ["relationship.accounts_branch", "relationship.branches_district"],
                 "label": "the District of the Account's Branch"}},
   {"id": "owner_district", "meaning": "the District of the Account's Owner", "...": "..."}]}
```

- `meaning` names every entity on the route by its label. A hop between two
  entities related more than once is named by the relationship's own label, or
  else by its foreign-key columns (`the Flight's Airport (origin_airport_id)`),
  a one-to-many hop reads "any of the …" (`any of the Account's Memberships`),
  and a hop into a validity window reads "… valid at the time" (`the Plan of
  the Billing version valid at the time of the Team signup's Team`).
- `id` is unique within the refusal and never an entity key: the waypoint and
  target entity keys (`branch_district`), or a direct hop's foreign-key column
  without its `_id`/`_key`/`_code` suffix (`origin_airport`); `_2` on a clash.
- `decision` is the `graph.path_preferences` row that makes the option the
  package default, with `label` set to the meaning. When that row would
  disagree with existing rows (see "Rows must agree" below), the option adds
  `conflicts_with`: those rows, to change before recording it. Its `query`
  still answers per call.
- `query` is the refused call with the option's route added to
  [`routes`](QUERY_CALL.md#routes) (`{from, to, via}`), ready to send.

An answer (and Architect's route census) adds `groups` beside the options, so a pair with
many routes asks among a few meanings. The hops every route shares are set aside, and the
routes that take the same next hop form a group, named by the entity it reaches (`via`). In
a group, routes rank by their one-to-many hops, then hops, then id; the group then lists:

- one route: its option;
- two or more lookups from `via` to the target (a work order's billing building and its
  serviced room's building): each as an option, never one as the group's meaning;
- else one route ranked first: its option, the others counted in `more_routes`;
- else up to three routes: each as an option;
- else no option: `decide_first` names the entity its routes pass through (`via`) and the
  target. A package author decides which of the group's routes the asked pair means.

```json
{"options_total": 41, "groups_total": 3, "listed": 3,
 "ordered": "by one-to-many hops, then hops, then id; not a preference",
 "groups": [
   {"id": "staff_building", "via": "entity.staff", "routes": 1, "more_routes": 0,
    "options": ["staff_building"]},
   {"id": "via_work_order", "via": "entity.work_order", "routes": 2, "more_routes": 0,
    "options": ["work_order_building", "work_order_room_building"]},
   {"id": "via_project", "via": "entity.project", "routes": 38,
    "decide_first": {"source_entity": "entity.project", "target_entity": "entity.building"}}]}
```

Grouping chooses nothing and changes no answer: `options` keeps every route, which route a
query takes and every policy result read the routes as before, and a group's option is a
whole route with its own `decision` row.

To decide a `decide_first` group, record **the asked pair's own route**. In Architect's route
census, the group's `decide_first.parts` lists each of its routes from `via` on: its option
`id`, its `meaning` read from `via` ("the Building of any of the Project's Tasks") and its
`relationship_path` from there, with `decision`, the asked pair's row for the whole route
through that part. Pass the chosen part's `decision` to `record_route_decision`. Preview it
with `dry_run` and read `route_changes` before writing: a row holds wherever a route walks its
pair, so other pairs whose routes walk the asked pair by another route move too. Such a pair
that answered is refused when the route that follows the row is longer than `max_hops`
(`PATH_NOT_FOUND`, `excluded_by_decision`), and an undecided pair whose other routes are all
excluded is answered by the one left (`inherited`), which nobody chose. A part longer than the
pair's shortest route is the usual cause; if a listed change isn't what the business means,
choose another part. The pair
`via` to the target stays undecided; a row recorded for it later must agree with this one
(see "Rows must agree" below), so the asked pair keeps the route that was chosen. Don't record a row
for the `decide_first` pair (`via` to the target) on its own: a route for that pair can
pass back through the asked pair's start, and the asked pair is then answered by another
group's route, which nobody chose. To record that pair too, send its row and the asked pair's
row together in one `record_route_decision` `decisions` batch, previewed with `dry_run`: the
batch is refused unless the changed package resolves each row's pair, the asked pair
included, to that row's route.

Every option can be applied two ways. For the person who asked, the agent
sends the option's `query`: that call only, not a
default. For everyone, a maintainer records the option's `decision` in the package (Architect
`record_route_decision` writes it for review); then the question answers
without asking.

A relationship's `path_preference` weight no longer exists: a package that
still sets one fails to load with `INVALID_CONFIG`, naming the relationship.
Record the route as a `graph.path_preferences` row instead;
[`semantic-rails project upgrade`](#upgrading-a-package) deletes the weights.

### `graph.path_preferences:` — recording a route

Record the route per entity pair:

```yaml
# graph.yml
graph:
  path_preferences:
    # A line item's region: its customer's home region, not the ship-to region.
    - source_entity: line_item
      target_entity: region
      relationship_path:
        - relationship.line_items_order
        - relationship.orders_customer
        - relationship.customers_city
        - relationship.cities_region
      label: the Region of the City of the Line item's Customer
```

`source_entity` and `target_entity` take an entity's key, name or id (a
clarification option's `decision` uses ids). Rows are validated at load time
(unknown entities and relationships, broken chains, and disallowed traversal
directions are `INVALID_CONFIG`), and the fanout safety analysis still applies
to the recorded route. A row decides its own pair, and every other pair whose
routes walk through it inherits it (rule 3 above), except where the start
entity holds its own key to the target (rule 2). So one row usually serves a
whole family of questions: record the shortest pair that carries the meaning.
The optional `label` states the meaning in business words; it keeps the
decision reviewable, the package writer keeps it, and a compile's `hop_profile`
target and discovery's path availability show it as `route_label` for the
pair's recorded route.

Rows must agree. When one row's path walks through another row's pair, the
part between them must be that row's path (or, walked the other way, its path
reversed); otherwise the package fails to load with `INVALID_CONFIG`, naming
the rows in `details.rows`. A configuration built in code (for example with
`Runtime.from_config`) is held to the same check when it is first used. A row
for a pair with one route is allowed: it records a definition.

Four guard rails back this up:

- **Routes in the answer** — where the engine chose one of two or more routes
  for a pair the compiled query reads (root, leaf, predicate and conversion
  paths, and the direct read of a key), the answer's `routes` names it as
  `{from, to, via}`, at every verbosity. Compact and full responses add how
  (`basis`):
  - `own_key` (rule 2): `alternatives` holds, for each other route whose row
    would load beside the package's rows, the `graph.path_preferences` row that
    would make it the default, and `conflicts_with` lists any other route with
    the rows its row would disagree with;
  - `recorded` (rule 1, or rule 3 with the pairs whose rows it follows in
    `recorded_for`).

  A pair with one route is not listed. So adding a route never changes an
  answer silently: a pair whose one route is its own key keeps its answer and
  now names it, and any other pair is refused until a row records it. `routes`
  names only a route the SQL reads, and only when the pair's resolution chose
  that route, so the same query names the same routes whatever ran before it; a
  count read from a child's rows along the counted entity's route names it once.
  For a recorded route, the check whether multiple routes fit `max_hops` uses
  bounded reachability scans, without enumerating alternatives or caching a
  route refusal.
- **`AMBIGUOUS_PATH` error** — rule 5 above. A `graph.relationships:` entry
  never replaces a foreign key on other columns: the model keeps both, so an
  origin and a destination key into one `airport` entity are two routes. Any
  query that reaches the airport is refused until you record the role it means:
  its city, its key (`airport_code`, even though the leg's table holds the
  foreign key), a filter on either, or a metric predicate on the airport. An
  entry that restates the inferred foreign key (the same `via` columns, or none)
  replaces it. Two authored entries on the same `via` columns are refused at
  load (`INVALID_CONFIG`, naming both): keep one, or give each its own `via`
  if they are different roles.
  A `path_preferences` row for the pair also decides a query from another
  entity whose routes pass through the pair, one that continues past the
  target, and one that starts at the target (walking the row backwards), unless
  that query's start holds its own key to its target. A recorded many-to-one
  role supplies its key from the column on the row that names the entity. A leg
  with a destination code that has no matching airport groups under its code,
  as it does with a single role. The airport's city and other lookup attributes
  read NULL. Grouping and filters on the key use the chosen role.
- **Route census** — parsing the package (`semantic-rails check`, `validate`)
  lists every entity pair a question can need that is still refused for want of
  a decision, role-playing keys included, and warns once with `ROUTES_UNDECIDED`
  about those the package's own metrics, examples and tests walk
  ([below](#route-census-and-route-changes)).
- **`PATH_JOIN_CONFLICT` error** — one query needs the same physical table
  through two different relationships (e.g. a customer's region recorded as
  the regions its orders ship to while its city is read through its own key).
  One table instance cannot serve both semantics, so the compiler refuses with
  both routes named. Fix by recording a consistent route for every affected
  target, or by modeling the second role as its own entity over a dedicated
  relation. Two rows that record different routes through one pair never get
  this far: the package fails to load (above).

### Route census and route changes

A route is a business definition, so a package needs one for every entity pair
a question can need: every entity is a start, including distinct-values and
synthetic-count queries, to each other reachable entity. The
census resolves every pair once, including only-route crossings; impact and
guard comparisons resolve every pair using package decisions, independently
of any active query route overrides.

**Census.** The parse report (`semantic-rails check`, `validate`, and
Architect's `project_status`) carries `route_census`. A large warehouse has
thousands of entity pairs with two or more routes, and most of them no question
ever asks about, so the census also says which ones the package's own queries
walk: each metric alone (one that reads periods with a time block), and each
example's and test's query (a test that expects a refusal walks none). Each is
compiled, never run; a query refused at a route fork walks that fork, then the
rest of the query with the fork's first route. Only those pairs warn.

- `undecided`: `[{source_entity, target_entity, needed_by, details}]`, the pairs refused
  with `AMBIGUOUS_PATH`, where `details` is the refusal's own (each route, its
  meaning and `details.clarification.options[*].decision`, the row that records
  it) and `needed_by` the ids of the queries that walk the pair
  (`metric.<id>`, `example.<id>`, `test.<id>`); pairs some query needs come first. One
  `ROUTES_UNDECIDED` warning gives the needed pairs' `count` and `pairs` (with
  `needed_by`), `first_pair_rows`, the rows that would decide the first one, and
  `unwalked`, how many other pairs are undecided. Record the route each needed pair means
  as a `graph.path_preferences` row: write it in `graph.yml` (`semantic-rails project
  validate` prints the first pair's rows to choose from) or with Architect's
  `record_route_decision`. The warning is advisory and never blocks a promotion. A pair no
  query walks needs nothing now and never warns: a question that needs one is asked which
  route it means (`plan` returns that question with a ready call per route), never
  answered by a guess. Leaving a pair undecided is a valid end state. Don't record a
  meaning the business doesn't hold.
- `assumed`: `[{source_entity, target_entity, relationship_path, basis}]`, the
  pairs with two or more routes answered by the
  start's own key (`basis: colocated_key`). Confirm the route, or record
  another.
- `defaults`: `[{source_entity, target_entity, relationship_path, by, meaning,
  other_routes}]`, the pairs with two or more routes answered by a lookup
  default (rule 5): the questions an engine without the default refused. Each
  answers as its `meaning` says; record another route to change it.
- `pass_through`: `[{source_entity, target_entity, needed_by, message, details}]`,
  resolved only or inherited routes crossing undeclared child rows. The parse report and
  `project_status` carry each one a query of the package walks as a `ROUTE_PASS_THROUGH`
  warning on the two entities, with the same meaning, basis and fixes as an answer; any
  other is disclosed by the answer that reads it. These pairs are already resolved and do
  not need a route decision.

**Route changes.** A new relationship can give a pair a second route, so a
question that answered before is refused, or now takes the start's own key. A
pair answered by a lookup default is an answer like any other: a change that
moves it is a route change.
`impact-report` (Architect's `impact_project`) resolves every census pair of
either package, between entities both declare, and lists each one the change
resolves differently under `route_changes`:

```json
{"source_entity": "entity.bank_invoice", "target_entity": "entity.bank_region",
 "base": {"relationship_path": ["relationship.invoices_account", "relationship.accounts_branch_region"]},
 "head": {"refused": "AMBIGUOUS_PATH"}}
```

`base` and `head` hold the pair's route or the code it is refused with.
No recovery rows are suggested. Any entry makes the
risk `high` and counts in `changed_behavior_count`, and the Markdown summary
lists each one in entity labels ("Invoice to Region: was Invoice → Account →
Region, now refused (AMBIGUOUS_PATH)").

**Architect requires explicit route decisions.** Every Architect write goes
through one transaction, which compares the package before and after the
change. A change that would refuse an answered pair whose route still exists,
or answer it by another route, is refused with `ROUTE_DECISION_NOT_RECORDED`
until the author records a decision. Previews use the same guard; nothing is
written and no route rows are generated without an explicit keep choice. The
refusal lists affected pairs in
`details.route_changes`. Its message names the explicit `graph.path_preferences`
fields (`source_entity`, `target_entity`, `relationship_path`), without suggesting
rows. Architect `upsert_relationship(..., keep_existing_routes=True)` records each
moved pair's previous path in the same transaction and confirms newly ambiguous
own-key routes. The result lists those rows in `kept_route_decisions`. Previously
answered pairs must retain their routes. A previously refused pair may take the
relationship's own outcome, but generated decisions must not change that outcome;
otherwise the call refuses without writing. The keep retry hint appears only for
`upsert_relationship` refusals. Otherwise choose routes and call
`record_route_decision(decisions=[...])` with several explicit rows before adding
the relationship, or include chosen rows in the authored change. An ordinary change that
moves an inherited answer also needs that pair's own decision.

An explicit route chooses a relationship path, not a promise that orphan keys
keep their values. For example, after adding an origin role alongside a
destination role, a decision for the destination path uses the airport lookup:
a destination key with no airport row groups under `NULL` and does not match
a filter on the airport key. Review the chosen route against reference SQL.

`record_route_decision` writes where the loader reads route rows (`graph.yml`, else
`package.yml`'s `graph` block), rewriting that file as Architect YAML and dropping comments.
The `decisions` form accepts a nonempty list of rows with `source_entity`,
`target_entity`, `relationship_path`, and optional `label`, instead of single-pair
arguments. All pair replacements are validated together: one invalid, duplicate,
or conflicting row refuses the whole batch without files or receipts. The result's
`route_decisions` reports each row's `replaced` value and `summary`.
It deliberately changes the default and reports every moved pair, inherited
pairs included. `remove_object` uses the same preservation guard: a removed
route or one beyond the new `max_hops` may leave a pair refused, but switching
to another answer requires the author to record that route first. In every
case `route_changes` lists every changed pair, including refused → answered,
and `route_decisions_added` is empty. Hand edits get the same report from
`impact-report`.

With `validate_after=False`, a write from a loadable package to loader-invalid
input, including a preview, is refused with `INVALID_CONFIG` before anything
is written, so an invalid intermediate edit cannot erase the earlier route baseline. Ordinary
parse-gated rollback and writes that repair an already-invalid package retain
their existing behavior.

### `hop_profile` — observing entity hops

Every compile/query response carries a `hop_profile`: the root entity, the
chosen relationship chain per target entity with per-hop direction /
cardinality / safety and the rule that chose it (`route_basis`: `query` for the call's own
`routes` row, then `decided`, `colocated_key`, `inherited`, `only_route` or `default`, the
route rule's rungs 1-5; `only_route` whenever the caller's view keeps one route, whatever
chose it among routes the caller can't see), the hop ceiling, and `long_hop_targets` (targets 3+ hops out). Operators can log this to find questions that repeatedly cross
many entities — those are the candidates for a shortcut relationship, an
authored `model.variants:` rollup, or physical colocation in the
warehouse.

## Physical variants and aggregate routing

Use `model.variants:` when one semantic model is physically stored at multiple
time grains, such as transaction, daily, weekly, and monthly tables. The model
continues to own the measures, dimensions, entities, and default time role. Each
non-transaction variant declares what the rollup table covers, and its `columns:`
names every measure and dimension column a query may read from it. A query that
needs a measure or dimension it doesn't name reads the base tables, so the model's
`relation:` must hold every measure and dimension, whatever its rollups hold. A
variant that inherits another's `columns:` (`inherits_from`) leaves one out with
`excludes: {measures: [...], dimensions: [...]}`.

The loader normalizes each eligible non-transaction variant into an internal
`AggregateRelationConfig`. Query compilation can then route a compatible measure
leaf to the rollup relation instead of the raw relation while preserving the
same public measure and dimension IDs. An optional variant `id:` preserves a
rollup's public relation ID. Hosts supplying managed rollups attach entries in
this same `variants:` shape to the model.

Declare rollups only under the model's `variants:`. The loader refuses top-level
`aggregate_relations:`, string variant `grain`, and variant `time_grain`,
`time_column`, `temporal_role`, `covers`, `filters`, `selection.prefer_for_grains`,
`equivalence.baseline`, and model `default_variant` with `INVALID_CONFIG`.
Use `grain: {time, entities}` and `time: {role, column}`. Without `time.role`, a
variant inherits the model's default time role; without `time.column`, it uses
the default time role's column. Transaction queries use the model's `relation`.

```yaml
# models/orders.yml
model:
  id: orders
  relation: order_fact
  entities:                           # graph.entities.order.model: orders
    order: {}
    customer: {}
    store: {}
  times:
    ordered_at:
      column: ordered_at
      kind: timestamp
      class: event_time
      default: true
  dimensions:
    store_id: { kind: categorical }
    customer_id: { kind: categorical }
  measures:
    revenue_usd:
      kind: aggregate
      expr: order_total_cents / 100.0
      default_agg: sum
      rollup: additive
      accumulation: { kind: flow }
      value_type: currency

  variants:
    tx:
      relation: order_fact
      grain: { time: transaction, entities: [order] }

    monthly:
      relation: order_monthly
      grain: { time: month, entities: [store] }
      time: { role: ordered_at, column: month_start }
      excludes:
        dimensions: [customer_id]
      columns:
        store_id: store_id
        revenue_usd: revenue_usd
      eligible_time_grains: [month, quarter, year]
      selection: { priority: 50 }
      equivalence: { kind: exact }
      source: default
```

Routing is conservative in the MVP:

- `source` must be `default`. Cross-warehouse routing is intentionally a future
  opportunity, not current behavior.
- `equivalence.kind` must be `exact`.
- The query must declare a time grain, and that grain must be listed in
  `eligible_time_grains`.
- The rollup grain must not be coarser than the requested query grain. A monthly
  table can answer month, quarter, or year queries, but not day queries.
- A weekly rollup answers only week queries, because weeks straddle month,
  quarter, and year boundaries. Its default `eligible_time_grains` is `[week]`.
  Build it on Monday-start (ISO) weeks, the weeks the compiled SQL uses; the
  engine doesn't check this.
- The query's `start` and `end` must fall on the rollup's bucket boundaries, with
  no UTC offset (or a zero one): a monthly table answers `2026-01-01` to
  `2026-04-01`, not `2026-01-15` to `2026-03-31`. A minute or hour rollup needs
  bounds on day boundaries.
- Each measure column holds one aggregate per rollup row, and the query must ask
  for that aggregation: a `sum` column answers `sum` queries (re-added with
  `SUM`), a `min` or `max` column answers `min` or `max` (re-aggregated with
  `MIN` or `MAX`). Declare it with `holds:` (`sum`, `min`, `max` or
  `count_distinct`), as in `revenue: {column: max_amount, holds: max}`. A column
  without `holds:` needs `rollup: additive` (the variant default) or
  `precomputed`, and holds a sum for an `aggregate` measure or a distinct count
  for an `entity_count` measure. `avg`, `median` and `percentile` queries, and
  stock (semi-additive) measures, run on the base tables.
- A `count_distinct` routes across rollup rows only when it counts the
  single-column row key of a model (for example distinct
  `order_id` on an orders model keyed by `order_id`). Distinct counts of
  anything else, such as customers or one column of a composite key, can't be
  added up across rollup rows. A column declared `holds: count_distinct` still
  answers them at the rollup's own time grain when every rollup dimension is
  grouped or pinned to one value by an `is` condition, so each result row is one
  rollup row. A rollup dimension is each one `columns:` names and every other
  dimension of the model (but an `id` one) the variant doesn't exclude, since the
  table may be grouped by a column it doesn't name: `excludes:` the dimensions the
  table isn't grouped by. The rollup must have one row per time bucket and dimension columns
  (and per key of any `grain.entities`); an `is` list of several values or a range on a rollup
  dimension that isn't grouped runs on the base tables.
- A time role whose `column_timezone` differs from its `timezone` runs on the
  base tables: the rollup path buckets the stored column's clock, without the
  role's zone conversion.
- A dimension column pre-joined from another model (for example `region` from
  customers) uses its full dimension ID in the variant's `columns:` and declares
  the relationships it was built along: `columns: {dimension.region: {column: region, path:
  [relationship.orders_customer]}}`. It routes only when the query joins that
  model along the same path, and only if every hop is many-to-one (or one-to-one)
  with no `temporal_validity`. A rollup holding a pre-joined column without such a
  `path` never routes, even for queries that don't use that column: a one-to-many
  join would have repeated fact rows in every other column.
  Another model's key read from a foreign key (such as the customer key) needs a
  `path` of the one relationship between the two models, and doesn't route when
  two relationships link them. Every declared path is checked even when the
  column can be read from a foreign key and the query doesn't use it; an unsafe
  path rejects the rollup with `join_path_mismatch`.
  Build a pre-joined column with an inner join: the
  base path joins a dimension a rollup of the measure's model holds with an inner
  join too, so a fact row with no match is left out of both and routing never
  changes an answer. So a rollup with a pre-joined column answers only queries that
  group or filter by that column; the base path doesn't join it otherwise and keeps
  such rows. A measure whose
  expression, or a time role whose column, comes from another model doesn't route.
- Every selected measure must be named in the variant's `columns:`.
- Every grouped or filtered dimension must be named in the variant's `columns:`.
  If a query groups by `customer_id` and the monthly table doesn't name that
  dimension, the planner scans the raw relation.
- Entity filters on aggregates (`{entity, having, over}`) and other `metric_predicate`
  shapes, including one inside an aggregate's `filter`, do not route through variants yet.

When a rollup can't answer a query exactly, the query runs on the base tables, and
`logical_plan.measure_plans[].aggregate_relation_rejections` maps each rejected
rollup of that measure's entity to the reason.
`performance_plan.aggregate_routing.candidates` lists every rollup considered for
each measure leaf as `selected`, `eligible`, `rejected` or `unknown`, with its
reason (at most 200 rows; `candidates_omitted` counts the rest). A leaf lowered as
separate queries, such as a `distribution`'s branches, reports a rollup it didn't
reject with reason `lowered_separately`: `unknown` if some branch reads it,
`eligible` if none does. `aggregate_routing.selected` lists every rollup the
compiled SQL reads, branches included. Set
`SEMANTIC_RAILS_AGGREGATE_ROUTING=off` to run every query on the base tables (see
[QUERY_API.md](QUERY_API.md)).

Strict config validation checks the `variants` shape, nested keys
(`grain`, `time`, `excludes`, `selection`, `equivalence`), value-list fields,
inheritance cycles, unknown semantic references, and the MVP `source: default`
constraint. Authors can use `inherits_from` on variants to share common fields
between daily, weekly, and monthly rollups, then override only the differences.

## Default-time cascade

A model's default `times:` entry (the one with `default: true`) cascades to its
measures. Measures only need an explicit `times:` list when they override the
model default:

```yaml
model:
  times:
    ordered_at:
      column: ordered_at
      class: event_time
      default: true
  measures:
    order_count:
      kind: entity_count
      entity_key: order_id     # inherits ordered_at
    refund_amount:
      kind: aggregate
      expr: refund_usd
      default_agg: sum
      times: [refund_recognized_time]   # explicit override
```

Metrics do NOT inherit a model's default time — they remain explicit because
metrics often span entities.

## Empty periods

A sum or count reads `0` for a period with no rows only when the period is loaded: no data
is `NULL`, data of nothing is `0` (the full rule is in
[Empty groups](QUERY_CALL.md#empty-groups-null-or-0)). How far a table is loaded is its
**edge**, and `zero_through` says where it comes from. Set it on a model (a table), or once
for the package in `defaults.yml`; a model's own value wins. There is no per-measure key.

| `zero_through` | The edge | Use it when |
|---|---|---|
| `data` (the default) | the table's last row at or before `now` | nothing records how far the load ran |
| `{loaded: <model>.<field>}` | `MAX(<field>)` over that model's table, capped at `now` | a load log (or a coverage mart) records each completed load |
| `now` | the request's `now` | the table is always loaded, and you accept that a stalled load also reads `0` |

```yaml
# defaults.yml: every model's tables are loaded by the nightly that writes export_runs
defaults:
  zero_through: {loaded: export_runs.through_day}

# models/export_runs.yml: one row per completed load
model:
  id: export_runs
  relation: export_runs
  entities: {export_run: {}}
  times:
    through_day: {column: through_day, kind: date}   # the last day each run loaded completely

# models/lifecycle_events.yml: a quiet event table the same nightly loads
model:
  id: lifecycle_events
  relation: fct_lifecycle_event
  entities: {lifecycle_event: {}}
  # (no zero_through: the project's load log applies; write data or now to override it)
```

- **`data`.** A quiet table whose last event is from 12 September reads `NULL` for every
  later week, with `NO_DATA_YET`: "its last row is dated 2026-09-12. Nothing says this data is
  loaded past it, so later weeks read NULL, not 0." The answer's `window.data_through` is that
  last row's date.
- **`{loaded: …}`.** The field is a `date` or `timestamp` time of any other model on the
  same connection, read over a plain table or view (not a relation pipeline). A
  date means the load completed through the end of that day in the query clock's zone (the
  next local midnight, on the clock, across daylight-saving changes); a timestamp is that
  instant. A period reads `0` when it ends by then. A load that reached the start of today (a
  nightly that ran) also covers a period that starts before its edge and runs into today, such
  as "this month so far", whose unfinished part the answer states (`PARTIAL_PERIOD`); today's
  own day, which nothing of is loaded yet, reads `NULL`. A load that stalled a whole day or more
  covers only the periods that end by its edge: the week it stopped in, and every later one,
  reads `NULL` with `NO_DATA_YET`: "its data is loaded through 2026-10-11, so later weeks read
  NULL, not 0". An empty load log (no date) certifies nothing, so no row is read and every
  period reads `NULL`: "its loaded-through date is unavailable". `window.data_through` is the
  loaded-through date and `window.data_through_source` names the load log as declared
  (`export_runs.through_day`), or says `loaded` to a caller whose view hides that model; with
  `sql_profile: "off"` no plan descriptor names it either. A caller who may read the SQL sees
  the load log's table and column in it (the reads that cap each measure and bound coverage).
- **`now`.** Every empty period up to `now` reads `0` once the table has data, and the answer
  carries the note `ZERO_AFTER_LAST_ROW`: "reads 0 after its last row (2026-09-12) because the
  package says this table is always loaded; a stalled load would also read 0".
  `window.data_through_source` is `now`.

**A declared edge caps what is read.** Every measure of the model reads only the rows at or
before its edge, on the clock the query reads it by (for a load log, rows before the next local
midnight after its date, or at or before its timestamp; for `now`, rows at or before the
request's `now`): series, totals, an answer without a window, running totals, shares, prior
periods, entity filters and each operand of a conversion all see the same rows, and so does an
`aggregate_if` over the model's rows, on its model's `default: true` time. A stray row after the
edge is not read, so its period reads `NULL` like any other period the load hasn't reached. Such a measure reads its
base table, never a rollup, whose buckets can't stop at an instant. A measure dated by another
model's clock (refunds dated by their order's `ordered_at`, through `times:`) is capped on that
clock with no time window: a refund is read when its order is at or before the edge, so a refund
on an order after the load log, or whose order is missing, isn't read. That needs one route of
to-one relationships to the clock's model, the route a series on that clock joins; a model the
measure reaches by two routes the package hasn't decided between isn't capped, and its answers
with no window read as under `data`. A series or window on another model's clock is not capped.

The edge is only the upper bound: a period before the table's first row still reads `NULL`.
Up to the edge, the table is observed whether or not a metric's `filter` matches any of its
rows: a count filtered to enterprise accounts reads `0` in every loaded week before the first
enterprise account signs up (data of nothing), and `NULL` with `NO_DATA_YET` after the edge, so
no `COALESCE(..., 0)` is needed (it would also read the weeks after the edge as a silent `0`).
The same holds before the summed column holds any value: refunds filtered to refunded orders,
and a refund rate over revenue, read `0` in a loaded week of paid orders before the first
refund, while a refunded order with no amount leaves its week `NULL`.
A call's `where` counts as before: under `observation_scope: "query"` a week is observed only if
the `where` keeps a row of the table. Balances, averages,
distinct populations and `additive: false` measures never read `0` for an empty period, edge or
not. A caller row filter never
filters the load log (it records how far the whole load ran); a `row_filter` policy on the
load log's own model refuses the query for the callers it applies to (`POLICY_DENIED`,
`row_filter_on_load_log`), so the log is never read unfiltered. ClickHouse reads no loaded
coverage, so a ClickHouse package refuses any value but `data` (`INVALID_CONFIG`). Name one
load log per load job; a model that another job loads declares its own.

**Whose edge.** A measure's periods are covered by its own table's edge, however far away the
column it is grouped by lives. Weekly revenue by customer region (orders, then customers, then
regions) reads `0` in a week the orders' load log covers with no order, and `NULL` before the
first order and past the log, as revenue by customer tier does. A load log declared only on
the customers model says how far signups are loaded, not orders: the orders read with edge
`data` (`0` through their last row, `PARTIAL_DATA` where a week runs past it). An order whose
customer the customers table doesn't hold yet reads under no region (a `NULL` group); a
customers table that lags never drops it, and never changes which weeks read `0`.

The same holds with no time window: "how many enterprise accounts have we ever had?" reads `0`
before the first one signs up, once the table holds a row the edge lets through, and `NULL`
with `NO_DATA_IN_SCOPE` on a model whose edge is `data`. On another model's clock the edge
lets a row through by that clock: "how many goods refunds have we ever issued?" reads `0` before
the first goods refund once a refund's order is loaded, and `NULL` under an empty load log, as
every refund count does there.

Known limits:

- An entity filter whose threshold an entity with no rows passes (`lte 0`, `is 0`, `lt 1`),
  taken per period or over the window, on a measure whose table declares an edge is refused
  (`INVALID_METRIC_PREDICATE`): the edge stops what is read, but a window or period that runs
  past it would still count each entity with no loaded rows there, such as a customer whose
  order isn't loaded yet, as 0. A threshold 0 fails (`gte 1`) answers, and so does
  `over: "all_time"`.
- A window total (a window with no grain) answers its one row only on DuckDB, MotherDuck,
  DuckLake and Postgres. On Snowflake, BigQuery, Databricks, Athena and ClickHouse it groups by
  a constant with no one-row spine, so a quiet window total returns no row at all, whatever the
  edge. A named window's series is covered by the edge on every warehouse but ClickHouse.

## Examples and tests

Examples also teach `plan` the package's own questions. An example answers only
its exact question, with the authored call and pattern `package_example`.
Case and whitespace aside (and the contractions `plan` expands in every
question, so "What's" reads as "What is"), any other wording gets normal
planning: different punctuation, plurals, numbers, signs or symbols, a different
top-N count, or another day or time phrase. The authored query is never edited.
The author's groupings, filters, ordering and limit count as requested, and the
whole matched question is recorded as a consumed span. The query still passes
the normal validation and caller visibility checks, and an example that compares
periods is held with `PERIOD_COMPARISON_INCOMPLETE` until each period it returns
has ended at the request's `now`. There is no fuzzy matching.
Several valid, visible examples matching the same question require clarification with
their IDs. Invalid examples fall through to normal planning with their IDs in
`why.details.invalid_examples`. An example referring to a hidden object anywhere in
its call is invalid for that caller,
exactly as it would be in a package without the object; the response never names
the hidden object.

The runtime loads the same `examples/` entries that package validation checks,
once per runtime generation. `reload` refreshes them. A runtime without a
source path has no package examples.

Package-local review assets:

- `examples/` — runnable example queries surfaced through discovery and inspect.
- `tests/` — package-local semantic assertions (`query_returns_columns`,
  `query_row_count_bounds`, `validate_fails_with_code`, `explain_contains`,
  `query_matches_snapshot`, `metric_equals_query`, `caveat_applies`). The test runner walks
  `<package>/tests/*.yml` directly.

Both are loaded from **directories only** — the package root's `examples/` and
`tests/` folders (for a single-file package, the directory holding the
`package.yml`). Top-level `examples:` or `tests:` blocks written inside
`package.yml` are silently ignored by `run-examples` and `test-package`; keep
them in sibling files.

Each entry's `query:` is a [query call](QUERY_CALL.md). The arguments beside the call are
entry keys: `now:`, the instant `last` and `this` windows resolve against (see
[`now`](QUERY_CALL.md#now)), and `context:`, the identity the entry runs as, such as
`context: {audience: external_partner}` (see [Identity](QUERY_CALL.md#identity)). A `now:`
at a file's top level applies to every entry in that file that doesn't set its own;
`--now` on `run-examples`, `test-package` and `check` covers the rest. Pin `now` wherever a
call reads a relative window, so the entry answers the same on every run.

An `examples/` file maps example IDs to a question, a call, and an expected
shape (`uv run semantic-rails run-examples` executes them). Columns are checked
against the result's output descriptors even when a time window returns no rows;
checks request compact responses, and reports retain the authored query. `min_rows` and
`max_rows` still enforce the declared row counts:

```yaml
# examples/core.yml
now: "2026-03-02"            # every example in this file that sets no now of its own
examples:
  top_stores_by_revenue:
    question: Top stores by revenue
    query:
      select: [measure.shop.revenue_usd]
      group_by: [dimension.shop_store_name]
      order_by:
        - field: revenue_usd
          direction: desc
      limit: 5
    expected_shape:
      columns: [dimension.shop_store_name, revenue_usd]
      min_rows: 2
      max_rows: 2

  revenue_last_month:
    question: Revenue last month
    query:
      select: [measure.shop.revenue_usd]
      time: {last: {unit: month, value: 1}}
    expected_shape:
      columns: [revenue_usd]
```

A `tests/` file maps test IDs to a `kind:` and its kind-specific assertion
fields (`uv run semantic-rails test-package` runs them). A grain series' columns start
with `period`; `period_partial` is compared only when the expectation names it:

```yaml
# tests/core.yml
now: "2026-03-02"
tests:
  monthly_revenue_columns:
    kind: query_returns_columns
    query:
      select: [measure.shop.revenue_usd]
      time:
        temporal_role: temporal_role.shop_order_ordered_at
        grain: month
      order_by:
        - field: period
          direction: asc
      limit: 5
    columns: [period, revenue_usd]

  last_week_daily_orders:
    kind: query_row_count_bounds
    now: "2026-02-02"        # this test's own instant
    query:
      select: [measure.shop.order_count]
      time: {last: {unit: week, value: 1}, grain: day}
    min_rows: 7              # a named window answers every day
    max_rows: 7

  partner_revenue_denied:
    kind: validate_fails_with_code
    context: {audience: external_partner}
    query:
      select: [measure.shop.revenue_usd]
    code: POLICY_DENIED

  duplicate_alias_rejected:
    kind: validate_fails_with_code
    query:
      select:
        - {expression: measure.shop.order_count, as: value}
        - {expression: measure.shop.revenue_usd, as: value}
    code: DUPLICATE_OUTPUT_ALIAS

  store_a_caveat_on_february:
    kind: caveat_applies
    caveat: caveat.shop.store_a_closed_feb_2016
    query:
      select: [measure.shop.revenue_usd]
      group_by: [dimension.shop_store_name]
      time: {start: "2016-02-01", end: "2016-03-01", grain: month}

  store_a_caveat_not_on_march:
    kind: caveat_applies
    caveat: caveat.shop.store_a_closed_feb_2016
    applies: false           # the caveat must not be stated
    query:
      select: [measure.shop.revenue_usd]
      group_by: [dimension.shop_store_name]
      time: {start: "2016-03-01", end: "2016-04-01", grain: month}
```

A `caveat_applies` test validates its call (nothing runs on the warehouse) and checks
whether the response states the named caveat as a `SEMANTIC_CAVEAT_APPLIED` warning;
`applies: false` asserts that it does not. Each failure names what the author should fix:

| Code | Message | When |
|---|---|---|
| `CAVEAT_APPLIES_MISMATCH` | `caveat '<id>' did not apply to the query` | `applies` is true (the default) and the call does not state the caveat; `details.applied_caveats` lists the caveats it does state |
| `CAVEAT_APPLIES_MISMATCH` | `caveat '<id>' applied to the query, which the test says it must not` | `applies: false` and the call states it |
| `INVALID_CONFIG` | `a caveat_applies test must name the caveat it checks in caveat` | no `caveat:` |
| `INVALID_CONFIG` | `caveat_applies names caveat '<id>', which the package does not declare` | the id is not in `caveats.yml`; `details.known_caveats` lists those that are |
| `INVALID_CONFIG` | `a caveat_applies test's applies must be true or false` | `applies` is not a boolean |
| the refusal's own code | the refusal's own message | the call is refused, in either form: a refused call never passes as "not applied" |

The test runs as its `context:` (audience, environment), so a caveat scoped to an audience
or environment is checked as that caller sees it.

See `configs/semantic_rails/jaffle_shop/examples/core.yml` and
`configs/semantic_rails/jaffle_shop/tests/core.yml` for the full worked set,
including `query_matches_snapshot` (`expected_rows:`) and
`query_row_count_bounds` (`min_rows:` / `max_rows:`).

## Validation commands

`--package` only accepts the **registered** package IDs shipped under
`configs/semantic_rails/` (`jaffle_shop`, `tpch_sf1_showcase`, ...). For a
package you are authoring anywhere else, use `--path` — point it at the
`package.yml` file for single-file packages, or at the package directory for
the split layout:

```bash
uv run semantic-rails parse-config --path ./my_pkg/package.yml
uv run semantic-rails validate-config --path ./my_pkg/package.yml --quiet
uv run semantic-rails run-examples --path ./my_pkg/package.yml
uv run semantic-rails test-package --path ./my_pkg/package.yml
uv run semantic-rails check --path ./my_pkg/package.yml --artifact dist/my_pkg.semantic-rails.tar.gz
uv run pytest -q tests/semantic_rails -n auto
```

Use `semantic-rails check` as the default GitHub PR gate.

Before uploading a package to a hosted service that refuses YAML aliases, run
`semantic-rails check --strict --path ./my_pkg`. The check reports the file and
the line of its first alias reference (`*name`), including references in YAML
merge keys. Write the repeated values out before uploading. An unused anchor
(`&name`) is allowed. For a single-file package, `--strict` checks that file and
its sibling `examples/` and `tests/` YAML files. When you pass `--artifact`,
the check also scans any YAML included in the artifact.

The discovery and query surface takes `--path` too, so a custom package gets
the same agent loop as a registered one: `catalog`, `discover`, `inspect`,
`valid-values`, `plan`, `build-options`, `validate`, `compile`, `query`, and
`mcp stdio` / `serve` all accept it (query-error recovery hints reference
these commands by name). The config/CI verbs — `parse-config`,
`validate-config`, `check`, `build-package`, `run-examples`, `test-package`,
`diff-package`, `impact-report`, `promote-package`, `doctor` — accept `--path`
as a mutually exclusive alternative to `--package`. Only `serve` and the
`segment-*` commands remain registry-only.

`build-package` (and `check --artifact`) bundles a single-file package's
referenced seed SQL (`package.seed.source` / `post_sql`) plus its sibling
`examples/` and `tests/` directories, so a check-passing artifact can hydrate
its own warehouse. If a declared seed asset is missing on disk, the build fails
with a structured `INVALID_CONFIG` error (`details.missing_assets` +
`recovery_hints`) instead of shipping an artifact that cannot self-hydrate.

### Segment references

`parse-config`, `validate-config` and `check` reject a segment that the catalog,
`inspect` and segment validate, explain and preview (the MCP `segment` tool, or the
CLI `segment-*` commands) could not serve:

- Its `entity:` names no graph entity. It may be a graph entity key, name or id.
  An `entity:` inside a membership `metric_predicate` must be an entity id. When
  one is close, the error suggests its id.
- The catalog cannot describe it: its entity is not allowed as a query root or has
  no key dimensions, the `basis_metric` is unknown or rooted on another entity,
  or a preview dimension is unknown, not groupable, or belongs to another entity.
- The query that segment validation (MCP `segment` with `action: "validate"`, CLI
  `segment-validate`) derives from it does not compile.

### Unknown keys

Loading a package runs the same authoring checks as `validate-config`, so `serve`, MCP, the
Architect and `Runtime.from_path` refuse a package `validate-config` refuses, with one
`INVALID_CONFIG` that lists every error in `details.errors`. These blocks have a closed key
set: the document top level; `package:` and `package.seed`; `defaults:` and its `dimension`,
`time`, `measure` and `relationship` entries; `graph:`, its `entities`, its `relationships`
entries and their `rollup_safe`; `graph.path_policy`; `semantic_caveats` rows and their
`time`; every model (including `defaults:`, which no model reads) and its `entities` entries,
`dimensions`, `times`, `measures` (and each measure's `accumulation:`, which takes `kind` and
`snapshot`, as does `defaults.measure.accumulation`, and its `validity_windows` and
`external_discontinuities` rows) and `variants`, with each
variant's `grain`, `time`, `excludes`, `selection`, `equivalence` and every `columns:`
binding; metrics; segments and their `membership`. A `columns:` binding takes the keys of what
its name resolves to: a measure (by key or by the one id the loader gives it: `as:` when set,
else the id the namespace gives it, such as `measure.shop.revenue_usd`), a
dimension (by key, by `as:` when set, or a `dimension.` id, which the loader
refuses when the package has no such dimension), or a key or foreign-key column the
loader turns into a key dimension (including the key of a graph entity named after the model,
which binds it by default). A name that resolves to none of them is refused, with the names it
could mean: the loader would ignore it, and a measure it meant to bind would read the column
named after the measure, summed. Each `relations` entry and each of its steps is closed too:
a step is one key naming its kind, and its mapping takes the keys that kind reads (a `select`
or `window` step may instead hold its columns directly), each in one spelling. So does each mapping nested in a
step: a `group_by` aggregate, a join's `on` rows, `date_lag` and `pre_aggregate` sides, a
window's specs and `order_by` rows, an `attribution_join` key and `lookback`, and a `union_all`
branch. A key that starts with `_` is an annotation, beside a step's kind too.

In a directory package, each file is read through one root key: `defaults.yml`, `graph.yml`,
`relations.yml`, `metrics.yml` and `segments.yml` through `defaults:`, `graph:`,
`relations:`, `metrics:` and `segments:`; a file under `models/` through `model:` (one model
per file); and a file under `relations/`, `metrics/` or `segments/` through its `relations:`,
`metrics:` or `segments:` map. Any other root key is refused, as is a file whose contents are
not under its wrapper.
`policies.yml` and `caveats.yml` may still hold a bare list. A root file or directory the
loader doesn't read, a block declared in two files, and an object defined twice are refused
too (see [Directory layout](#directory-layout)).

`parse-config`, `validate-config` and `check` reject a metric or segment key the
loader doesn't read, in every layout it reads: files under `metrics/` and
`segments/`, root `metrics.yml` and `segments.yml`, and `package.yml`. The loader
would ignore such a key, so the package would behave differently from what it says:

- a mistyped key, such as `valeu_type` on a metric;
- a segment's `where` or `metric_filters` written outside `membership:`;
- an unknown key inside `membership:`. The loader reads `where`, `metric_filters`,
  `time` and `temporal_role_overrides` there. `filters` and
  `dimension_filters`, the spellings other tools use, point to `membership.where`.

Every metric also gets the kind checks: a metric with an unknown `kind:`, or
without a field its kind requires, such as a ratio's `denominator`, is rejected.

The loader hands a metric's `expression:` to the expression parser as written, and
carries every direct field a metric kind takes into the expression it builds, so a part
is kept or rejected and never dropped to make the metric load:

- An unknown expression `kind:`, or a field its kind does not support (a `where` on a
  `metric` reference, an `anchor` on a plain measure), is rejected with the metric named.
- Direct fields follow the same table. `partition_by` on a `rolling`, `period_to_date`
  or `cumulative` metric, `window` on a `rolling` metric, and `window_scope` on a
  `cumulative` metric reach the compiled metric. A field the kind does not take, such as
  `window` on a `cumulative`, `partition_by` on a `prior_period` or a `ratio`, or
  `order_by` anywhere, is rejected. `partition_by` declares a grouping the query must
  include: the window already runs separately within each group the query groups by, so
  the field changes no value, and a query that does not group by the dimension is refused
  with `INVALID_QUERY`, naming the
  metric and listing the dimension under `partition_by_missing_from_group_by`, instead of
  returning an unpartitioned value. A `partition_by` that is not a list is rejected at load.
- A metric is written either with an `expression:` block or with direct fields, never
  both. A metric that has an `expression:` and also any direct field (`measure`,
  `aggregation`, `numerator`, `denominator`, `window`, `window_scope`,
  `offset`, `period`, `partition_by`, `order_by`) is rejected at load, naming the metric
  and the fields; move them inside `expression:`. A `kind:` beside `expression:` is fine.
- Every `partition_by` entry must be a dimension of the package, or the metric is rejected
  at load. A short key resolves against the model of the measure the window reads (a
  `rolling` over a metric reference or a formula takes only full `dimension.` ids), and is
  stored as the full id.
- A `window` on a plain `aggregate` loads but is refused when the metric is queried,
  because a plain aggregate has no window. Use a `rolling` metric.
- `scoped_aggregate` keeps its `anchor`, `window`, `where` and `predicates`. A short
  `measure` key, and a short `where` field key on the measure's own model, resolve as they
  do elsewhere in the package. An `anchor` with a `window` is refused when the metric is
  queried, until anchored windows compile (see `docs/CAPABILITIES.md`); it is never
  computed as a lifetime value.

### Runtime probes

Runtime validation probes measures and metrics through the normal query policy
checks. A probe missing a policy's `required_group_by` retries with those fields,
including constraints inherited through a metric's measures. If `required_where`
needs an authored filter, the probe is marked `skipped: true` with a reason and
the policy effects, rather than failing or inventing a filter value. Skipped
probes count separately from passed and failed probes; other policy denials
remain failures. Add an example or package test with an allowed filter to check
execution of a skipped object.

Segment probes execute the authored preview query without repairs or skips. A
missing required grouping or filter fails with `POLICY_DENIED`; a non-additive
basis also fails rather than being regrouped. Fix the segment definition to
satisfy the runtime's query requirements.

Duplicate-measure warnings compare the IDs of `metric_constraint` policies
naming each measure as well as its entity, expression, aggregation and default
clock. Measures with different constraint policies remain distinct.

### Filter values

Validation that reads the data (`validate-config`, `check`, and the `runtime`
and `full` modes) looks up the values of each string dimension a metric's
`filter` compares with `is` or `not` (or their spellings `=`, `!=`, `IN`, `NOT IN`), through the same live
lookup as `valid-values`. A literal that matches no value, such as `'Completed'`
over data holding `completed`, gets a `FILTER_VALUE_NOT_FOUND` warning that
names the closest value. It is a warning because sample data can lack a value
that production data holds. A dimension with more values than the
`valid-values` limit is skipped, and parse-only validation reads no data.

### Semantic collision warnings

`validate-config` flags pairs of measures, metrics, dimensions, or
segments whose label / name / search_terms overlap enough that the MCP
`discover` ranker may surface them indistinguishably. Each warning
names both ids and the specific overlap, with a one-line remediation
hint:

> semantic collision risk between measure measure.shop.revenue_a and
> measure measure.shop.revenue_b — identical label; shared search_terms
> ['revenue', 'sales']. MCP `discover` may rank them indistinguishably.
> Differentiate `label`, `name`, or `search_terms` on one of them.

The detector fires conservatively — it skips ID-typed dimensions
(`semantic_kind: id`, auto-generated from entity primary keys) and a
measure beside a plain metric of it that keeps its name and label.
A zero-collision package is one where every object is distinguishable
by label/name/search_terms from every other in its class. Treat any
flagged pair as an authoring debt: tighten the label or differentiate
search_terms so an LLM-driven agent can pick the right object without
context.

### Look-alike models

An agent picks its source on purpose: asked how many rooms there are, it can count a rooms
table's history, which holds one row per version of each room, and answer with another
population. Only the package's author knows which model a question means, so `parse-config`,
`validate-config`, `check`, and the Architect's `validate_project` and `project_status` name each
group of look-alike models once, with a `LOOKALIKE_MODELS` warning that asks which one is
canonical. The groups come from the YAML alone, never from descriptions:

| `details.kind` | The models | Example |
| --- | --- | --- |
| `same_rows` | Rows that are the same things. Either both are keyed by the same key, or one is keyed by the other's key plus time columns of its own (columns a `times:` role reads). Or neither has a key, and one's dimensions read every column the other's do, and at least one. Every key column must say what it identifies, so a bare `id` never counts. | `rooms` (key `room_id`) and `rooms_hist` (key `room_id`, `valid_from`); a keyless survey and its snapshots, which add a snapshot date |
| `same_count` | Rows that aren't the same things, each with a published count of the same label (without a `(<table>)` suffix) over the same column, counted the same way (its card's `count_unit`, without the model). | `floors` and `space_detail`, each counting distinct `building_id` as "Distinct buildings" |

A group links its models pair by pair, so a table, its history and a staging copy make one
group. The message names up to five models (`details.models` has them all). A `same_rows`
group has each model's key in `details.keys`; a `same_count` group has its counts by model in
`details.measures`, with their `unit` and `name`. These are never a group:

- a table and one that holds its key, such as invoices and their payments, whether or not a
  relationship links them;
- a calendar (`kind: time`) and a model keyed by its date: the calendar is the package's time
  axis;
- two tables whose only shared count is a row count, such as a `sum` of `1`: each counts its own
  rows.

A warning names the models by model id (`details.models`), and their entities in
`details.entities`. For either kind, list the others in the canonical model's
[`prefer_over:`](#prefer_over--the-canonical-model-of-look-alikes), which clears the group's
warning. When two models of a `same_rows` group are different things, list one in the other's
[`distinct_from:`](#distinct_from--models-that-only-look-alike) instead, which takes the pair out
of the group; it never settles a `same_count` group, which the counts' labels settle. For a
`same_rows` group, also say what each model's rows are in its `description` (a
refusal's look-alike rows and a measure's card show its first sentence). For a `same_count`
group where no model answers every question the others do, label each count for the rows it
counts instead ("Buildings with a floor"), which takes it out of the group, or set
`publish: false` on those no question needs. `project_status` adds a next action that counts the
groups no model is declared canonical of.

## Upgrading a package

A package written for an earlier release can hold forms this engine refuses. One command rewrites
them to the current forms in one change:

```bash
uv run semantic-rails project upgrade --path ./my_pkg           # preview: rules, proof and diff
uv run semantic-rails project upgrade --path ./my_pkg --write   # write the change
```

- The preview lists each matching rule with the file, line and path of every hit, a proof line,
  and the unified diff. It writes nothing. `--json` prints the full report.
- `--write` writes every file in one transaction: the whole package must parse afterwards, or every
  file is restored. Edits keep comments and the lines they don't touch.
- Run it again and it reports `up_to_date` only if the unchanged package loads successfully.
  A malformed package with no matching rules is refused with its load error; nothing is written.
- Exit codes: 0 when the package is current, previewed or upgraded; 1 when the upgrade is refused or
  the result is invalid; 2 when choices are pending.
- It upgrades a package directory with `package.yml` or a single-file package.
  Single-file revisions and staged parsing include only the selected file and its sibling
  `examples/` and `tests/` folders. Unrelated siblings do not affect the upgrade; symlinks
  inside the package's source set are still refused.
- The transaction's receipt and lock live under `.semantic-rails/` in the current directory when it
  contains the package, otherwise in the package's parent directory; never in loader-read source folders.
- The Architect tool [`upgrade_project`](ARCHITECT_MCP.md#upgrading-a-package) runs the same
  upgrade.

The report gives each rule a tier describing what was actually checked:

- `proven`: the package loads on this engine before the rewrite, and the rewrite leaves its semantic
  fingerprint and the SQL of every example and test query the baseline compiles unchanged. A
  non-retired rule touching a baseline-refused query must make it compile on its own above all
  retired rewrites and the translated baseline, or be `unverified`. Queries are compiled, never run.
- `translated`: a query-call spelling rewrite, or a rule rewriting a form the engine refuses
  before it can compare equivalence. Query-call rewrites are spelling-only translations:
  review the diff. The upgrade loads the staged package and compiles rewritten calls with the
  entry's `now` and `context` (a fixed clock of `2026-01-01T00:00:00Z` when no clock is given).
  It never executes data or compares legacy answers, and does not certify these translations.
  Contextual predicates (whose grouping context and inherited filters would be lost), start-only
  windows (which would gain an upper bound at `now`), windows with a grain that set `fill: false`
  or carry a `limit` (a named window answers every period, and a period with no data answers 0,
  which a limit can pick), and case-changing `LIKE` translations require hand edits with suggested calls and reasons; nothing is written until resolved.
  Other rules for refused forms are also `translated`: a rule with effect `retired` follows a
  release that removed the meaning and claims no equivalence. When the package does not load
  as authored, the baseline is the shortest prefix, in registry order, of applicable retired
  rules and rules explicitly marked `refused` at load that makes it load. Those prefix rules
  are `translated`; rules after that baseline still pass the fingerprint and SQL checks.
  A `same_meaning` rule can be marked `refused` without changing its effect.
- A rule that changes the fingerprint or an example's or test's SQL is refused with
  `CONFIG_CONFLICT`, `details.conflict_kind: "upgrade_not_equivalent"`, `details.rule` and the
  first difference. Nothing is written.
- A preview reports `unverified` when no baseline loads, or a non-retired rule cannot make its
  affected baseline-refused queries compile on its own above all retired rewrites and the translated
  baseline. A write refuses
  any `unverified` rule with
  `CONFIG_CONFLICT`, `details.conflict_kind: "upgrade_not_equivalent"` and `details.rule`; nothing
  is written. When no baseline loads, the refusal and `next_actions` give the load error in
  `details.difference.load_error`, and `details.rule` names the first other rule whose rewrite
  would make the package load (it rewrites a refused form without a permitted baseline; report it), or is
  `null` when no rule covers the error.
- The upgrade never picks a join route. Pairs left ambiguous appear in `next_actions`, to record as
  `graph.path_preferences` rows; examples that don't compile appear there with their codes.

Some rules ask instead of rewriting. The preview lists each pending choice with its key, file,
line, question and options, and `--write` stops with exit code 2 until each is answered with
`--choose KEY=OPTION` (the preview prints the exact flag). The proof covers only the rewrites no
one chose; an option that changes answers is reported as "changes answers by your choice".
An unresolved finding with no edits or options is a stop: its rule is `unverified`, with a
`reason` naming the finding, and the preview returns `status: "unverified"` and `ok: false`.
Stops are excluded from `choices_pending`; real choices in the same run remain there with
tier `choice`. A stop refuses `--write` with `CONFIG_CONFLICT` and exit code 1; fix the
named definition by hand before upgrading.

| Rule | Since | Legacy form | Current form |
|---|---|---|---|
| `authoring-aliases` | 0.3.2 | Model `relation_ref`, dimension `type`, time `temporal_class`, metric `time`, segment `metric`, measure `snapshot_policy`; dimension/time aliases also under `defaults` | `relation`, `kind`, `class`, `temporal_role`, `basis_metric`, nested `accumulation.snapshot`; equal spellings delete the alias. Disagreements, member aliases with canonical dimension/time defaults, member snapshots with accumulation/snapshot defaults, and every `defaults.measure.snapshot_policy` stop without edits: rewrite by hand |
| `null-behavior` | 0.3.2rc3 | `null_behavior` on metrics, in expressions, and in example, test and segment membership queries | Deleted: aggregation and `observation_scope` decide empty groups |
| `measure-parent-rollup` | 0.3.2rc3 | `subject_entity` and `aggregation_entity` on measures and under `defaults.measure` | Deleted: measures aggregate at their own model's grain |
| `forward-rollup-hints` | 0.3.2rc3 | `rollup_safe_aggregations` and `rollup_safe` in `defaults.relationship` and on model joins; `rollup_safe.forward`, or a `rollup_safe` list, in `graph.relationships` | Deleted; `rollup_safe.reverse` in `graph.relationships` stays |
| `relationship-path-preference` | 0.3.2rc3 | `path_preference` on relationships and model joins | Deleted; record a route as a `graph.path_preferences` row |
| `query-path-policy` | 0.3.2rc3 | The query key `path_policy` in example, test and segment membership queries | Deleted; `graph.path_policy` is unchanged |
| `policy-flat` | 0.3.2 | Nested policy `config:`, `visibility`, `rule`, and `description` (except nested row filters) | Flat kind-specific fields, `action` and `rationale`; nested scope or identity fields, disagreements, and release-label changes stop without choices |
| `policy-redact-deny` | 0.3.2 | `object_access` action `redact` | `deny`; refusal decisions stay the same and effect labels now name `deny` |
| `expression-arithmetic` | 0.3.2 | Expression `kind: binary` and `kind: measure_ref`, conversion `matching:` and `in`/`not_in` `left:`, in metrics, segments, measure `expr:`, relation steps and example, test and segment membership queries | `kind: arithmetic`, `kind: measure`, `matching_mode:` and `expr:`, which parse to the same nodes; when both keys appear, the retired one (which was ignored) is deleted |
| `query-call-v2` | 0.3.2 | Example and test queries in the previous call shape: `query`, and both `metric_query` and `expected_query` of comparison tests; reference objects, select dimensions, `metric_filters`, child groups, predicate scopes, `route_decisions` and route options, `policy_context`, `time.range`, SQL ops, `div`/`sub`/`mul`, `operands`/`terms`, tool arguments inside the query, and the retired spellings above inside it | The current call: id strings, `group_by`, `having` and entity filters, `routes`, `time.last`, equivalent filter words, `now:` and `context:` on the entry, and `period` for the time column in `columns`, `expected_shape.columns` and `expected_rows` keys. Refusal tests (`validate_fails_with_code`) require a hand edit with a suggested call and the expected code to verify. Moving a comparison's clock or context to its shared entry requires a hand edit too. Contextual predicates and start-only windows also require hand edits. Answer-changing translations (`not` keeps unknown rows; text words replacing `LIKE` ignore case) and sites with no current form (a pattern with `_`, a route option id, `max_rows`, a fiscal `calendar_id`, ...) stop at their file, line and path; nothing is written |
| `time-default-axis` | 0.3.2 | `default_query_axis` on time roles or under `defaults.time` | Deleted; `default: true` supplies each model's default axis. A required axis without any declared time stops for a manual declaration |
| `ignored-key` | 0.3.2 | Keys the loader never read: `observation_scope` in the `package:` block, and a dimension's `expr:` | Deleted when the loader already reads the same value (`defaults.observation_scope`; the dimension's `column:`, or its key). Otherwise a choice: delete it and keep today's answers, or move the value to the key the loader reads, which may change answers |
| `package-schema-strict` | 0.3.2 | `package.schema_strict` | Deleted (a drop: only that field of the fingerprint changes) |
| `measure-auto-publish` | 0.3.2 | A measure's `publish:` mapping | In a package without `schema_strict: true`, the metric it published, authored under `metrics:` with the mapping's overrides, and `publish: false` on the measure; in a strict package, where the mapping was never read, deleted. A mapping with `topics`, or a metric key or id already taken, stops. A measure with no `publish:` key or with `publish: true` is left unchanged, and the upgrade may report `up_to_date`: [author its metric by hand](#metrics-a-measure-published-implicitly) |
| `model-grain` | 0.3.2 | A model `grain:` beside `entities:` | Deleted when it equals the entity's key, binding that entity's `model:` when the grain chose it. A grain finer than the key stops: model those rows as their own entity |
| `model-primary-key` | 0.3.2 | `keys:` and a singular `entity:` (and a block-less model's `grain:`) | An `entities:` block that states the same keys (`bridge: false` when the legacy keys inferred no relationship). A key with a role, keys that disagree with the block, or a model with no row key stop |
| `model-joins` | 0.3.2 | A model `joins:` block | `graph.relationships` rows with the same ids (`traversal` becomes `allowed_directions`). A join that never read its cardinality as one, names no columns under a different key, or isn't on its entity's home model stops |
| `object-as` | 0.3.2 | `id:` on graph entities and relationships, dimensions, times, measures, metrics and segments | Renamed to `as:`, or deleted when the key derives the same id. A metric or segment alone in its file and without `name:` takes its key from that `id:`, so it stops: author it under the file's `metrics:` or `segments:` map |
| `measure-times` | 0.3.2 | A measure's `time:` (also under `defaults.measure`) | `times: [<role>]` naming the clock the loader read; deleted beside a non-empty `times:` (the measure's, or `defaults.measure.times` when the measure has no `times:` key), which the loader read instead. When the rewrite would move any measure's clock (a measure's empty `time:` or `times:` under a `defaults.measure.time:`), that measure and `defaults.measure` stop: rewrite them by hand |

## Reference

The sections above are the source-controlled reference for every supported
authoring field, default, validation rule, and runnable example.
