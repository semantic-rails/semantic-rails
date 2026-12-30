- **Empty totals on DuckDB 1.5.** A query with no visible rows now returns a count of zero
  when its window ends beyond the range of a nanosecond clock.
