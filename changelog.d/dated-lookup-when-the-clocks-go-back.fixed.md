- **Dated tables, when the clocks go back:** in a package whose `timezone` sets its clocks back,
  a call could read the wrong version of a `valid:` table for a row in the hour that comes twice:
  an order placed twenty minutes after an account changed its tier was counted under the old
  tier, and a row could be counted under two versions.
  A version's dates and the moment it is read at are now compared as moments where both have a
  time of day. **Answer change** for such rows, on DuckDB, PostgreSQL, Snowflake, BigQuery,
  Databricks and Athena; ClickHouse still compares what the clock shows. A package in UTC, and a
  `valid:` of two dates, read as before.
