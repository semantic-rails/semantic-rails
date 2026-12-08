"""Writes a small DuckDB file of Pigeon's tables, so the examples run on rows.

    python examples/pigeon_data.py              # writes examples/pigeon/pigeon.duckdb
    python examples/pigeon_data.py my.duckdb    # or the file you name

The file holds the schema `pigeon` with the six tables `examples/pigeon` describes: the columns
its models name, and a few rows whose keys all match. With no argument it is written where the
package's own `connection: {path: pigeon.duckdb}` reads it, so the command line runs on it; a
call from Python may also name any copy, as `connection={"path": "my.duckdb"}`.
"""

from __future__ import annotations

import sys
from pathlib import Path

# table -> (its columns, its rows)
TABLES = {
    "accounts": (
        "account_id INTEGER, owner_user_id INTEGER, billing_user_id INTEGER, "
        "created_at TIMESTAMP, account_name VARCHAR, plan VARCHAR, region VARCHAR",
        "(1, 1, 1, '2025-11-02', 'Acme', 'pro', 'eu'), (2, 3, 3, '2025-12-10', 'Birch', 'free', "
        "'us'), (3, 4, 4, '2026-01-05', 'Cedar', 'pro', 'us'), "
        "(4, 5, 5, '2026-01-20', 'Dune', 'starter', 'eu')",
    ),
    "users": (
        "user_id INTEGER, account_id INTEGER, created_at TIMESTAMP, country VARCHAR, role VARCHAR",
        "(1, 1, '2025-11-02', 'DE', 'owner'), (2, 1, '2025-11-05', 'FR', 'member'), "
        "(3, 2, '2025-12-10', 'US', 'owner'), (4, 3, '2026-01-05', 'US', 'owner'), "
        "(5, 4, '2026-01-20', 'ES', 'owner')",
    ),
    "campaigns": (
        "campaign_id INTEGER, account_id INTEGER, campaign_name VARCHAR, channel VARCHAR",
        "(1, 1, 'Winter', 'newsletter'), (2, 3, 'Launch', 'promo')",
    ),
    "email_sends": (
        "sender_user_id INTEGER, campaign_id INTEGER, sent_at TIMESTAMP, status VARCHAR",
        "(1, 1, '2026-01-10 09:00', 'delivered'), (2, 1, '2026-01-11 09:00', 'bounced'), "
        "(4, 2, '2026-02-03 10:00', 'delivered'), (4, 2, '2026-03-04 10:00', 'delivered')",
    ),
    "sms_sends": (
        "account_id INTEGER, sent_at TIMESTAMP, segments INTEGER, cost_usd DECIMAL(10, 2)",
        "(1, '2026-01-12 08:00', 1, 0.05), (3, '2026-02-14 08:00', 2, 0.10)",
    ),
    "credit_balances_daily": (
        "account_id INTEGER, balance_date DATE, balance_usd DECIMAL(10, 2)",
        "(1, '2026-01-01', 10.00), (1, '2026-01-02', 9.50), (3, '2026-01-01', 20.00), "
        "(3, '2026-01-02', 19.00)",
    ),
}


def build(path: Path) -> None:
    """Pigeon's tables in a new DuckDB file at `path`, in the schema `pigeon`. A file named like
    the schema makes the schema's bare name ambiguous in DuckDB, so every table is written with
    its catalog first."""
    import duckdb

    if path.exists():
        raise FileExistsError(f"{path} is already there; remove it or name another file")
    catalog = '"' + path.stem.replace('"', '""') + '"'
    with duckdb.connect(str(path)) as con:
        con.execute(f"CREATE SCHEMA {catalog}.pigeon")
        for table, (columns, rows) in TABLES.items():
            con.execute(f"CREATE TABLE {catalog}.pigeon.{table} ({columns})")
            con.execute(f"INSERT INTO {catalog}.pigeon.{table} VALUES {rows}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) > 1 or (args and args[0].startswith("-")):
        print(__doc__)
        return 0 if args and args[0] in ("-h", "--help") else 2
    path = Path(args[0]) if args else Path(__file__).resolve().parent / "pigeon" / "pigeon.duckdb"
    try:
        build(path)
    except FileExistsError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"wrote {path}: schema pigeon, {len(TABLES)} tables")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
