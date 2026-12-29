# Semantic Rails docs

- [Writing a package](PACKAGE_AUTHORING.md): the folder, `package.yml`, `graph.yml`, model and
  metric files, the one-line grammar, which operations a measure allows, and every load finding.
- [The query call](QUERY_CALL.md): the call's keys, compositions that build on each other,
  listings with no metric, the arguments of `query()`, the reply and its verdicts, what is refused,
  `catalog` and `values`.
- [The Architect MCP](ARCHITECT_MCP.md): the server that builds and checks a package, its eight
  tools, and the Query server an asking agent uses.
- [Public contracts](CONTRACTS.md): the v1 contract JSON that dbt and SQLMesh read.
- [First 48 hours](FIRST-48-HOURS.md): moving a dbt project with MetricFlow definitions, step by step,
  with the [converter](../tools/metricflow_converter/README.md).

The worked package of every page is [`examples/pigeon`](../examples/pigeon). Install, the command
line and the two servers are in the top-level [README](../README.md).
