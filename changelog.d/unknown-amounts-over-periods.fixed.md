- `running`, `rolling`, `ytd`, `qtd` and `mtd` of a sum are blank where every amount they read is
  blank, also when a period without rows is listed for another measure or by `fill: zero`. They
  read 0 there, and a difference of two such sums read the other amount. `sum(x per day)` follows
  the same rule beside the days that a fill adds.
