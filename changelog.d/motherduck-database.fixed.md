- On MotherDuck every statement reads the database the connection names. A call's were sent to the
  account's default database, so it failed when that one had no such table, and read the wrong
  table when it had. `check` and `profile` could read a table of the same name in any database of
  the account.
