- On Snowflake, a call through the standard connector now runs its session in the package's
  `timezone`, as the ADBC connection already did. It ran in the zone of the named profile, the user
  or the account, which is `America/Los_Angeles` unless someone changed it. Answers change for a
  `TIMESTAMP_LTZ` clock in a UTC package, which was cut into days, weeks and months in that zone,
  and in any package where a `date_diff` between two columns, or a cast to text, reads a
  `TIMESTAMP_LTZ`. No statement is added.
- On Snowflake, in a UTC package, a `TIMESTAMP_TZ` clock is now counted on its day in UTC. It was
  counted on the day of its own offset, while the window compared it in the session's zone, so a
  row could be inside the window and in a period outside it. The SQL of a UTC package changes for
  every clock: it is read as `CAST(CAST(x AS TIMESTAMP_LTZ) AS TIMESTAMP_NTZ)`, which leaves a
  `DATE` and a `TIMESTAMP_NTZ` as they are. The window still compares the bare column. The same
  holds for `date_diff` between two columns, for `valid:` dates, and for `check`.
- An executor passed as `connection=` keeps its own session: run it in the package's `timezone`.
