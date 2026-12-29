- A call with many `previous` or `rolling` columns reads its rows once more for each, where each
  one doubled the reads on a warehouse that runs a CTE anew at each use. On DuckDB five measures,
  each beside last month and last year, ran out of memory; they answer now, and answers are the
  same.
