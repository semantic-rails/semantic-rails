- When a statement that runs beside the answer fails, the rows now come back. Before, a total or
  a count of unmatched rows that ran out of memory or time turned the whole call into `failed`.
  The check's own field is null, `not_measured` lists the check with a reason, and the text says
  so straight after the rows. `not_measured` is a new key of every query reply, `[]` when every
  check was measured. An error or a timeout before the rows are read still fails the call.
- The checks beside an answer share a time limit of their own: 10 seconds, or as long as the rows
  took when that was longer, within `timeout_s`. The count of unmatched rows runs first.
