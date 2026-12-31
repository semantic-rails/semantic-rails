"""The statement that computes values before an answer under a row condition, in a package whose zone
is not UTC. There a clock is read inside a CASE on its type, so one operation stands on many ways.

- It computes no operation on a way that only rows of another of its ways take, so it stays short.
- It computes each operation for every row the caller may see where the package computes it, and
  for no other row: a value that cannot be computed fails the call, whatever the call leaves out.
  An operation that stands only in the test of a CASE is one too.
"""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = """\
entities: [rental, member]
links:
  rental ->? member: rentals
"""
CLOCKS = {
    "own_day": "date_trunc('day', signed_on)",
    "joined_week": "date_trunc('week', joined_at)",
    "days_to_join": "date_diff('day', signed_on, joined_at)",
    "hours_open": "date_diff('hour', joined_at, closed_at)",
}
# The note of a rental of kind a or b is read as a number, on two ways, and that of no other kind.
NOTES = {
    # a row takes the one way or the other
    "either": "if(kind = 'a', cast(note, 'integer'), if(kind = 'b', cast(note, 'integer') + 1, 0))",
    # each row on the second way is on the first one too
    "both": "if(kind != 'c', cast(note, 'integer') + if(kind = 'a', cast(note, 'integer'), 0), 0)",
}
# `rental * 2` for every row, and once more behind a test that reads the note as a number.
TESTED = {
    "by_name": "if(note_number > 15, rental * 2, 0) + rental * 2",
    "by_blank": "coalesce(cast(note, 'integer'), rental * 2) + rental * 2",
}
MODELS = {
    "members": "table: members\nvalid: [since, until]\nkeys: {member: unique member}\nderived:\n"
    + "".join(f'  {name}: "{text}"\n' for name, text in CLOCKS.items())
    + f"dimensions: [{', '.join(CLOCKS)}]\n",
    "rentals": "table: rentals\nkeys: {rental: primary rental, member: foreign member}\nderived:\n"
    + "".join(f'  {name}_note: "{text}"\n' for name, text in NOTES.items())
    + "  note_number: \"cast(note, 'integer')\"\n"
    + "clocks: [rented_at]\ndimensions: [kind]\nmeasures:\n  rentals: count()\n"
    + "".join(f"  {name}: sum({name}_note)\n" for name in NOTES)
    + "".join(f'  {name}: "sum({text})"\n' for name, text in TESTED.items()),
}
MEMBERS = (
    [("member", "int"), ("signed_on", "date"), ("joined_at", "instant"), ("closed_at", "instant?")]
    + [("since", "date?"), ("until", "date?")],
    [(1, "2026-06-01", "2026-06-01 02:00:00+00:00", None, None, None)],
)
SEEN, HIDDEN = 1, 9  # the caller sees the rentals below 9


def rentals(*rows: tuple[int, str, str]) -> tuple:
    columns = [("rental", "int"), ("kind", "text"), ("note", "text")]
    columns += [("member", "int"), ("rented_at", "timestamp")]
    kept = [(2, "a", "10"), (3, "b", "20"), *rows]
    return columns, [(n, kind, note, 1, "2026-06-02 01:00:00") for n, kind, note in kept]


@pytest.fixture
def store(duckdb_built, tmp_path):
    def built(*rows: tuple[int, str, str]):
        return duckdb_built(
            tmp_path,
            graph=GRAPH,
            models=MODELS,
            tables={"members": MEMBERS, "rentals": rentals(*rows)},
            timezone="America/New_York",
        )

    return built


def asked(store, call: dict, **more):
    seen = RowCondition(where="rental < :n", params={"n": HIDDEN})
    view = CallerView(row_conditions={"rental": seen})
    return query(store.package, call, connection=store.connection, caller_view=view, **more)


@pytest.mark.parametrize("name", list(CLOCKS))
def test_the_statement_that_computes_values_first_stays_short(store, name):
    result = asked(store(), {"metrics": ["rentals"], "by": [f"member.{name}"]}, dry_run=True)
    assert result.sql is not None, result.message
    (first,) = [s.sql for s in result.sql_also if "computed_values" in s.for_]
    assert len(first) < 15 * len(result.sql)


@pytest.mark.parametrize(("metric", "total"), [("either", 31), ("both", 40)])
@pytest.mark.parametrize(
    ("row", "answered"),
    [
        ((SEEN, "a", "ten"), False),
        ((SEEN, "b", "ten"), False),
        ((SEEN, "c", "ten"), True),
        ((HIDDEN, "a", "ten"), True),
        ((HIDDEN, "b", "ten"), True),
    ],
)
def test_a_value_is_computed_on_every_way_a_row_takes(store, metric, total, row, answered):
    # the call leaves the row out, so only the statement before the answer can meet its note
    result = asked(store(row), {"metrics": [metric], "where": [f"rental != {row[0]}"]})
    assert result.rows == ([[total]] if answered else None), result.message


@pytest.mark.parametrize(("metric", "total"), [("by_name", 16), ("by_blank", 40)])
@pytest.mark.parametrize(("rental", "answered"), [(SEEN, False), (HIDDEN, True)])
def test_a_value_that_only_a_test_reads_is_computed_too(store, metric, total, rental, answered):
    result = asked(
        store((rental, "c", "ten")), {"metrics": [metric], "where": [f"rental != {rental}"]}
    )
    assert result.rows == ([[total]] if answered else None), result.message
