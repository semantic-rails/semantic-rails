- A column beside `previous`, `rolling`, `ytd`, `qtd`, `mtd` or `running(... over all time)` counts
  the days of the call's window only. Before, when `from` fell inside a period, as `2026-03-15` does
  at month grain, the column also counted the first period's days before `from`, while its `total`
  did not, and a group with rows on those days alone was listed. A `running` in such a call, which
  starts with the window, started with those days too. Answers change for such calls. What
  `previous`, `rolling`, `ytd`, `qtd`, `mtd` and `running(... over all time)` read of a measure is
  as before.
