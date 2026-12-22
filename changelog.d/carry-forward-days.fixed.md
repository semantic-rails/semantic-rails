- A balance with `gaps: carry_forward` grouped by `any()` stands in every group its account
  reaches, as it does with `gaps: none`. Before, each balance was read in one of its groups, and
  not always the same one, so the answer could change from one run to the next.
- With `gaps: carry_forward`, every row a member has on the last day read is counted, as with
  `gaps: none`. Before, one of them was read, and which one was not fixed. Only answers over faulty
  data change: a member with two rows on that day, or looked up through a key held twice or with
  two versions at once, now has each counted, and so do the rows that name no member. The live
  checks report repeated days and keys.
