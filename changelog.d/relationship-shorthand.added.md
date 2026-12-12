- Declare lookups and memberships in `graph.yml` with `>`, `>?` and `<>`. Omit the model
  when exactly one holds the required keys, or select it by filename.
- Declare the columns that identify a row with `unique: store_id + order_id`. Package
  checks verify the combination and allow missing references on optional `>?` lookups.
