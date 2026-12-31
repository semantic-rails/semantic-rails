- **Names that end in a line break:** `profile`, the suggested links of `check` and the Architect's
  `solve_links` read a column whose name ends in a line break as that column. They read the one
  with the same name and no line break in its place, so its counts and values were shown, or the
  table could not be profiled when there was none. A table's name was read so too. The answers of
  `query`, `values` and `export` stay the same.
