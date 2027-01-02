- A `derived:` column of a linked table reads blank for a row whose key names no member there, as a
  stored column does. An `if` with an else, `coalesce` or a test for blank gave such a row a value,
  so a split counted it in a group its filter left out.
- A filter on a linked table leaves out every row without a member there, as documented.
