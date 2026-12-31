- **Conditions beside `now()`:** Outside UTC, a condition between a derived column made with `now()`
  and a timestamp with a zone, both read through the counted table's own entity as in
  `person.until_now < person.seen_at`, could put two moments closer than the zone's offset in the
  wrong order. It now keeps the same rows as `until_now < seen_at`. Packages in UTC are not affected.
