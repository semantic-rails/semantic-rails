- A `sum`, `last` or `first` measure can set `empty: zero` or `empty: blank` to say what it reads
  where no row matched. `0` is read only where no row matched: rows whose values are all blank
  still read blank.
- DuckDB packages can name their database file through `connection.path_env`, an environment
  variable read when a call connects.
