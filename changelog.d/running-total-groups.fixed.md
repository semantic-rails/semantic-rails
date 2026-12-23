- A call with `rolling`, `running`, `ytd`, `qtd` or `mtd` and a `by` lists, in each period shown,
  every group the total reads a row of. Before, a group with no row in the period itself was left
  out with no mark, so the groups added up to less than the period's total: a balance by region for
  March missed each region whose last change was in January. Answers change for such calls, which
  now return more rows. `fill: zero` answered them rightly before, and answers as it did.
- `previous` around such a total, as in `previous(ytd(amount), 1 year)`, reads the total a group had
  in the period before also where the group had no row in that period itself. It was blank there.
