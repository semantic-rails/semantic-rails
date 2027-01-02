- **Hidden names in the warehouse's error text:** `query` and `values` now withhold
  `warehouse_error.message` from a caller when it holds a name that their view hides, or a column
  that such a name stands for. A warehouse may offer one in place of a column that is missing.
