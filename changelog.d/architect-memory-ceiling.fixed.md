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
