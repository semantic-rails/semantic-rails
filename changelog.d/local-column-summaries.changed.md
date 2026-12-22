- A grouped query or a listing with no time grain, whose first page holds every row, no longer
  sends its column summaries statement on DuckDB, DuckLake, PostgreSQL and ClickHouse when the rows
  give the same values exactly. `column_summaries` in the reply is unchanged, and `sql_also` leaves
  out the statement that did not run.
