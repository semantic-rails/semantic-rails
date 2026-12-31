- **Files the Query MCP's `export_dataset` may write:** It no longer writes into the package folder,
  where an added file kept the package from loading, and it replaces no file that is not named
  `.csv` or `.parquet`. A new file has one of these endings or none. A hidden folder of the package,
  which it does not read, still works.
