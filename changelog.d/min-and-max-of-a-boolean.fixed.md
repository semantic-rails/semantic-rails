- **`min` and `max` of a boolean on PostgreSQL:** a measure such as `any_open: max(is_open)` failed,
  since PostgreSQL has no `MIN` or `MAX` of a boolean. The call is now written again with the first
  value in the type's own order, and so is one of a `uuid` or a `jsonb` column. A call that reads no
  such column is sent as before.
