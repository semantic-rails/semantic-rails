- **Files the Query MCP's `export_dataset` may write:** It no longer writes into the package folder,
  where an added file kept the package from loading, and it replaces no file that is not named
  `.csv` or `.parquet`. A hidden folder there, which a package does not read, still works.
