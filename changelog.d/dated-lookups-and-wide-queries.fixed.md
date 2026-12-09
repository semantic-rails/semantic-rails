- Dated lookups count overlapping versions once per affected row and full composite key.
  Lookup counts also resolve derived key columns.
- DuckDB handles long filter conjunctions: a `WHERE` of more than 256 conditions is written as
  `CASE` arms there, and a narrower one is the `AND` it was. Result column types scale to wider
  queries.
- The loader reports an informational finding when a composite key repeats a column.
  Existing declarations continue to load and use the column order as written.
