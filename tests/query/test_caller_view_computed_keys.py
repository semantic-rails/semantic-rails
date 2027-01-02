"""Under row conditions, a computed key that is never blank gives a row no member.

A `derived:` key may have a value for blanks: `if(code is null, 'none', code)`, `coalesce`, and the
functions around them. A loan whose reader is hidden, or is not there at all, still belongs to no
reader the caller may see. So under a condition on the reader each call here is refused, or gives
the loans of the readers that pass it and no other:

- whichever side computes the key, both or one;
- where the loan's own key to its reader names one for blanks, and a fine is counted through its
  loan: a fine without a loan has no reader, though the key of no loan would name one;
- for a condition that a blank passes (`!=`, `not in`, `is null`) as for one that it does not
  (`=`, `in`).

The answers are plain SQL that joins on the stored codes and never reads a computed key. A second
database holds the same shown rows and none of the hidden ones: the replies are the same.
"""

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query, values
from semantic_rails.loader import load_package_texts

READERS = [  # code, name, area
    ("a1", "Ana", "north"),
    ("b2", "Bo", "south"),
    ("c3", "Cy", None),
    ("d4", "Di", "south"),
]
LOANS = [  # number, reader, title, fee
    (1, "a1", "atlas", 1),
    (2, "b2", "diary", 10),
    (3, "b2", "novel", 100),
    (4, "c3", "poems", 1000),
    (5, "z9", "ghost", 10000),  # no reader has this code
    (6, None, "walk-in", 100000),
    (7, "d4", "maps", 1000000),
]
FINES = [(n, n, f"for {title}", fee) for n, _, title, fee in LOANS]
FINES += [(8, None, "for nothing", 10**7), (9, 99, "for a lost loan", 10**8)]
COLUMNS: dict[str, list[tuple[str, str]]] = {
    "readers": [
        ("code", "text"),
        ("name", "text"),
        ("area", "text?"),
    ],
    "loans": [
        ("loan_no", "int"),
        ("code", "text?"),
        ("title", "text"),
        ("fee", "bigint"),
    ],
    "fines": [("fine_no", "int"), ("loan_no", "int?"), ("reason", "text"), ("due", "bigint")],
}
# Each condition with its values, the same in SQL of a reader who is there, and whom it hides.
NOT_SOUTH = "r.area IS DISTINCT FROM 'south'"
NORTH = "r.area = 'north'"
CONDITIONS: dict[str, tuple[str, dict[str, Any], str, str]] = {
    "not_equal": ("area != :a", {"a": "south"}, NOT_SOUTH, "no_south"),
    "not_in": ("area not in (:a, :b)", {"a": "south", "b": "east"}, NOT_SOUTH, "no_south"),
    "or_is_null": ("area = :a or area is null", {"a": "north"}, NOT_SOUTH, "no_south"),
    "not_both": (
        "not (area = :a and name != :n)",
        {"a": "south", "n": "Nobody"},
        NOT_SOUTH,
        "no_south",
    ),
    "is_null": ("area is null", {}, "r.area IS NULL", "no_area"),
    "equal": ("area = :a", {"a": "north"}, NORTH, "only_north"),
    "in": ("area in (:a, :b)", {"a": "north", "b": "east"}, NORTH, "only_north"),
}
HIDDEN = {
    "every": (),
    "no_south": ("b2", "d4"),
    "no_area": ("a1", "b2", "d4"),
    "only_north": ("b2", "c3", "d4"),
}
NEVER_BLANK = {
    "if": "if(code is null, 'none', code)",
    "if_not": "if(not (code is null), code, 'none')",
    "if_in": "if(code in ('a1', 'b2', 'c3', 'd4', 'z9'), code, 'none')",
    "coalesce": "coalesce(code, 'none')",
    "lower_if": "lower(if(code is null, 'none', code))",
    "substr_if": "substr(if(code is null, 'none', code), 1, 9)",
    "cast_if": "cast(if(code is null, 'none', code), 'varchar')",
    "trim_coalesce": "trim(coalesce(code, 'none'))",
}


def _models(readers: str | None, loans: str | None) -> dict[str, str]:
    """The three models, with the key of the readers and the loans' key to them computed so."""

    def key(expression: str | None) -> tuple[str, str]:
        if expression is None:
            return "code", ""
        return "reader_key", f'derived:\n  reader_key: "{expression}"\n'

    (theirs, their_line), (ours, our_line) = key(readers), key(loans)
    return {
        "readers": f"table: readers\nkeys: {{{theirs}: primary reader}}\n{their_line}"
        "dimensions: [name, area]\n",
        "loans": f"table: loans\nkeys: {{loan_no: primary loan, {ours}: foreign reader}}\n"
        f"{our_line}dimensions: [title]\n"
        "measures:\n  loans: count()\n  fees: sum(fee)\n",
        "fines": "table: fines\nkeys: {fine_no: primary fine, loan_no: foreign loan}\n"
        "dimensions: [reason]\nmeasures:\n  fines: count()\n  dues: sum(due)\n",
    }


SIDES = {
    "stored": lambda _: _models(None, None),
    "both_sides": lambda key: _models(key, key),
    "the_readers": lambda key: _models(key, None),
    "the_loans": lambda key: _models(None, key),
}
# The key's form and who computes it: the first in every place and call, the others on both sides.
PLACES = [("if", side) for side in SIDES] + [(form, "both_sides") for form in list(NEVER_BLANK)[1:]]
SEEN = "FROM loans l JOIN readers r ON r.code = l.code WHERE ({0})"
CALLS: dict[str, tuple[Any, str]] = {
    "a_total": ({"metrics": ["fees"]}, f"SELECT coalesce(sum(l.fee), 0) {SEEN}"),
    "a_split": (
        {"metrics": ["loans"], "by": ["title"]},
        f"SELECT l.title, count(*) {SEEN} GROUP BY 1",
    ),
    "a_split_by_the_reader": (
        {"metrics": ["fees"], "by": ["reader.area"]},
        f"SELECT r.area, sum(l.fee) {SEEN} GROUP BY 1",
    ),
    "a_filter": (
        {"metrics": ["loans"], "where": ["title = 'diary'"]},
        f"SELECT count(*) {SEEN} AND l.title = 'diary'",
    ),
    "a_listing": ({"by": ["loan", "title"]}, f"SELECT l.loan_no, l.title {SEEN}"),
    "values": ("loan.title", f"SELECT DISTINCT l.title {SEEN}"),
}


class Executor:
    """One DuckDB file, open for every call."""

    supports_parameters = True

    def __init__(self, path: str) -> None:
        self.db = duckdb.connect(path, read_only=True, config={"threads": 1})

    def execute(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        found = self.db.execute(sql, list(params))
        names = [column[0] for column in found.description]
        return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


@pytest.fixture(scope="module")
def databases(tmp_path_factory, table_sql):
    """Every row, and those left when the readers a condition hides are gone with their loans."""
    folder = tmp_path_factory.mktemp("keys")
    made = {}
    for name, hidden in HIDDEN.items():
        rows = {
            "readers": [row for row in READERS if row[0] not in hidden],
            "loans": [row for row in LOANS if row[1] not in hidden],
            "fines": FINES,
        }
        tables = {table: (COLUMNS[table], rows[table]) for table in rows}
        with duckdb.connect(str(folder / name)) as db:
            for sql in table_sql("duckdb", "main", tables):
                db.execute(sql)
        made[name] = Executor(str(folder / name))
    yield made
    for one in made.values():
        one.db.close()


def _package(models: dict[str, str]) -> Any:
    links = "links:\n  loan ->? reader: loans\n  fine ->? loan: fines\n"
    texts = {
        "package.yml": "package: library\nwarehouse: duckdb\nschema: main\n",
        "graph.yml": f"entities: [reader, loan, fine]\n{links}",
        **{f"models/{name}.yml": text for name, text in models.items()},
    }
    found = load_package_texts(texts)
    assert found.package is not None, found.findings
    return found.package


@pytest.fixture(scope="module")
def packages():
    return {(form, side): _package(SIDES[side](NEVER_BLANK[form])) for form, side in PLACES}


def _view(name: str) -> CallerView:
    where, params, *_ = CONDITIONS[name]
    return CallerView(row_conditions={"reader": RowCondition(where=where, params=params)})


def _told(package: Any, connection: Any, call: Any, view: CallerView) -> tuple[Any, Any, Any]:
    """The rows in order, None for a refusal; and what a refusal says."""
    if isinstance(call, str):
        page = values(package, call, connection=connection, caller_view=view)
        assert page.warehouse_error is None, page.warehouse_error
        if page.refusal is not None:
            return None, page.refusal.code, page.refusal.message
        return sorted([entry.value] for entry in page.values), None, None
    reply = query(package, call, connection=connection, caller_view=view)
    if reply.rows is None:
        assert reply.verdict == "not_available", (call, reply.errors or reply.message)
        return None, reply.reason, reply.message
    return _ordered(reply.rows), None, None


def _ordered(rows: Any) -> list[list[Any]]:
    plain = [[int(c) if hasattr(c, "as_integer_ratio") else c for c in row] for row in rows]
    return sorted(plain, key=repr)


def _answer(databases: Any, sql: str, condition: str) -> list[list[Any]]:
    """The answer of plain SQL over the stored columns."""
    every = databases["every"].db
    return _ordered(every.execute(sql.format(CONDITIONS[condition][2])).fetchall())


@pytest.mark.parametrize("condition", CONDITIONS)
@pytest.mark.parametrize("form,side", PLACES)
def test_only_the_loans_of_the_readers_shown(packages, databases, form, side, condition):
    package, view = packages[form, side], _view(condition)
    twin = databases[CONDITIONS[condition][3]]
    for name in CALLS if form == "if" else ("a_total", "a_listing"):
        call, sql = CALLS[name]
        told = _told(package, databases["every"], call, view)
        if side == "stored" or told[0] is not None:
            assert told[0] == _answer(databases, sql, condition), (name, told)
        assert told == _told(package, twin, call, view), name


# ---------------------------------------------------------------- a key that points to a member
FIRST = "coalesce(l.code, 'a1')"  # the package says that a loan without a code is Ana's
FINED = (
    f"FROM fines f JOIN loans l USING (loan_no) JOIN readers r ON r.code = {FIRST} WHERE ({{0}})"
)
OF_FINES: dict[str, tuple[Any, str]] = {
    "a_total": ({"metrics": ["dues"]}, f"SELECT coalesce(sum(f.due), 0) {FINED}"),
    "a_split": (
        {"metrics": ["fines"], "by": ["reason"]},
        f"SELECT f.reason, count(*) {FINED} GROUP BY 1",
    ),
    "a_listing": ({"by": ["fine", "reason"]}, f"SELECT f.fine_no, f.reason {FINED}"),
    "values": ("fine.reason", f"SELECT DISTINCT f.reason {FINED}"),
}


@pytest.mark.parametrize("condition", CONDITIONS)
def test_a_fine_without_a_loan_has_no_reader(databases, condition):
    package = _package(_models(None, "if(code is null, 'a1', code)"))
    for name, (call, sql) in OF_FINES.items():
        told = _told(package, databases["every"], call, _view(condition))
        assert told[0] is None or told[0] == _answer(databases, sql, condition), (name, told)
