- The count of unmatched rows no longer numbers rows with `ROW_NUMBER()` in a window with no order,
  which Snowflake and Databricks refuse, or puts a subquery inside an aggregate (#688).
- The count of unmatched rows is faster and needs less memory on large tables, so fewer calls end
  in `memory_limit_exceeded` under a DuckDB `memory_limit`. The counts are the same.
- A call that reads both a chain such as `user.account` and an entity named `user_account` counts
  each step's unmatched rows on its own key. Before, one step was counted on the other's key.
