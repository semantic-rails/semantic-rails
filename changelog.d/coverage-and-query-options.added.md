- Declare model coverage for freshness reporting and period filling. Per-period statistics
  include zero-valued periods according to the measure's empty policy and the query's fill
  policy. Use a replayable `now()` in row expressions and read opening and closing values
  from a single daily level.
- The Query MCP accepts a connection factory for Python embedders.
