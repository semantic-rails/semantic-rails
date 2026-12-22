- A package's `timezone` is held to the exact spelling of the IANA list on every machine, and the
  finding names it: `america/denver` is `bad_value`, with the fix `write timezone: America/Denver`.
  It loaded where the file system ignores case, as on macOS, and was refused elsewhere. Aliases
  such as `US/Mountain` load as before.
