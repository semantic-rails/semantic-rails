- `create_project(from_dbt=...)` lists each dbt table under the name a model file needs: bare only
  when it is in the package's own `schema`, and otherwise with its schema, and with its database
  when that differs too. Before, a project that builds into several schemas could list a staging
  table as if it were in the package's schema.
- `create_project(from_dbt=...)` lists the tables in the package's schema first, so they are the
  last to be left out of a long list, and the reply says which of the rest `list_tables` and
  `profile_table` can read. It names the manifest's schema only when none of dbt's tables is in the
  package's.
