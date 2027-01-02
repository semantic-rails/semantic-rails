- **PostgreSQL names in other letters than the table's:** the live check `columns_exist` reports a
  table, a schema or a column that the package writes with other capitals than PostgreSQL holds,
  such as `Amount` for `amount`. It passed such a name, and every call that read it then failed with
  "column does not exist".
