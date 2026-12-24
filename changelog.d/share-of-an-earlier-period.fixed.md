- `share(previous(amount, 1 month) across region)` divides by every region of the month before. It
  left out each region with no row in the month shown, with no mark, so a region with 20 of last
  month's 80 could read 1 where 0.25 is right. Answers change for such calls: each period now lists
  every region of the earlier one, so the shares add up to 1.
- `previous(previous(amount, 1 month), 1 month)` reads the value two months back, as
  `previous(amount, 2 months)` does, also for a group with no row in the month between when another
  group has one there. It was blank.
