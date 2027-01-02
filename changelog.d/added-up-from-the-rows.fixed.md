- `may_be_added_up` is false for a sum or a difference with a row that is blank because the stored
  amounts of one side are, while the total stated beside the rows counts the other side. It stays
  true when no row is blank, when the columns beside it show both sides blank in the same rows, and
  when the whole column is blank. It is also false when the reply does not hold every row, or the
  call has a `having`, unless the column is made of counts only.
- `may_be_added_up` is false across periods for `previous` when a group or a period with earlier rows
  only may be missing: with a `by` and no `fill: zero`, or in a window with periods that are not
  listed. Values, rows and SQL are the same.
