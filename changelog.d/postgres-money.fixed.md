- On PostgreSQL, a `money` column now comes back as a decimal, in the places of the database's
  currency: `5.00`. It came back as a whole number of cents, `500`, in `query`, `values`, `export`
  and the smallest or largest of a column. A result over a table with a `money` column that an
  earlier version returned should be read again.
- A sum of a `money` column is now answered with and without groups, its total too. With groups it
  lost every total of the call, and without groups the call failed. A sum of an `interval` column
  had the same fault.
- An average or a share of a `money` column, or a number compared or combined with one, is refused
  with a message that names the derived decimal column to write. It failed with PostgreSQL's own
  error.
- On PostgreSQL, an `oid` of 2147483648 or more no longer comes back as a negative number, a
  `regproc` column is refused with the derived column to write, where its number came back, and an
  empty `"char"` is an empty text.
- On PostgreSQL, `column_summaries` now holds the median of a `money` or an `oid` value column. It
  was null.
- A PostgreSQL statement over a table with a `money`, `oid` or `regproc` column first asks the
  server for the types of its result, without running it. No other statement costs more.
