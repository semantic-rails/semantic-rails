- A comparison with a literal of the wrong type, such as `frame_size < 56` on a text column, now
  gets `invalid_request` with the column, its type and the literal to write (`'56'`), in place
  of the raw error of DuckDB, PostgreSQL or ClickHouse. Only a comparison the warehouse has
  refused is explained this way: one it answers by casting the value still answers, and sends no
  extra statement. `export` replies the same way.
- A composed metric of numbers alone, such as `{"x": "0"}`, now says that it needs at least one
  measure or metric.
- A column written with its table in a formula, such as `max(orders.amount)`, now gets the reply
  the bare column gets, with the closest measures, instead of a message about how `max` is written.
  Metric files get the same `raw_column` finding.
