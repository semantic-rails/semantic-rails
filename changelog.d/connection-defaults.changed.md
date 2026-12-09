- When a connection sets both an option and its environment variable, a nonblank environment
  value now takes precedence. A blank or unset variable uses the written default.
- Managed Query MCP queries and value listings now have a 30-second default deadline for
  connection setup and statements. Dataset exports use the opening deadline and the connector's
  streaming timeout. Set `--timeout-s 0` to disable the default.
