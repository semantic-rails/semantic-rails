- Every query reply has a new key, `statement_sent`: whether a statement of the call went to the
  warehouse. It is `false` on a dry run and on a refusal the definitions decide. Three refusals
  come only after the warehouse was asked, and their text said "nothing was run": a literal of a
  type the warehouse refuses, two columns whose types do not compare, and a ClickHouse date out of
  range. They now have `true`, and the text says that a statement was sent and no rows came back.
