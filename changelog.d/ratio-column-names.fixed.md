- **Ratios over columns with an apostrophe or a bracket in their name:** a metric that adds,
  subtracts or multiplies two ratios over a column such as `owner's id` gave a wrong number on
  PostgreSQL, Snowflake, Databricks and Athena, and a ratio over one such as `a) owner` failed. A
  filter for a text that holds `/ NULLIF(` could miss its rows beside such a column. Answers change
  for such metrics and filters alone.
