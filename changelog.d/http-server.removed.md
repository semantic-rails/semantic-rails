- **Breaking:** The HTTP server is removed: the `semantic-rails serve` command, the ASGI app
  (`semantic_rails.asgi:app`), the `/api/v1/*` routes, the Streamable HTTP `/mcp` endpoint, the
  `SEMANTIC_RAILS_API_KEYS` / `SEMANTIC_RAILS_API_KEY_FILE` key check, the `Dockerfile` and
  `docker-compose.yml` that ran it, the shipped `http_api.v1.openapi.json` contract and the
  `semantic_rails.embedding` module. Use the command line, the MCP servers over stdio or the
  Python functions of `semantic_rails`.
