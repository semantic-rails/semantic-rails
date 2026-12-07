- **Breaking:** 0.4.0 is a new engine. A package is one folder of small YAML files
  (`package.yml`, `graph.yml`, `models/`, `metrics/`) in which every definition is one line of a
  small, closed grammar, with no SQL. An agent asks one JSON call by name (`metrics`, `by`,
  `where`, `for`, `having`, `time`, `order`, `limit`, `offset`, `dry_run`) and gets the SQL, the
  rows and a verdict: `defined`, `composed`, `more_than_one_meaning`, `not_available`,
  `invalid_request` or `failed`. See [Writing a package](docs/PACKAGE_AUTHORING.md) and
  [the query call](docs/QUERY_CALL.md).
- **Breaking:** A 0.3 package does not load as it stands: rewrite it in the new format. Its
  `policies.yml`, segments, examples and `caveats.yml` are refused as `file_not_read`, a `tests/`
  folder is noted and not read, and each key the new format dropped is refused with its
  replacement named. A 0.3 call is answered `invalid_request`, naming each key it does not have
  with its fix (`select` becomes `metrics`, `group_by` becomes `by`).
- **Breaking:** The Python facade is `load_package`, `check_package`, `catalog`, `values`,
  `query`, `render_text`, `export_contract` and `profile`, with their types. The 0.3 engine's
  modules are removed with it.
