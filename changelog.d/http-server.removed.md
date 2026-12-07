- **Breaking:** The HTTP server is removed: the `semantic-rails serve` command, the ASGI app
  (`semantic_rails.asgi:app`), the `/api/v1/*` routes, the Streamable HTTP `/mcp` endpoint, the
  `SEMANTIC_RAILS_API_KEYS` / `SEMANTIC_RAILS_API_KEY_FILE` key check and the `Dockerfile` and
  `docker-compose.yml` that ran it. The shipped `http_api.v1.openapi.json` contract is gone, and
  `semantic_rails.embedding` no longer exports `API_VERSION`, `PUBLIC_V1_ROUTES`,
  `SemanticHTTPService`, `MCPHTTPResponse` or `handle_streamable_http_request`. Use the CLI, the
  stdio MCP server (`semantic-rails mcp stdio`) or the Python facade; a host that serves MCP over
  its own HTTP transport passes each message to `handle_jsonrpc_message` with the caller's
  `request_context`. The Architect MCP's own Streamable HTTP transport and the `server` extra
  are unchanged.
