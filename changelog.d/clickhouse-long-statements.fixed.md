- On ClickHouse, a listing by a cast column of a dated table that is looked up answers under a
  caller's row condition. Its statement repeated the condition so often that the server refused it.
- A `rolling` total reads its rows once, not once for each period it spans. On ClickHouse a ratio by
  day over 28 days, a total over 28 days by a column of many values, and a total by day with
  `fill: zero` under a row condition ran out of time, memory or steps; they answer now. The
  statement is shorter on every warehouse, and the answers are the same.
