- **Entities that have a member:** a call's `for` may test the members of an entity with no measure
  that counts them, such as `account with any(user).country = 'US'` or
  `shop with not any(tag where label = 'vip')`. Each entity is kept once, so nothing is counted
  twice. It reads child tables and `<->` bridges, a bridge with `valid:` as of now, under the
  caller's row conditions. Two tests that could be of one member or of two are refused, with both
  ways to write them.
