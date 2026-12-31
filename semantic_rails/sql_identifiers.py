"""One spelling for warehouse relations: the raw dotted form.

The SQL renderer splits an authored relation such as ``sales-data.fct orders``
on its dots and quotes each part, so a part may hold spaces, hyphens or quotes
but never a dot. Authoring and introspection accept and return that form.
"""

from __future__ import annotations

import re

# The endings by which DuckDB 2.0 takes a table that the database lacks for a file, also with .gz,
# .zst or ?... after them, and an address (https://, s3://), which needs no ending. In an absolute
# path any ending counts, so one that a later version adds opens no other folder.
_FILE = re.compile(
    r"(^|\.)(avro|csv|db|ddb|duckdb|fgb|geojsonl?|gpkg|gz|jsonl?|ndjson|parquet|shp|tsv|xlsx|zst)"
    r"(\?|$)|^\w+:[/\\]|^[/\\~].*\.",
    re.IGNORECASE,
)


def names_a_file(relation: str, warehouse: str | None) -> bool:
    """Whether a relation's dotted name is one that DuckDB reads as a file or an address where the
    database has no such table (its replacement scans)."""
    return warehouse in ("duckdb", "motherduck", "ducklake") and bool(_FILE.search(relation))


def relation_parts(relation: str) -> list[str] | None:
    """A relation's dotted parts (at most three), or None when it cannot be one."""
    parts = str(relation or "").strip().split(".")
    # A relation is a dotted sequence of names, not a SQL fragment or a path.
    if len(parts) > 3 or not all(
        part and part.isprintable() and not any(ch in "/\\" for ch in part) for part in parts
    ):
        return None
    return parts


def quote_identifier(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'
