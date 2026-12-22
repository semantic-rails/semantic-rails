- On a connection the engine opens itself, a call now sets the session's time zone and statement
  timeout once, and again only when a statement needs another value. It read, set and restored
  them around every statement. A PostgreSQL call of five statements makes 34 round trips instead
  of 94. Snowflake and Databricks calls send fewer session statements for the same reason. Each
  statement still stops at its own time limit.
