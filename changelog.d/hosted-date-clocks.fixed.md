- On Snowflake, BigQuery, Databricks and Athena, a clock that is a date is now its own day in every
  `timezone`. Answers change for a package with such a clock and a `timezone` other than UTC. The
  date was read as midnight UTC, so west of UTC it fell on the day before: a row dated the first
  of a month was counted in the month before, or left out of the window. Snapshots, data-through
  dates and the `valid:` dates of a dated table follow the same rule in every zone.
- In a `timezone` other than UTC, a timestamp with a zone is now shown in the package's zone by its
  own instant. Before, its wall time in its own zone or the session's was taken as UTC. Answers
  change on Snowflake for `TIMESTAMP_TZ` clocks with an offset and for `TIMESTAMP_LTZ` clocks, on
  Databricks for `TIMESTAMP` clocks when the session's zone is not UTC, and on Athena for
  `timestamp with time zone` clocks stored in a zone other than UTC. `check` reads these clocks as
  a query does.
- On Athena, in a `timezone` other than UTC, a call's window now starts and ends at midnight in the
  package's zone. It was compared at midnight UTC, for a plain timestamp too.
