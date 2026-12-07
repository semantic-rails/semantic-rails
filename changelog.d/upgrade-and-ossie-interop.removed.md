- **Breaking:** Package upgrade and Apache Ossie interchange are removed: the
  `semantic-rails project upgrade`, `semantic-rails export --format ossie` and
  `semantic-rails import --from ossie` commands and the Architect MCP's `upgrade_project` tool
  are gone (the Architect server lists 29 tools). A package that still holds a form earlier
  releases accepted is refused at load with `INVALID_CONFIG` and a hint naming the current form,
  as before; rewrite it by hand. Those hints, and the hints `project validate`, `project_status`
  and a failed Architect write gave, no longer point at `project upgrade`.
  `semantic-rails export-contract` is unchanged.
