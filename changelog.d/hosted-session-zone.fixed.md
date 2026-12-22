- On Databricks and BigQuery, every statement now runs in UTC, the zone its SQL is written for,
  whatever the package's `timezone`. It ran in the default zone of the SQL warehouse, or of the
  BigQuery project or organization. Answers change only where someone set that default to another
  zone: a UTC package counted a `TIMESTAMP` clock on the days of that zone, and on BigQuery a
  package in another zone read a `DATETIME` clock as a time in it. The zone is an option of the
  Databricks session and of each BigQuery job, so no statement is added.
- An executor passed as `connection=` keeps its own session. `docs/QUERY_CALL.md` now lists what it
  sets on each warehouse.
