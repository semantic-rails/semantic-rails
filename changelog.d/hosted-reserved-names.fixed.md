- On BigQuery, Databricks and Athena, a table, a column or a name of the engine's own that is a word
  the warehouse reserves, such as `hash`, `window` or `groups` on BigQuery and `first` or `table` on
  Athena, is written in quotes. BigQuery refused every call that filled empty periods for each group.
