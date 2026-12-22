- The Query MCP runs up to four calls at once instead of one after another, so questions an
  agent sends together no longer wait for each other. Each call sends its warehouse statements
  one at a time. Calls that overlap on one DuckDB file share it, with up to
  `--duckdb-memory-limit` of buffer memory for each. DuckLake and MotherDuck calls, a connection
  factory's executors and every Architect MCP call still run one at a time.
