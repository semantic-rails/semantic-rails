- DuckDB checks repeated inputs to `any()` together when counting unmatched rows, keeping
  the original row counts and distinct missing keys while reducing memory use.
- Embedded DuckDB accepts `connection.memory_limit`. The Query MCP defaults to a 1 GB buffer
  ceiling per managed connection, configurable with `--duckdb-memory-limit`. A DuckDB
  allocation failure returns `failed` with `warehouse_error.kind` `memory_limit_exceeded`.
