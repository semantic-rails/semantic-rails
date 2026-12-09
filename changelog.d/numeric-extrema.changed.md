- The catalog offers numeric statistics on a `min` or `max` measure when its input is known
  to be numeric. For an untyped column, query and streaming export check its warehouse type.
  Supported numeric columns keep their calculations. Date and timestamp inputs receive a
  refusal, as does DuckDB `BIGNUM` arithmetic that could silently round wide integers.
