- **Texts with a backslash on PostgreSQL:** Such a text is now written as `E'...'`, so it reads the
  same whatever the session's `standard_conforming_strings` is, also in a session that a program
  passes as an executor. Answers on the engine's own connection stay the same. The SQL of
  `contains`, `starts_with` and `ends_with` now ends in `ESCAPE E'\\'`.
