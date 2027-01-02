- **Members listed after the last covered day:** A call with `include_empty` and a count failed with
  "the warehouse returned an error" when its window started after the last covered day, for a date in
  `as_of` and for a loads table that gives no first day. It now answers, with the count blank. A
  count that comes back blank for any other days still fails the call, now also for a table that
  has a first covered day.
