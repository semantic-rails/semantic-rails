- A caller whose view has `sees_sql: false` no longer reads the line of a measure or metric in
  `definitions_used` and `closest`, nor in the text made from them: `expr` is null there. A line
  names the columns of its table and may hold a value, as `sum(net_cents) where kind = 'S'` does,
  and `catalog` already left it out for such a caller. The names are still given.
