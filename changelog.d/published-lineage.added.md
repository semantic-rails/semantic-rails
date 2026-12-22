- `catalog(package, tables_read=True)` gives each entry the tables and columns it reads on its own,
  as a dry run that names only that entry reports them, under the same `caller_view`. No warehouse
  is opened, and a catalog asked for without it reads as before.
