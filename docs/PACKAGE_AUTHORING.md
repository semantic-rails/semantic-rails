# Writing a package

A package is one folder of YAML files, and no SQL: every definition is one line of a small
grammar. The examples use Pigeon: accounts, their users, their email campaigns, the emails and text
messages they send, and a daily credit balance per account.

Contents: [the folder](#the-folder), [a complete package](#a-complete-package),
[package.yml](#packageyml), [graph.yml](#graphyml), [model files](#model-files),
[the one-line grammar](#the-one-line-grammar), [metric files](#metric-files),
[which operations a measure allows](#which-operations-a-measure-allows),
[load findings](#load-findings), [the loop](#the-loop).

## The folder

- `package.yml` and `graph.yml` at the top, one file per table under `models/`, and any number of
  files under `metrics/`. A model's name is its file's name.
- Any other file is the error `file_not_read` (no `policies.yml`, segments, examples or
  `caveats.yml`), but the DuckDB file `connection: {path: ...}` names may sit here. A `tests/`
  folder is noted (`tests_not_read`) and not read.
- Every file is read strictly: a key written twice in one map is `repeated_key`, a key the format
  does not have is `unknown_key` (its fix lists the keys accepted there), and a YAML anchor, alias
  or merge key (`&name`, `*name`, `<<`) is `yaml_unreadable`. Files are UTF-8 text.
- The revision is a hash of the definitions; comments, formatting and connection do not change it.

## A complete package

Pigeon's files, in [`examples/pigeon`](../examples/pigeon), are one.

## package.yml

| Key | Required | Value |
|---|---|---|
| `package` | no; default the folder's name | lower-case letters, digits and `_` |
| `warehouse` | yes | `duckdb`, `snowflake`, `postgres`, `bigquery`, `databricks`, `motherduck`, `ducklake`, `athena` or `clickhouse` |
| `schema` | yes | where a `table:` with no dots is read; it may be `catalog.schema`, on BigQuery `project.dataset` |
| `connection` | no | the options that are not secret (below) |
| `business_owner`, `technical_owner` | no | logical owner IDs used as independent package defaults |
| `timezone` | no; `UTC` | an IANA zone such as `America/Denver`, in the list's own upper and lower case: days, weeks and "now" are taken in it; every reply states it. A date clock is its own day in every zone, a plain timestamp is taken as stored in UTC, and a timestamp with a zone is shown in this one |
| `week_start` | no; `monday` | `monday` or `sunday` |
| `fill.empty_periods` | no; `none` | `none` or `zero`, for periods with no rows; a call may ask for the other ([what `zero` fills](QUERY_CALL.md#time)) |
| `fill.snapshot_gaps` | no; `none` | `none` or `carry_forward`, for a snapshot member with no row on a closing day |
| `loads` | no | the warehouse table that records which days each table covers, for models written `as_of: loads` ([below](#covered-days-from-a-warehouse-table)) |

**connection**: a secret is never a value: name the environment variable that holds it,
`password_env: PG_PASSWORD`, or a file that holds it, in a key that ends in `_file`. A secret
written as a value (`password: ...`) is `unknown_key`, whose fix names `password_env`.

| Warehouse | `connection:` options |
|---|---|
| `duckdb` | `path`, `path_env`, `memory_limit` |
| `postgres` | `host`, `host_env`, `hostaddr`, `port`, `database`, `user`, `user_env`, `password_env`, `password_file`, `sslmode`, `connect_timeout_seconds`, `read_timeout_seconds` |
| `clickhouse` | `host`, `host_env`, `port`, `database`, `user`, `user_env`, `password_env`, `password_file`, `secure`, `connect_timeout_seconds`, `read_timeout_seconds` |
| `snowflake` | `account`, `account_env`, `user`, `user_env`, `password_env`, `password_file`, `private_key_file`, `private_key_env`, `private_key_passphrase_env`, `private_key_passphrase_file`, `token_env`, `token_file`, `authenticator`, `database`, `warehouse`, `role`, `query_tag`, `cert_revocation_check_mode`, `use_high_precision`, `connect_timeout_seconds`, `read_timeout_seconds` |
| `bigquery` | `project`, `project_env`, `dataset`, `location`, `credentials_file`, `credentials_file_env`, `connect_timeout_seconds`, `read_timeout_seconds` |
| `databricks` | `host`, `host_env`, `http_path`, `http_path_env`, `token_env`, `token_file`, `catalog`, `connect_timeout_seconds`, `read_timeout_seconds` |
| `athena` | `region`, `region_env`, `database`, `workgroup`, `s3_staging_dir`, `s3_staging_dir_env`, `connect_timeout_seconds`, `read_timeout_seconds` |
| `motherduck` | `database`, `token_env`, `token_file` |
| `ducklake` | `catalog_path`, `catalog_path_env`, `data_path`, `data_path_env` |

DuckDB, PostgreSQL and ClickHouse are the tested warehouses. The other six are experimental:
the adapter and its SQL dialect ship, and CI runs no test on a live one.

For embedded DuckDB, `connection: {path: shop.duckdb, memory_limit: 512MB}` limits buffer memory.
Use a positive whole number with MB, GB, MiB or GiB. Both MCP servers also hold a connection to
their own ceiling, 1 GB unless the operator passes `--duckdb-memory-limit`, so a `memory_limit`
above it has no effect there. The command line and the Python functions set none: with no
`memory_limit` a call has DuckDB's default, most of the machine's memory. Work that exceeds a
limit goes to a private folder under the system temp directory, removed when the call ends.

DuckDB reads one database file. `path` names it; `path_env` names an environment variable that
holds its path, read when a call opens the connection and never when the package loads, so one
package folder serves each machine's own file. Either path may be absolute; a relative one is
relative to the package folder. When the connector accepts both forms of a locator, a nonblank
`<option>_env` variable overrides the written `<option>` default. An unset or whitespace-only
variable uses the default.

Snowflake connects through `snowflake-connector-python`, the `snowflake` extra, which is also what
the live Snowflake tests run on. This holds however the account, the user and the secret are
written: as a value, an `_env` variable or a `_file`.

The `snowflake-adbc` extra is a second connector, which no live test covers. A package asks for it
with the option `use_high_precision`, and nothing else picks it. `true` is that driver's own
default. That connector takes one password or private key,
and refuses `token_env`, `token_file`, `authenticator`, `cert_revocation_check_mode` and the two
`_timeout_seconds` options.

```yaml
# package.yml
package: pigeon
warehouse: snowflake
schema: pigeon
connection:
  account: my_org-my_account
  user: reporting
  password_env: PIGEON_SF_PASSWORD
  # use_high_precision: true   # asks for snowflake-adbc instead
```

A private key is PEM text, encrypted or not; `snowflake` also takes the base64 text of its DER
form.

A missing path or a path that names no file gives a `failed` reply with a `warehouse_error`. A
file named only through `path_env` sits outside the package folder; inside it, it is
`file_not_read`.

`database` has no `_env` form: `database_env` is `unknown_key`, whose fix, as for any wrong key,
lists the warehouse's own options. PostgreSQL needs `host` or `host_env`, and `user` or `user_env`
unless the host is a socket folder (a path that starts with `/`); `hostaddr` is one IP address
dialled for that host. These are checked when a call opens the connection.

```yaml
# package.yml
package: pigeon
warehouse: postgres
schema: pigeon
connection:
  host_env: PIGEON_PG_HOST
  port: 5432
  database: pigeon
  user_env: PIGEON_PG_USER
  password_env: PIGEON_PG_PASSWORD
```

Loading a package opens nothing and reads no variable. A function that talks to the warehouse uses
the `connection=` it is given; with none, it uses this map, reading each `*_env` variable at that
call. There is no other place a connection is kept. Without either, a query is answered `failed`
with a message naming both.

## graph.yml

Pigeon's: [`examples/pigeon/graph.yml`](../examples/pigeon/graph.yml).

- An entity's `disallowed_names: [...]` may never be used, in any letter case, as the name of
  another entity, a dimension, a measure, a metric or a role; a key line may still map such a
  column, which is how it joins the entity under its one name. An entity no key line names is the warning `unused_entity`.
- `user -> account:` means each user belongs to one account. One model must hold both a
  `primary` or `unique` user key and a `foreign` (many to one) or `unique` (one to one)
  account key. One-to-one links can also be read in reverse.
- `user ->? account:` allows a user to have no account. This affects the
  [live check](#recheck-keys-and-relationships). Both forms preserve rows with a missing
  lookup in a grouping. An account can have no users under either form.
- `user <-> account:` describes membership through a model with two `foreign` keys.
  A call uses this bridge only with `any()`, in `by` or in `for`. First check whether the crosswalk table
  holds each user once, with `solve_links` or a `unique` key and `key_unique`. If it does, write
  that key as `unique` or `primary` and the link as `user -> account:`, which needs no `any()`.
- Declare each link once, in `graph.yml`. The loader infers the source for a declared link
  only when exactly one model has both plain keys of the right kinds. Keys with a role
  stay local to that role. Merely carrying the keys never publishes a link.
  If several qualify (`link_model_ambiguous`), select one with `user -> account: users.yml`.
  For example, a membership table and an activity log
  might both carry two foreign keys. Choose `user <-> account: memberships.yml` to include
  members who have never been active. The filename names a model in `models/`.
- A model name without `.yml` also works. The long form takes `model` and an optional
  `description`. Rewriting a link with the same meaning and source preserves the package revision.
- A table reaches an entity by its own key, or along links from the many side to the one side. A
  route line picks one of two ways: `through` every name between the two sides, joined by dots, and
  `as` a role (`campaigns -> user: through account as owner`). It must match exactly one way;
  otherwise the error prints each way in this form.
- A metric whose reading has two ways and no route does not load (`route_needed`); a measure alone
  loads with the warning `route_needed`. graph.yml names no column.

## Ownership and display names

Each owner is an opaque string, such as `finance-ops` or `analyst@example.org`: printable text
on one line, at most 200 characters, as a `label` is.
Write either role in `package.yml` to set a default. A model can override either role
for its measures and dimensions. A measure or metric can override either role in
its long form alongside `is`. Omission or null inherits the role.

For each role, a metric inherits from the models underlying its formula and
`for` entries, including nested metrics. When all those models agree, their
owner applies. Otherwise the package default applies, or null if it is absent.
A measure-specific owner applies to that measure alone.

A measure or metric can also have a `label`, a display name, which the catalog shows beside
the name. Calls and formulas use the definition's original name.

## Model files

A model file takes its name from its filename. Two model files may name the same warehouse table
when it serves two purposes. Give each measure a distinct name across the package. The history
example below uses one model for a dated lookup and another to count changes.

| Key | Value |
|---|---|
| `table` | required: the table or view; a name with dots overrides `schema`. On DuckDB, MotherDuck and DuckLake a name that ends like a data file's, such as `plans.csv` or `raw.json`, is `bad_value`: create a view that reads the file, or the table of that name, and name the view |
| `unique` | optional list of one or more columns that together identify a row |
| `distinct` | optional list of physical columns to keep once per complete tuple in a lookup |
| `as_of` | optional last calendar day covered by a completed load, e.g. `as_of: 2026-01-31`. Update the date when a new load completes. It applies to every measure of this model, including a status count with no clock. Write `as_of: loads` to read the day from the warehouse on each run ([below](#covered-days-from-a-warehouse-table)). |
| `description` | one line of plain text, at most 500 characters, shown by `catalog`; also on a measure, a metric or a link. Where several tables hold similar data, say what one row is, how fresh and complete the table is, and which table to use first |
| `derived`, `keys`, `clocks`, `measures`, `snapshot`, `valid` | below |
| `dimensions` | the columns a call may split or filter by; one not listed is a raw column to a caller and refused; a measure line may read any column of its own table |
| `shared` | `true`: no row belongs to one member of a filtered entity, so a caller limited to some accounts still reads every row |

One more key, `rollups`, is read and checked and used by no call yet. No other key: any
other is `unknown_key`, whose fix lists these.

### Covered days from a warehouse table

A date in `as_of` changes the package, and so its revision, with each load. If the loads are
recorded in a warehouse table, name that table once in `package.yml` and write `as_of: loads` in
the models it describes. The files and the revision then stay the same from one load to the next.

```yaml
# package.yml
package: pigeon
warehouse: duckdb
schema: pigeon
loads:
  table: pipeline_loads     # read under schema:, or with its own schema when written with dots
  name: table_name          # the column that holds a model's table
  from: loaded_from         # optional: the first covered day
  through: loaded_through   # the last covered day
---
# models/deliveries.yml
table: deliveries
as_of: loads
keys: {account_id: foreign account}
clocks: [delivered_on]
measures:
  deliveries: count()
```

- The table holds one row per loaded table. `name` holds the model's `table:` exactly as the model
  file writes it, in the same letter case and with a schema only if the file has one. `check` and a
  query both hold to that, also where the warehouse compares text in any letter case.
- The loads table must be a separate table from model tables: a package that names the table of a
  model or of its `rollups` is refused as `loads_table_is_a_model`. Letter case and quote marks do
  not make a name another one, and neither does a database that only one of the two names gives.
- On DuckDB, MotherDuck and DuckLake its name follows the rule of a model's `table:`: one that ends
  like a data file's, or is written like an address, is `bad_value`.
- `from` and `through` are DATE columns, and both days are covered. A timestamp is not taken as a
  day: cast it in a view.
- `from` may be left out of `loads:`, or blank in a row. The first covered day is then not known,
  and earlier periods read as they do without it.
- A call reads the rows of the models it uses, in one statement before the answer's. It reads no
  other model's row, and a caller's row conditions do not apply to this table.
- A model has no covered days when its row is missing or repeated, `through` is blank, `from` is
  after `through`, a value is not a date, or the table cannot be read. The rows still come back.
  No period is filled, a period with no rows never reads `0`, and
  [`not_measured`](QUERY_CALL.md#a-check-that-was-not-measured) lists `coverage`. The engine puts no
  other day in their place.

[The covered days of a call](QUERY_CALL.md#the-covered-days) says what a period before the first
covered day reads. A model with a date, or with no `as_of`, works as before beside these.

**Row uniqueness.** An order number can recur in different stores. In this example
the store and order number together identify one row.

```yaml
# models/store_orders.yml
table: store_orders
unique:
  - Store_ID
  - Order_ID
```

List real or derived columns, even for a single column (`unique: [id]`). Omit `unique`
when a `primary` entity key already identifies rows or the row grain is unknown.
This declaration adds no entity or join and never removes repeated rows. To join on
the pair as one entity, use a multi-column key under `keys`.

**Repeated lookups.** A sales table can repeat an account's fee on each payment.
Keep the payment measures in their original model. Read the fee from a separate
model over the same table.

```yaml
# models/account_fees.yml
table: sales
distinct:
  - account_id
  - fee
keys:
  account_id: unique account
dimensions: [fee]
---
# models/payments.yml
table: sales
keys:
  account_id: foreign account
measures:
  paid: sum(amount)
```

Every payment contributes to `paid`. The lookup keeps each different
`(account_id, fee)` pair once before any derived expressions, joins, listings,
value counts or key checks. Two fees for one account still produce two rows.
Run a live `check` before relying on the lookup. Its `key_unique` check fails
for that account. The engine never chooses one of the conflicting fees.

Put every attribute with one value per account in the lookup, not only the key and one
other column. An attribute is reached through a model with a `primary` or `unique` key. Left
under `dimensions:` of `payments`, which has only a `foreign` key, it splits the payment
measures alone, and a call that groups another table by it is told that the column belongs to
no entity. A load reports such columns as the informational finding
`stranded_sibling_dimensions`. It compares the files only, so it cannot tell an attribute of
the account from a value that changes by payment, such as a payment method: move the first to
the lookup, in `dimensions` and `distinct`, and leave the second where it is. After a move,
`key_unique` fails if the column has two values for one account.

List each physical column once, including every input to a key, row key,
dimension, local clock or derived expression. Omitted columns do not distinguish
rows. Use `distinct` only for lookup or policy data. A projected model cannot
use `now()`, measures, `valid`, `snapshot` or `rollups`.

**keys**: `<column>: <kind> <entity>[ as <role>]`, the kind `primary`, `unique` (a side table) or
`foreign`. A table holds one plain key and any number of role keys of an entity. A role is never on
a `primary` key, and never shares a name with an entity or a model. A key's column may be a derived
column. An entity's attributes are the dimensions of its `primary` table and of its `unique` side
tables; an attribute name is unique per entity. A table needs no key of its own.

A key of several columns joins them with `+` (`site_no + slot_no: primary slot`). Every other line
of that entity pairs with the primary line: by name when it names the same columns, in any order;
otherwise in the order written, so `to_site + to_no: foreign slot as target` reads `to_site` as
`site_no`. A line that names only some of the primary line's columns pairs in the order written
too: in `slot_no + bay: foreign slot`, `slot_no` holds the `site_no`. Two lines meet where they
pair with the same column of the primary line. With no primary line, two lines pair by name when
they name the same columns, otherwise in the order written, and a call joins two lines only when
one of them is a `unique` line with no role, the line a lookup lands on. Two lines that name the
same columns in two orders are `key_column_order` when each pairs in the order written with a line
of other columns: with a primary line of other columns, when one of the two is a `unique` line
with no role; with no primary line, when a call joins the two and joins each of them to a line as
wide of other columns. A line such as `u + u: foreign slot` loads and pairs its columns
as written. The informational finding `repeated_key_column` identifies that declaration.

**clocks**, the time columns: with more than one and none pinned by the measure, a call names the
clock, or is asked which. A table with no time column of its own may borrow one by a plain way, as
`<entity>.<clock>`, from the entity's primary table; a borrowed clock is never borrowed again. Only
declared clocks exist.

### measures

A measure line is `aggregate [where condition] [by clock] [as unit]` ([the grammar](#a-measure-line));
the long form adds `description`, `internal: true`, `allow:`, `empty:`
([blank or 0](#blank-or-0-where-no-row-matched)) and `tags:` (a list of names, which
`catalog` shows with the entry; a metric's long form takes them too). A measure name is unique across the
package, measures and metrics together. This file uses each suffix, the long form, a quoted column
and a borrowed clock:

```yaml
# models/support_tickets.yml
table: support_tickets
derived:
  ticket_month: '"month"'
keys:
  account_id: foreign account
  agent_user_id: foreign user as agent
clocks: [opened_at, closed_at, account.created_at]
dimensions: [channel, priority, ticket_month]
measures:
  urgent_tickets: count() where priority in ('urgent', 'high') and not channel starts_with 'test' by opened_at
  tickets_by_signup: count() by account.created_at
  ticket_hours: sum(coalesce(date_diff('hour', opened_at, closed_at), 0)) by closed_at as number
  slow_reply: percentile(first_reply_minutes, 0.9) by opened_at
  avg_reply_minutes:
    is: avg(first_reply_minutes) by opened_at
    description: Minutes from opening to the first reply, averaged over tickets.
    allow: [avg, max, previous]
  ticket_agents: count_distinct(agent) by opened_at
  refund_usd:
    is: sum(round(refund_cents / 100.0, 2)) where refund_cents > 0 by closed_at as usd
    internal: true
```

A call may take `min` and `max` of a dimension, and never its `sum` or `avg`: any other formula
reads measures and metrics. For an amount, a year, a capacity or any other column with an order,
define `sum`, `avg` or `count_distinct` where the result means something, and a `min` or a `max`
measure where the answer deserves a name and a unit. `min` and `max` give the same answer on a
table that repeats the value; `sum` and `avg` count each repeat.

| Written | Finding | Instead |
|---|---|---|
| `count(x)`, `count(*)`, `count(distinct x)` | `count_takes_nothing` | `count()`, or `count_distinct(account)` |
| `count_distinct(account_id)`, a key column whose entity or role has another name | `count_distinct_key_column` | `count_distinct(account)` |
| `count_distinct` of a column not listed | `count_distinct_undeclared_column` | an entity, a role, a chain that pins a way (`campaign.account`) or a listed dimension |
| a dotted name in a measure's `where`, which reads only this table's columns | `measure_where_reads_other_table` | filter in a call's `for` or a metric's `for:` |
| `sum(x) where account is not null`, an entity or a role of this table's keys | `measure_where_names_entity` | the key column, `account_id`, or a test of each column of a longer key; a column named `account` is listed under `dimensions`, unless a `derived` line reads it |
| `emails_sent year to date` | `time_word` | `ytd(emails_sent)` in a metric or a call |
| `additive:` or `caveat:` | `unknown_key` | `allow:` without `sum`; meaning goes in `description` |
| `empty:` on a measure that is not a `sum`, `last` or `first` | `empty_not_summable` | remove `empty:` |

`by <clock>` names a clock this table lists, as it is listed. `as <unit>` is `percent`, `ratio`,
`count`, `number`, or a lower-case currency code (`usd`, `eur`): a label that never changes the
value.

### Blank or 0 where no row matched

A filtered slice, a group beside another measure's rows, or a period that `fill: zero` adds may
hold no row of a measure. There the measure reads:

| Measure | Reads where no row matched |
|---|---|
| `count()`, `count_distinct(...)` | `0`, always |
| `sum(x)` that may be added up | `0` |
| `sum(x)` whose `allow:` leaves out `sum`; `last(x)`, `first(x)` | blank |
| `avg`, `min`, `max`, `median`, `percentile` | blank, always |

`empty:` in the long form of a `sum`, `last` or `first` measure says which: `empty: zero` reads
`0`, `empty: blank` reads blank. A value other than those two is `bad_value`. A sum takes it the
same way: `trial_credit_limit: {is: sum(credit_limit), allow: [], empty: zero}`.

For a statistic such as `avg(trial_credits per day)`, a day with source rows but no row
matching the measure's condition contributes zero when `empty: zero` is set. The same
applies under `fill: zero` to a measure that reads zero in a missing group. With fill
enabled, covered days with no source rows also contribute zero, up to the same horizon
as a daily series. A matched day containing only blank amounts still contributes a blank, and a
`sum` of days whose matched ones are all blank reads blank. The call's own filters select the rows
before these days are counted.
For a statistic of a formula with several measures, every input must set `empty: zero`
to include a day none of them matched, unless the call fills with zero.

```yaml
# models/credit_balances_daily.yml
table: credit_balances_daily
keys:
  account_id: foreign account
clocks: [balance_date]
snapshot: {of: account, every: balance_date}
measures:
  credit_balance: {is: last(balance_usd) as usd, empty: zero}
```

- `0` means no row matched inside coverage, and nothing else. Where rows matched and every value
  of theirs is blank, the measure reads blank under either setting: a blank value is unknown, not
  zero. An ungrained window that starts strictly after the table's coverage (`as_of`, clipped by
  today, or `data_through` when `as_of` is not declared) also reads blank rather than fabricating
  `0`.
- The rows a measure matches are the ones the call's `where`, `for` and window leave, less the
  ones the measure's own `where` (in its line, or after its name in a formula) drops. For a
  snapshot measure they are the rows of the day read ([snapshot](#snapshot)).
- `sum(m per <entity>)` reads `0` where no member has a row when every measure under it sets
  `empty: zero`; otherwise it reads blank, as every `per` statistic does.
- A `for` entry reads a member with no row the same way: `account with base_mrr = 0` keeps such a
  member only when `base_mrr` reads `0` there.
- `empty:` changes no row that is counted and no operation a measure allows.
  [Where a call's `where` sits](QUERY_CALL.md#where) decides whether a group is listed at all.

### snapshot

One row per member per date, `snapshot: {of: account, every: count_date, gaps: carry_forward}`:
`of` names an entity held by a plain, single-column key. A composite member key produces
`snapshot_composite_key` at load. `every` is one of the table’s own clocks. Its measures
are `last(col)`, `first(col)` or `count_distinct(...)`. For a table holding a single level per day,
write `snapshot: {every: count_date}` and omit the member key. The opening and closing values come
from the first and last recorded days of the period. Rows with a blank snapshot clock are
excluded, including when carrying a balance forward. A member with two rows on one day breaks the
claim: whatever the `gaps`, every row of the day read is counted, so its balance adds up twice. The
live `snapshot_grain` check detects repeated days.

- `last(col)` is each member's value on the period's closing day, the last day in the period with
  any row; `first(col)` on its opening day. Both add up across members, never across days.
- A member with no row on the closing day is left out (`gaps: none`) or read on its own last day in
  the period (`gaps: carry_forward`); the reply counts such members either way. `gaps` on the table
  overrides `fill.snapshot_gaps`, and on a measure (long form) overrides the table.
- Here `sum(col)` is `snapshot_sum`, another statistic `snapshot_bare_statistic` (an average is a
  metric, `avg(credit_balance per account)`), `count()` `snapshot_count`. `last` and `first` off a
  snapshot table are `last_needs_snapshot`.

How the day read is chosen, for each period of the call's grain (with no grain, the whole window):

1. The closing day is the last day in the period on which the table holds any row at all (for
   `first`, the opening day is the first such day). It is found under the window and the caller's
   view only. A period after the table's last row has no closing day and no row.
2. A `where` never moves that day, with one exception: a part that reads only the snapshot's own
   clock (`balance_date <= '2026-01-30'`) limits the days searched. A filter on anything else
   (`status = 'active'`, `account.plan = 'pro'`) chooses rows on the day already found, so a
   member it drops that day adds nothing, and a period none of whose closing-day rows pass has no
   row: blank, or `0` under `empty: zero`.
3. `gaps: none` reads exactly the closing day's rows; a member with no row that day is left out.
   `gaps: carry_forward` reads each member's own last day in the period instead (first, for
   `first`). Under it a call's `where` is applied before that day is picked, so the row read is the
   member's last one that passes; a measure's own `where` is tested on the row picked, whatever it
   is. Two measures of one table with different `gaps:` each keep their own.
4. Under either, a row stands in every group it reaches: by `account.any(user).country`, a balance
   is in full in each country one of the account's users holds.

Grouping a balance by its member entity lists members with a row on the selected day (or a
carried row). A measure-level `where` tests the balance after that row is chosen, so an excluded
member can still appear with a blank balance, or 0 under `empty: zero`. Use the call’s `where`
to restrict the members listed.

Use `accounts_over_limit: count_distinct(account) where credits_used > credit_limit`
to count accounts over their limit. To label rows in `derived:`, write
`limit_band: if(credits_used >= credit_limit, 'at or above', 'below or unknown')`.
Both operands of the condition read columns of the same table.

### valid

`valid: [valid_from, valid_to]` marks versioned rows: `unique` then means at most one row per
member at any one moment, and a call reads an attribute at the moment each counted row happened.
The members that `any()` reads are those of now.
A measure on a dated table that is not a snapshot table counts every version: group it by the
table's own columns (`level`); its entity's attributes read back from the same rows
(`customer.level`) are refused.
An empty `valid_to` means still valid; an empty `valid_from`, valid since the beginning. `primary`
with `valid:` is `primary_with_valid`: write `unique`.
Where `valid_from` or `valid_to` and the row's clock both have a time of day, the two are compared
as moments, also in the hour that a zone's clocks show twice when they go back. A date among them
begins at midnight on the package's clock. On ClickHouse they are compared as the package's clock
shows them, so there a row in that hour may read the version before or after its own.

For a slowly changing dimension (SCD Type 2), one account can have several rows with different
service tiers. The first model below supplies the tier at the event time. The interval includes
`valid_from` and excludes `valid_to`. The second counts versions by their effective start.

```yaml
# models/account_history.yml
table: account_versions
keys: {account_id: unique account}
valid: [valid_from, valid_to]
dimensions: [service_tier]
```

```yaml
# models/tier_changes.yml
table: account_versions
keys: {account_id: foreign account}
clocks: [valid_from]
measures: {tier_versions: count() by valid_from}
```

### derived

Each line names a cleaned column for a key line, a dimension or a measure. A key column whose
values carry a prefix the member table lacks is cleaned, then keyed by its derived name:
`account_key: if(account_ref starts_with 'ACC-', substr(account_ref, 5), account_ref)`, then
`account_key: foreign account` under `keys:`. `derived:` makes a column and never exposes one: a
call names it only when `dimensions` lists it. A key written in another way, such as padded or made
of several columns, is built the same way with `concat`, `substr`, `trim` or `if`. To find the
member table, probe the raw column with the Architect's `check` (`source_column` and
`suggest_links: true`; a derived name can't be probed). `key_orphans` then counts what the derived
key still leaves unmatched.

- A derived value reads real columns only: naming a derived column, or itself, is
  `derived_reads_derived`. It is not a clock, not in `valid:` and not `snapshot.every`
  (`derived_not_allowed_here`).
- A derived value that is only a column name is a rename, usable anywhere a column is, a clock
  included. A column whose name is a word of the grammar (`month`, `day`, `by`) or holds other
  characters is written in double quotes inside the YAML string and renamed (`ticket_month` above);
  listing it directly is `reserved_word`. On Snowflake, double quotes keep the column's exact letter
  case, so `"amount"` reads a lower-case quoted column while `"MONTH"` reads an ordinary upper-case
  column.
- On PostgreSQL a `jsonb` column is listed as its JSON text, and an `inet`, `cidr` or `macaddr`
  column as the text PostgreSQL casts it to, such as `10.0.0.1/32`, which a filter takes too.
  Cast a column of another such type to text and list the derived name: an array, a range, or
  `json`, which PostgreSQL cannot group or sort. `ports_text: cast(ports, 'varchar')` lists an
  array as `{80,443}`.
- On PostgreSQL a `money` column is listed as a decimal with the places of the database's currency.
  `sum`, `min` and `max` read it as it is. PostgreSQL does not average or divide it, or compare or
  combine it with a number, and reads a text beside it in the currency's own way of writing
  (`'2,50'` where a comma is the decimal point). For any of these, use a decimal:
  `price_amount: cast(price, 'decimal(19,2)')`, with as many places as the currency has.

## The one-line grammar

One grammar writes measure lines, `derived:` values, metric formulas and a call's expressions. It
is closed: a function or word it does not know is an error that lists what it knows.

### A measure line

```text
measure_line := aggregate [ where condition ] [ by clock ] [ as unit ]
aggregate    := count() | count_distinct(entity | role | chain | dimension)
              | sum(x) | avg(x) | min(x) | max(x) | median(x) | percentile(x, p)
              | last(column) | first(column)            snapshot tables only
x            := column | number | 'text' | true | false | call | x op x | -x | (x)
op           := + | - | * | /
```

### Calls inside a row value

These calls and no other; each is checked for its count of arguments (`bad_call`). A name not in
the list is `unknown_function`; `try_cast` names `cast`.

| Call | Arguments |
|---|---|
| `abs`, `ceil`, `ceiling`, `floor`, `exp`, `ln`, `log`, `sqrt`, `length`, `lower`, `upper`, `trim` | one value; `log` is to base 10, `ln` natural; `trim` is not on ClickHouse |
| `round(x[, n])` | a value, and optionally a whole number |
| `power(x, y)`, `nullif(a, b)` | two values |
| `coalesce(a, b, ...)` | two or more values |
| `concat(a, b, ...)` | two or more values. A blank one reads as no text: `concat(first_name, ' ', last_name)` still names a person with no last name. Where all are blank, the text is empty and not blank. A value that is no text is written as the warehouse writes it: a whole number and, by default, a date (`2026-01-31`) the same on every one, but not always a decimal or a float (`1.50` or `1.5`), a time, or true and false (`true` or `t`). On Snowflake, BigQuery and Athena a value can't hold bytes (`BINARY`, `BYTES`, `VARBINARY`). |
| `replace(t, from, to)` | three values |
| `substr(t, start[, length])`, `substring` the same | `start` counts from 1 |
| `now()` | the call's UTC timestamp, fixed once per call. Set `time.now` to replay it. For a package-local calendar day use `date_trunc('day', now())`. On Databricks, comparisons with zoned timestamps use UTC microseconds, so values within the same microsecond compare equal. |
| `date_diff('<unit>', start, end)` | a unit (`minute` to `year`), then two values. It counts how many of the unit begin between them. Days and longer units are the calendar's, in the package's `timezone`. Minutes and hours between two timestamps last as long as they say where the clocks change too, so `date_diff('hour', x, date_add('hour', 48, x))` is 48; the hours are those of the clock at `start`. A date or a time in quotes has no zone: beside one, the two clocks are compared. Athena supports `day`, counting crossed midnight boundaries. |
| `date_trunc('<grain>', x)` | a grain (`day` to `year`), then one value; a week starts on `week_start` |
| `date_add('<unit>', n, date)` | a unit, a number, then a value |
| `cast(x, '<type>')` | `double`, `integer`, `bigint`, `varchar`, `decimal(p,s)`. A cast to `integer` or `bigint` rounds to the nearest whole number on every warehouse; `floor(x)` gives the one below. |
| `if(condition, a, b)` | a condition, then two values; nest it for more branches |

### Conditions

```text
condition  := comparison | condition and condition | condition or condition
            | not condition | (condition)
comparison := name (= | != | < | <= | > | >=) (literal | name)
            | name in (literal, ...) | name not in (literal, ...)
            | name is null | name is not null
            | name contains 'text' | name starts_with 'text' | name ends_with 'text'
literal    := 'text' | number | true | false
```

- Compare columns with compatible warehouse types, such as two dates, two numbers or two text
  columns. `a != b` keeps a row when either or both columns are blank. `a = b` and ordered
  comparisons require both values to be present. A caller's row condition compares with bound
  parameters. A live `check` reports incompatible column types in model conditions.
  On DuckDB, PostgreSQL and ClickHouse a query checks physical operand types before running
  its comparison. An ordered comparison of ClickHouse Enum columns uses their labels.
  A plain timestamp and a date compare as stored, with the date at midnight. For a local
  calendar-day comparison, derive `date_trunc('day', observed_at)` and compare it to the date.
- `contains`, `starts_with` and `ends_with` ignore letter case and match the text literally (`%` and
  `_` are plain characters). `like` and `ilike` are `like_refused`, whose fix names the word the
  pattern means.
- `not`, `!=` and `not in` keep rows whose value is blank; add `and <name> is not null` to drop them.
- In a measure line or a `derived:` value a name is a column of the table. In a metric or a call it
  is a dimension, an attribute by its way (`account.plan`, `campaign.account.plan`), or a clock.

### Names

- The names you invent are lower-case letters, digits and `_`, starting with a letter (`bad_name`).
  A warehouse column keeps its own spelling, upper-case letters included.
- A measure or metric may not share a name with a dimension, a clock, an entity or a role
  (`name_collision`), so every name in a call has one meaning.
- The words of the grammar are not names (`reserved_word`): `where`, `by`, `as`, `per`, `and`, `or`,
  `not`, `in`, `is`, `null`, `true`, `false`, `with`, `within`, `across`, `over`, `contains`,
  `starts_with`, `ends_with`, `like`, `ilike`, every function and call name, and the grain words
  `day`, `week`, `month`, `quarter`, `year`.

## Metric files

A file in `metrics/` holds only metrics, with no header; a top-level `metrics:` key is `bad_value`.

```text
formula   := term { + | - term }
term      := factor { * | / factor }
factor    := number | -factor | (formula)
           | name [ where condition ]                a measure or metric
           | stat(formula [ per entity | role | chain | grain ])
           | percentile(formula [ per ... ], p)
           | ytd(f) | qtd(f) | mtd(f) | previous(f [, n unit]) | running(f [ over all time ])
           | rolling(f, n unit) | share(f [ across by_column ])
           | conversion(base, converted per name { + name }, within n unit)
stat      := sum | avg | min | max | median
grain     := day | week | month | quarter | year
unit      := day(s) | week(s) | month(s) | quarter(s) | year(s); minute(s) and hour(s) in conversion
metric    := formula [ as unit_label ]
```

- `m where <condition>` may read what a call's `where` may.
- `per` runs a statistic over the members, or periods, that have rows, and the reply says how many.
  With no `per`, over the measure's own rows: `avg(sms_cost)` is the average cost of one SMS.
- `share(emails_sent across account.plan)` divides each plan's count by the sum across plans
  within the same period and other grouping keys. Include `account.plan` in `by`. The call’s
  `where` changes the denominator. A `having` filter hides groups after computing their shares.
  A share of an earlier period, `share(previous(emails_sent, 1 month) across account.plan)`, is
  divided by the sum across every plan of that earlier period, those with no row in the period
  shown included.
- At day grain, `rolling(emails_sent, 7 days)` sums the current and preceding six days.
  `running(emails_sent)` accumulates from the start of the query window.
  `running(emails_sent over all time)` includes earlier visible history.
- In each period shown, `rolling`, `running`, `ytd`, `qtd` and `mtd` list every group with a row in
  a period they read, also one with no row in the period shown, so the groups add up to the
  period's total.
- `ytd`, `qtd` and `mtd` start again on the first day of each year, quarter or month, and end with
  each period shown. By a period that can hold such a first day anywhere but at its start they are
  refused, and the refusal offers the same question by day: all three by week, `mtd` by quarter,
  `qtd` and `mtd` by year.
- `rolling`, `running`, `ytd`, `qtd` and `mtd` accept additive totals and ratios of two such
  totals. For `delivery_rate: emails_delivered / emails_sent as percent`,
  `rolling(delivery_rate, 7 days)` divides the seven-day deliveries by the seven-day sends.
  Both totals keep the metric's filters. A zero or blank denominator gives null.
  You can add or subtract totals and scale a total or rate by a constant. Each input is
  summed over the window before addition or subtraction. For example, `running(a + b)`
  means `running(a) + running(b)`. A blank day for `b` still contributes that day's `a`
  to its own total. For products of measures or fixed offsets, apply the window first,
  as in `running(emails_sent) + 10`.
- `previous` may wrap one other time function (`previous(ytd(emails_sent), 1 year)`); no other
  nesting (`nested_time_function`).
- `conversion`: both measures are `count()` on tables with a `primary` key
  (`conversion_needs_primary`), and both are written by name alone: a `where` inside the brackets
  is `bad_call`. A `where` on the metric or in a call picks base events only and never filters the
  converted side, which keeps its own measure's condition. To count only some converted events,
  define the filtered measure and convert to it: `paid_orders: count() where status = 'paid'`,
  then `conversion(sessions, paid_orders per customer, within 7 days)`. A paid order at the
  session start qualifies. One exactly seven days later falls outside the window
  ([what a call's `where` reaches](QUERY_CALL.md#where)). A window in minutes or hours lasts that
  long where the clocks change too.
  Each name after `per` must resolve on both measures. Use
  `conversion(actions, logins per user + account, within 7 days)` to match the same user in
  the same account. Each name appears once. A single dimension such as `per region` matches
  any two events in the same region, even when their users differ.
- Names in a formula are measures or metrics, `internal` ones included, never columns
  (`raw_column`, with or without the table's name); an unknown name is `unknown_name`, with the
  closest names. One measure's name alone is the warning `pass_through_metric`; a loop of
  metrics is `metric_cycle`; `count_distinct(...)` is `unknown_function` here: write it in the
  model.
- Long form keys include `is`, `description`, `internal`, `for`, `tags`, `label`,
  `business_owner` and `technical_owner`. `for:` keeps the members whose measure
  passes a test, and the metric is computed over their rows; entries are written as in a call's
  [`for`](QUERY_CALL.md#for), and both apply. Brackets with no `where`, or a `where` after the
  number, are `unknown_word`. In YAML, quote an entry that holds `'` or `:`.

## Which operations a measure allows

They follow from the measure's function; `catalog` lists them as `allows`. A refused operation is
`forbidden_by_rule`: nothing runs, and the reply names the measure, its class, why, and the calls
allowed instead; in a metric file it is a load error.

| Class (line) | Allows, and nothing else |
|---|---|
| Event count (`count()`) | every `per` statistic, every time function, `share`, `conversion`; no row-level statistic: `avg(emails_sent)` names `avg(emails_sent per account)` and `avg(emails_sent per day)` |
| Additive flow (`sum`) | the same, row-level statistics included, but it is no operand of `conversion` |
| Snapshot (`last`, `first`) | a non-sum statistic per an entity or a grain (per a grain, of each closing-day total), `sum(m per <entity>)`, `previous`; never `sum(credit_balance per day)` or a summing time function (`ytd`, `qtd`, `mtd`, `running`, `rolling`) |
| Distinct (`count_distinct`) | a non-sum statistic per an entity or a grain, `previous`: a sum would count an account once per day |
| Intensive (`avg`, `min`, `max`, `median`, `percentile`) | a non-sum statistic, row-level or `per`, `previous` |
| Non-additive (`sum` whose `allow:` leaves out `sum`) | below |

A non-sum statistic is `avg`, `min`, `max`, `median` or `percentile`.
For `min(x)` and `max(x)`, the catalog offers `min`, `max` and `previous` when the package
cannot establish a numeric input. This covers dates, timestamps and untyped raw columns.
Numeric statistics and arithmetic on an untyped extremum still work when its warehouse
expression has a supported numeric type. The engine checks that type before running the
calculation, even on an empty table. DuckDB's arbitrary-width `BIGNUM` needs an explicit
cast to a type that can represent the intended calculation. An explicit numeric expression such as
`max(cast(amount, 'decimal(18,2)'))` also makes numeric statistics visible in the offline catalog.
An `allow:` list further narrows these operations.

A product that rebuilds a refused sum (`avg_reply_minutes * urgent_tickets`) is refused, and so is a
statistic of a statistic (`sum(max(credit_balance per account) per day)`).

**allow** narrows, never widens: the operations kept, from `sum`, `avg`, `min`, `max`, `median`,
`percentile`, `previous`, `ytd`, `qtd`, `mtd`, `running`, `rolling`, `share`, `conversion`. A name the
class allows nowhere is `allow_cannot_widen`; a name outside the list is `allow_unknown`.
`allow: [sum]` on a snapshot measure keeps `sum(m per <entity>)` only. A sum whose `allow:` leaves
out `sum` (`weekly_actives: {is: sum(wau), allow: [avg, max, previous]}`) is read by its own name
only when the call groups by the entity of the model's `primary` key, so each row is one stored
row; on a model with no `primary` key, never; in a metric too.

## Load findings

Every load reports every finding in one reply, ordered by file and line, each with `severity`,
`file`, `line`, `code`, `problem` (plain words) and `fix` (the line to write). An `error` stops the
package from loading; a `warning` (`route_needed` on a measure, `pass_through_metric`,
`unused_entity`) and an `info` (`tests_not_read`, `repeated_key_column` or
`stranded_sibling_dimensions`) do not. The codes:

- **Reading**: `repeated_key`, `yaml_unreadable`, `file_not_read`, `tests_not_read`.
- **Shape**: `unknown_key`, `missing_key`, `bad_value`, `bad_name`, `text_too_long`,
  `allow_unknown`.
- **Lines**: `bad_key_line`, `bad_arrow`, `unknown_function`, `bad_call`, `unknown_word`,
  `count_takes_nothing`, `like_refused`, `text_word_letter`, `time_word`, `unknown_unit`,
  `reserved_word`, `unknown_clock`, `measure_where_reads_other_table`, `measure_where_names_entity`,
  `count_distinct_key_column`, `count_distinct_undeclared_column`, `derived_reads_derived`,
  `derived_not_allowed_here`.
- **Tables**: `primary_with_valid`, `role_on_primary`, `two_plain_keys`, `snapshot_sum`,
  `snapshot_bare_statistic`, `snapshot_count`, `last_needs_snapshot`, `snapshot_of_not_held`,
  `snapshot_composite_key`, `snapshot_every_not_clock`, `gaps_not_snapshot`, `empty_not_summable`, `allow_cannot_widen`.
- **Across files**: `unknown_entity`, `key_column_count`, `key_column_order`, `repeated_key_column`,
  `two_primary_tables`, `role_name_taken`, `attribute_defined_twice`, `link_keys_not_held`,
  `link_model_ambiguous`, `link_defined_twice`,
  `route_left_not_model`, `route_not_one_way`, `route_names_any`, `route_over_own_key`,
  `borrowed_clock_borrowed`, `borrowed_clock_no_way`, `borrowed_clock_several_ways`,
  `borrowed_clock_not_listed`, `raw_column`, `unknown_name`, `metric_cycle`, `name_defined_twice`,
  `name_collision`, `disallowed_name`, `conversion_needs_primary`, `route_needed`, `no_way`,
  `forbidden_by_rule`, `nested_time_function`, `unsupported`, `pass_through_metric`,
  `unused_entity`, `stranded_sibling_dimensions`, `loads_not_declared`, `loads_table_is_a_model`.

## The loop

The loop is the [Architect MCP](ARCHITECT_MCP.md)'s. At a terminal, `semantic-rails check
--static --path examples/pigeon`; without `--static` the live checks run too when a connection is
found. From Python (the live checks read `pigeon.duckdb`, a DuckDB file of Pigeon's tables that
`python examples/pigeon_data.py pigeon.duckdb` writes; without it the report says the warehouse
could not be opened):

```python
from semantic_rails import PackageInvalid, check_package, load_package, render_text

try:
    package = load_package("examples/pigeon")
except PackageInvalid as invalid:
    for finding in invalid.report.static.findings:
        print(finding.file, finding.line, finding.code, finding.fix)
else:
    print([finding.code for finding in package.findings])
    report = check_package("examples/pigeon", connection={"path": "pigeon.duckdb"})
    print(render_text(report))
```

A live item marked “not measured” has no result for that check. Read its reason and coverage.
For example, `key_types` needs a primary member key to compare with foreign keys. If an entity
exists only as IDs in event tables, list it in `graph.yml` and declare those IDs as foreign
keys. Leave the primary model absent. Member-table checks can report `no_member_table`, while
the entity IDs still support grouping and distinct counts. Declare a `primary` key when a
table actually provides one row per member.

### Check the covered days

When a model is written `as_of: loads`, `check` runs `load_dates` (`--only load_dates` for it
alone). The item of `package.yml` fails when the loads table or a column it names does not exist,
when `from` or `through` is not a DATE column, or when a table has more than one row. Each model's
item fails when the model has no row, its `through` is blank or after today, or its `from` is after
its `through`. It warns when the model's table holds rows dated before `from` or after `through`,
and counts them for each clock.

### Recheck keys and relationships

Run `semantic-rails check --path examples/pigeon` with a connection. Each live check
reads current rows by default. Ordinary loading and queries never run verification probes.

To reuse successful whole-table key and relationship checks, supply **both**
`--cache-dir DIR` and `--snapshot-id ID`. Python callers use
`check_package(folder, cache_dir=directory, snapshot_id=load_id)`. Only opt in when
you can guarantee an immutable snapshot. The engine trusts the ID you provide. Reusing
an ID after rows change can hide a failed check. Both values must be nonblank.
The CLI requires `--snapshot-id` with `--cache-dir` and both options with `--recheck`.
Python checks run fresh if either argument is omitted or if you supply a connection or
executor.

A model's `unique` check compares the entire tuple. A repeated complete tuple fails the
check. A missing component raises a warning. A missing key on an optional `->?` link is
counted without a warning. A populated key with no parent still raises a warning and
multiple matches fail the check. For inferred links the live item's message names the
model supplying the lookup.

The text report counts reused checks separately. In `--json`, a reused item has
`reused: true`, zero statements and no fresh counts, examples or SQL. Warnings, failures,
samples, missing evidence and time-dependent lookups require another measurement.
Changing the physical bindings, relevant derived expressions, source location, schema,
check version or `--snapshot-id` invalidates the affected evidence.

Use a trusted directory outside the package, separate for each warehouse access scope.
Metadata and other live checks still run. Use `--recheck` (`recheck=True` in Python) to
force a new measurement, or `--only key_unique,link_orphans` or `--model purchases` to
refresh a selection. `--full` requests fresh measurements and allows whole-table reads
over the sampling threshold. Use `--static` for an offline check.

### Check a package edit

Run `semantic-rails check --path candidate --against baseline` before publishing a package edit.
The comparison runs offline. It checks each model's default route to each entity, the short
`any(entity)` selectors and any concrete calls you supply with repeatable `--call` arguments
(JSON or `@file`, one object per file). A changed verdict or physical route for a previously
supported call exits 1. Use `--json` for the before/after physical keys and tables. Under
`compare.patch`, `routes` contains suggested entries for graph.yml. The checker tries the pins
together in memory and lists repaired, remaining and newly introduced regressions. Review those
lists before applying a pin. An ambiguous short selector may need a qualified path in the call.

The catalog summary counts reachable measure/grouping pairs out of all public measures times all
catalog grouping names. An isolated model shares no declared entity with another model.
`entityless_models` lists models with no declared keys, and `models_without_measures` lists
models that declare no measures.
`unreachable_models` lists models outside the public measures and their catalog grouping paths.
For declared warehouse keys measured by `profile(package, table)`, each grain check also
reports the rows with null keys, no match, one match or multiple matches.

For onboarding, opt in with `check_package(..., suggest_links=True)` or `check --suggest-links`,
or send `suggest_links: true` to the Architect MCP’s `check` tool. In Python and Architect,
pass `source_column` with `models` to focus the comparison budget on one unbound column.
The checker compares unbound physical columns to declared scalar primary or unique keys of a
compatible type: text, signed integers, unsigned integers or decimals, each of any width. A
column named after the target's entity or key is compared first, then other key-like names, then
the rest. At most 256 comparisons run within the check's time limit; pass a number for another
cap (`suggest_links=1000`, `--suggest-links 1000`). A target must pass a complete non-null
uniqueness check; one that fails is listed under `blocked` with its reason and uses none of the
cap. `live.suggestions` records examined, skipped and total pairs, truncation, raw row support
and competing entity names. Review each advisory proposal before declaring a role.

For data evidence, pin the candidate's read-only connection to a fixed warehouse snapshot or
immutable load epoch and pass its identifier with `--snapshot-id`. The author supplies this
identity separately from the effective time used for dated lookups. The JSON check report
records the package revision, snapshot ID and row support. Key checks partition examined rows
into `null_source`, `zero_matches`, `one_match` and `multiple_matches`. Dated lookups use the
check's effective instant. Bridge counts include all examined rows, the rows resolving both ends
exactly once and distinct entities and groups participating in overlap in each direction.

Endpoint comparisons run both routes on the same source rows, compare whole sets for `any()`
and count observed endpoint disagreements. Only a route that changed, or whose source table,
grain or member tables changed, is compared. A strict coverage improvement requires a complete
comparison (`--full`, or a source table within `--max-rows`) with every prior match retained,
identical populated endpoints and at least one newly resolved row. Bounded runs report
observations. A missing snapshot identity or incompatible population or grain prevents the claim.
