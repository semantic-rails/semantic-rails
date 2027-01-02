- **Keys written with more or fewer zeros on PostgreSQL:** a `numeric` key that is 1.0 in one month
  and 1.00 in the next, or in another table, is read as one key by `fill: zero`, `previous` and
  `rolling`. Before, such a call could show 0 or a blank where there are rows. Numbers change only
  where one key is written in two ways.
