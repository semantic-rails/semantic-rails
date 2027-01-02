"""A row whose key names no member reads that member's columns as blank, derived ones too.

The docs say of a split that "a blank value (an account with no plan, a user with no account) comes
last", and of a filter that "if a required lookup has no matching member, the filter excludes the
row even for `!=`". So, for loans of which two name no reader, a `derived:` column of the readers
that makes a value of blanks (an `if` with an else, `coalesce`, a test for blank):

- reads blank for the two loans, in every place of a call that reads it through the link, and its
  split, its filters and the total agree;
- does so whatever makes the readers' key: a stored column, or a derived one that is itself never
  blank; through one link, through two, through a role, and from a table with `valid:`, where a
  reader with no version at the loan's moment has no row either.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import export, query, render_text, values

READERS = [  # number, code, age, letter
    (1, "R-1", 12, "yes"),
    (2, "R-2", 40, None),
    (3, "R-3", None, None),
    (4, "R-4", 30, "yes"),
]
LOANS = [  # number, reader, payer, fee, lent
    (1, "R-1", "R-2", 10000, "2026-01-15 10:00:00"),
    (2, "R-2", None, 1000, "2026-01-16 10:00:00"),
    (3, "R-3", "R-1", 100, "2026-01-17 10:00:00"),
    (4, "none", "R-2", 10, "2026-01-18 10:00:00"),  # no reader has this code
    (5, None, "R-9", 1, "2026-01-19 10:00:00"),
]
TABLES = {
    "readers": (
        [("reader_no", "int"), ("code", "text"), ("age", "int?"), ("letter", "text?")],
        READERS,
    ),
    "levels": (
        [
            ("reader_no", "int"),
            ("code", "text"),
            ("level", "text?"),
            ("since", "timestamp"),
            ("until", "timestamp?"),
        ],
        [
            (1, "R-1", "gold", "2026-02-01 00:00:00", None),  # after the first loan
            (2, "R-2", "silver", "2025-01-01 00:00:00", None),
            (3, "R-3", None, "2025-01-01 00:00:00", None),
        ],
    ),
    "loans": (
        [
            ("loan_no", "int"),
            ("reader", "text?"),
            ("payer", "text?"),
            ("fee", "int"),
            ("lent_at", "timestamp"),
        ],
        LOANS,
    ),
    "fines": (
        [("fine_no", "int"), ("loan_no", "int?")],
        [(1, 1), (2, 2), (3, 4), (4, 9), (5, None)],
    ),
}
DERIVED = {
    "age_group": "if(age >= 18, 'adult', 'child')",
    "letter_text": "coalesce(letter, 'no')",
    "age_given": "if(age is null, 'not given', 'given')",
}
# what the readers' key is made of; all but the first are never blank
KEYS = {
    "stored": "code",
    "concat": "concat('R-', cast(reader_no, 'varchar'))",
    "coalesce": "coalesce(code, 'none')",
    "if": "if(code is null, 'none', code)",
}


def _models(key: str) -> dict[str, str]:
    column, line = ("code", "") if key == "code" else ("reader_key", f'  reader_key: "{key}"\n')
    derived = "".join(f'  {name}: "{text}"\n' for name, text in DERIVED.items())
    return {
        "readers": (
            f"table: readers\nderived:\n{line}{derived}keys: {{{column}: primary reader}}\n"
            f"dimensions: [letter, {', '.join(DERIVED)}]\nmeasures: {{readers: count()}}\n"
        ),
        "levels": (
            f"table: levels\nderived:\n{line}  level_text: \"coalesce(level, 'none')\"\n"
            f"keys: {{{column}: unique reader}}\nvalid: [since, until]\ndimensions: [level_text]\n"
        ),
        "loans": (
            "table: loans\nderived: {size: \"if(fee > 500, 'big', 'small')\"}\n"
            "keys:\n  loan_no: primary loan\n  reader: foreign reader\n"
            "  payer: foreign reader as payer\nclocks: [lent_at]\ndimensions: [size]\n"
            "measures: {loans: count(), fees: sum(fee) as eur}\n"
        ),
        "fines": (
            "table: fines\nkeys: {fine_no: primary fine, loan_no: foreign loan}\n"
            "measures: {fines: count()}\n"
        ),
    }


@pytest.fixture(scope="module", params=list(KEYS))
def library(request, duckdb_built, tmp_path_factory):
    return duckdb_built(
        tmp_path_factory.mktemp("library"),
        graph=(
            "entities: [reader, loan, fine]\n"
            "links:\n  loan ->? reader: loans\n  fine ->? loan: fines\n"
        ),
        models=_models(KEYS[request.param]),
        metrics="fees_of_the_rest: fees where reader.age_group != 'adult'\n",
        tables=TABLES,
        name="library",
    )


def _ask(library, call: dict[str, Any], **more: Any) -> list[list[Any]]:
    got = query(library.package, call, connection=library.connection, **more)
    assert got.rows is not None, got.message
    return got.rows


# ------------------------------------------------------------------ split, filter and total
VALUES = {  # each reader's value of each derived column
    "age_group": {"R-1": "child", "R-2": "adult", "R-3": "child"},
    "letter_text": {"R-1": "yes", "R-2": "no", "R-3": "no"},
    "age_given": {"R-1": "given", "R-2": "given", "R-3": "not given"},
}
CONDITIONS = {
    "=": ("{c} = '{v}'", lambda value, v: value == v),
    "in": ("{c} in ('{v}')", lambda value, v: value == v),
    "!=": ("{c} != '{v}'", lambda value, v: value != v),
    "not": ("not {c} = '{v}'", lambda value, v: value != v),
    "not in": ("{c} not in ('{v}')", lambda value, v: value != v),
    "is null": ("{c} is null", lambda value, v: value is None),
    "is not null": ("{c} is not null", lambda value, v: value is not None),
    "or": ("({c} = '{v}' or {c} is null)", lambda value, v: value in (v, None)),
}


@pytest.mark.parametrize("column", list(VALUES))
def test_a_split_keeps_the_rows_without_a_member_blank(library, column):
    right: dict[str | None, int] = {}
    for _, reader, _, fee, _ in LOANS:
        value = VALUES[column].get(reader or "")
        right[value] = right.get(value, 0) + fee
    rows = _ask(library, {"metrics": ["fees"], "by": [f"reader.{column}"]})
    assert dict(map(tuple, rows)) == right
    assert rows[-1] == [None, 11]
    assert sum(fees for _, fees in rows) == _ask(library, {"metrics": ["fees"]})[0][0] == 11111


@pytest.mark.parametrize("condition", list(CONDITIONS))
@pytest.mark.parametrize("column", list(VALUES))
def test_a_filter_leaves_them_out_and_agrees_with_the_split(library, column, condition):
    text, holds = CONDITIONS[condition]
    split = _ask(library, {"metrics": ["fees"], "by": [f"reader.{column}"]})
    for value in sorted(set(VALUES[column].values())):
        written = text.format(c=f"reader.{column}", v=value)
        right = sum(fees for v, fees in split if v is not None and holds(v, value))
        assert _ask(library, {"metrics": ["fees"], "where": [written]}) == [[right]]
        assert _ask(library, {"metrics": [{"x": f"fees where {written}"}]}) == [[right]]


@pytest.mark.parametrize("condition", list(CONDITIONS))
def test_a_filter_on_a_stored_column_leaves_them_out(library, condition):
    text, holds = CONDITIONS[condition]
    letters = {code: letter for _, code, _, letter in READERS}
    written = text.format(c="reader.letter", v="yes")
    right = sum(fee for _, r, _, fee, _ in LOANS if r in letters and holds(letters[r], "yes"))
    assert _ask(library, {"metrics": ["fees"], "where": [written]}) == [[right]]


# ------------------------------------------------------------------ every place that reads it
PLACES: dict[str, tuple[dict[str, Any], list[list[Any]]]] = {
    "a_listing": (
        {"by": ["loan", "reader.age_group"]},
        [[1, "child"], [2, "adult"], [3, "child"], [4, None], [5, None]],
    ),
    "a_listing_of_values": ({"by": ["reader.age_group"]}, [["adult"], ["child"]]),
    "having": (
        {
            "metrics": ["loans"],
            "by": ["reader.age_group"],
            "having": ["reader.age_group = 'child'"],
        },
        [["child", 2]],
    ),
    "order": (
        {"metrics": ["loans"], "by": ["loan"], "order": ["reader.age_group desc", "loan"]},
        [[1, 1], [3, 1], [2, 1], [4, 1], [5, 1]],
    ),
    "a_metric": ({"metrics": ["fees_of_the_rest"]}, [[10100]]),
    "a_for_entry": (
        {
            "metrics": ["fees"],
            "for": ["loan with (loans where reader.age_group != 'adult') > 0 over all time"],
        },
        [[10100]],
    ),
    "a_share": (
        {
            "metrics": [{"x": "share(loans across reader.age_group)"}],
            "by": ["reader.age_group"],
        },
        [["adult", 0.2], ["child", 0.4], [None, 0.4]],
    ),
    "a_statistic": ({"metrics": [{"x": "avg(loans per reader.age_group)"}]}, [[1.5]]),
    "a_distinct_count": (
        {
            "metrics": ["loans", {"x": "count_distinct(reader.age_group)"}],
            "where": ["loan > 3"],
        },
        [[2, 0]],
    ),
    "a_role": (
        {"metrics": ["fees"], "by": ["payer.age_group"]},
        [["adult", 10010], ["child", 100], [None, 1001]],
    ),
    "a_role_filtered": (
        {"metrics": ["fees"], "where": ["payer.age_group != 'adult'"]},
        [[100]],
    ),
    "two_links": (
        {"metrics": ["fines"], "by": ["loan.reader.age_group"]},
        [["adult", 1], ["child", 1], [None, 3]],
    ),
    "two_links_filtered": (
        {"metrics": ["fines"], "where": ["loan.reader.age_group != 'adult'"]},
        [[1]],
    ),
    "the_first_of_two_links": (
        {"metrics": ["fines"], "by": ["loan.size"]},
        [["big", 2], ["small", 1], [None, 2]],
    ),
    "any_of_many": (
        {"metrics": ["readers"], "by": ["any(loan).size"]},
        [["big", 2], ["small", 1], [None, 1]],
    ),
    "a_version": (
        {"metrics": ["loans"], "by": ["reader.level_text"]},
        [["none", 1], ["silver", 1], [None, 3]],
    ),
    "a_version_filtered": (
        {"metrics": ["fees"], "where": ["reader.level_text != 'silver'"]},
        [[100]],
    ),
    "a_version_by_month": (
        {
            "metrics": ["loans"],
            "by": ["reader.level_text"],
            "time": {"grain": "month"},
        },
        [["2026-01-01", "none", 1], ["2026-01-01", "silver", 1], ["2026-01-01", None, 3]],
    ),
}


@pytest.mark.parametrize(("call", "rows"), list(PLACES.values()), ids=list(PLACES))
def test_every_place_reads_it_blank(library, plain, call, rows):
    assert plain(_ask(library, call)) == plain(rows)


def test_values_and_an_export_read_it_so(library, tmp_path):
    got = values(library.package, "reader.age_group", connection=library.connection)
    assert {v.value: v.count for v in got.values} == {"adult": 2, "child": 2}
    target = tmp_path / "loans.csv"
    call = {"metrics": ["loans"], "by": ["reader.age_group"]}
    report = export(library.package, call, target, connection=library.connection)
    assert report.verdict == "defined", report.message
    assert target.read_text().splitlines()[1:] == ["adult,1", "child,2", ",2"]


def test_the_text_counts_the_blank_rows_its_table_shows(library):
    call = {"metrics": ["loans"], "by": ["reader.age_group"]}
    got = query(library.package, call, connection=library.connection)
    assert got.rows is not None and got.rows[-1] == [None, 2]
    counted = {entry.case: entry.rows for entry in got.unmatched}
    assert counted == {"blank_key": 1, "no_member": 1}
    assert "Blank:" in render_text(got)
