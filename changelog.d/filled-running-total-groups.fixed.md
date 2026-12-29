- With `fill: zero`, a call with `rolling`, `running`, `ytd`, `qtd` or `mtd` and a `by` lists every
  group the total reads a row of also in a period after the last filled one. The fill ends where the
  first of the tables read ends, so a `rolling(sold - refunded, 3 months)` for June left out a region
  with a refund in April and no sale in June once refunds ended in April, and the regions added up to
  less than the month. Answers change for such calls, which now return more rows, and
  `time.empty_periods.omitted` no longer counts the pairs those rows show.
