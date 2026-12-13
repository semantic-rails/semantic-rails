- The Architect can inventory keys and dates with `list_tables(keys_only=true)` and test
  candidate entity groups with `solve_links`. A live check offers scoped link suggestions
  for isolated and entityless models. The server tracks untested tables across batches
  and tests exact duplicate rows as possible lookups. Pair cardinality uses complete tuples
  and reports excluded rows separately. All suggestions require author review.
  Check summaries show warnings for links and foreign keys with no matches among
  populated keys before other warnings.
