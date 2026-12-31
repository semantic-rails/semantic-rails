- **Groups with no rows:** a call may say `include_empty: true` to list every member of the entity
  it groups by, those with no matching row too. Counts and sums read `0` there, averages and ratios
  blank, and nothing reads `0` outside the days a table is declared to hold. The members come from
  the entity's `primary` table, under the caller's row conditions. A call whose groups no one such
  table lists is refused.
