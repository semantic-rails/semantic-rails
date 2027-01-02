- **BigQuery totals and shares split by a `FLOAT64` column:** `running`, `ytd`, `qtd` and `mtd` by
  such a column, and a `share` across another one, are answered. BigQuery partitions no window by a
  `FLOAT64`, so it refused the statement.
