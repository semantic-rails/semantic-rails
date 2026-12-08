- **Breaking:** The natural-language planner is removed: the `semantic-rails ask` and
  `semantic-rails plan` commands, the query MCP's `plan` tool and the HTTP `POST /api/v1/plan`
  route are gone, with the question classifier and its `OUT_OF_SCOPE` refusal. An agent finds
  names with `catalog` and `values` and sends the call itself with `query`.
