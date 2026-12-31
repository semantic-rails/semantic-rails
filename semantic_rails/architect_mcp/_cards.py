"""The Architect's `guide` cards: one start card and seven topic cards.

Docs come in layers through one tool: the start card is at most 1,500 characters and each topic
card at most 4,000. The cards teach the package files, the one-line grammar, and the keys, links
and routes. Every YAML example is a whole package file, written as Pigeon
writes it, so each one loads beside Pigeon's own files; every JSON example is a whole call that
Pigeon answers. `tools/check_agent_surfaces.py` loads and runs them all.

The topic `keywords` is the page "Keywords and grammar": one line
of meaning and one example, a whole line of a package file or a call inside a fenced block, for
each of `per`, `previous`, `rolling`, `ytd` / `qtd` / `mtd`, `share`, `running`, `conversion`,
`for ... over ...`, `any()` and `allow:`. No example uses a name or a value of any other dataset:
the names are Pigeon's, or belong to no test data.
"""

from __future__ import annotations

START = """\
A package is one folder of YAML files:
  package.yml        warehouse, schema, connection, time settings
  graph.yml          entities, the links between them, routes
  models/<name>.yml  one warehouse table: keys, clocks, dimensions, measures
  metrics/*.yml      formulas over measures
No SQL anywhere: every definition is one line of a small grammar.

After create_project:
1. list_tables(keys_only=true) inventories the schema. profile_table clarifies keys and grain.
2. Group plausible keys across the entire inventory by business entity. Include lookups, foreign-only and multi-key tables. Keep roles separate and tuple order consistent.
3. Test with solve_links(entities={"order":["orders.(shop + id)","items.(shop + order_id)"]}). Review pair counts, fanout and orphans. For duplicate lookups verify a distinct: projection that holds every lookup attribute. Preserve raw measures.
4. write_files with whole YAML files, then check with project alone. For remaining gaps inspect untested tables, repeat solve_links on plausible keys, review competing routes, write approved links and check again. Never infer identity from names or force unrelated links.
5. Smoke-test with query, including totals and groups with no children. dry_run shows SQL.

project is the package folder, relative to the workspace.
Topics: guide("files"), guide("models"), guide("graph"), guide("metrics"), guide("keywords") \
(every keyword with an example), guide("check"), guide("query")."""

FILES = """\
package.yml takes these keys and no other:

```yaml
# package.yml
package: pigeon
warehouse: duckdb
schema: pigeon
timezone: UTC
week_start: monday
fill:
  empty_periods: none
  snapshot_gaps: none
```

- warehouse: duckdb, snowflake, postgres, bigquery, databricks, motherduck, ducklake, athena or \
clickhouse.
- schema: where a table: with no dots is read; it may be catalog.schema.
- connection: the options that are not secret. A secret is never a value: name the environment \
variable that holds it, password_env: PG_PASSWORD. DuckDB takes path, relative to the package \
folder, or path_env, a variable read when a call connects. PostgreSQL takes host, host_env, hostaddr, port, database, user, user_env, password_env, \
password_file, sslmode, connect_timeout_seconds and read_timeout_seconds; database has no _env \
form (database_env is unknown_key). A host that is not a socket folder needs user or user_env.
- timezone (default UTC) and week_start (monday or sunday) set days, weeks and "now".
- fill.empty_periods: none or zero, for periods with no rows; a call may ask for the other.
- fill.snapshot_gaps: none or carry_forward, for a snapshot member with no row on a closing day.

```yaml
# package.yml
package: pigeon
warehouse: postgres
schema: pigeon
connection:
  host_env: PIGEON_PG_HOST
  database: pigeon
  user_env: PIGEON_PG_USER
  password_env: PIGEON_PG_PASSWORD
```

Any other file in the folder is the error file_not_read: no policies.yml, segments, examples or \
caveats.yml. A tests/ folder is noted and not read. The revision is a hash of the definitions; \
comments, formatting and connection do not change it."""

MODELS = """\
A model file describes one table. Its name is the file's name. Two model files may read one \
table for different purposes, such as version history and event counts.

```yaml
# models/accounts.yml
table: accounts
keys:
  account_id: primary account
  owner_user_id: foreign user as owner
  billing_user_id: foreign user as billing
clocks: [created_at]
dimensions: [account_name, plan, region]
measures:
  accounts: count()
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

keys: `<column>: <kind> <entity>[ as <role>]`. primary: one row per member, the entity's member \
list (one table per entity). unique: at most one row per member. foreign: any number. A role names \
a second key of one entity (owner, billing). Several columns: `currency + rate_date: primary rate`.

Model-level `unique: [store_id, order_id]` lists the columns that identify a row. It adds no \
entity or link. Omit it when a primary key already identifies rows or the grain is unknown.

`distinct: [order_id, fee]` keeps each pair once. List all physical inputs. Lookup models only, \
without measures, valid, snapshot or rollups. Give the lookup every column with one value per key, \
not just the key and a name: one left on a sibling model with only foreign keys belongs to no \
entity. Keep the sibling for row measures. check's key_unique fails if a column varies per key.

clocks: the time columns. With more than one, a measure pins its own: `count() by paid_at`.
dimensions: the columns a call may split or filter by. A column keeps the warehouse's spelling.

A measure line: count(), count_distinct(<entity or dimension>), sum(x), avg(x), min(x), max(x), \
median(x), percentile(x, 0.9); then optional `where <condition>`, `by <clock>`, `as <unit>` \
(usd, percent, ratio, count, number), in that order. x is a column, a number, or +, -, *, / and \
calls such as coalesce(a, 0), if(cond, a, b), cast(x, 'double').
A call may take min and max of a dimension, never its sum or avg: give each amount, year, \
capacity or rank sum or avg measures where they mean something.

description: one line. Where tables overlap, say what a row is, how fresh and complete the table \
is, and which one to use first.

The long form: `is: <line>` with description, internal: true (a helper no call may \
name) and allow: [...] (narrows the operations; leaving out sum makes it not additive). On a \
sum, last or first measure, empty: zero reads 0 where no row matched (a balance and a sum that \
may not be added up read blank otherwise); rows whose values are all blank still read blank.

```yaml
# models/credit_balances_daily.yml
table: credit_balances_daily
keys:
  account_id: foreign account
clocks: [balance_date]
snapshot: {of: account, every: balance_date}
measures:
  credit_balance: last(balance_usd) as usd
```

snapshot: one row per member per date. Its measures are last(col), first(col) or \
count_distinct(...); a sum or avg of a balance is an error. valid: [valid_from, valid_to] marks \
versioned rows. snapshot.of needs a single-column key. Grouping a balance by its member can show \
rows its own where excludes, with a blank or empty: zero balance.

Look at the sampled text of dimensions and keys for a prefix or other noise (such as EU-).
derived: names a cleaned column, one line each, that a key line, a dimension or a measure may \
use as a column of the table:

```yaml
# models/accounts.yml
table: accounts
derived:
  region_code: if(region starts_with 'EU-', substr(region, 4), region)
  signup_month: date_trunc('month', created_at)
keys:
  account_id: primary account
clocks: [created_at]
dimensions: [account_name, plan, region, region_code, signup_month]
measures:
  accounts: count()
```

A key in another format is cleaned the same way: guide("graph")."""

GRAPH = """\
graph.yml names the entities, the links between them, and the routes.

```yaml
# graph.yml
entities: [account, user, campaign]
links:
  user -> account:
  campaign -> account: campaigns.yml
routes:
  email_sends -> account: through user
```

- entities: a list, or a map for an option: `customer_account: {disallowed_names: [caid]}`.
- `a -> b:` means each a has one b. A model holds a as primary or unique and b as foreign \
(many to one) or unique (one to one). `a ->? b:` allows a missing b.
- `a <-> b:` is a membership bridge. A model holds foreign keys of both. Use only with any(), in by or for.
- Declare each link once. Exactly one model with both plain keys allows inference. Select a \
source with `user -> account: users.yml` when several qualify. \
Role keys never supply a link. The long form takes `model` and an optional `description`.
- A table reaches an entity by its own key, or along links from the many side to the one side. \
When a model reaches one entity by two ways, a route line names the one the business means: \
`email_sends -> account: through user`. A role is chosen with `as`: `accounts -> user: as owner`.
- A crosswalk table may still hold each a once. Compare solve_links' pair counts first: if so, key \
a as unique (or primary), b as foreign, and write `a -> b:`, which groups without any(). Write \
`a <-> b:` only when both sides repeat.
- A metric whose reading has two ways and no route does not load (route_needed); the error names \
the lines to choose from. check's route_divergence shows how often the two ways disagree.

A key may be written in another format than the member table's: a prefix, padding, or several \
columns in one text. Probe the raw column with check(project, models=["invoices"], \
source_column="account_ref", suggest_links=true); source_column takes a column of the table, not a \
derived name. If few rows match, compare both sides in profile_table, build the member's format \
under derived: with concat, substr, trim or if, and key the derived name. key_orphans then counts \
what is still unmatched.

```yaml
# models/invoices.yml
table: invoices
derived:
  account_key: if(account_ref starts_with 'ACC-', substr(account_ref, 5), account_ref)
keys:
  account_key: foreign account
clocks: [issued_at]
measures:
  invoices: count()
```"""

METRICS = """\
A metric is a formula over measures and other metrics, one line or a long form. A file in \
metrics/ holds only metrics, with no header.

```yaml
# metrics/emails.yml
delivery_rate: emails_delivered / emails_sent as percent
```

```yaml
# metrics/balances.yml
avg_account_balance: avg(credit_balance per account)
avg_daily_balance:
  is: avg(credit_balance per day)
  description: The average day's total credit balance across all accounts.
```

- Names in a formula are measures or metrics, never columns.
- as percent is a label for display; the value stays a fraction (0.5, not 50).
- `m where <condition>` adds a row condition to one measure.
- Statistics: sum, avg, min, max, median of a measure, per an entity, a role or a grain (day, \
week, month, quarter, year): avg(credit_balance per account). percentile(m per account, 0.9).
- Time: ytd(m), qtd(m), mtd(m), previous(m), previous(m, 1 year), running(m), \
rolling(m, 7 days), share(m), share(m across <by column>).
- conversion(base, converted per user + account, within 7 days): both event counts on tables with a \
primary key. Match one name or several joined by +. The converted event may occur at the base \
event time and must precede that time plus seven days.
- Long form keys: is, description, internal, for: [account with sms_sent > 1 over window].
- Which operations a measure allows follows from its function (a count may be summed over time; \
a snapshot may not); catalog lists them as allows. A refusal names the allowed form."""

CHECK = """\
check tests what the files claim against today's rows. Each item points at the line that makes \
the claim; fail means numbers can be wrong, warn means a reply will count the rows apart.

- columns_exist: every table and column the files name exists (and no derived name shadows one).
- key_types: each key column has the type of its entity's primary key column.
- key_unique: a primary or unique key has one row per key; fail with up to 3 repeated keys.
- link_orphans and key_orphans: keys that the member table lacks (orphans) and blank keys; \
key_orphans shows orphan values beside member key values, so a prefix such as ACC- shows.
- route_divergence: when a model reaches an entity two ways, how many rows land on different \
members; warn when they disagree and no route picks one.
- snapshot_grain: one row per member per date. snapshot_gaps: members missing between their first \
and last date, and on each month's closing day.
- valid_overlaps: two versions of one key valid at once.
- load_dates: with loads: in package.yml, that table has one row per table name with usable days (from on or before through, through not after today); warn when a model holds rows outside them.

The file checks come first. Their note stranded_sibling_dimensions names dimensions of a model \
with no primary or unique key whose table another model keys. Move those with one value per key to \
the keyed model, in dimensions and distinct, and run key_unique. Leave those that change by row.

Parameters: only (check names), models (model names), full (read whole tables above max_rows), \
counts_only (no values), max_rows. A table above max_rows is sampled: uniqueness is then not \
measured. Read the reason for each “not measured” item. If an entity only appears as foreign keys,
leave its primary model absent. Its IDs still support grouping.
Without a connection in package.yml only the file checks run.
By default check probes isolated or entityless models. Set suggest_links to false to skip, or true for a broader search. Restrict probes with models and source_column.
Review target entities and match counts alongside isolated and entityless models. Use suggestion_offset for more.

Read profile_table first: its short value lists and smallest and largest text values show a key \
mismatch before the line is written. Then write the key line, then check it."""

QUERY = """\
query sends one call, as the Query server takes it:

```json
{"metrics": ["emails_sent", {"per_account": "emails_sent / sending_accounts"}],
 "by": ["account.plan"],
 "where": ["status = 'delivered'"],
 "for": ["account with sms_sent > 1 over window"],
 "having": ["emails_sent > 100"],
 "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
 "order": ["emails_sent desc"], "limit": 50, "offset": 0, "dry_run": false}
```

- metrics: names, or {"new_name": "formula"} to compose one. A formula may name a new_name \
given earlier in the list, read as if written out; a new_name is never a measure's or metric's name.
- a formula reads measures, not columns: sum(price) of a dimension is refused, so define the \
measure. Only count_distinct(<dimension>), min(<dimension>) and max(<dimension>) need none: beside a \
measure of the same table, or by a way, max(customer.tier).
- metrics left out or [], with by: the distinct values of by, verdict defined (an entity alone: its \
keys). Use distinct: false for repeated observations from one anchor. where and for filter listings.
- include_empty: true with by adds the members of by's entity that no counted row names: counts \
and sums read 0, averages blank. It needs that entity's primary table, and with a grain fill zero. \
A where on the member narrows the list; one on the counted rows does not.
- order: sort by a reachable attribute or governed measure without adding an output column.
- at(m, key) attaches a parent value, at(m) the overall value. With at() values only, the groups are the rows a listing of by reads.
- rank(m desc) and dense_rank(m desc) follow ordinary having filters. having on a rank keeps ties.
- show lists output columns in order and preserves each grouped or listed row, so a key that is in \
by only to keep two members of one name apart can be left out.
- by: an entity (account), a dimension (status), entity.attribute (account.plan), a prefix that \
picks the way (campaign.account.plan), a role (owner.country), any(user).country.
- where compares rows, for filters entities, having compares result columns. A word on the
right names a column (credits_used > credit_limit). Quote a text value (status = 'active'). \
contains, starts_with and ends_with ignore letter case; there is no like or ilike.
- time: from and to are periods, both included (2026, 2026-Q1, 2026-06, 2026-06-30); grain day \
to year; clock; fill none or zero; now. The period column takes the grain’s name, such as month.
- dry_run: true returns the SQL and the verdict, and runs nothing.
- include, beside the call: ["definitions", "lineage", "sql"] adds those sections to the text.

A listing, and a ratio built on a column composed before it:

```json
{"by": ["account.plan", "user.country"], "where": ["account.plan = 'pro'"]}
```

```json
{"metrics": ["emails_sent", {"bounced": "emails_sent where status = 'bounced'"},
             {"bounce_rate": "bounced / emails_sent"}],
 "by": ["account.plan"], "order": ["bounce_rate desc"]}
```

The reply's verdict: defined, composed, not_available (with the reason and what to send \
instead), more_than_one_meaning (the readings to choose from), invalid_request (each fault, \
where, and the fix), failed (the warehouse's own error, with the SQL)."""

KEYWORDS = """\
Keywords and grammar

Each keyword: what it means, then an example as a file or a call writes it. Pigeon's measures.

```yaml
# metrics/keywords.yml
busiest_day: max(emails_sent per day)
emails_last_month: previous(emails_sent)
emails_week: rolling(emails_sent, 7 days)
emails_ytd: ytd(emails_sent)
plan_share: share(emails_sent across account.plan)
emails_to_date: running(emails_sent)
account_to_user: conversion(accounts, users per account, within 7 days)
texters_emails:
  is: emails_sent
  for: [account with sms_sent > 1 over window]
```

- per: what a statistic (sum, avg, min, max, median, percentile) runs over: an entity, a role or \
a grain. busiest_day is the most emails sent on one day.
- previous: the value one period of the call's grain earlier; previous(m, 1 year) a year earlier.
- rolling: the sum over the trailing n units (day to year), ending with each period.
- ytd / qtd / mtd: the running total within each year, quarter or month.
- share: each group’s fraction of the period total. Across one by column holds the others fixed.
where restricts the denominator. having hides groups after their shares are computed.
- running: the running total from the window's first day; add over all time to start at the \
first row.
- conversion: the fraction of base events with a converted event in the window matching every \
name after per, such as per user + account.
- for ... over: keep the members whose measure passes the test; over window, over all time or \
over a period sets where that measure is counted. A date means one day. Even over all time,
a measure on a multi-clock model needs a clock pin or time.clock.

A call groups by an attribute of any one of many members with any():

```json
{"metrics": ["accounts"], "by": ["any(user).country"]}
```

- any(): group by an attribute reached through the many side; an account counts once in each \
country one of its users holds.
- in for, account with any(user).country = 'US' keeps the accounts with such a user, each once, and \
account with not any(user where ...) those with none. No measure is needed. A call only, never a \
metric's for:.

A measure's long form narrows its operations with allow:

```yaml
# models/sms_sends.yml
table: sms_sends
keys:
  account_id: foreign account
clocks: [sent_at]
dimensions: [segments]
measures:
  sms_sent: count()
  sms_cost:
    is: sum(cost_usd) as usd
    allow: [sum, avg, previous]
```

- allow: the operations kept, from sum, avg, min, max, median, percentile, previous, ytd, qtd, \
mtd, running, rolling, share, conversion; it never adds one the class refuses.

Every refusal names the form that is allowed instead."""

TOPICS: dict[str, str] = {
    "files": FILES,
    "models": MODELS,
    "graph": GRAPH,
    "metrics": METRICS,
    "keywords": KEYWORDS,
    "check": CHECK,
    "query": QUERY,
}
