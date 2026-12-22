- On PostgreSQL, a check beside the answer that the server refuses no longer ends the ones after
  it: only its own field is null, as on DuckDB and ClickHouse. The later checks read the same
  snapshot as the answer. The connection still closes after a statement that is stopped or loses
  its server.
- On PostgreSQL, a package check whose statement the server refuses no longer costs a new
  connection for the next one.
- `warehouse_error.code` now holds PostgreSQL's SQLSTATE for an error met while rows are read, such
  as a text that is no number in a cast column. It was null.
