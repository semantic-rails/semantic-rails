- **Breaking:** Route groups are removed. An `AMBIGUOUS_PATH` refusal
  (`details.reason: route_decision_required`) keeps its flat `details.clarification.options`, one
  per route with its `meaning`, `decision` and ready `query`, but no longer carries `groups`,
  `options_total`, `groups_total`, `listed` or `ordered`, its message lists every route's
  meaning instead of the groups, and its hint no longer gives advice on groups. Over the MCP
  answer budget, such a refusal is no longer shortened group by group: it gets the same bounded
  `RESULT_TOO_LARGE` refusal as any other reply that does not fit. The `inspect` card's
  `reachable_entities` rows that need a route decision count `routes` only (no `groups`), and the
  Architect route census rows no longer carry `groups` or a fork's `decide_first.parts`.
