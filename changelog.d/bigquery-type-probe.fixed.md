- On BigQuery, a call that compares two columns no longer fails as it reads their types. The
  statement used an outer join with no equality between its two sides, which BigQuery refuses.
