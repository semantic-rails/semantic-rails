- `may_be_added_up` is false for a sum or a difference in which a measure reads blank where no row
  matched, such as a snapshot balance or a measure set to `empty: blank`. A group missing on that
  side has a blank row, so the rows added up to less or more than the total stated beside them.
  It is also false across groups for `previous` without `fill: zero`, where a group with rows only
  in the earlier period is not listed.
