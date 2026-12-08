"""The suite's datasets: build the ones the suite builds, and fingerprint all of them.

A dataset is one DuckDB file. Frozen data stays where it is, outside the suite, is listed in
datasets.yml, and is only ever opened read-only. A dataset the suite builds lives in its own folder,
datasets/<name>/, with its build script and its own dataset.yml.

  build <name> ...          run the dataset's build script and make its DuckDB file again
  fingerprint --write ...   work out each dataset's fingerprint and write it into the file that lists it
  check ...                 work the fingerprints out again and fail on any difference

With no name, every dataset. Run (from the the suite folder):"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import subprocess
import sys
from decimal import Decimal

from . import common

ENTRY_KEYS = [
    "name",
    "file",
    "schema",
    "frozen",
    "build",
    "built_by",
    "sources",
    "note",
    "used_by",
    "sha256",
    "sources_sha256",
    "tables",
]


def canon(value):
    """One value in the fixed form the digest hashes."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return float(format(value, ".12g"))
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value == value else "NaN"
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return f"{value.total_seconds():.6f}s"
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [canon(v) for v in value]
    if isinstance(value, dict):
        return {str(k): canon(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    return str(value)


BIG_TABLE = 2_000_000  # above this many rows a table's digest is of a summary, not of every row


def summary_digest(con, table: str) -> str:
    """For a table too big to write out row by row: per column, how many values, the smallest, the
    largest, and for a number the sum. Worked out by the warehouse, hashed here."""
    parts = []
    for column, kind in [(r[0], r[1]) for r in con.execute(f'DESCRIBE "{table}"').fetchall()]:
        numeric = any(
            word in kind.upper() for word in ("INT", "DECIMAL", "DOUBLE", "FLOAT", "NUMERIC")
        )
        total = f', sum("{column}")' if numeric else ""
        row = con.execute(
            f'SELECT count("{column}"), min("{column}"), max("{column}"){total} FROM "{table}"'
        ).fetchone()
        parts.append([column] + [canon(v) for v in row])
    return hashlib.sha256(
        json.dumps(parts, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def table_fingerprints(entry: dict) -> dict[str, dict]:
    con = common.connect(entry)
    try:
        schema = entry.get("schema")
        names = [
            r[0]
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY table_name",
                [schema],
            ).fetchall()
        ]
        out: dict[str, dict] = {}
        for name in names:
            count = con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
            if count > BIG_TABLE:
                out[name] = {
                    "rows": count,
                    "digest": summary_digest(con, name),
                    "digest_of": "summary",
                }
                continue
            cursor = con.execute(f'SELECT * FROM "{name}"')
            columns = [d[0] for d in cursor.description]
            rows: list[str] = []
            while True:
                chunk = cursor.fetchmany(50_000)
                if not chunk:
                    break
                rows += [
                    json.dumps([canon(v) for v in row], separators=(",", ":"), ensure_ascii=False)
                    for row in chunk
                ]
            rows.sort()
            digest = hashlib.sha256()
            digest.update(json.dumps(columns, separators=(",", ":")).encode("utf-8"))
            for row in rows:
                digest.update(b"\n")
                digest.update(row.encode("utf-8"))
            out[name] = {"rows": len(rows), "digest": digest.hexdigest()}
        return out
    finally:
        con.close()


def build(name: str, entry: dict) -> int:
    if entry.get("frozen"):
        print(f"skip  {name}: frozen data is never built again by the suite")
        return 0
    home = pathlib.Path(entry["home"])
    script = entry.get("build")
    if not script:
        print(f"FAIL  {name}: dataset.yml names no build script")
        return 1
    path = pathlib.Path(entry["path"])
    if not str(path).startswith(str(common.DATASETS)):
        print(f"FAIL  {name}: a built dataset's file is inside datasets/")
        return 1
    for stale in (path, path.with_suffix(path.suffix + ".wal")):
        if stale.exists():
            stale.unlink()
    if script.endswith(".py"):
        done = subprocess.run([sys.executable, "-I", script], cwd=home.parent, check=False)
        if done.returncode != 0:
            print(f"FAIL  {name}: {script} ended with code {done.returncode}")
            return 1
    else:
        import duckdb

        con = duckdb.connect(str(path))
        try:
            con.execute("SET TimeZone = 'UTC'")
            con.execute((home.parent / script).read_text(encoding="utf-8"))
        finally:
            con.close()
    if not path.exists():
        print(f"FAIL  {name}: {script} ran, and {path.name} was not written")
        return 1
    print(f"built {name}: {path}")
    return 0
