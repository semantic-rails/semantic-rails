- **Values that aren't UTF-8 in row conditions:** a text with half of a surrogate pair is now
  `invalid_request` at its parameter. Snowflake was sent it as it is.
