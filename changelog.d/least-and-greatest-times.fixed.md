- **Times with a zone, when the clocks go back:** `column_summaries` could name a wrong least or
  greatest time in grouped calls and listings without a time grain, where the right one lies in the
  hour that comes twice. It now compares the moments, not the clocks. Rows, totals, counts and SQL
  stay the same.
