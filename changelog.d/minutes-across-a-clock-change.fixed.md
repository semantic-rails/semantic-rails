- **`date_diff` in minutes and hours, where the clocks change:** Outside UTC, minutes and hours
  between two timestamps with a zone are now those that pass. A ticket open for 20 minutes while New
  York's clocks went back read `-40`, and every interval with one change of the clocks in it was off
  by that change. `date_diff('hour', x, date_add('hour', 48, x))` is now 48 all year, as
  `conversion(..., within 48 hours)` already counted.
- **`date_diff` in minutes and hours between two types of timestamp:** Outside UTC, a timestamp with a
  zone beside a plain one, which is stored in UTC, was off by the zone's distance from UTC. Both are
  now read as moments. Days and longer units, two plain timestamps, dates and packages in UTC answer
  as before.
- **`date_diff` in minutes and hours of a moved timestamp on BigQuery:** Outside UTC, a `TIMESTAMP`
  that `date_add` moved was read on UTC's clock, and is now read on the package's, as on every other
  warehouse. `date_diff('hour', started_on, date_add('hour', 1, started_at))` was off by the zone's
  distance from UTC. Days that `date_add` adds there follow the zone's calendar.
