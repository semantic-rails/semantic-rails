- **Shorter SQL under row conditions:** Outside UTC, a call under a caller's row conditions that reads
  a date or a timestamp from a dated table sends a much shorter statement before its answer. That
  statement computes the call's values first, and it repeated an operation for every way to it; it
  now leaves out a way whose rows all take another one too. What is computed, for which rows, and
  what is refused stay the same. Packages in UTC are not affected.
