- **Renamed columns in `valid:`:** a call reads the versions of a table by the columns that the renames
  stand for, as `check` does. It read columns of the renames' own names. Where the table had none,
  every call that read the table failed. Where it had some, the answer went by the wrong dates, with
  no error. A package with such a rename gets a new revision and a new semantic hash once, so what
  was pinned to the old ones, such as an approval, has to be made again. Its contract names the
  table's own columns in place of the renames.
