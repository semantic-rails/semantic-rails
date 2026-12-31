- **Columns of any name:** `profile`, the live checks of `check` and the architect's `solve_links`
  read every column as itself. On PostgreSQL they read a column named `user` as the login's name and
  `current_date` as today, on ClickHouse `inf`, `nan` and `false` as values and `list` as a number of
  the statement's own, and on BigQuery a column named like its table as the whole row, so the counts
  of such a column were wrong and `check` could pass a broken link. A table with a column named `end`
  or `desc` (PostgreSQL, DuckDB) or `row_count` (ClickHouse) could not be profiled. The answers of
  `query`, `values` and `export` stay the same.
