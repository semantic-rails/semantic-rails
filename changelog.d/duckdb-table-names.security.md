- **Table names on DuckDB:** On DuckDB, MotherDuck and DuckLake, `table:` and `schema:` name what the
  database holds, and so does the table of `loads:`. A name that ends like a data file's (`.csv`, `.json`, `.parquet` and so on), or is
  written like a path or an address, is now `bad_value` when the package loads. A package that names
  a file, or a table called `json` or `csv`, needs a view that reads it, and that view's name in
  `table:`. Views that read files work as before.
