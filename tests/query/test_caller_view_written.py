"""Under row conditions, a value beside a column is one that the column's type holds.

A warehouse turns a written value into the type of the column it stands beside, and may do so only
when there is a row to compare. A value the type does not hold would then stop a statement for one
table and not for another, whichever rows the caller sees. So the type is read first, with no row.

- `test_a_reply_does_not_say_whether_there_are_rows`: a condition of the view compares a column of
  each type with each value, on an empty table and on one whose rows count for nothing. The replies
  are the same, and none is a failure of the warehouse: what is let through can be compared.
- `test_a_window_at_the_ends_of_the_calendar`: a clock of nanoseconds does not hold the year 2300.
- `test_a_type_holds_a_value`: the names that the other warehouses give their types.
- `test_only_a_text_column_holds_the_digits_of_another_script`: they are digits to Python alone.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query
from semantic_rails._comparison_types import takes

GRAPH = "entities: [account]\n"
MODELS = {
    "accounts": """\
table: accounts
keys:
  account_id: primary account
clocks: [made_at]
dimensions: [tenant, note]
measures:
  accounts: count()
"""
}
A_UUID = "0b0e9c1e-7d5c-4a43-9d1c-0d6f7a1b2c3d"
TYPES = {  # a type, and a value of it
    "TINYINT": "1",
    "INTEGER": "1",
    "BIGINT": "1",
    "UBIGINT": "1",
    "HUGEINT": "1",
    "DOUBLE": "1.5",
    "DECIMAL(10,2)": "1.5",
    "DECIMAL(38,20)": "1.5",
    "DECIMAL(38,38)": "0.5",
    "VARCHAR": "'x'",
    "ENUM('x','y')": "'x'",
    "BOOLEAN": "true",
    "DATE": "DATE '2026-01-01'",
    "TIMESTAMP": "TIMESTAMP '2026-01-01'",
    "TIMESTAMP_NS": "TIMESTAMP_NS '2026-01-01'",
    "TIMESTAMPTZ": "TIMESTAMPTZ '2026-01-01 00:00:00Z'",
    "TIME": "TIME '10:00:00'",
    "UUID": f"UUID '{A_UUID}'",
    "BLOB": "'x'::BLOB",
    "JSON": "'{}'::JSON",
}
WRITTEN: list[Any] = [5, -5, 10**12, 10**19, 10**30, True, "abc", "", "5", "1" * 26, "1.5"]
WRITTEN += ["true", A_UUID, "2026-01-01", "2026-01-01 10:30:00", "2300-01-01", "9999-12-31"]
# A digit of another script is no number to a warehouse: an Arabic-Indic 7, a Devanagari 7, a
# fullwidth 7, and one beside a digit that is.
WRITTEN += ["\u0667", "\u096d", "\uff17", "1\u0667"]
# What a call relies on: a value of the column's own type is taken.
TAKEN = {
    ("INTEGER", 5),
    ("INTEGER", 10**12),
    ("INTEGER", "5"),
    ("BIGINT", -5),
    ("DOUBLE", 5),
    ("DECIMAL(10,2)", 5),
    ("BOOLEAN", True),
    ("DATE", "2026-01-01"),
    ("TIMESTAMP", "2026-01-01"),
    ("TIMESTAMP", "2026-01-01 10:30:00"),
    ("UUID", A_UUID),
    *(("VARCHAR", value) for value in WRITTEN if isinstance(value, str)),
}


def _built(duckdb_built: Any, folder: Any, *rows: str, **types: str) -> Any:
    """`accounts` with a column of each of ``types``, and ``rows`` of (id, note, the columns)."""
    import duckdb

    columns = [("account_id", "int"), ("note", "text")]
    tables = {"accounts": (columns, [(0, "none")])}
    made = duckdb_built(folder, graph=GRAPH, models=MODELS, tables=tables)
    with duckdb.connect(made.connection["path"]) as connection:
        connection.execute("DELETE FROM shop.accounts")
        for name, kind in types.items():
            connection.execute(f"ALTER TABLE shop.accounts ADD COLUMN {name} {kind}")
        for row in rows:
            connection.execute(f"INSERT INTO shop.accounts VALUES ({row})")
    return made


@pytest.mark.parametrize("kind", TYPES)
def test_a_reply_does_not_say_whether_there_are_rows(tmp_path, duckdb_built, kind):
    types = {"tenant": kind, "made_at": "TIMESTAMP"}
    row = f"2, 'other', {TYPES[kind]}, NULL"
    empty = _built(duckdb_built, tmp_path / "empty", **types)
    full = _built(duckdb_built, tmp_path / "full", "1, 'other', NULL, NULL", row, **types)
    now = {"now": "2026-06-01T00:00:00Z"}
    call = {"metrics": ["accounts"], "where": ["note = 'asked for'"], "time": now}
    asked: list[tuple[str, Any]] = [("tenant != :t", value) for value in WRITTEN]
    asked += [("tenant in (:t)", [5]), ("tenant in (:t)", ["5", "abc"])]
    for condition, value in asked:
        view = CallerView(
            row_conditions={"account": RowCondition(where=condition, params={"t": value})}
        )
        first, second = (
            query(made.package, call, connection=made.connection, caller_view=view)
            for made in (empty, full)
        )
        told = [(r.verdict, r.reason, r.message, r.rows, r.errors) for r in (first, second)]
        assert told[0] == told[1], (condition, value)
        taken = first.verdict == "defined"
        assert taken or (first.verdict, first.reason) == ("not_available", "unsupported")
        expected = not isinstance(value, list) and (kind, value) in TAKEN
        assert taken or not expected, (condition, value, first.message)


@pytest.mark.parametrize("window", [("2300", "2300"), ("1500", "9999")])
@pytest.mark.parametrize("where", [[], ["note is null"]])
def test_a_window_at_the_ends_of_the_calendar(tmp_path, duckdb_built, window, where):
    view = CallerView(
        row_conditions={"account": RowCondition(where="tenant = :t", params={"t": "a"})}
    )
    call = {
        "metrics": ["accounts"],
        "time": {"from": window[0], "to": window[1], "now": "2026-06-01T00:00:00Z"},
        "where": where,
    }
    day = "TIMESTAMP '2026-01-05'"
    for clock, shown in (("TIMESTAMP", 1), ("TIMESTAMP_NS", 1), ("TIMESTAMP_NS", 0)):
        replies = []
        for i, hidden in enumerate(([], [f"2, NULL, 'b', {day}"], [f"3, 'x', 'b', {day}"])):
            rows = [f"1, NULL, 'a', {day}"] * shown + hidden
            types = {"tenant": "VARCHAR", "made_at": clock}
            made = _built(duckdb_built, tmp_path / f"{clock}{shown}{i}", *rows, **types)
            reply = query(made.package, call, connection=made.connection, caller_view=view)
            replies.append((reply.verdict, reply.rows, reply.message))
        assert replies[1:] == replies[:1] * 2, (clock, shown)
        if clock == "TIMESTAMP" or not shown:
            inside = shown if window[0] != "2300" else 0
            assert replies[0][:2] == ("defined", [[inside]]), replies[0]


@pytest.mark.parametrize(
    "kind, held, not_held",
    [
        ("NUMBER(38,0)[SB1]", [5, 10**18, "5"], ["abc", 10**38]),
        ("NUMBER(10,2)[SB8]", [99_999_999], [10**8]),
        ("FLOAT[DOUBLE]", [5, "5"], ["abc"]),
        ("VARCHAR(16777216)[LOB]", ["abc"], [5]),
        ("TIMESTAMP_NTZ(9)[SB8]", ["2026-01-01"], ["2300-01-01", "x"]),
        ("VARIANT[LOB]", [], [5, "x", True]),
        ("decimal(38,20)", [10**17], [10**18]),
        ("bigint", [2**63 - 1, "9223372036854775807"], [2**63, "9223372036854775808"]),
        ("int", [2**40, "7"], [str(2**40)]),
        ("timestamp(9) with time zone", ["2026-01-01"], ["2262-05-01"]),
        ("INT64", [2**63 - 1], [2**63, "x"]),
        ("NUMERIC", [10**18], [10**19]),
        ("Nullable(Decimal(38, 20))", [10**17], [10**18]),
        ("LowCardinality(Nullable(String))", ["x"], [5]),
        ("UInt8", [255, "255"], ["256", "-1"]),
        ("DateTime64(9)", ["2026-01-01"], ["2299-01-01"]),
        ("Array(Int64)", [], [5, "5"]),
        ("a type nobody knows", [], [5, "5", True]),
    ],
)
def test_a_type_holds_a_value(kind, held, not_held):
    assert [value for value in held if not takes(kind, value)] == []
    assert [value for value in not_held if takes(kind, value)] == []


SCRIPTS = {  # each script's own 0
    "Arabic-Indic": "\u0660",
    "Persian": "\u06f0",
    "Devanagari": "\u0966",
    "Bengali": "\u09e6",
    "Tamil": "\u0be6",
    "Thai": "\u0e50",
    "fullwidth": "\uff10",
    "mathematical bold": "\U0001d7ce",
}


@pytest.mark.parametrize("script", SCRIPTS)
def test_only_a_text_column_holds_the_digits_of_another_script(script):
    def written(text: str) -> str:
        return "".join(chr(ord(SCRIPTS[script]) + int(c)) if c.isdigit() else c for c in text)

    for kind, plain in [
        *((kind, "57") for kind in ("INTEGER", "NUMBER(38,0)[SB1]", "UInt8", "DOUBLE", "INT64")),
        ("DATE", "2026-01-01"),
        ("TIMESTAMP", "2026-01-01 10:30:00"),
        ("UUID", A_UUID),
    ]:
        assert takes(kind, plain), kind
        assert not takes(kind, written(plain)), kind
        assert not takes(kind, plain[:-1] + written("1")), kind  # one digit among plain ones
        assert takes("VARCHAR", written(plain))
    assert not takes("INTEGER", "-" + written("57"))
