- `query`, `catalog` and `values` take a `caller_view` that limits what one caller may see:
  `hidden_names`, row conditions by entity whose values are bound as statement parameters, whether
  shared tables are accepted, and whether the caller sees SQL. A hidden name is `not_available`,
  `not_permitted`, in every spelling a call can write: an entity alone, as any step of a chain
  (`customer.store`) and through each of its roles; a `derived:` column that reads a hidden column
  is hidden with it; a call by time whose measure a hidden clock dates is refused, and so is a
  snapshot measure with no time; and where a statement of an answer reads a column a hidden name
  stands for, the reply's SQL and lineage are withheld. A view never fails open: a `hidden_names`
  entry the package does not define is `invalid_request` at `caller_view.hidden_names`, a table
  that cannot reach a filtered entity is refused, and every statement is checked against the view
  before it is sent. A condition tested through a dated table is tested at the row's own moment in
  the package's `timezone`. Three limits in 0.4.0: a row condition relies on the keys the package
  declares (`check` fails `key_unique` where the data breaks one); overlapping versions on an
  entity whose only table is dated count a row once for each (`check` reports `valid_overlaps`);
  and ClickHouse binds no parameter, so a call under a row condition is `unsupported` there. See
  [the arguments of `query()`](docs/QUERY_CALL.md#the-arguments-of-query-beside-the-call).
