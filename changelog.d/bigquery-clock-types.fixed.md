- On BigQuery, clocks of different types now work together. A call over a `DATETIME` and a
  `TIMESTAMP` clock was refused, because BigQuery puts the two in no one column or comparison. In a
  UTC package every period is now a `DATETIME`, and a window still compares with the bare column, so
  BigQuery can skip partitions.
- On BigQuery, a `TIMESTAMP` clock no longer fails in a conversion, a comparison with an earlier
  period or a filled period, and `date_add` takes a `TIMESTAMP` column.
- On BigQuery, a `DATE` clock no longer fails in the data-through date, nor do the `valid:` dates of
  a table read at now. They were compared with a text that holds a time of day.
