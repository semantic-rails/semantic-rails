- **Covered days from a warehouse table:** Name the table that records your loads under `loads:` in
  `package.yml`, and write `as_of: loads` in a model file. Each run then reads the model's last
  covered day from the warehouse, so a daily load no longer changes the package or its revision.
  The loads table must be a separate table from model tables.
- **First covered day:** The loads table can also give the first covered day. A period that ends
  before it reads blank, never `0`, and the period that holds it is listed in
  `time.partial_periods` as `before_coverage`. If the days cannot be read or used, no period is
  filled and `not_measured` lists `coverage`.
- **`load_dates` check:** `check` tests the loads table, and warns when a table holds rows outside
  its covered days.
