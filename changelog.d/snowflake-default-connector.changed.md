- **Snowflake connects through the tested connector:** A package that writes `account` or `user` as a
  value, or uses `password_file` or `private_key_passphrase_file`, now connects through
  `snowflake-connector-python` (the `snowflake` extra). Before, it was given the experimental ADBC
  connector without asking for it. To keep ADBC, write `use_high_precision: true` under
  `connection:`, which is now the only option that picks it. If you installed only
  `snowflake-adbc`, add that line or install `snowflake`.
