- Numeric statistics and arithmetic on a `min` or `max` measure now require a known numeric
  input. If an existing measure uses an untyped amount column, write the cast in the measure,
  for example `max(cast(amount, 'decimal(18,2)'))`. This also applies to explicit `allow`
  entries and metrics defined in the package.
