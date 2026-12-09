- Declare model coverage for freshness reporting and period filling. Per-period statistics can
  include zero for observed periods with no matches. Use a replayable `now()` in row expressions
  and read opening and closing values from a single daily level.
- Environment-backed connection options can override local defaults. The Query MCP accepts a
  connection factory and applies a configurable 30-second default timeout to managed queries.
