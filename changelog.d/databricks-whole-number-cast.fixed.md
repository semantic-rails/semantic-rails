- On Databricks, `cast(x, 'integer')` and `cast(x, 'bigint')` round to the nearest whole number, as
  on every other warehouse. They cut the fraction off before: hours of 1.75 and 2.90 cast to whole
  numbers summed to 3 and now sum to 5, and a rating of 4.6 was listed under 4. A text with a
  fraction, which was refused, is rounded too. Answers change for a package on Databricks that casts
  numbers with a fraction; to keep the whole number below, write `floor(x)`.
