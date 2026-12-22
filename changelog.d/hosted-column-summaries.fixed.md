- BigQuery: a call that returns rows no longer fails on its column summaries, which used `TRY_CAST`
  and `DOUBLE`, two words BigQuery does not have. A column's median keeps the digits of a `FLOAT64`,
  a `NUMERIC` and an `INT64`.
- Databricks and Athena: a call whose value column holds a date or a plain timestamp, such as
  `max(ordered_on)`, no longer fails on its column summaries, and on Databricks the median of a
  `TIMESTAMP` column is blank, not a number of seconds.
