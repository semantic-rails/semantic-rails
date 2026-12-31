- **Derived columns made with `now()`:** Outside UTC, a measure that names such a column now gives
  what the same formula gives written out. With `until_now: coalesce(closed_at, now())`,
  `date_diff('day', opened_at, until_now)` could be a day off near midnight where `opened_at` has a
  zone. Packages in UTC are not affected.
