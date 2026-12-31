- **Snowflake lower-case quoted identifiers:** Preserve double quotes on lower-case and mixed-case
  identifiers written in double quotes in package definitions (such as `sum("amount")` or
  `derived: {amt: '"amount"'}`) and read from Snowflake's catalog, so Snowflake reads the exact
  quoted column or table rather than folding it to upper case. Unquoted identifiers continue to
  fold to upper case as before.
