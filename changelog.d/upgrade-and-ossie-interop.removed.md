- **Breaking:** Package upgrade and Apache Ossie interchange are removed: the
  `semantic-rails project upgrade`, `semantic-rails export --format ossie` and
  `semantic-rails import --from ossie` commands and the Architect MCP's `upgrade_project` tool
  are gone. 0.4.0 reads and writes no Ossie document. A package in an earlier form does not
  load: each key the new format dropped is `unknown_key`, with the keys accepted there; rewrite
  it by hand. `semantic-rails export-contract` remains.
