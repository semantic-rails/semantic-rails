- **Warehouse tables with a dot in their name:** `profile` and the architect server's `solve_links`
  say that they can't read such a table, as no package can. Read it through a view with a plain
  name. On PostgreSQL, with a database named like its schema, they read another table with no error:
  in a database `shop`, the table `a.b` of the schema `shop` was read as the table `b` of the schema
  `a`. Elsewhere the warehouse refused the statement.
