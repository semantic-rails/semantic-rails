- **DuckDB 2.0.1 or later:** the lowest DuckDB version is now 2.0.1, where it was 1.5.6. An
  environment that pins an older one needs an update. Two kinds of answer change with it. A time
  with a zone that is written as text, `cast(x, 'varchar')`, and compared with a text such as
  `'2026-02'` counts the rows whose text passes, where DuckDB 1.5.6 counted none. A query with no
  visible rows gives a count of zero, where a window that ends after the year 2262 could fail.
