- The Architect MCP holds DuckDB to a memory ceiling, 1 GB by default, as the Query MCP does. It
  covers `check`, `profile_table`, `list_tables`, `solve_links` and `query`, and larger work goes
  to a private temporary folder instead of `.tmp` in the server's folder. Start it with
  `--duckdb-memory-limit 4GB` to raise the ceiling: a `memory_limit` above it in `package.yml` is
  now held to it, and a smaller one still applies.
- A live check or a profile that DuckDB has no memory for says so: its `warehouse_error.kind` is
  `memory_limit_exceeded`, and a check's text names the setting to raise.
