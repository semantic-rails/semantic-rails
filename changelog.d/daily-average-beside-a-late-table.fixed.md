- **A daily average beside a late table:** With `fill: zero`, `avg(orders per day)` counted a day
  with no order only up to the last day that every table of the call was loaded (`as_of: loads`).
  Beside a table whose load was late it divided by the days that had orders and read far too high.
  It now counts each covered day of its own table.
