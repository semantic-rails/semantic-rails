- **ClickHouse quoted identifier escaping:** Escape backslashes inside quoted identifiers for
  ClickHouse so schema, table, column, and catalog names containing backslashes or quotes are read
  under their exact names across `query`, `values`, `export`, `check`, `profile`, and Architect
  link discovery.
