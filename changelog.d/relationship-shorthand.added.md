- Omit a link's model in `graph.yml` when exactly one holds the required keys, or select
  it by filename. Use `->?` for an optional lookup that allows missing keys.
- List the columns that identify a row with `unique: [store_id, order_id]`. Package
  checks verify the combination.
