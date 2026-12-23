- On Snowflake, a password or a private key given as a value in `connection=` works with the
  `snowflake` extra. Such a map picked the ADBC connector, whose driver no extra installs, and
  failed with `Could not load snowflake`. With `connect_timeout_seconds` or `read_timeout_seconds`
  beside it, it was refused, though the documentation lists both. To use the ADBC connector with
  a secret given as a value, add `use_high_precision: true`.
- On Snowflake, a written `account` and `user` work beside `token_env`, `authenticator` and the
  timeouts.
- On Snowflake, the standard connector takes a private key as PEM text, encrypted or not. It took
  only the base64 text of the DER form.
