- On Snowflake, column summaries no longer fail to compile with "Function TRY_CAST cannot be
  used with arguments of types NUMBER and FLOAT". A value column's median reads any numeric
  type, keeps a float's digits, and is blank for a date, a time or a text.
- On Snowflake, `check --against` numbers the rows it compares in an order, which
  Snowflake requires.
