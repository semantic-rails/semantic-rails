- **The day after a date is the day after it in every time zone.** In a package west of UTC,
  `date_trunc('day', date_add('day', 1, signed_on))` gave `signed_on` itself, and the month after
  1 February came out as February. A date in quotes was read a day early in the same way. On
  PostgreSQL, the day of a moved timestamp with a zone, as in
  `date_trunc('day', date_add('hour', 6, opened_at))`, was wrong for rows near midnight in every
  package that is not in UTC. Answers change for such dimensions and conditions only.
