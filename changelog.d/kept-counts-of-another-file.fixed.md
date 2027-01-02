- **Kept counts of unmatched rows when a link is moved:** With `SEMANTIC_RAILS_READ_ONCE` set to
  `checks`, a call now keeps and uses no count if a link or a folder led DuckDB to another file than
  the one the engine had looked at. Before, a link moved while a call opened its file, and moved
  back at once, could leave the other file's count behind for later calls.
