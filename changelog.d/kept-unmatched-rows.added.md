- **Unmatched rows counted once (experimental, off by default):** With the environment variable
  `SEMANTIC_RAILS_READ_ONCE` set to `checks`, a call on a DuckDB file doesn't count the unmatched
  rows again while the file is unchanged. `sql_also` lists only the statements that the call ran;
  one whose rows were held from an earlier call is in the new key `sql_remembered`, which a reply
  has only then. Without the variable nothing changes.
