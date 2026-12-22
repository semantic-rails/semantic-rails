- When a Snowflake connection mixes options of its two drivers, the refusal lists the options it
  can take. The list no longer has `statement_timeout_seconds`, which no connection takes:
  `timeout_s` sets how long a call may run.
