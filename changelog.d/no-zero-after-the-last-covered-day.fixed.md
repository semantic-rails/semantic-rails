- **The last covered day.** Where the loads table says that a model (`as_of: loads`) is loaded up
  to a day, a later period or window with no row of it now reads blank and not `0`, as a period
  before its first covered day does; `previous` of such a period is blank too. Rows the table
  already holds there still count. `running`, `ytd`, `qtd`, `mtd` and `rolling` end with the period
  of that day: a later one repeated the last total as if nothing had been added. A model with a date
  in `as_of`, or with none, answers as before.
