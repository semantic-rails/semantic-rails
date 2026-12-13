- Embedded DuckDB accepts `connection.memory_limit`. The Query MCP defaults to a 1 GB buffer
  ceiling per managed connection, configurable with `--duckdb-memory-limit`. A DuckDB
  allocation failure returns `failed` with the new `warehouse_error.kind`
  `memory_limit_exceeded`. A limited connection moves larger work to a private folder under
  the system temp directory, removed when the call ends.
