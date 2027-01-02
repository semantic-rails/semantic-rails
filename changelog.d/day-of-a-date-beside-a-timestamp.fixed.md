- In a package of another zone than UTC, a `DATE` column beside a `TIMESTAMP` column in one value
  keeps its day. `date_trunc('day', coalesce(due_on, paid_at))` read the date as a time in UTC and
  was a day early for it in every zone west of UTC, so an invoice due on 1 July counted in June. An
  `if` between the two, and a day in quotes beside a timestamp, were read the same way. A package in
  UTC gets the same SQL as before.
