- On Snowflake, BigQuery, Databricks and Athena, `concat(...)` reads a blank part as no text, as it
  does on the other warehouses: `concat(first_name, ' ', last_name)` names a person with no last
  name. There, one blank part made the whole text blank, so such rows fell into one blank group, a
  distinct count left them out, and a filter on the text missed them. Answers change for such rows.
- On Athena, a part of `concat(...)` may be a number, a date, a time, or true or false. Athena
  refused such a call.
- On Snowflake, BigQuery and Athena, a part of `concat(...)` can no longer be a column of bytes
  (`BINARY`, `BYTES`, `VARBINARY`), which can't be joined with a text there: such a call is refused.
