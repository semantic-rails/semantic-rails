- When a connection sets both an option and its environment variable, a nonblank environment
  value now takes precedence. A blank or unset variable uses the written default.
- Managed Query MCP queries and dataset exports now default to a 30-second timeout.
  Set `--timeout-s 0` to disable it.
