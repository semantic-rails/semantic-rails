# Changelog

All notable changes to this project are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

Pending changes live as fragments in [`changelog.d/`](changelog.d/) until the next release.

## 0.4.3 — 2026-12-23 — Hosted warehouses, row conditions, and checks beside the answer

### Added

- `CallerView` takes `hidden_as`: with `"not_defined"`, `query`, `values`, `catalog` and `export`
  answer a hidden name as a name the package does not define. The default, `"not_permitted"`,
  answers as before, and any other value is refused.
- `catalog(package, tables_read=True)` gives each entry the tables and columns it reads on its own,
  as a dry run that names only that entry reports them, under the same `caller_view`. No warehouse
  is opened, and a catalog asked for without it reads as before.
- Every query reply has a new key, `statement_sent`: whether a statement of the call went to the
  warehouse. It is `false` on a dry run and on a refusal the definitions decide. Some refusals come
  only after the warehouse was asked, and their text said "nothing was run", such as a literal of a
  type the warehouse refuses, two columns whose types do not compare, and a ClickHouse date out of
  range. They now have `true`, and the text says that a statement was sent and no rows came back.
- Each statement the engine sends on a connection it opens now ends with a comment that says what
  it is for, such as `/* semantic-rails: unmatched */`, so a warehouse's query history shows what
  the checks beside an answer cost. The comment is constant, `sql` and `sql_also` hold the text
  without it, and an executor is sent the text without it. `query_tag` works as before.
- `render_text(result, include=["sql"])`, the Query server's `include: ["sql"]` and
  `query --sql` also print the statements in `sql_also`, each headed by its purpose.
- `docs/QUERY_CALL.md` lists the statements a call can run, and when each is skipped.

### Changed

- On Athena the checks of a call share 20 seconds, not 10. Athena takes a second or two to start
  each statement, so a call with several checks could go without its column summaries.
- On a connection the engine opens itself, a call now sets the session's time zone and statement
  timeout once, and again only when a statement needs another value. It read, set and restored
  them around every statement. A PostgreSQL call of five statements makes 34 round trips instead
  of 94. Snowflake and Databricks calls send fewer session statements for the same reason. Each
  statement still stops at its own time limit.
- When a statement that runs beside the answer fails, the rows now come back. Before, a total or
  a count of unmatched rows that ran out of memory or time turned the whole call into `failed`.
  The check's own field is null, `not_measured` lists the check with a reason, and the text says
  so straight after the rows. `not_measured` is a new key of every query reply, `[]` when every
  check was measured. An error or a timeout before the rows are read still fails the call.
- The checks beside an answer share a time limit of their own: 10 seconds, or as long as the rows
  took when that was longer, within `timeout_s`. The count of unmatched rows runs first.
- A grouped query or a listing with no time grain, whose first page holds every row, no longer
  sends its column summaries statement on DuckDB, DuckLake, PostgreSQL and ClickHouse when the rows
  give the same values exactly. `column_summaries` in the reply is unchanged, and `sql_also` leaves
  out the statement that did not run.
- Under a caller's view, a measure with several clocks is dated by the only one the caller may use,
  without asking for `time.clock`. With two or more left, the reply offers those. A clock the
  package names itself, in a measure's `by` or a snapshot's `every`, is not replaced by another.
- The Query MCP runs up to four calls at once instead of one after another, so questions an
  agent sends together no longer wait for each other. Each call sends its warehouse statements
  one at a time. Calls that overlap on one DuckDB file share it, with up to
  `--duckdb-memory-limit` of buffer memory for each. DuckLake and MotherDuck calls, a connection
  factory's executors and every Architect MCP call still run one at a time.

### Removed

- The DuckDB and DuckLake adapters no longer take `confine_to`, which 0.3.2 added for hosts that open
  connections themselves. No package or connection option set it.

### Fixed

- On Snowflake, column summaries no longer fail to compile with "Function TRY_CAST cannot be
  used with arguments of types NUMBER and FLOAT". A value column's median reads any numeric
  type, keeps a float's digits, and is blank for a date, a time or a text.
- On Snowflake, `check --against` numbers the rows it compares in an order, which
  Snowflake requires.
- The Architect MCP holds DuckDB to a memory ceiling, 1 GB by default, as the Query MCP does. It
  covers `check`, `profile_table`, `list_tables`, `solve_links` and `query`, and larger work goes
  to a private temporary folder instead of `.tmp` in the server's folder. Start it with
  `--duckdb-memory-limit 4GB` to raise the ceiling: a `memory_limit` above it in `package.yml` is
  now held to it, and a smaller one still applies.
- When DuckDB runs out of memory, the text of a query, a check, a profile or `solve_links` names
  the settings to raise, `memory_limit` and the server's `--duckdb-memory-limit`, instead of
  repeating DuckDB's `SET` statements. It says to free disk space when the temporary files filled
  the disk. The `warehouse_error.kind` of a live check or a profile is then `memory_limit_exceeded`.
- A profile of a table with many columns no longer runs out of memory on DuckDB. Where one
  statement for all the columns does not fit, the columns are counted a few at a time.
- On Athena a package with a `timezone` other than UTC counts days and periods in that zone. They
  were counted in UTC.
- On Athena, a statement that ends within a few seconds is noticed sooner. The engine asked once a
  second whether it had ended; now it asks after a fifth of a second and waits a little longer each
  time, up to a second. The time limits of a call and the cancelling of a statement are unchanged.
- On Snowflake, `check`, `profile` and the authoring tools read the columns in the catalog. They
  quoted three names in small letters, which Snowflake refuses, so no check could run.
- On BigQuery, `check`, `profile` and the authoring tools read the catalog of the package's dataset.
  They named no dataset, which BigQuery refuses, so no check could run.
- A BigQuery package may name its project, `schema: my-project.my_dataset`. A dash in the project's id
  was written as another character, so every call read a project that does not exist.
- On BigQuery, clocks of different types now work together. A call over a `DATETIME` and a
  `TIMESTAMP` clock was refused, because BigQuery puts the two in no one column or comparison. In a
  UTC package every period is now a `DATETIME`, and a window still compares with the bare column, so
  BigQuery can skip partitions.
- On BigQuery, a `TIMESTAMP` clock no longer fails in a conversion, a comparison with an earlier
  period or a filled period, and `date_add` takes a `TIMESTAMP` column.
- On BigQuery, a `DATE` clock no longer fails in the data-through date, nor do the `valid:` dates of
  a table read at now. They were compared with a text that holds a time of day.
- On BigQuery, a call that compares two columns no longer fails as it reads their types. The
  statement used an outer join with no equality between its two sides, which BigQuery refuses.
- A balance with `gaps: carry_forward` grouped by `any()` stands in every group its account
  reaches, as it does with `gaps: none`. Before, each balance was read in one of its groups, and
  not always the same one, so the answer could change from one run to the next.
- With `gaps: carry_forward`, every row a member has on the last day read is counted, as with
  `gaps: none`. Before, one of them was read, and which one was not fixed. Only answers over faulty
  data change: a member with two rows on that day, or looked up through a key held twice or with
  two versions at once, now has each counted, and so do the rows that name no member. The live
  checks report repeated days and keys.
- The unmatched rows of a balance are counted among the rows the answer read. Before, the count
  could describe another day when a `where` on the measure or on one column dropped the rows of the
  day read, when a statistic was taken over periods (`avg(balance per month)`), or when a `for`
  entry was counted `over window` under a grain. With `gaps: carry_forward` it could also leave out
  a row a filter could not test, when the member had a later row outside the window.
- A comparison with a literal of the wrong type, such as `frame_size < 56` on a text column, now
  gets `invalid_request` with the column, its type and the literal to write (`'56'`), in place
  of the raw error of DuckDB, PostgreSQL or ClickHouse. Only a comparison the warehouse has
  refused is explained this way: one it answers by casting the value still answers, and sends no
  extra statement. `export` replies the same way.
- A composed metric of numbers alone, such as `{"x": "0"}`, now says that it needs at least one
  measure or metric.
- A column written with its table in a formula, such as `max(orders.amount)`, now gets the reply
  the bare column gets, with the closest measures, instead of a message about how `max` is written.
  Metric files get the same `raw_column` finding.
- On ClickHouse, `warehouse_error.code` holds the server's error number for a call under a caller's
  view that binds values. It was null, so a literal of the wrong type was not explained there.
- On ClickHouse, a call under a caller's row conditions whose SQL is longer than 128 KiB runs. The
  server refused it with `Field value too long`.
- Under a `caller_view`, a new name in `metrics` is compared with the measures and metrics
  `catalog` lists for that caller; any other name is free. The column is `composed`, as every new
  name's is, and `show`, the offers of a refusal and the reply's SQL treat it as the call's own.
- `create_project(from_dbt=...)` lists each dbt table under the name a model file needs: bare only
  when it is in the package's own `schema`, and otherwise with its schema, and with its database
  when that differs too. Before, a project that builds into several schemas could list a staging
  table as if it were in the package's schema.
- `create_project(from_dbt=...)` lists the tables in the package's schema first, so they are the
  last to be left out of a long list, and the reply says which of the rest `list_tables` and
  `profile_table` can read. It names the manifest's schema only when none of dbt's tables is in the
  package's.
- A package's `timezone` is held to the exact spelling of the IANA list on every machine, and the
  finding names it: `america/denver` is `bad_value`, with the fix `write timezone: America/Denver`.
  It loaded where the file system ignores case, as on macOS, and was refused elsewhere. Aliases
  such as `US/Mountain` load as before.
- Through an executor, a column whose name the warehouse cannot hold is found under the name the
  statement gives it: any name with a dot on BigQuery, and one longer than 63 bytes on PostgreSQL.
  Such a call failed with a message about a missing column.
- The fix of a refused `having` entry now names only the columns `having` can compare. It also named
  the period's column and columns made by `any()`, which were refused in turn.
- An example in a fix that uses names of the example package now reads `such as`, so it is not taken
  for a call to send.
- BigQuery: a call that returns rows no longer fails on its column summaries, which used `TRY_CAST`
  and `DOUBLE`, two words BigQuery does not have. A column's median keeps the digits of a `FLOAT64`,
  a `NUMERIC` and an `INT64`.
- Databricks and Athena: a call whose value column holds a date or a plain timestamp, such as
  `max(ordered_on)`, no longer fails on its column summaries, and on Databricks the median of a
  `TIMESTAMP` column is blank, not a number of seconds.
- On Snowflake, BigQuery, Databricks and Athena, a clock that is a date is now its own day in every
  `timezone`. Answers change for a package with such a clock and a `timezone` other than UTC. The
  date was read as midnight UTC, so west of UTC it fell on the day before: a row dated the first
  of a month was counted in the month before, or left out of the window. Snapshots, data-through
  dates and the `valid:` dates of a dated table follow the same rule in every zone.
- In a `timezone` other than UTC, a timestamp with a zone is now shown in the package's zone by its
  own instant. Before, its wall time in its own zone or the session's was taken as UTC. Answers
  change on Snowflake for `TIMESTAMP_TZ` clocks with an offset and for `TIMESTAMP_LTZ` clocks, on
  Databricks for `TIMESTAMP` clocks when the session's zone is not UTC, and on Athena for
  `timestamp with time zone` clocks stored in a zone other than UTC. `check` reads these clocks as
  a query does.
- On Athena, in a `timezone` other than UTC, a call's window now starts and ends at midnight in the
  package's zone. It was compared at midnight UTC, for a plain timestamp too.
- On BigQuery, Databricks and Athena, a table, a column or a name of the engine's own that is a word
  the warehouse reserves, such as `hash`, `window` or `groups` on BigQuery and `first` or `table` on
  Athena, is written in quotes. BigQuery refused every call that filled empty periods for each group.
- On Databricks and BigQuery, every statement now runs in UTC, the zone its SQL is written for,
  whatever the package's `timezone`. It ran in the default zone of the SQL warehouse, or of the
  BigQuery project or organization. Answers change only where someone set that default to another
  zone: a UTC package counted a `TIMESTAMP` clock on the days of that zone, and on BigQuery a
  package in another zone read a `DATETIME` clock as a time in it. The zone is an option of the
  Databricks session and of each BigQuery job, so no statement is added.
- In a package whose `timezone` is not UTC, `date_diff` between two columns now counts a timestamp
  with a zone on its day in the package's zone on every warehouse, as it did on DuckDB and
  PostgreSQL. Databricks and BigQuery counted days in UTC, ClickHouse in the server's zone, and
  Snowflake and Athena by the value's own offset. A plain timestamp and a date still count as
  stored. `date_diff` with `now()` is unchanged.
- On Snowflake, the engine's connections now set `WEEK_START` to 1. An account or a user with
  another first day of the week moved every period of `grain: week` and of
  `date_trunc('week', ...)`. The ADBC connection sets it with one statement as it opens.
- An executor passed as `connection=` keeps its own session. `docs/QUERY_CALL.md` now lists what it
  sets on each warehouse.
- The name of an `internal: true` definition is `not_defined` wherever a call writes it: as a group,
  in a condition, and in `conversion`, `count_distinct` and `avg(... per ...)` too. Under a
  `caller_view` the reply is the one an unused name gets; with none it says that the name is not
  defined for a call. A new name in `metrics` may be an internal definition's name.
- Cancelling a tool call no longer stops either MCP server, at whatever moment the cancellation
  arrives. A call cancelled while it waits for its turn is never run, and one cancelled while it
  runs is answered as cancelled. One that the server has not begun, or that already has its reply,
  is answered as usual, also when the client has not read the reply yet. The other calls keep their
  replies.
- On MotherDuck every statement reads the database the connection names. A call's were sent to the
  account's default database, so it failed when that one had no such table, and read the wrong
  table when it had. `check` and `profile` could read a table of the same name in any database of
  the account.
- The SQL a reply gives, on a run and on a dry run, now runs as it stands for a call with a
  `rank` or `dense_rank`, a `having` on it and `show`. It named two CTEs `result`, which
  warehouses refuse. The rows were right, but `export` of such a call failed, and so did the call
  itself in a package with a model named `result`.
- A call that reads two tables of members by `any()` no longer gets `This call cannot be built on
  this warehouse.` when the second one's model is named as the first with a number, as `tags` and
  `tags_2` are.
- On PostgreSQL, a check beside the answer that the server refuses no longer ends the ones after
  it: only its own field is null, as on DuckDB and ClickHouse. The later checks read the same
  snapshot as the answer. The connection still closes after a statement that is stopped or loses
  its server.
- On PostgreSQL, a package check whose statement the server refuses no longer costs a new
  connection for the next one.
- `warehouse_error.code` now holds PostgreSQL's SQLSTATE for an error met while rows are read, such
  as a text that is no number in a cast column. It was null.
- On PostgreSQL, a call that lists or groups by a `jsonb` column now returns the value's JSON
  text, as on DuckDB, where it failed with `unsupported Arrow type extension<arrow.json>`.
  `inet`, `cidr`, `macaddr` and `macaddr8` columns now return the text PostgreSQL casts them to,
  which for a single address holds its prefix length: `10.0.0.1/32`. This holds for `query`,
  `values` and `export`, and a filter takes the value as shown.
- A PostgreSQL column the engine still cannot return (an array, a range, a composite type) is
  refused with a message that names the column, what its type is, and the derived column to
  write: `cast(<column>, 'varchar')`. A `json` column, which PostgreSQL itself cannot group or
  sort, gets the same advice instead of the bare operator error.
- On PostgreSQL, a `money` column now comes back as a decimal, in the places of the database's
  currency: `5.00`. It came back as a whole number of cents, `500`, in `query`, `values`, `export`
  and the smallest or largest of a column. A result over a table with a `money` column that an
  earlier version returned should be read again.
- A sum of a `money` column is now answered with and without groups, its total too. With groups it
  lost every total of the call, and without groups the call failed. A sum of an `interval` column
  had the same fault.
- An average or a share of a `money` column, or a number compared or combined with one, is refused
  with a message that names the derived decimal column to write. It failed with PostgreSQL's own
  error.
- On PostgreSQL, an `oid` of 2147483648 or more no longer comes back as a negative number, a
  `regproc` column is refused with the derived column to write, where its number came back, and an
  empty `"char"` is an empty text.
- On PostgreSQL, `column_summaries` now holds the median of a `money` or an `oid` value column. It
  was null.
- A PostgreSQL statement over a table with a `money`, `oid` or `regproc` column first asks the
  server for the types of its result, without running it. No other statement costs more.
- The `snapshot_gaps` check needs far less time, memory and disk on a snapshot with many members and
  dates, since it no longer pairs every member with every date. The counts and the examples are the
  same.
- When a Snowflake connection mixes options of its two drivers, the refusal lists the options it
  can take. The list no longer has `statement_timeout_seconds`, which no connection takes:
  `timeout_s` sets how long a call may run.
- On Snowflake, a call through the standard connector now runs its session in the package's
  `timezone`, as the ADBC connection already did. It ran in the zone of the named profile, the user
  or the account, which is `America/Los_Angeles` unless someone changed it. Answers change for a
  `TIMESTAMP_LTZ` clock in a UTC package, which was cut into days, weeks and months in that zone,
  and in any package where a `date_diff` between two columns, or a cast to text, reads a
  `TIMESTAMP_LTZ`. No statement is added.
- On Snowflake, in a UTC package, a `TIMESTAMP_TZ` clock is now counted on its day in UTC. It was
  counted on the day of its own offset, while the window compared it in the session's zone, so a
  row could be inside the window and in a period outside it. The SQL of a UTC package changes for
  every clock: it is read as `CAST(CAST(x AS TIMESTAMP_LTZ) AS TIMESTAMP_NTZ)`, which leaves a
  `DATE` and a `TIMESTAMP_NTZ` as they are. The window still compares the bare column. The same
  holds for `date_diff` between two columns, for `valid:` dates, and for `check`.
- The count of unmatched rows no longer numbers rows with `ROW_NUMBER()` in a window with no order,
  which Snowflake and Databricks refuse (#688).
- The count of unmatched rows is faster and needs less memory on large tables, so fewer calls end
  in `memory_limit_exceeded` under a DuckDB `memory_limit`. The counts are the same.
- A call that reads both a chain such as `user.account` and an entity named `user_account` counts
  each step's unmatched rows on its own key. Before, one step was counted on the other's key.
- `unmatched` no longer reports `two_versions` for a dated table that has one version of the moment,
  in a call that also reads `any()`. It did where the table of members held a pair twice, or held
  one member at two times. Each different row of that table now meets the versions of its own
  moment, so `no_version` also counts a row that has a member with none.

### Security

- Under a caller's view, a column written in a formula, with or without its table, is now read
  against the names that view shows.
- Under a caller's view, an attribute hidden as `customer.tier`, or with its entity, gets the reply
  of one hidden by its bare name, in a call, in the columns a refusal knows and in the definition
  lines a reply shows. An unlisted `derived:` column that reads it is hidden with it.
- Under a `caller_view`, a call that names a hidden measure or metric is `not_permitted` whatever
  `time.clock` or condition stands beside it, and the dates an unknown `time.clock` lists are
  those the caller may use.
- Under a caller's view that hides the `every` clock of a `snapshot:` table, a measure of that
  table is `not_permitted` with either `hidden_as`, with a time or without, and when the call names
  another clock. A listing of the table is `not_permitted` too.
- Under a caller's view, an answer names the definitions the caller may use and those the call
  wrote. A column made by `any()` has its long form when the view hides no step of it, and is
  otherwise named as the call wrote it. `same_as_metric` is a metric the caller may use, or null.
- Under a caller's row conditions, a reply does not depend on the rows they hide. A value the
  package or the call computes is computed for the rows the caller may see, and
  `docs/QUERY_CALL.md` lists what row conditions do not hide. On ClickHouse the
  rows the caller may see are read first, in a step of their own (`WITH <table>_shown`).
- Under a caller's row conditions, each value that could fail to compute (a cast, arithmetic, a
  total, a clock read as a month) is computed before the answer, for every row the caller may see,
  whatever the call's window and other conditions. When one cannot be computed the call fails. The
  statement's purpose is `computed_values`, and a call with no such value sends none.
- Under a caller's row conditions, a join and a condition compare columns as the tables hold them. A
  call that joins by a computed key or by two keys of different types is `not_available`
  (`unsupported`) before a row is read, and so is a row condition on a `derived:` column.
- Under a caller's row conditions, a value beside a column is one that the column's type holds. A
  call is `not_available` (`unsupported`) before a row is read when a parameter of a row condition is
  of another type than its column, or does not fit it. The types are read in the `comparison_types`
  statement, which most calls under row conditions now send.
- Under a caller's row conditions, a literal is written as its column's own type (`code = '7'` on
  a text column). A call that writes another is `invalid_request` with the comparison to write,
  before a row is read. A call that compares a column with a literal can send one more statement,
  which reads types and no rows.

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
