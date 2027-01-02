- **Totals over tables covered from different days:** With `as_of: loads`, `running`, `ytd`, `qtd`,
  `mtd` and `rolling` of a formula such as `revenue - spend` or `revenue / spend` now add up only the
  periods in which every table of the formula is covered. Before, revenue of periods whose spend was
  never loaded was counted too, so a running margin or return read too high.
