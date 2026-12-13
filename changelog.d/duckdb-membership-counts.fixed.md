- DuckDB checks repeated inputs to `any()` together when counting unmatched rows, keeping
  the original row counts and distinct missing keys while reducing memory use.
