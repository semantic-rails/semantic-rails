- The catalog offers numeric statistics on a `min` or `max` measure when its input is known
  to be numeric. For an untyped column, query and streaming export check its warehouse type.
  Existing numeric calculations keep working, and date or timestamp inputs receive a refusal.
