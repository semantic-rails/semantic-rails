- In a package of another zone than UTC, the day, week or month of a date that `date_add` moved is
  its own. `date_trunc('day', date_add('day', 30, issued_on))` over a `DATE` column was a day early
  for every row west of UTC on DuckDB, PostgreSQL, BigQuery and Databricks, so an invoice due on
  1 July counted in June. On PostgreSQL the same was wrong for a timestamp with a zone, for events
  near midnight. A `DATE` beside `now()`, as in `coalesce(ended_on, now())`, keeps its day too. A
  package in UTC gets the same SQL as before.
