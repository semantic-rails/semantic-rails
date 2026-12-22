- On PostgreSQL, a call that lists or groups by a `jsonb` column now returns the value's JSON
  text, as on DuckDB, where it failed with `unsupported Arrow type extension<arrow.json>`.
  `inet`, `cidr`, `macaddr` and `macaddr8` columns now return the text PostgreSQL casts them to,
  which for a single address holds its prefix length: `10.0.0.1/32`. This holds for `query`,
  `values` and `export`, and a filter takes the value as shown.
- A PostgreSQL column the engine still cannot return (an array, a range, a composite type) is
  refused with a message that names the column, what its type is, and the derived column to
  write: `cast(<column>, 'varchar')`. A `json` column, which PostgreSQL itself cannot group or
  sort, gets the same advice instead of the bare operator error.
