- The `snowflake` extra needs `snowflake-connector-python` 4.7.4 or later. Before 4.7.4 the driver
  handed over a result with fewer rows than Snowflake had counted as if it were whole, and the
  answer lacked them. Now such a call is `failed`.
