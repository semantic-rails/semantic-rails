- **Values that are no number:** A stored `NaN` or infinity, such as a division by zero leaves in a
  DuckDB table, now reads `NaN`, `Infinity` or `-Infinity` in an answer, in `values` and in an
  export's preview. It read as blank, like a row with no value. Answers change for such data: a cell,
  a total or a summary that was null in the typed result is now that text.
