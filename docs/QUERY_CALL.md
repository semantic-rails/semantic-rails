# The query call

A call is one JSON object. Every filter in it is a string in the package's own one-line grammar
(see [writing a package](PACKAGE_AUTHORING.md#the-one-line-grammar)), never an object tree, and a
call names no table and no SQL. The examples use Pigeon, the package in
[`examples/pigeon`](../examples/pigeon).

```json
{"metrics": ["emails_sent", {"emails_per_account": "emails_sent / sending_accounts"}],
 "by": ["account.plan"], "where": ["campaign.channel = 'newsletter'"],
 "for": ["account with sms_sent > 1 over window"], "having": ["emails_sent > 100"],
 "time": {"from": "2026-01", "to": "2026-06", "grain": "month",
          "clock": "sent_at", "fill": "zero", "now": "2026-07-01T00:00:00Z"},
 "order": ["emails_sent desc"], "limit": 50, "offset": 0, "dry_run": false}
```

Contents: [where a call is sent](#where-a-call-is-sent), [the keys](#the-keys), [metrics](#metrics),
[compositions that build on each other](#compositions-that-build-on-each-other),
[by](#by), [listings with no metric](#listings-with-no-metric), [where](#where), [for](#for),
[time](#time), [the arguments of query()](#the-arguments-of-query-beside-the-call),
[what comes back](#what-comes-back), [what is refused](#what-is-refused),
[catalog and values](#catalog-and-values).

## Where a call is sent

The same object goes to `query(package, call, ...)` (a `dict` or JSON text), to `semantic-rails
query --query-json '<call>'` (or `@call.json`), and to the `query` tool of the Query MCP server and
of the Architect server (beside `project`).

## The keys

The engine accepts the following call keys and the six keys of `time`.

| Key | Says |
|---|---|
| `metrics` | what to compute: names and `{"name": "formula"}` objects; left out or `[]`, the call lists its `by` values |
| `by` | how to split it |
| `where` | which rows count, before counting; entries joined by `and` |
| `for` | which entities count, by a measure; each entry tested apart |
| `having` | which result rows show, by result column names; joined by `and`; an operation there (`avg(sms_cost) > 5`) is refused: compose it in `metrics`; the period's column (set `time`) and a column made by `any()` are not compared |
| `time` | an object: the window, the grain, the clock, empty periods, now |
| `order` | a result column, a reachable attribute or a governed measure or metric, followed by `asc` or `desc` (`asc` if left out); with none, the grouping columns' order, the period first; text sorts by code point everywhere |
| `limit`, `offset` | rows in this page (at least 1; default 50), rows skipped before it (default 0) |
| `distinct` | listings default to `true`; use `false` to return one row per anchor observation |
| `include_empty` | `true` or `false` (default): also list the groups that no counted row falls in ([below](#groups-with-no-rows)) |
| `dry_run` | `true` or `false` (default): compile and describe, run nothing |

Every key but `time`, `limit`, `offset`, `distinct`, `include_empty` and `dry_run` takes a list of strings (`metrics` objects
too); a list holding one string sends one entry. There is no `routes` key: a prefix in
`by` or `where` chooses the way (`campaign.account.plan`). `connection`, `timeout_s`, `query_tag`
and `caller_view` are arguments of `query()`, never keys of the call.

Each page runs the call again; nothing is kept between calls. A reply is never refused for its
size: it gives `rows_total` and `next_offset`. When another page exists, `render_text` warns
that the row limit clipped this page. The default order returns older periods first, so use
`next_offset` to reach the newest periods or request descending period order. A dry run (`"dry_run": true`, or `dry_run=True` on
`query()`) reads the call, chooses the ways, builds the SQL and makes no warehouse call; it returns
the same typed result with `rows` and every field that needs the warehouse null, the reason in
`null_reasons`, and its text prints the SQL. A refusal needing no data is the same either way.
PostgreSQL has no `MIN` or `MAX` of a boolean: a run that meets one writes the call again, so its
SQL differs from the dry run's there.

## metrics

| Entry | Means |
|---|---|
| a defined name | a measure or a metric, by its own name, with no table or package prefix: `"emails_sent"`; an `internal: true` name is `not_defined` |
| a composition | `{"emails_per_account": "emails_sent / sending_accounts"}`: a new column's name and any formula of a metric file over defined names and the new names given before it (below), marked `composed`; a form the measure does not allow says what is allowed instead |
| a distinct count | `{"statuses": "count_distinct(status)"}`: of a dimension, an entity, a role or a chain, on the table of the call's other measures (none, or more than one table: `not_available`, `unsupported`); never added up across groups or periods |
| a least or greatest value | `{"newest_plan": "max(account.plan)"}`: `min` or `max` of a dimension or an attribute, by the ways and on the rows a distinct count of it reads ([below](#the-least-and-the-greatest-value-of-a-dimension)) |

Every result column has its own name. A call with no metric lists the values of its `by` entries
([below](#listings-with-no-metric)); a call with neither a metric nor a `by` entry is
`invalid_request` at `metrics`.

With `by: ["account.plan"]`, `share(emails_sent across account.plan)` gives each plan’s fraction
of the total for its period. Other grouping keys stay fixed. A `where` on plan limits the rows
in the denominator. A `having` on the computed share hides result rows afterward, so the visible
shares may sum to less than one. At day grain, `rolling(emails_sent, 7 days)` sums each trailing
seven-day window, and `running(emails_sent)` accumulates from the window start.

For a delivery rate of 1 out of 1 on Monday and 1 out of 9 on Tuesday,
`rolling(delivery_rate, 2 days)` at day grain gives 20% on Tuesday (2 out of 10).
For an equal-weight average of the two daily rates, ask for `avg(delivery_rate per day)`
over those two days without a time grain. The result is 55.56%. Days with an undefined
rate drop out of that average.

In a call composition, `at(emails_sent, account.plan)` computes the measure independently at
the named grouping. Use `at(emails_sent)` for the grand total. Each grouping argument must
occur in `by`. Both reads use the call’s row filters and entity cohorts. A blank grouping key
matches its own parent group. For example, `emails_sent / at(emails_sent)` divides each group
by the eligible total before `having`, sorting and paging. A zero or blank denominator gives null.
A group with no rows at the parent grouping reads what the measure reads over no rows: 0 for a
count or a sum that may be added up, as the same measure beside it would.
This also works for a distinct count or a measure split across overlapping memberships.
When every value comes from `at()`, the groups are the rows a listing of the same `by`, `where`
and `for` reads ([below](#listings-with-no-metric)), under the same caller view. Two depots in
one region that serve the same customer each show a regional distinct-customer count of one.
Entries more than one table could list are refused as a listing's are: name a metric to say
which rows are meant.

Use `rank(emails_sent desc)` or `dense_rank(emails_sent desc)` to rank groups. Ties receive the same rank.
Only `rank` leaves a gap after a tie. Blank values rank last in either direction.
`having` filters ordinary columns before ranking and rank aliases afterward. Use `"having": ["r = 1"]` to keep every winner.
A comparison may read two ordinary result columns (`revenue > budget`) or two rank aliases
(`r1 < r2`). Mixing stages in one comparison (`r > orders`) gives `invalid_request`.
An `and` inside one entry is staged the same way; an `or` or a `not` over both kinds is refused.
`show` lists output columns in display order. Grouping, sorting, paging, and repeated rows are preserved.

### The least and the greatest value of a dimension

`min(<name>)` and `max(<name>)` read a dimension or an attribute that no measure is defined on:

```json
{"metrics": ["emails_sent", {"first_country": "min(user.country)"},
             {"last_status": "max(status)"}],
 "by": ["account.plan"]}
```

The name and the rows are those of a `count_distinct` of the same name. A bare name (`status`) is a
dimension of the one table the call's other measures count. An attribute with its entity or a chain
(`account.plan`) is looked up from the rows those measures count, one row each, so nothing is
counted twice; asked with no other measure, it is read from the entity's own table. A dated
attribute is read at each row's own moment, and a snapshot table on its closing day.

- Texts compare by code point, as they sort; a time with a zone by its moment; `false` is less than
  `true`. A blank value is passed over.
- Over no rows, or rows whose every value is blank, the answer is blank, never `0`, `fill: zero`
  included. A period outside the covered days is blank too.
- The column is `composed`, and `may_be_added_up` is false across groups and across periods.
- A caller's row conditions hold on the counted table and on every table looked up.
- `sum`, `avg`, `median` and `percentile` of a dimension stay `raw_column`: define the measure. So
  do `min` and `max` of a clock, of a key and of a column no line lists.
- A name a measure or a metric has is that definition: `max(revenue)` is a statistic of its rows.
- A condition inside the brackets is `invalid_request`: write it in `where`.

Arithmetic takes a number only. A statistic of one is taken over periods
(`avg(max(product.price) per month)`), never over the rows again.

## Compositions that build on each other

A formula in `metrics` may name a new name given earlier in the same list. It is read as if that
composition were written out in its place, so every rule of a formula holds on the whole (no raw
column, no statistic over a statistic, the forms each measure allows, the ways, a caller's view),
and the column is `composed`. A filter on a new name is carried onto every measure under it. Every
entry is still a result column, and `order` and `having` name a new name as they name any column.

```json
{"metrics": ["emails_sent", {"bounced": "emails_sent where status = 'bounced'"},
             {"pro_bounce_rate": "(bounced where account.plan = 'pro') / emails_sent"}],
 "by": ["campaign.channel"], "having": ["pro_bounce_rate > 0.01"]}
```

In the reply, `composed_columns` gives each column's `expr` written out over defined names only,
which can be sent again as one composition: here `(emails_sent where account.plan = 'pro' and
status = 'bounced') / emails_sent`. Its `base_definitions` are the definitions under it.

A new name that repeats a name given before it in `metrics` is refused as a repeated column; it is
never read as a new formula for that name. A new name that is a measure's or a metric's name is
`invalid_request` too (`<name> is the name of a definition.`). The measures and metrics are those
`catalog` lists, under a `caller_view` for that caller, and any other name is free, an `internal`
one among them. A new name that `graph.yml` lists under an entity's `disallowed_names` is
`not_available`, `forbidden_by_rule`, with an `instead` to choose another name. A new name may be an
entity's or a dimension's name. Whatever its name, the column is marked `composed`, with its formula
in `composed_columns`.

Each of these is `invalid_request` at `metrics[i]`, the entry at fault:

```text
[{"a": "a + emails_sent"}]                     a names itself
[{"r": "m / 2"}, {"m": "emails_sent"}]         r names m, which metrics gives later
[{"u": "count_distinct(account)"},
 {"f": "u where status = 'bounced'"}]          a filter on u cannot reach count_distinct or conversion
[{"k": "100"},
 {"f": "k where status = 'bounced'"}]          a filter on k has nothing to filter: k names no
                                               measure or metric
compositions past 2,000 terms in all           with <name>, the compositions of this call hold
                                               more than 2,000 terms in all, written out
```

A loop always names a column given later, so the second line refuses it. A composition that names
itself is found once the package is read, as the definition fault above is; a fault in the call's
form (a `limit` below 1, a name given later) is found first and comes back alone. When its name is
a measure's or a metric's, it gets the definition fault instead of the first line. The 2,000 terms
are counted over the compositions of the call that name an earlier one, each written out; the
first entry that takes the total past 2,000 is refused, and only it. A chain that nests deeper than
the grammar allows, or whose written-out `expr` would nest more than 24 brackets (more than a text
sent in a call may), is refused as `<name> nests too deep`.

An earlier new name is read in a formula only, never inside a condition or inside
`conversion(...)`: there it is `not_available`, `not_defined`, so write the measure by its own name.

## by

An entity (`account`, its key); a dimension of the counted table by its own name (`status`, a
derived one too); an attribute by the default way (`account.plan`), by a prefix that chooses the way
(`campaign.account.plan`) or through a role (`owner.country`); or `any(user).country`, an attribute
of any one of many members: an account counts once in each country one of its users holds. When the
table that says who is a member is dated (`valid:`), the members are those of now (`time.now` when
the call sends it), whenever the counted rows happened, and the reply says `as of now`. Several
versions that hold now with one country are one country, and an account that no version names now
has no member. Such a table with a clock of its own is `not_available`, `unsupported`. The time
grain is `time.grain`, never in `by`.

A measure of a dated table (one with `valid:`, not a snapshot table) counts every version of its
rows. An entry that reads the table's entity back from those rows (`customer.level`, counted from
the table of customer levels) would read each row's own version, not the entity at the moment the
reply states, so it is `not_available`, `unsupported`. The message names that moment (`as of now`;
`as of each period's closing day` under a grain; `as of each row's <clock>` for a chain past a
link the row holds) and what each row holds instead: the column by its own name (`level`), or the
chain from the next step, which the row holds (`store.city` for `customer.store.city`). Beside a
measure of another table that the call groups or filters by the same entry, it says to ask the
dated table's measure in a call of its own, or, when that measure is `internal: true` and no call
may ask it, says so and offers nothing. A `for` entry's own measure reads the entry's `where`
alone, so there the message says to write the held name, which answers when written in the `for`
entry. When a package metric's or measure's own text reads the entry, it names that definition,
whose author writes the held name there (an internal definition is not named). Read through
another table (`customer.tier`, or a second dated table of customers) the entity is read as for
any other measure. A snapshot table with `valid:` is read on each period's closing day and is not
refused this way.

## Listings with no metric

With `metrics` left out or `[]` and at least one `by` entry, the call lists the distinct values of
its `by` entries by default, with one output column per entry. An entity alone (`account`) lists
its keys from the entity's own table. `where`, `for`, `order`, `limit` and `offset` work
as in a grouped answer, with `rows_total` and `next_offset`; with no `order` every column is
ascending, and a blank value (an account with no plan, a user with no account) comes last.

```json
{"by": ["account.plan", "user.country"], "where": ["account.plan = 'pro'"],
 "order": ["user.country desc"], "limit": 20}
```

A sort key can be omitted from the output. A governed measure sorts groups at their displayed
grain. A displayed group with no matching measure row has a null sort key and sorts last.
With several eligible values of an unprojected attribute, ascending order uses the least
non-null value in each group and descending order uses the greatest. Ties use the grouping keys.
With `distinct: false`, each eligible anchor row contributes one observation, including repeated
values. Every lookup must be to one row. Projected or sort-only metrics, `any()`, ambiguous
anchors and dated lookups that could match overlapping versions are refused.

The rows come from one table, the anchor. The candidates are the tables that hold what the call
names: an entity's own table, each table holding a role, each table listing a bare dimension. A
candidate could list the call when every name in `by` and `where` reads from it along declared
links, each to one row, or when the only thing in the way is a name it reaches more than one way.
When exactly one candidate could list the call and it reads everything, it is the anchor: here
`users`, since each user has one account. When that one candidate reaches a name two ways and the
package names no route, the reply is `more_than_one_meaning`, with one option for each way that
would answer, and the options give different rows. When more than one candidate could list the
call (a dimension two tables hold, or a table that could answer once a way is chosen beside one
that answers now), the call is `not_available`, `unsupported`: the entries can be listed from
more than one set of rows, so name a metric to say which rows are meant. Each `routing` entry of
a listing has `measure: ""`.

A listing counts nothing and takes no window, so `time`, `having` and `any()` in `by` are
`not_available`, `unsupported`, each with an `instead` (for `having`: write the condition in
`where`). As for a metric, names no table reaches are `no_route`. An entity alone is `unsupported`
when no table lists its members: name a measure that counts it.

```json
{"by": ["campaign.channel", "user.country"]}
```

This one is `no_route`: a campaign's table reaches its account, never a user, and links are never
read backwards; the reply offers `owner.country` and `billing.country`.

Take a measure of the anchor that pins no clock, in a call with no `time`. A listing reads an
attribute of a dated table (one with `valid:`) at the moment that measure would read it: with one
clock on the anchor, at each row's own clock; with none, as of now. A listing of a snapshot table
(one with `snapshot:`) lists every day's rows, so it too reads a dated table at each row's own day,
not at a period's closing day. Any other anchor that lists the members of an entity (its primary
table, or a side table keyed on it) reads that entity's attributes as of now, as the measure does,
clock or not. With several clocks, the listing answers when nothing it reads is dated by a clock;
when something is, it is `not_available`, `unsupported`, naming that entry, since nothing in a
listing says which clock: name a metric and `time.clock`.

When the anchor is itself a dated table, each of its rows is one version over time. A column of
those rows, listed by its own name, lists every version's value. An entry that reads the anchor's
entity back from those same rows (the level of a customer, listed from the table of customer
levels) is `not_available`, `unsupported`, as it is in a count of the same rows, and names what
each row holds instead: the column by its own name (`level` for `customer.level`), or the chain
from the next step, which the row holds (`store.city` for `customer.store.city`).

When a listing reads a dated table, `time.measures` holds one entry for it, with `measure: ""`, its
`clock`, `clock_set_by` and `moments`; when it reads none, `time.measures` is `[]`. The text says
`<entry> read as of each row's <clock>.` or `<entry> read as of now.`, and `The rows listed are
dated by <clock>.` when a clock is set (none is when the anchor has no clock, or several). When the
caller's view hides the clock, the text says neither line that names it.

When both answer, a listing holds exactly the groups a count of the anchor's rows, split and
filtered the same way, shows, as long as that count's measure pins no clock and the anchor is not
a snapshot table. A row whose `where` reads a name through a link with no row to read (a user with
no account) is left out, as it is from that count. The count reports such rows under `unmatched`;
a listing's `unmatched` is always `[]`, so send the count to see how many were left out.

Under a caller's view a listing is refused, `not_permitted`, whenever a count of the anchor's rows
would be refused for its `by`, its `where` or the view's row conditions. A listing with no anchor is
judged on each candidate that could list it; when the view refuses them all, it is refused with the
cause of the candidate whose model name sorts first, and offers no way the view would refuse. When
the view refuses a listing for a row condition on an entity it also hides, the message is `A listing
by <entries> is not available to you.` and the fix `List other entries, or ask for a metric.`, with
`names` the `by` entries.

## where

Row conditions in the grammar's condition form, on the names `by` takes, with the same prefixes:
`"not campaign.campaign_name starts_with 'test'"`. `not`, `!=`
and `not in` keep blank values unless the condition adds `and <name> is not null`.
Compare two columns with `=`, `!=`, `<`, `<=`, `>` or `>=`, for example
`"shipped_at > order.promised_at"`. Each name follows its own route from the rows being filtered.
`a != b` keeps rows with either or both values blank. Equality and ordered comparisons require
both values to be present. If a required lookup has no matching member, the filter excludes the row even for
`!=`. A measure reports the untested row under `unmatched`. Quote a text value, as in
`state = 'active'`. Without quotes, `active` names another column. A text column of numbers takes
quotes too: `frame_size < '56'`. A literal of another type is sent as written, because
warehouses differ in which ones they cast. When DuckDB, PostgreSQL or ClickHouse refuses it, the
reply is `invalid_request` with the column, its type and the literal to write. `dry_run` sends
nothing, so it does not find this. Under a caller's row conditions a literal is always [written as
its column's own type](#what-row-conditions-do-not-hide).
`IS NULL` and `IS NOT NULL` accept any capitalization in `where` and `having`.

**Where the condition sits decides which groups are listed.** A call's `where` drops rows before
anything is grouped, so a group none of whose rows pass is not in the answer: there is no row to
read `0` or blank. A `where` on one column (`{"bounced": "emails_sent where status = 'bounced'"}`,
or one written in the measure's own line) filters that column only. Beside another column, every
group the other column has rows in is still listed, and the filtered one reads there what it
reads where no row matched; alone in the call, it lists only the groups it has rows in.

**`0` or blank where no row matched.** With no `by`, a call always returns one row, whatever its
`where` leaves. In that row, in a group listed for another column, and in a period `fill: zero`
adds, a count, a distinct count and a sum that may be added up read `0`. A statistic, a snapshot
balance and a sum that may not be added up read blank, unless the package sets `empty: zero` on
the measure ([authoring](PACKAGE_AUTHORING.md#blank-or-0-where-no-row-matched)). `0` always means
no row matched: where rows matched and every value of theirs is blank, a sum or a balance reads
blank. A stored value that is no number, such as a division by zero leaves in some warehouses, is
not blank: it, and what is computed from it, reads `NaN`, `Infinity` or `-Infinity`, in the typed
result as text.

**Matching conversion events.** In `conversion(actions, logins per user + account, within 7 days)`,
a login must match both keys and fall in the [conversion window](PACKAGE_AUTHORING.md#metric-files).
Each action counts once, even with several matching logins. An action with a blank key or no
matching login stays in the denominator. A group with actions and no matches has a rate of zero.

**`conversion` is filtered by its base side.** A call's `where`, its `by`, its window, and a
`where` after a conversion metric's name all pick base events; converted events keep only their
own measure's condition. A condition only the converted table can read is `no_route`. A filter
on an earlier new name that holds `conversion(...)` or `count_distinct(...)` is `invalid_request`
([compositions](#compositions-that-build-on-each-other)): write the condition in the call's
`where`, or on a measure. To filter the converted side, the package defines a filtered measure
and the conversion names it.

## Groups with no rows

A grouped answer lists the groups its counted rows fall in, so an account that sent nothing is not
in it. With `"include_empty": true` it is:

```json
{"metrics": ["emails_sent", "delivery_rate"], "by": ["account.account_name"],
 "include_empty": true, "order": ["emails_sent asc"]}
```

The groups come from the table of the entity's own members, its `primary` table, and stand beside
the groups that have rows. Rows whose key is blank or names no member keep their group. A
member with no rows reads `0` or blank by [the rule above](#where): `0` for a count, a
distinct count and a sum that may be added up, blank for an average, a least or greatest value and
a ratio, and what `empty:` says where the package sets it. Totals do not change. `having`,
`order`, `limit`, `offset`, `rows_total`, `share` and `rank` read these rows as any other, so
`"having": ["emails_sent = 0"]` finds the accounts that sent nothing.

- **Which `where` narrows the list.** A condition on the member (`account.plan = 'pro'`) narrows
  the members and the counted rows. A condition on the counted rows (`status = 'delivered'`) narrows
  those rows only: the member stays, at `0`. Conditions joined by `and` are taken apart; an `or`
  that reads both is one on the counted rows. A name that reaches the entity's attribute by another
  way than `by` does is on the counted rows too. A `for` entry on an entity the member reaches
  keeps the members that pass.
- **A window is no condition on the members.** With a `grain`, `fill: zero` is needed: each member
  is then listed in each filled period, up to `data_through`.
- **`0` is never made up.** A measure reads blank for a member with no rows when the window lies
  outside the days its table is declared to hold, or when those [covered days](#the-covered-days)
  could not be read.
- **Under a caller's view** the row conditions hold for the members and for the counted rows. A
  condition that the member table cannot reach is `not_permitted`, unless that table is `shared`.

It is refused, `not_available`, when no one table says which groups are missing: a `by` entry that
starts from a dimension, a role, `any()` or an entity with no `primary` table; entries of
entities that no one member holds (write the chain, `campaign.account.plan`, when one leads to
the other), or that two member tables could list; a name read from a dated table; an `order`
attribute the members do not reach; and a call with no `by` or no metric.

## for

Each entry keeps the entities whose measure passes a test:

```text
<entity> with <measure> <comparison> <number> [over <scope>]
<entity> with (<measure> where <condition>) <comparison> <number> [over <scope>]
```

The measure may be a measure or a metric. A `where` after the number is refused; its fix shows the
entry rewritten.

With no measure to count them, `any()` tests the members themselves:

```text
<entity> with [not] any(<member>)[.<name> <test>] [over <scope>]
<entity> with [not] any(<member> where <condition>) [over <scope>]
```

- `account with any(user).country = 'US'` keeps the accounts that have a user in the US, each once,
  however many of its users pass. A test is one `where` takes: `=`, `<`, `in`, `contains`,
  `is null` and the others.
- `not any(user).country = 'US'` keeps the accounts with no such user, those with no user at all
  among them. `any(user).country != 'US'` is another question: some user is elsewhere.
- One member must pass the whole of `any(user where country = 'US' and role = 'admin')`. Where
  different members may pass, write one entry for each test. Two tests joined outside the brackets
  are refused, since they could mean either.
- A name is an attribute of the member or a way on from it (`any(order).store.city`), else a column
  or a clock of the table that joins the two.
- The members are found as `by` finds them for `any()`: through the `->` or `<->` link between the
  two entities; with no such link, from the member's `primary` table. An entity that has one of the
  other (`user with any(account)`) is refused: test it in `where`.
- The scope is the one a count of the members would have, below. **Members dated by a clock are read
  in the call's window unless the entry ends with `over all time`.** A joining table with no clock is read
  whole. One that keeps versions (`valid:`) is read as of now, which
  `time.measures[].moments` says. Neither takes `over window` or a period. A daily snapshot is refused.
- The caller's row conditions hold for the joining table and the member's: a member the caller may
  not see is no member. If the loaded days of the joining table are not known, a value that would
  read `0` is blank.
- An entry of a metric's own `for:` in a package counts a measure and takes no `any()`.

| Scope written | The measure is counted over |
|---|---|
| nothing | each result row's own period, at the call's grain; with no grain, the whole window |
| `over window` | the call's whole window |
| `over all time` | every row the table holds |
| `over 2025-12` | a period of its own, written as a `time` literal |

With no `time` window at all the default scope is every row. A date after `over` covers one
calendar day, including when the call groups by week. Use a year, quarter, month or date here.
`over all time` removes date bounds from the entry but still resolves its measure’s clock. On a
model with multiple clocks, pin the measure (`count() by paid_at`) or set `time.clock` to a
clock on that model. An ambiguous choice returns `more_than_one_meaning`.

## time

| Key | Meaning |
|---|---|
| `from`, `to` | the first and last periods of the window, both included |
| `grain` | `day`, `week`, `month`, `quarter` or `year`: one row per period; absent, one row for the window |
| `clock` | which clock dates the measures, when a measure's table has more than one and the measure pins none |
| `fill` | `"none"` or `"zero"`; overrides the package's `fill.empty_periods`; needs a `grain` |
| `now` | an ISO date-time or date that fixes "now"; without it the engine's clock is used |

- `"from": "2026-01", "to": "2026-06"` is 2026-01-01 to 2026-06-30. A period is a year `2026`, a
  quarter `2026-Q1`, a month `2026-06` or a day `2026-06-30` (a week: its first day); `from` and
  `to` may differ in size.
- Write both `from` and `to`, or neither; with a grain and no window, every period that has rows.
- A window that starts inside a period counts that period from the window's first day. `previous`
  reads the whole of the earlier period all the same, and `rolling`, `ytd`, `qtd` and `mtd` the days
  before the window that they add up.
- With `fill: none` a period is shown when it has a row, and lists the groups that have one there.
  A `rolling`, `running`, `ytd`, `qtd` or `mtd` column, and a `share` of a `previous`, also lists
  each group with a row in an earlier period that it reads. In that row a count or a sum beside it reads `0`, as in a filled
  period.
- The output period column takes the grain’s name and holds the period’s first day. At month
  grain, order by `month desc` or include `month` in `show`.
- Days are in the package's `timezone:`, and a week starts on its `week_start`.
- With no declared coverage, `fill: zero` shows every period of the window, from its first, up to the period of
  `data_through`: the latest row at or before now of each dated table read, under the caller's
  view and before the call's `where`; with several tables, the earliest of them. A period after
  that is listed only if it has rows, and is never filled, so a window that runs into the future
  stops where the data does. With no window the periods start at the first one that has a row.
  With a `by`, each period is paired with every group the answer has a row for.
- A model's `as_of` declaration appears on its measures as `time.measures[].declared_through`.
  Each `coverage_model` names the model file supplying that declaration. A caller whose
  view withholds SQL sees the declared day with the model name withheld.
  An unwindowed, ungrained call also returns and prints `time.as_of` when all its measures
  declare the same day. A listing with no measures uses the declaration of the model
  supplying the listed rows. A cohort filter on the listing reports its own measure's date
  separately. Each date describes that model's load. Check a joined attribute's
  source model separately for its freshness. With different declarations, read each measure's date.
  For a dated call, `time.data_through` still describes the last observed rows. A declared
  model uses its coverage date for filling, up to the call's local day. The earliest of
  these bounds and the other dated models' last rows is `time.coverage_through`. A call with no
  window and no grain has it too when every model its metrics read declares a day.
  If one of those other models has no dated rows, there is no common fill horizon.
  With declared coverage, this bound follows the selected metrics' period clocks.
  A cohort filter can read its own interval, and a conversion follows the base events'
  clock. Check the converted model's date separately when judging follow-up completeness.
  A model written `as_of: loads` takes its day from the warehouse on each run
  ([below](#the-covered-days)).
- With no window and no grain, no statement reads the last observed rows, so
  `time.data_through` is null. A call that reads only balances of `snapshot:` tables has it all
  the same, on each measure too: the day is read with the closing day. It stays null where a
  `where` reads the snapshot's own clock, or where a row is dated after now.
- For a window with no grain, `time.partial_periods` lists the window's first day with
  `why: "data_not_through"` when the window ends after coverage (by default, `data_through`). If the window
  starts after that day, the text gives the coverage date for each affected measure. The mark
  covers a measure that a conversion matches and a cohort measure counted over the call's
  window. A cohort counted over a period of its own, or over all time, keeps its own data
  date and does not mark the selected total as incomplete.
  An ungrouped total also marks `before_first_row` when its whole window precedes a source's
  first dated row, and `empty_source` when a source has no visible rows. Both list the affected
  `measures`. An unwindowed empty-source mark has `period: null`. These marks describe history
  visible to the caller before the call’s filters. Each measure keeps its value for the rows
  it matched.
- A filled period reads `0` for a count, a distinct count, a sum that may be added up and a
  measure whose package sets `empty: zero`; every other column reads blank there, a snapshot
  balance and a statistic among them. `time.empty_periods` in the reply counts the periods
  `omitted` or `filled`.
- A snapshot measure is read on each period's closing day, the last day in the period on which
  its table holds any row. A `where` on anything but the snapshot's own clock chooses rows on that
  day and never moves it ([the rule](PACKAGE_AUTHORING.md#snapshot)); `unmatched` counts the
  members with no row that day. A column's `read_on` lists those days. What `previous` reads of a
  balance was read on an earlier period's closing day, which `read_on` doesn't list: a column that
  reads nothing else has a null `read_on`.
- A clock is named by its own name, never with a table; a borrowed clock as the table lists it.
  A measure that pins its clock (`count() by paid_at`) keeps it: a call naming another clock of
  that table is refused, and the reply offers the call with no `clock`. Several clocks, none pinned
  and none named: `more_than_one_meaning`, listing the clocks.

### The covered days

A model written `as_of: loads` has its covered days in
[a warehouse table](PACKAGE_AUTHORING.md#covered-days-from-a-warehouse-table), which each run reads
before it writes the answer's statement. The last day is `declared_through`, as a date in `as_of`
is. The first day, when the table gives one, is `time.measures[].declared_from`, and the latest of
them is `time.coverage_from`. Both fields are left out when no first day is known.

**A period or a window that ends before a measure's first covered day reads blank for that measure,
never `0`**, with or without `fill: zero`, and even if the table holds a few rows there. With orders
covered from 2026-01-10, visits with no first day, and `fill: zero`:

| month | orders | visits |
|---|---|---|
| 2025-12-01 | blank | 0 |
| 2026-01-01 | 2 | 1 |
| 2026-02-01 | 0 | 1 |

- The period that holds the first covered day keeps the value of the days it has, and
  `time.partial_periods` lists it with `why: "before_coverage"` and the `measures` it is partial
  for. With no grain, a window that starts before the first covered day is listed the same way.
- **After a measure's last covered day no `0` is made up either.** A period or a window that starts
  after it reads the rows the table holds there, and blank where it holds none: the load that would
  say so has not ended. So does a conversion rate with no match, when its second event is not
  loaded that far.
- `running`, `ytd`, `qtd`, `mtd` and `rolling` add up the covered periods only. They read blank up
  to the first of them and after the one that holds the last covered day, and a `rolling` window
  that reaches back past the first adds up the part it has.
- `previous` reads blank when the earlier period ends before the first covered day, and so does any
  change worked out from it. A `share` reads blank in such a period.
- `avg(orders per day)` divides by the covered days: earlier ones are not days with 0 orders. With
  `fill: zero` it counts each covered day of its own table, also beside a table loaded less far.
- A formula over several measures is covered from the latest of their first days, and a conversion
  from the later of its two events'. A total of the formula starts there too, and ends with the
  earliest of their last days: `running(revenue - spend)` adds up neither measure in a period
  before both are covered.
- A column's `total` still counts every row of the window. If periods of the answer may lie before
  the first covered day, `may_be_added_up.across_periods` is `false`.
- A call with no window and no grain counts every row, as before.
- Rows after the last covered day, such as those of a day that is still loading, count as they are.
  The period of the last one is listed with `why: "data_not_through"`, as is the period in which
  the covered days end. If a period is partial for some of the measures only, `measures` names them.

If the days of any table the call reads cannot be used, `not_measured` lists `coverage` with its
reason, and the call fills no period. That holds for a table read only by a `for` entry or as the
event a conversion matches, too. A value of such a table reads blank where it has no rows, and so
does one counted over a cohort that the table picks, and a conversion rate with no match in it. A
row whose own value is blank is still a row: `count_distinct` reads `0` there. The table's
`declared_through`, and `coverage_through` and `partial_periods`, are null, with `failed` in
`null_reasons`. So is `for[].passing`, where a period or a 0 could be rows not loaded.

`dry_run` does not connect, so it does not read the days either. Its `message` says so, the days are
null with `dry_run` in `null_reasons`, and `sql_also` lists the statement that would read them. The
SQL it shows for the answer is written without them, and a run's SQL differs.

## The arguments of query() beside the call

The two examples read a DuckDB file that holds Pigeon's tables, here `pigeon.duckdb` in the
folder you run them from: the repository holds the package, not its data, and
`python examples/pigeon_data.py pigeon.duckdb` writes one. Without it the first answers `failed`;
the second cannot open the file and raises.

```python
from semantic_rails import load_package, query

package = load_package("examples/pigeon")
call = {
    "metrics": ["delivery_rate"],
    "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
}
result = query(
    package, call, connection={"path": "pigeon.duckdb"}, timeout_s=30, query_tag="weekly-report"
)
print(result.verdict, result.rows_total)
```

- **connection**: the options of `connection:` in `package.yml`, where a secret may also be a value
  (`password` beside `password_env`); left out, the package's own map. A wrong key is
  `invalid_request` at `connection.<key>`, no value echoed. One call opens at most one connection,
  read-only where the warehouse allows, and closes it; one that cannot be opened is `failed`, with
  `warehouse_error.kind` `connection_failed`.
- **connection as an executor** (type `SqlExecutor`): an object with a method
  `execute(sql: str, params: Sequence[Any] = ()) -> Sequence[Mapping[str, Any]]` and an optional
  attribute `supports_parameters`, for a program that holds its own pooled connections, credentials
  and time limits; `timeout_s` and `query_tag` are then refused: set them in the executor.
  It also sets its session's time zone, [as each warehouse needs](#what-an-executor-sets).
- **timeout_s**: bounds the call's whole warehouse time. Reaching it before the rows are read is
  `failed` with `warehouse_error.kind` `timeout`, and nothing partial comes back. Reaching it
  after, in a check, keeps the rows ([below](#a-check-that-was-not-measured)).
- On embedded DuckDB, `connection={"path": "shop.duckdb", "memory_limit": "512MB"}` limits
  buffer memory. If DuckDB cannot allocate memory for the rows, the verdict is `failed` with
  `warehouse_error.kind` `memory_limit_exceeded`, and the reply contains no partial results.
- **query_tag**: goes to the warehouse's own query tag, or a leading SQL comment; at most 200
  characters of ASCII letters, digits, space and `_ - . : = , /`.
- **caller_view**: limits what one caller may see; a hidden name is `not_available`,
  `not_permitted`. Each entry of `hidden_names` is a name `catalog()` lists with no view: a
  measure, a metric, an entity, a role, an attribute (`customer.tier`), a dimension or a clock. An
  entry the package does not define is `invalid_request` at `caller_view.hidden_names` (`catalog`
  and `values` raise `ArgumentInvalid`), so a misspelled name never hides nothing. Hiding an
  entity hides its attributes, each of its roles, and every chain that writes it or a role of it
  as a step, the last step too (`customer.store` reads the key of `store`); hiding a clock hides
  it as another table borrows it (`order.ordered_at`), and hiding an entity hides a clock
  borrowed through it. A `derived:` column that reads a hidden column of its own table is hidden
  with it. However the view names a column, `customer.tier`, `tier` or its entity, every spelling
  of it gets one reply, and a measure whose line reads it answers without that line in
  `definitions_used` and `closest`. A table with the keys of two entities gives each of its columns
  a name for each (`order.status`, `customer.status`): hiding one leaves the other. The rows of a
  table with several clocks are dated by those the caller may use, as if the table listed no
  other: with one, a measure answers by it without asking, and
  `time.measures` names it with `clock_set_by` `only_clock`; with two or more, the reply is
  `more_than_one_meaning` and offers those. A clock the package names itself is not replaced by
  another: a measure's own (`by closed_at`), or the `every` of a `snapshot:` table. A call by
  time (a window, a grain, a `for` entry over a period) whose measure is dated by a hidden clock
  is `not_permitted` even when it names no clock; with no time the measure answers, and the reply
  names no clock. A measure of a `snapshot:` table is read at a day of its `every` clock whatever the
  call asks, so with that clock hidden it is `not_permitted` with no time too, and when the call
  names another clock of the table, and so is a listing of the table; a measure whose own line names
  another clock (`by loaded_at`) is dated by that one and answers. A call that names
  nothing hidden is answered even where a statement reads a column a hidden name stands for (the
  key of a hidden entity on the way): `sql`, `sql_also`, `tables_read` and `physical_lineage` are
  then null with `withheld_from_caller`, as they are with `sees_sql: false`. The same holds for
  them and for `warehouse_error.message` when the warehouse's own error text holds a hidden name or
  column: DuckDB, for one, offers the column spelled most like a missing one. An answer names
  definitions the caller may use and those the call wrote: a column made by `any()` whose long
  form passes a hidden name is named as the call wrote it, and `order` and `show` take that name;
  `same_as_metric` is a metric the caller may use, or null. Hiding is per table and column: a
  column of another table spelled like a hidden one is a different column, and a reply may show
  it. Under a row condition, a row is shown when its key leads to a member that passes the
  condition. A row with a blank key is not shown, nor is one whose key has no row in the entity's
  own table, also where the condition keeps blanks (`not in`, `!=`, `is null`): a view on
  `customer` leaves out every order with no customer. A blank attribute of a member is tested as
  in [`where`](#where): `tier not in (:tiers)` keeps a customer with no tier. Each version of a
  dated table (`valid:`) the condition applies to is tested on its own: what a call reads from a
  looked-up version is shown only when that version passes the condition, not when another version
  of the same member does. A version the condition hides reads blank, as if it were not in the
  warehouse. A reply does not depend on the rows the
  conditions hide, but for [what they do not hide](#what-row-conditions-do-not-hide). A condition tested through a dated table is
  tested at the row's own moment in the package's `timezone`; `values` reads as of now, and
  tests its rows' way to the entity as of now too.

  `hidden_as` says how a hidden name is answered. `"not_permitted"`, the default, is described
  above. With `"not_defined"`, `query`, `values`, `catalog` and `export` answer a hidden name as a
  name the package does not define: the verdict, the reason, the message, the fixes, the options
  and the text are those an unused name gets, also where a table or a column of the warehouse is
  spelled the same. Any other value is refused when the view is built. With it:

  - The numbers of an answer are the same with either value. What is left also answers: an entity
    with two ways, one of them through a hidden name, is reached by the other.
  - A call by time that only a hidden clock could date stays `not_permitted`, as does a measure of
    a `snapshot:` table whose `every` names a hidden clock: a measure with no clock counts all
    its rows whatever window is asked, so it is not answered as one. No reply names the clock.
  - A call the row conditions stop stays `not_permitted`.

  Row conditions rely on the following key and validity guarantees:

  - It relies on the keys the package declares. Where several rows share a `primary` or `unique`
    key that has no `valid:`, or a snapshot table declares `unique` for its own entity, a
    looked-up row can be read through another row of the same key that passes the condition.
    `semantic-rails check` fails `key_unique` on both: give a view only to a package whose check
    passes on the warehouse it reads.
  - On an entity whose only table is dated, two versions of one member that overlap in time
    count a row once for each version. `check` reports the overlap as `valid_overlaps`.

  The ClickHouse, BigQuery and Databricks adapters bind typed parameters for both `query` and
  `values`. DuckDB, MotherDuck, DuckLake, PostgreSQL and both Snowflake connectors also support
  native binding, and Athena has none. An injected executor that declares
  `supports_parameters = True` receives the SQL and its values separately: the SQL marks each
  value with `?` in the order the values are given (`$1`, `$2` on PostgreSQL), on every
  warehouse. A ClickHouse client takes no `?`, so an executor for ClickHouse writes each one as
  a parameter of its own client. When the selected connection cannot bind, the engine refuses
  the condition before sending SQL.

```python
from collections.abc import Mapping, Sequence
from typing import Any

import duckdb

from semantic_rails import load_package, query


class DuckDBExecutor:
    supports_parameters = True

    def __init__(self, path: str) -> None:
        self.connection = duckdb.connect(path, read_only=True)
        self.connection.execute("SET TimeZone = 'UTC'")  # the package's timezone

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Sequence[Mapping[str, Any]]:
        cursor = self.connection.execute(sql, list(params))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


package = load_package("examples/pigeon")
result = query(package, {"metrics": ["emails_sent"]}, connection=DuckDBExecutor("pigeon.duckdb"))
```

### What an executor sets

A connection the engine opens itself needs none of this, except where the table says so. An
executor's session is its own, and the engine cannot see how it is set. In another zone the call
still answers, with no error, and a timestamp with a zone may be counted on the wrong day.

| Warehouse | Set for every statement |
|---|---|
| DuckDB, MotherDuck, DuckLake | `SET TimeZone = '<zone>'`, the package's `timezone`. The default is the machine's zone |
| PostgreSQL | `SET TIME ZONE '<zone>'`, the package's `timezone` |
| Snowflake | `ALTER SESSION SET TIMEZONE = '<zone>'`, the package's `timezone`. The default is `America/Los_Angeles`. Also `WEEK_START = 1`, for either `week_start` of the package: the SQL makes a Sunday week from a Monday one |
| Databricks | `SET TIME ZONE 'UTC'`, for a package in any zone |
| BigQuery | the connection property `time_zone` = `UTC` on each query job, for a package in any zone |
| ClickHouse | `session_timezone = 'UTC'`, for a package in any zone, unless the server is in UTC; the engine's own connection takes the server's zone. ClickHouse 24 also needs `allow_experimental_join_condition = 1` |
| Athena | nothing |

No other warehouse has a session setting that moves the start of a week.

A statement names each table by the package's `schema:`, so the session also needs the database,
catalog or project that holds that schema as its default.

### What row conditions do not hide

Under row conditions, a reply does not depend on the rows they hide: two warehouses that hold the
same rows the caller may see give the same verdict, rows, errors and checks, whatever else they
hold. Where the engine cannot tell, it refuses the call. Five rules follow:

- A value that is computed, by the package or in the call, is computed for the rows the caller may
  see: the SQL writes it `CASE WHEN <the row passes> THEN <the value> END`.
- A value that cannot be computed, such as a text cast to a number or a total out of range, fails
  every call that reads it, whatever else the call asks. Each value that could fail is computed
  first, in one statement of its own (`computed_values`). A value of a row is computed for every
  row the caller may see, of the counted table and of each table looked up: neither the call's
  `time` window nor its other conditions limit it. A value of a group is computed for every group,
  before `having`, `order` and `limit`. What only a check computes is computed there too. To let
  such a call answer, give the column a value for every row in the package:
  `if(kind = 'number', cast(code, 'integer'), null)` is computed where its condition holds
  (ClickHouse may compute the cast for every row all the same, so there the table itself has to
  hold a value).
- What decides which rows there are is compared as the tables hold it, since a join and a row
  condition are tested on every row. A call is `not_available` (`unsupported`), before a row is
  read, when a key is computed or has another type than the key it is joined to, when a row
  condition names a column the package computes, or when a condition or a definition compares a
  column with a column of another type. Two values that the package computes are compared only
  where the engine can tell that their types are one.
- A value beside a column, in a row condition, in the call or in the package, is one that the
  column's type holds. Any other makes the call `not_available` (`unsupported`), before a row is
  read: a text beside a number column (unless it is a whole number, as `'42'` is, which is then
  bound as that number: an executor gets an `int`), a number with more digits before the point
  than a decimal column has, a text that is no UUID beside a UUID column, a day before the year
  1700 or after 2199 in quotes beside a date or time column. The types are read in a statement of
  their own (`comparison_types`). A `time` window may reach any year. A text with half of a
  surrogate pair in it is not UTF-8, and makes the call `invalid_request`.
- A literal is written as its column's own type, which is settled before a row is read: a number
  without quotes beside a number column (at most 19 digits before the point and 9 after it), a text
  in quotes beside a text column, `true` or `false` beside a true or false column, and a day or a
  time such as `'2026-01-31'` or `'2026-01-31 10:30:00'` beside a date or time column. Any other is
  `invalid_request`, with the comparison to write. Beside a column of a type the engine does not
  know, such as JSON, a literal is `not_available`, unless the warehouse settles the comparison
  before it reads a row.

These are not hidden:

- **Time and memory.** How long a call takes follows from every row a table holds, and so does
  reaching a limit of time or memory.
- **What follows from the order in which a warehouse reads the rows.** The last digits of a sum or
  an average of floating-point numbers, whether one whose parts pass the largest number overflows,
  and which of two equal values a `max` or a `min` returns (`1.0` or `1.00` in a PostgreSQL
  `numeric` column with no scale). They can differ from one run of a call to the next.
- **A clock, and the dates of a `valid:` table.** They are read as moments for every row, to decide
  which rows a window or a dated lookup takes. One that cannot be read as a moment fails the calls
  that read the table.
- **A warehouse that computes ahead.** The first two rules rely on a `CASE` computing a result only
  where its condition holds. PostgreSQL, BigQuery, Databricks and Trino (Athena) document that, and
  the engine's tests hold DuckDB to it. ClickHouse documents it with exceptions, so there the rows
  the caller may see are read in a step of their own before a condition of the call computes a
  value. Snowflake documents the order of the conditions only.

## What comes back

Every reply has one verdict; `not_available`, one reason.

| Verdict | Means |
|---|---|
| `defined` | rows; every result column is one governed definition, unchanged, or a `by` entry of a listing |
| `composed` | rows; at least one column was built in this call from governed parts |
| `more_than_one_meaning` | the call reads more than one way; nothing runs; `options` lists each reading as one thing to send |
| `not_available` | the answer is not in the definitions, or the caller may not have it |
| `invalid_request` | the call could not be read; `errors` lists each fault: `at`, `problem`, `fix` |
| `failed` | no rows: the warehouse returned an error, the connection failed, or the timeout was reached; the SQL is kept |

| Reason, with `not_available` | Means |
|---|---|
| `not_defined` | a name has no definition, or is `internal` (with no `caller_view` the message says `<name> is not defined for a call.`), or is one `graph.yml` disallows (its entity first in `closest`) |
| `raw_column` | a column was named where a defined name is required, in a formula with or without its table (`avg(cost_usd)`, `avg(sms_sends.cost_usd)`) |
| `forbidden_by_rule` | a rule of a definition forbids it, such as adding a balance across days; or a composed column takes a name `graph.yml` disallows |
| `unsupported` | the engine cannot compute this shape of question, such as a listing given `time`, or a formula of numbers with no measure |
| `no_route` | nothing declared connects the measure's table (a listing's rows) to what was asked |
| `not_permitted` | the caller's view hides it |

`statement_sent` says whether a statement of the call went to the warehouse. It is `true` beside
rows, and `false` on a dry run and on a refusal the definitions decide, on which nothing runs. A
refusal that needs the warehouse first comes back with `true` and no rows: a literal of a type the
warehouse refused, columns whose types do not compare, under row conditions a column of a type that
does not hold the value beside it, and on ClickHouse a date before 1900 or after 2299. A `failed` reply has `true` unless it failed before a statement was sent, as when the
connection could not be opened.

A refusal is an answer, not an error: `instead` holds calls that are allowed, each as a fragment to
send, and `closest` the names nearest an unknown one. Beside the rows, the reply states the window
and its days, the clock of each measure (and of a listing's rows when it reads a dated table), the
way each entity was reached (`routing`), the scope of each `for` entry, how many empty periods were
left out or filled, the rows a lookup could not match (`unmatched`), and whether each column may be
added up (`may_be_added_up`). A sum or difference is not marked so when a measure in it reads blank
where no row matched: its row is blank there, while the total counts the other side. The same holds
when a row of it is blank because the stored amounts of one side are, and when the reply cannot show
that none is: the page does not hold every row, or the call has a `having`. A count
is never blank. Nor is `previous` across groups without `fill: zero`: a group with earlier rows only is
not listed. Across periods it is marked when every group and period of a closed window is listed: with
`fill: zero` up to the last period, or with no `by` and rows in each period. A dry run reads no rows,
so it states what the definitions allow. A column's `unit` is the definition's label: `as percent` is a label
for display; the value stays a fraction (0.5, not 50), and `render_text(result)` prints the unit in
the column header (`delivery_rate (percent)`). A metric or a composed column with no label of its
own has the unit its formula keeps: that of the measure under a `where`, a statistic, a time
function or `at`, and that of both sides of a `+` or a `-` when they have the same one. A product, a
ratio, a share, a rank and a conversion have none: label the metric (`revenue / orders as usd`).
`render_text(result)` prints it as text,
compact by default; `include` adds the definitions used, the tables read and the SQL: the
answer's, and that of each [statement beside it](#the-statements-a-call-runs).

```json
{"metrics": [{"naive": "sum(credit_balance per day)"}], "time": {"from": "2026-01", "to": "2026-01"}}
```

This one is refused: `forbidden_by_rule`, because `credit_balance` is a snapshot and adding it
across days counts one balance once per day. `instead` offers `credit_balance`,
`avg(credit_balance per day)` and `avg(credit_balance per account)`.

### A check that was not measured

After the rows, a call runs its checks: the unmatched rows, the row count, the data's last day, the
total and the column summaries. When one of them fails, the rows still come back with their
verdict, and `not_measured` lists the check. It is `[]` on every other reply.

```text
{"verdict": "defined", "rows": [["free", 149], ["pro", 19729]], "unmatched": null,
 "not_measured": [{"check": "unmatched", "reason": "memory_limit_exceeded"}],
 "null_reasons": {"unmatched": "failed"}}
```

The text says it straight after the rows: `Not measured: unmatched rows (DuckDB ran out of memory).
Rows may be missing from this answer.`

| `check` | Null in the reply |
|---|---|
| `unmatched` | `unmatched`, a snapshot column's `read_on` and, with no window and no grain, the `data_through` of balances. A row no filter could test is not in the answer, and nothing else in the reply says so |
| `rows_total` | `rows_total`. A full page still gives `next_offset`, since more rows may follow it |
| `data_through` | `time.data_through`, `time.partial_periods` and the missing `time.measures[].data_through`: the last period may be incomplete |
| `for` | `for[].passing` and `for[].of` |
| `total` | each column's `total`, and `per.members` |
| `coverage` | the covered days of a model written `as_of: loads`: `time.measures[].declared_through`, `time.coverage_through` and `time.partial_periods`. No period is filled, and no value with no rows reads 0 ([above](#the-covered-days)) |
| `column_summaries` | `column_summaries`, the counts of `time.empty_periods`, `time.partial_periods` of a total with no grain, and a column's `type` when every value on the page is blank |

Each of these fields is then null, never an empty list or 0, and `null_reasons` gives its path as
`failed`. A field that rests on two checks is null without either: the counts of empty periods
need the data's last day when periods are filled or the call has no window.

| `reason` | Means |
|---|---|
| `warehouse_error` | the warehouse refused the statement, or returned a value that cannot be read; `sql_also` holds the statement, to run by hand |
| `memory_limit_exceeded` | DuckDB could not allocate memory, or its temporary files filled the disk |
| `unusable_dates` | for `coverage`: the loads table was read, and a model of the call has no row there, more than one, or days that cannot be used |
| `timeout` | the call reached its `timeout_s`, or an executor raised `TimeoutError` |
| `out_of_time` | the checks' own time ran out |
| `connection_failed` | the connection closed after an earlier check failed, so this one was not sent. PostgreSQL's closes after a check that was stopped or lost its server, not after one the server refused; Snowflake's ADBC driver closes it after any error. A call opens a second only when reading the covered days closed the first |

The column summaries of a grouped call or a listing with no grain are read from the rows, and
their statement is not sent (nor listed in `sql_also`), when the page holds every row of the
answer and the rows are sure to give the warehouse's own values. That is so on DuckDB, DuckLake,
PostgreSQL and ClickHouse; elsewhere, and through an executor, the statement always runs.

The checks of a call share 10 seconds (20 on Athena, which takes a second or two to start each
statement), or as long as the rows took when that was longer, and never more than `timeout_s`
leaves them. The unmatched rows run first. A check is stopped by the
warehouse's own statement timeout. Athena, MotherDuck and DuckLake have none, so there the reply
stops waiting for the statement, and the warehouse may still finish it. Nothing stops a statement
inside an executor: its result is used, and the checks after it are not sent.

## The statements a call runs

A call runs the statement that answers it and, on the same connection, the statements that say
what the rows leave out. The warehouse bills each like any other query. `dry_run` runs none of
them, and lists them all with their SQL: the answer's in `sql`, the others in `sql_also`, each with
its purpose. On a run, `sql_also` lists those that ran.

| Purpose | What it is for | Skipped when |
|---|---|---|
| `answer` | the rows | never |
| `coverage` | the covered days of the models written `as_of: loads`, read before the statements that depend on them | no model of the call is written so |
| `comparison_types` | whether two compared columns, or a value a formula calculates with, have types that allow it; it reads types and no rows, before the answer, and the call is refused when they do not. Under a caller's row conditions it also reads the types of the keys, and of the columns compared with a value. A call the warehouse refused over a type sends one more, to name the literal to change; under a caller's row conditions that one is sent first, whenever the call compares a column with a literal, and `sql_also` does not list it | the package files settle every type |
| `computed_values` | whether each value the answer and its checks compute can be, for every row the caller may see; it runs before the answer, and the call fails when it does. It reads those columns with no `time` window, so a warehouse that bills by the data read bills them whole, and a table that takes no query without a partition filter refuses it | the caller has no row condition, or nothing the call computes can fail |
| `rows_total` | how many rows the answer has beyond this page | the page holds every row |
| `total` | each column over all rows, since a ratio or a distinct count is no sum of its groups | the call is a listing, or no column has a total |
| `data_through` | the last day with data, one statement per table and clock: which periods are partial | the call has no window and no grain |
| `unmatched` | the rows that a lookup could not match, a filter could not test or a clock does not date; the days a snapshot lacks; and, in a statement of its own, how many entities pass each `for` entry | the call reads only the measure's own table, with no window, grain, snapshot or `for` entry, or is a listing with no `for` entry |
| `column_summaries` | what each column holds over every row (distinct values, least, greatest, median), and the periods with no rows | the page holds every row and gives the same values ([above](#a-check-that-was-not-measured)) |

No option turns them off: a row that a filter could not test is missing from the answer, and only
`unmatched` says so. To see what they cost, read the warehouse's query history. On a connection
the engine opens, each statement ends with a comment that names its purpose, such as
`/* semantic-rails: unmatched */`; those of `values` and `export` say `values` and `export`, and
those of `check` and `profile` say `profile`. The comment never changes, so a warehouse's result
cache still works. `sql` and `sql_also` hold the text without it, and an executor is sent the text
without it.

### Counting unmatched rows once

Experimental, and off by default. With the environment variable `SEMANTIC_RAILS_READ_ONCE` set to
`checks`, the engine holds the rows of the `unmatched` statements in memory while a DuckDB file is
unchanged, and a later call that would send the same statement with the same values uses them
instead of sending it. With the variable unset, or set to anything else, every call sends every
statement, and its reply is as described above.

`sql_also` still lists only what the call sent. A statement that it did not send is in
`sql_remembered`, a key that is there only when there is one: a list like `sql_also`, of the
statements whose rows an earlier call read from the same state of the file. The counts are the same
either way, except that a call can have counts where the check would have run out of time. A caller
with `sees_sql: false` gets neither list.

Rows are held in one process, for a statement whose every table is a plain table of the file. A
view may read other files or the clock, so a statement that reads one is always sent, as is every
statement to another warehouse or an executor, to a file that has a second hard link or changed less
than two seconds ago, and on Windows. To tell plain tables from views, the engine reads the file's
own catalog once for each state of the file. That read holds no row of a table, and the reply
doesn't list it.

The engine tells that a file changed by its path, identity, size and times, and those of the logs
beside it. A program other than DuckDB that writes into the file, or a network disk that reports old
times, can hide a change: leave the variable unset there.

## What is refused

Each of these is `invalid_request`, with `at`, `problem` and `fix`; a call with several faults gets
every one.

| The call has | Fix named |
|---|---|
| an unknown key (`metric`, `group_by`, `routes`, `connection`) | the nearest key, or the call keys; for `routes`, a prefix in `by` or `where` |
| an unknown key in `time` (`through`, `start`, `end`) | `to` or `from`; both ends are included |
| a period it cannot read, a relative period (`last 3 months`), `to` before `from`, or only one of them | the accepted forms (`2026`, `2026-Q1`, `2026-06`, `2026-06-30`); write both |
| a `now` that is not an ISO date-time or date | `2026-07-01T00:00:00Z`, `2026-07-01` |
| `fill` other than `"none"` or `"zero"`, or `fill` with no `grain` | the two values; add a grain, or leave out fill |
| a wrong type (a bare string for a list, a `limit` below 1, a negative `offset`) | the accepted type; "wrap it in a list" |
| a `grain`, `clock`, `order` or `having` entry that names nothing of its kind | the grain words, the clocks of the call's tables, the result columns (for `having`, those it compares) |
| a formula with no name (`"emails_sent / sending_accounts"`), or a name a definition has | give it a new name: `{"emails_per_account": "..."}` |
| a composed column that names itself or one given later; a filter on one that holds `count_distinct`, `conversion` or `min` or `max` of a dimension, or no measure or metric; compositions past 2,000 terms in all | give it before; write the condition inside it, or on a measure or a metric; name fewer composed columns, or write shorter formulas ([above](#compositions-that-build-on-each-other)) |
| neither a metric nor a `by` entry | name a measure or metric, or list with `by` alone |
| a table or model name where an entity belongs | "write the entity or role" |
| a measure or metric in `where`, or `any()` in `where` | filter entities by it in `for`, by a measure or by `any()`; the `for` form |
| a literal the warehouse will not compare with its column (`frame_size < 56` on a text column), found when the call runs | the comparison with a literal of the column's type: `frame_size < '56'` |
| `like`; a function the grammar does not know | `contains`, `starts_with`, `ends_with`; the functions it knows |
| the same key twice in the JSON text | send it once |

A name that parses but has no definition is not `invalid_request`; it is `not_available`,
`not_defined`, with the closest names.

## catalog and values

`catalog` lists the names a call may use: measures (with the operations each allows, what it can
be grouped and dated by), metrics, dimensions, `entity.attribute`, roles, entities and clocks, each
with its `description`. It reads the files only. For a package that declares a
[loads table](PACKAGE_AUTHORING.md#covered-days-from-a-warehouse-table), it names the table and the
models whose covered days come from it, unless the caller's view withholds SQL.

`catalog(search="cost_usd")` also finds measures and dimensions that read that column, including
through a derived value. A source match or exact `name` may add short `details` lines. Use
`catalog(name="sms_cost")` to see the measure definition when source access permits.
Hidden dependencies and physical sources under `sees_sql=False` do not participate in source search.
An unfiltered catalog shows no added provenance.

When a Query MCP text listing exceeds 16 KiB, it groups matching names by kind and reports
how many it shows or omits. Source details appear as space permits. Narrow the matches with
`catalog(search=...)` or request a full entry with `catalog(name=...)`. Exact lookups and
`--typed` replies always keep their full detail.

A catalog entry carries its resolved `business_owner` and `technical_owner`, and a measure's or
a metric's entry its display `label`; the catalog's text shows a label on a `label:` line. Each
of the three keys is written only when it has a value, so an entry of a package that declares
none reads as it did in 0.4.0. Use `catalog(package, name=...)` for a named definition. To select
by owner, filter the visible entries:
`[e for e in catalog(package, caller_view=view).entries if e.technical_owner == "data-team"]`.

From Python, `catalog(package, tables_read=True)` also gives each entry its own `tables_read`: the
tables it reads, each with its columns, as a dry run that names only that entry reports them. No
warehouse is opened. A measure or metric that must be told which date to use gets what it reads
whichever of its `clocks` is chosen; a clock gets its own column. It is null, and left out of the
entry's JSON, where no call can name the entry alone (a column several tables list, an entity no
table lists the members of, a measure that may not be added up), and where that reply would
withhold it under the `caller_view`. A call that combines entries can read more tables than each of
them does: ask for the call's own `tables_read` with `dry_run`.

In a query reply, the measure and metric records in `definitions_used` carry each resolved
owner that is set. In a package check, model-specific findings and check items carry the
model's `technical_owner` when it has one.

`values` lists the values of one entity, dimension or attribute from the warehouse, each with a
count, a page at a time; use it to write a `where` with a value that exists.

```python
from semantic_rails import load_package, values

package = load_package("examples/pigeon")
plans = values(package, "account.plan", search="pro", connection={"path": "pigeon.duckdb"})
```

It returns one page: `name` as asked; `count_of`, the entity whose members each `count` counts
(null for a dimension of a table with no key of one column, whose rows are counted); `as_of`,
`"now"` when the attribute comes from a dated table, else null; `values`, this page, each
`{"value", "count"}`, sorted by value; `total`, the number of values on all pages; `offset` and
`limit` as used; `refusal` and `warehouse_error`, null unless the page could not be listed, its
`values` then empty. `search` keeps the values whose text holds the word, letter case ignored; a
word whose lower case differs from one warehouse to another (`Straße`) is refused, `unsupported`,
and nothing is sent. `values` takes no `timeout_s`.

The Query MCP runs up to four calls at once; a call's timeout starts when it runs. Overlapping calls
on one DuckDB file share it, with up to the memory limit for each.

The Query MCP gives engine-managed `query` and `values` calls 30 seconds to open the connection
and run their statements. Set `--timeout-s 120` for a longer call or `--timeout-s 0` to disable
the bound. After a timeout, the server waits for connection cleanup before starting another
managed warehouse call. Dataset exports use the same opening deadline and a warehouse-side streaming
timeout. MotherDuck has none, so an export there waits for its statement, however long it takes.

The Query MCP sets a 1 GB ceiling on buffer memory for each managed DuckDB connection.
Use `--duckdb-memory-limit 2GiB` to change it. A smaller connection limit still applies.
Total process memory can exceed the buffer limit. Allow headroom for other allocations and
concurrent calls. Disabling the timeout keeps the memory ceiling in effect.
Under a limit, DuckDB moves larger work to disk. Each limited connection writes it to a
private folder of its own under the system temp directory (`TMPDIR`), removed when the call
ends, and never to the working folder. The memory limit does not bound that disk use.

A Python embedder can start stdio with
`semantic_rails.query_mcp.main(["--path", folder], connection_factory=factory)`.
The zero-argument factory supplies an options map or a borrowed `SqlExecutor` per warehouse call.
The factory runs on the calling thread. The embedder owns its execution time and the borrowed
executor's lifetime, timeout and tagging. Dataset export needs a streaming
connection map.
