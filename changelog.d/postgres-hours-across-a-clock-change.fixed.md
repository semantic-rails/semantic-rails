- On PostgreSQL, hours and minutes added to a timestamp with a zone are counted as they pass, also
  where the clocks change in between, as on DuckDB. In a package of another zone than UTC,
  `conversion(..., within 48 hours)` lasted 47 hours in March and 49 in November, and
  `date_add('hour', 48, opened_at)` gave a time an hour off. Answers change for events near those
  two nights only; days and longer units stay calendar days.
