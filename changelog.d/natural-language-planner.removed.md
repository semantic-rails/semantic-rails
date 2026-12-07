- **Breaking:** The natural-language planner is removed: the `semantic-rails ask` and
  `semantic-rails plan` commands, the query MCP's `plan` tool and the HTTP `POST /api/v1/plan`
  route are gone. An agent writes the query call itself from `discover`, `inspect` and
  `valid-values`, then runs it with `execute` (`semantic-rails query`, `POST /api/v1/query`).
  A call to `plan` over MCP gets `UNKNOWN_MCP_TOOL`. `SEMANTIC_RAILS_MCP_HIDE_PLAN` and the
  adapter's `hide_plan=` argument are still accepted but have no effect. The plan benchmark
  gate (`scripts/benchmark_plan.py`) and the planner accuracy gate of `scripts/mcp_context.py`
  are removed with it. The question classifier goes too: `validate`, `compile` and `query` no
  longer refuse a call with `OUT_OF_SCOPE`, and `discover` no longer returns an `out_of_scope`
  block for an off-topic question; its `low_relevance` floor stays.
  The query MCP's `execute` description now says "Only 'run' costs a warehouse read" where the
  plan-hidden text said "reads the warehouse"; the meaning is the same.
