- **Complete group coverage in grouped window totals:** Grouped `rolling`, `running`, `ytd`,
  `qtd`, and `mtd` queries now include every group that contributes to a period's total, even
  groups with no rows in that exact period, so group rows sum to the period total (answers may now
  return additional rows). `previous()` around these totals also carries prior-period values
  for groups with no row in that prior period.
