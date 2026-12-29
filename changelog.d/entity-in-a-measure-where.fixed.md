- **Entity names in a measure's `where` are caught at load:** `sum(balance) where account is not
  null` on a table with `account_id: foreign account` is now refused as
  `measure_where_names_entity`, and the fix names the key column to test. Such a measure used to
  load, and every call then failed with only `the warehouse returned an error`. **Can stop a
  working package:** if the table also has a column named `account` that no `derived` line reads,
  list it under `dimensions`.
