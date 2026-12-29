- A `for` entry that names a metric keeps a member with no row where the value the metric reads
  there passes, as an entry that names a measure does: with `same_visits: visits`,
  `member with same_visits = 0` now lists the members who never came. Before, every such member was
  left out with no mark, for each comparison that 0 passes (`= 0`, `< 2`, `!= 2`), and
  `for[].passing` left them out too. A ratio and a statistic over no rows stay blank and pass no
  test. Answers change for such calls, and for a metric with such an entry in its own `for:`.
