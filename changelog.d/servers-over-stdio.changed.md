- **Breaking:** The Query MCP server has three tools, `catalog`, `values` and `query`, and its
  own program, `semantic-rails-query-mcp --path <package>` (`semantic-rails mcp stdio` serves
  the same). The Architect MCP server (`semantic-rails-architect-mcp --workspace-root <folder>`)
  has eight: `guide`, `create_project`, `project_status`, `write_files`, `list_tables`,
  `profile_table`, `check` and `query`. Both serve over stdio only: the Architect's Streamable
  HTTP transport and the `server` install extra are removed. See
  [the Architect MCP](docs/ARCHITECT_MCP.md).
