- On Databricks and BigQuery, every statement now runs in UTC, the zone its SQL is written for,
  whatever the package's `timezone`. It ran in the default zone of the SQL warehouse, or of the
  BigQuery project or organization. Answers change only where someone set that default to another
  zone: a UTC package counted a `TIMESTAMP` clock on the days of that zone, and on BigQuery a
  package in another zone read a `DATETIME` clock as a time in it. The zone is an option of the
  Databricks session and of each BigQuery job, so no statement is added.
- In a package whose `timezone` is not UTC, `date_diff` between two columns now counts a timestamp
  with a zone on its day in the package's zone on every warehouse, as it did on DuckDB and
  PostgreSQL. Databricks and BigQuery counted days in UTC, ClickHouse in the server's zone, and
  Snowflake and Athena by the value's own offset. A plain timestamp and a date still count as
  stored. `date_diff` with `now()` is unchanged: on Athena a timestamp with a zone counts on its
  day in the value's own zone, not always in UTC.
- On Snowflake, the engine's connections now set `WEEK_START` to 1. An account or a user with
  another first day of the week moved every period of `grain: week` and of
  `date_trunc('week', ...)`. The ADBC connection sets it with one statement as it opens.
- An executor passed as `connection=` keeps its own session. `docs/QUERY_CALL.md` now lists what it
  sets on each warehouse.
