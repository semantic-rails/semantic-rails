- **Metric unit inheritance, out-of-coverage `empty: zero`, entity `values()`, and text output:**
  Filtered and derived metrics without an explicit `as <unit>` now inherit the unit of their
  underlying measure or metric in query replies, and `render_text()` displays each column's unit in
  its header while preserving exact numeric values. Measures with `empty: zero` now return blank
  rather than fabricating `0` for an ungrained window starting strictly after data coverage
  (`as_of` or `data_through`). `values()` now accepts entity names, roles, and entity chains that
  `query(by=...)` accepts, with full caller-view enforcement. DuckDB missing-table errors no longer
  include DuckDB's fuzzy `Did you mean "..."?` table suggestion.
