- **Snowflake standard connector auth and config:** Inline passwords and PEM private keys
  (encrypted or unencrypted) now work directly with the `snowflake` extra instead of failing by
  routing to the uninstalled ADBC driver (pass `use_high_precision: true` to opt into ADBC).
  Inline `account` and `user` also now work alongside `token_env`, `authenticator`, and timeout
  options.
