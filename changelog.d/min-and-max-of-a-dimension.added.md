- **`min` and `max` of a dimension:** a call may ask for the least or the greatest value of a
  dimension or an attribute that no measure is defined on, such as `max(customer.tier)` or
  `min(status)`. It reads the rows `count_distinct` of the same name reads, keeps the caller's row
  conditions, and is blank over no rows. The column is marked `composed` and is never added up.
  `sum` and `avg` of a dimension are still refused.
