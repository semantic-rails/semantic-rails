- **Times compared as text on DuckDB 1.5.** A filter or a measure that compares
  `cast(x, 'varchar')` of a time with a zone with a text such as `'2026-02'` now counts the rows
  whose text passes. DuckDB 1.5.6 read such a text as a time and counted no row.
