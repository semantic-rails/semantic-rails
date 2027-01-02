- A `derived:` column that is a clock, and that `dimensions` does not list, is refused in `by`,
  `order` and `count_distinct` as any other clock is. Group by time with `time.grain`, or list it.
