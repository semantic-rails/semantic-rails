- **Dimensions no other table can use:** Loading and `check` now report `stranded_sibling_dimensions`
  when a model without a `primary` or `unique` key lists dimensions that belong on another model of
  the same table, such as attributes left out of a `distinct:` lookup. It is information and never
  stops a load.
