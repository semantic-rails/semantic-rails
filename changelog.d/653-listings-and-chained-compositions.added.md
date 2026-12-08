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
