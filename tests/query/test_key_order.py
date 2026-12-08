"""A key of several columns written in another order.

Every line of an entity pairs with the entity's primary line: by name when it names the primary
line's columns, in any order; otherwise in the order written. Two lines meet where they pair with
the same primary column, so a side table's line and a role's line of other names meet through the
primary line, never position by position with each other.

The package, `yard`:

- `slots`: the members of `slot`, `site_no + slot_no: primary slot`.
- `slot_info`: a side table, `slot_no + site_no: unique slot` (the primary line's columns in
  another order), with the slot's `colour` and its owner, a `site` (`slot -> site: slot_info`);
  slot (2, 1) has no owner. It also holds slot (1, 3), which is no member of `slots`.
- `slot_states`: a dated side table (`valid:`), `slot_no + site_no: unique slot`, with the slot's
  `state` and a role `next_site + next_no: foreign slot as next_slot`. The version of slot (1, 2)
  ended in 2025, so it has none now.
- `moves`: `to_site + to_no: foreign slot as target` (other names: `to_site` is `site_no`).
  Move `e` goes to slot (3, 1), which no table holds; read position by position against a side
  table's line it would be slot (1, 3), which the side tables hold.
- `visits`: `v_site + v_no: foreign slot`.
- `bins` (`a + b + c: primary bin`), `bin_info` (`c + a + b: unique bin`) and `picks`
  (`x + y + z: foreign bin`): the same with three columns.

Each reply equals a plain SQL statement that joins `moves.to_site` to the side table's `site_no`
and `moves.to_no` to its `slot_no` (and `x`, `y`, `z` to `a`, `b`, `c`), rows and unmatched
counts. A load refuses two lines that name the same columns in two orders when each pairs in the
order written with a line of other columns (`key_column_order`): with a primary line of other
columns, when one of the two is a `unique` line with no role; with no primary line, when a call can
join the two and can join each of them to a line as wide of other columns. Its fix,
followed, gives a package that answers as its author means. A line that names one column twice
pairs with each other line directly.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import PackageInvalid, export_contract, query

GRAPH = """\
entities: [slot, site, bin]
links:
  slot -> site: slot_info
"""

MODELS = {
    "slots": """\
table: slots
keys:
  site_no + slot_no: primary slot
dimensions: [kind]
measures:
  slots: count()
""",
    "slot_info": """\
table: slot_info
keys:
  slot_no + site_no: unique slot
  owner_site: foreign site
dimensions: [colour]
""",
    "slot_states": """\
table: slot_states
keys:
  slot_no + site_no: unique slot
  next_site + next_no: foreign slot as next_slot
valid: [valid_from, valid_to]
dimensions: [state]
measures:
  state_rows: count()
""",
    "moves": """\
table: moves
keys:
  to_site + to_no: foreign slot as target
dimensions: [why]
measures:
  moves: count()
""",
    "visits": """\
table: visits
keys:
  v_site + v_no: foreign slot
dimensions: [who]
measures:
  visits: count()
""",
    "sites": """\
table: sites
keys:
  site_no: primary site
dimensions: [town]
""",
    "bins": """\
table: bins
keys:
  a + b + c: primary bin
dimensions: [size]
""",
    "bin_info": """\
table: bin_info
keys:
  c + a + b: unique bin
dimensions: [shade]
""",
    "picks": """\
table: picks
keys:
  x + y + z: foreign bin
dimensions: [note]
measures:
  picks: count()
""",
}

TABLES: dict[str, Any] = {
    "slots": (
        [("site_no", "int"), ("slot_no", "int"), ("kind", "text")],
        [(1, 1, "big"), (1, 2, "small"), (2, 1, "big")],
    ),
    "slot_info": (
        [("site_no", "int"), ("slot_no", "int"), ("owner_site", "int?"), ("colour", "text")],
        [(1, 1, 1, "red"), (1, 2, 1, "green"), (2, 1, None, "blue"), (1, 3, 9, "grey")],
    ),
    "slot_states": (
        [
            ("site_no", "int"),
            ("slot_no", "int"),
            ("next_site", "int?"),
            ("next_no", "int?"),
            ("valid_from", "timestamp?"),
            ("valid_to", "timestamp?"),
            ("state", "text"),
        ],
        [
            (1, 1, 1, 2, "2025-01-01 00:00:00", None, "taken"),
            (1, 2, 2, 1, None, "2025-06-01 00:00:00", "free"),
            (2, 1, None, None, "2025-02-01 00:00:00", None, "shut"),
            (1, 3, None, None, None, None, "free"),
        ],
    ),
    "moves": (
        [("to_site", "int"), ("to_no", "int"), ("why", "text")],
        [(1, 2, "a"), (2, 1, "b"), (1, 1, "c"), (3, 1, "e")],
    ),
    "visits": (
        [("v_site", "int"), ("v_no", "int"), ("who", "text")],
        [(1, 2, "ann"), (2, 1, "bo"), (1, 2, "cy")],
    ),
    "sites": ([("site_no", "int"), ("town", "text")], [(1, "Oslo"), (2, "Lima"), (9, "Nuuk")]),
    "bins": (
        [("a", "int"), ("b", "int"), ("c", "int"), ("size", "text")],
        [(1, 2, 3, "L"), (3, 1, 2, "M"), (2, 3, 1, "S")],
    ),
    "bin_info": (
        [("a", "int"), ("b", "int"), ("c", "int"), ("shade", "text")],
        [(1, 2, 3, "p"), (3, 1, 2, "q"), (2, 3, 1, "r")],
    ),
    "picks": (
        [("x", "int"), ("y", "int"), ("z", "int"), ("note", "text")],
        [(1, 2, 3, "n1"), (3, 1, 2, "n2"), (1, 2, 3, "n3")],
    ),
}

# id: (call, rows in reply order, the unmatched counts that are not zero: (step, case) -> (rows,
# keys)). Move a's target is slot (1, 2), whose version ended; move b's is (2, 1); move e's is
# (3, 1), which no table holds.
CASES: dict[str, tuple[dict[str, Any], list[list[Any]], dict[tuple[str, str], Any]]] = {
    "role_to_dated_side_table": (
        {"metrics": ["moves"], "by": ["why", "target.state"]},
        [["a", None, 1], ["b", "shut", 1], ["c", "taken", 1], ["e", None, 1]],
        {("target", "no_member"): (1, 1), ("target", "no_version"): (1, 1)},
    ),
    "role_to_dated_side_table_listed": (
        {"by": ["why", "target.state"]},
        [["a", None], ["b", "shut"], ["c", "taken"], ["e", None]],
        {},
    ),
    "role_to_side_table_in_a_filter": (
        {"metrics": ["moves"], "by": ["why"], "where": ["target.colour = 'green'"]},
        [["a", 1]],
        {("target", "filter_untested"): (1, None)},
    ),
    "blank_filter_on_a_key_only_the_side_table_holds_crossed": (
        {"metrics": ["moves"], "by": ["why"], "where": ["target.colour is null"]},
        [],
        {("target", "filter_untested"): (1, None)},
    ),
    "role_to_dated_side_table_in_a_filter": (
        {"metrics": ["moves"], "by": ["why"], "where": ["target.state = 'free'"]},
        [],
        {("target", "filter_untested"): (2, None)},
    ),
    "role_to_dated_side_table_no_member": (
        {"metrics": ["moves"], "by": ["target.state"]},
        [["shut", 1], ["taken", 1], [None, 2]],
        {("target", "no_member"): (1, 1), ("target", "no_version"): (1, 1)},
    ),
    "foreign_key_to_side_table": (
        {"metrics": ["visits"], "by": ["slot.colour"]},
        [["blue", 1], ["green", 2]],
        {},
    ),
    "foreign_key_to_dated_side_table": (
        {"metrics": ["visits"], "by": ["slot.state"]},
        [["shut", 1], [None, 2]],
        {("slot", "no_version"): (2, 1)},
    ),
    "role_held_by_the_dated_side_table": (
        {"metrics": ["state_rows"], "by": ["state", "next_slot.colour"]},
        [["free", "blue", 1], ["free", None, 1], ["shut", None, 1], ["taken", "green", 1]],
        {("next_slot", "blank_key"): (2, None)},
    ),
    "link_held_by_the_side_table": (
        {"metrics": ["moves"], "by": ["why", "target.site.town"]},
        [["a", "Oslo", 1], ["b", None, 1], ["c", "Oslo", 1], ["e", None, 1]],
        {("target", "no_member"): (1, 1), ("target.site", "blank_key"): (1, None)},
    ),
    "link_held_by_the_side_table_listed": (
        {"by": ["why", "target.site.town"]},
        [["a", "Oslo"], ["b", None], ["c", "Oslo"], ["e", None]],
        {},
    ),
    "link_held_by_the_side_table_with_a_blank_onward_key": (
        {"metrics": ["visits"], "by": ["slot.site.town"]},
        [["Oslo", 2], [None, 1]],
        {("slot.site", "blank_key"): (1, None)},
    ),
    "three_columns": (
        {"metrics": ["picks"], "by": ["bin.shade"]},
        [["p", 2], ["q", 1]],
        {},
    ),
    "three_columns_listed": (
        {"by": ["note", "bin.shade"]},
        [["n1", "p"], ["n2", "q"], ["n3", "p"]],
        {},
    ),
}

# A line that names the primary line's columns, or meets the primary table: the same as always.
CONTROLS: dict[str, tuple[dict[str, Any], list[list[Any]], dict[tuple[str, str], Any]]] = {
    "foreign_key_to_the_primary_table": (
        {"metrics": ["visits"], "by": ["slot.kind"]},
        [["big", 1], ["small", 2]],
        {},
    ),
    "primary_key_to_a_side_table_by_name": (
        {"metrics": ["slots"], "by": ["kind", "slot.colour"]},
        [["big", "blue", 1], ["big", "red", 1], ["small", "green", 1]],
        {},
    ),
}


def _unmatched(result: Any) -> dict[tuple[str, str], Any]:
    return {(u.step, u.case): (u.rows, u.keys) for u in result.unmatched if u.rows}


@pytest.fixture(scope="module")
def yard(tmp_path_factory, duckdb_built):
    """The yard package on DuckDB."""
    root = tmp_path_factory.mktemp("yard")
    return duckdb_built(root, graph=GRAPH, models=MODELS, tables=TABLES, name="yard")


@pytest.mark.parametrize(("call", "rows", "unmatched"), CASES.values(), ids=CASES)
def test_a_key_in_another_order_is_joined_through_the_primary_line(yard, call, rows, unmatched):
    result = query(yard.package, call, connection=yard.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows
    assert _unmatched(result) == unmatched


@pytest.mark.parametrize(("call", "rows", "unmatched"), CONTROLS.values(), ids=CONTROLS)
def test_a_key_that_names_the_primary_lines_columns_pairs_by_name(yard, call, rows, unmatched):
    result = query(yard.package, call, connection=yard.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows
    assert _unmatched(result) == unmatched


def test_a_dated_side_table_looked_up_through_the_key_is_read_as_of_now(yard):
    result = query(
        yard.package, {"metrics": ["moves"], "by": ["target.state"]}, connection=yard.connection
    )
    assert result.verdict == "defined", result.message
    assert result.time is not None
    moments = [(m.reads, m.moment) for x in result.time.measures for m in x.moments]
    assert moments == [("target.state", "now")]


# ------------------------------------------------------------ the load finding

PROBLEM = (
    "The key {key} names the columns of the key {other} ({file} line 3) in another order; each "
    "pairs with {through} in the order written, so this key's {mine} meets that key's {theirs}."
)
PROBLEM_NO_PRIMARY = (
    "The key {key} names the columns of the key {other} ({file} line 3) in another order; the "
    "two pair by name, but each pairs with {through} in the order written, so this key's {mine} "
    "and that key's {theirs} both meet its {its}."
)
FIX = (
    "write this key and the key in {file} line 3 in one order: each column in the place of the "
    "column of {that} it holds"
)

SLOTS = (
    "table: slots\nkeys:\n  sid + sno: primary slot\ndimensions: [kind]\n"
    "measures:\n  slots: count()\n"
)
INFO = "table: slot_info\nkeys:\n  site_no + slot_no: unique slot\ndimensions: [colour]\n"
STATES = "table: slot_states\nkeys:\n  slot_no + site_no: unique slot\ndimensions: [state]\n"
STATES_FIXED = "table: slot_states\nkeys:\n  site_no + slot_no: unique slot\ndimensions: [state]\n"
MOVES = (
    "table: moves\nkeys:\n  to_site + to_no: foreign slot as target\ndimensions: [why]\n"
    "measures:\n  moves: count()\n"
)

# id: (models, the file and the finding's problem and fix)
REFUSED: dict[str, tuple[dict[str, str], str, str, str]] = {
    "no_primary_line_and_a_role_of_other_names": (
        {"slot_info": INFO, "slot_states": STATES, "moves": MOVES},
        "models/slot_states.yml",
        PROBLEM_NO_PRIMARY.format(
            key="slot_no + site_no",
            other="site_no + slot_no",
            file="models/slot_info.yml",
            through="the key to_site + to_no (models/moves.yml line 3)",
            mine="slot_no",
            theirs="site_no",
            its="to_site",
        ),
        FIX.format(file="models/slot_info.yml", that="the key to_site + to_no"),
    ),
    "a_primary_line_of_other_names_and_two_side_tables": (
        {"slots": SLOTS, "slot_info": INFO, "slot_states": STATES},
        "models/slot_states.yml",
        PROBLEM.format(
            key="slot_no + site_no",
            other="site_no + slot_no",
            file="models/slot_info.yml",
            through="the primary line sid + sno (models/slots.yml line 3)",
            mine="slot_no",
            theirs="site_no",
        ),
        FIX.format(file="models/slot_info.yml", that="the primary line sid + sno"),
    ),
    "a_primary_line_of_other_names_a_side_table_and_a_role": (
        {
            "slots": SLOTS,
            "slot_info": INFO,
            "moves": MOVES.replace("to_site + to_no", "slot_no + site_no"),
        },
        "models/slot_info.yml",
        PROBLEM.format(
            key="site_no + slot_no",
            other="slot_no + site_no",
            file="models/moves.yml",
            through="the primary line sid + sno (models/slots.yml line 3)",
            mine="site_no",
            theirs="slot_no",
        ),
        FIX.format(file="models/moves.yml", that="the primary line sid + sno"),
    ),
    "three_columns_and_no_primary_line": (
        {
            "a_info": "table: a_info\nkeys:\n  x + y + z: unique slot\n",
            "b_info": "table: b_info\nkeys:\n  z + x + y: unique slot\n",
            "picks": (
                "table: picks\nkeys:\n  p + q + r: foreign slot\nmeasures:\n  picks: count()\n"
            ),
        },
        "models/b_info.yml",
        PROBLEM_NO_PRIMARY.format(
            key="z + x + y",
            other="x + y + z",
            file="models/a_info.yml",
            through="the key p + q + r (models/picks.yml line 3)",
            mine="z",
            theirs="x",
            its="p",
        ),
        FIX.format(file="models/a_info.yml", that="the key p + q + r"),
    ),
    "no_primary_line_a_role_and_a_side_table_through_another_side_table": (
        {
            "bays": "table: bays\nkeys:\n  site_no + bay: foreign slot\n",
            "moves": MOVES.replace("to_site + to_no", "slot_no + site_no"),
            "slot_info": INFO,
            "slot_states": STATES.replace("slot_no + site_no", "sid + sno"),
        },
        "models/slot_info.yml",
        PROBLEM_NO_PRIMARY.format(
            key="site_no + slot_no",
            other="slot_no + site_no",
            file="models/moves.yml",
            through="the key sid + sno (models/slot_states.yml line 3)",
            mine="site_no",
            theirs="slot_no",
            its="sid",
        ),
        FIX.format(file="models/moves.yml", that="the key sid + sno"),
    ),
}

A_MOVES = "table: a_moves\nkeys:\n  x + y: foreign slot\nmeasures:\n  a_moves: count()\n"

# id: (models, tables, call, rows): packages whose every pairing is one rule, and load
LOADS: dict[str, tuple[dict[str, str], dict[str, Any], dict[str, Any], list[list[Any]]]] = {
    "two_foreign_lines_in_two_orders_meet_only_the_primary_line": (
        {
            "slots": SLOTS,
            "a_moves": A_MOVES,
            "b_moves": A_MOVES.replace("a_moves", "b_moves").replace("x + y", "y + x"),
        },
        {
            "slots": (
                [("sid", "int"), ("sno", "int"), ("kind", "text")],
                [(1, 2, "right"), (2, 1, "wrong")],
            ),
            "a_moves": ([("x", "int"), ("y", "int")], [(1, 2)]),
            "b_moves": ([("x", "int"), ("y", "int")], [(2, 1)]),
        },
        {"metrics": ["a_moves", "b_moves"], "by": ["slot.kind"]},
        [["right", 1, 1]],
    ),
    "a_foreign_line_and_a_role_in_two_orders_meet_only_the_primary_line": (
        {
            "slots": SLOTS,
            "a_moves": A_MOVES,
            "b_moves": (
                "table: b_moves\nkeys:\n  y + x: foreign slot as target\n"
                "measures:\n  b_moves: count()\n"
            ),
        },
        {
            "slots": (
                [("sid", "int"), ("sno", "int"), ("kind", "text")],
                [(1, 2, "right"), (2, 1, "wrong")],
            ),
            "a_moves": ([("x", "int"), ("y", "int")], [(1, 2)]),
            "b_moves": ([("x", "int"), ("y", "int")], [(2, 1)]),
        },
        {"metrics": ["b_moves"], "by": ["target.kind"]},
        [["right", 1]],
    ),
    "no_primary_line_and_no_line_of_other_names": (
        {
            "slot_info": INFO,
            "slot_states": STATES + "measures:\n  state_rows: count()\n",
        },
        {
            "slot_info": (
                [("site_no", "int"), ("slot_no", "int"), ("colour", "text")],
                [(1, 2, "green"), (2, 1, "blue")],
            ),
            "slot_states": (
                [("site_no", "int"), ("slot_no", "int"), ("state", "text")],
                [(1, 2, "free")],
            ),
        },
        {"metrics": ["state_rows"], "by": ["state", "slot.colour"]},
        [["free", "green", 1]],
    ),
}

FOLLOWED_TABLES: dict[str, Any] = {
    "slots": (
        [("sid", "int"), ("sno", "int"), ("kind", "text")],
        [(1, 2, "one-two"), (2, 1, "two-one")],
    ),
    "slot_info": (
        [("site_no", "int"), ("slot_no", "int"), ("colour", "text")],
        [(1, 2, "green"), (2, 1, "blue")],
    ),
    "slot_states": (
        [("site_no", "int"), ("slot_no", "int"), ("state", "text")],
        [(1, 2, "free"), (2, 1, "shut")],
    ),
    "moves": ([("to_site", "int"), ("to_no", "int"), ("why", "text")], [(1, 2, "a"), (2, 1, "b")]),
}

# id: (the models of a refused package with its fix followed, the call, rows): the author means
# `site_no` to hold the site (`sid`, `to_site`) and `slot_no` the slot's number
FOLLOWED: dict[str, tuple[dict[str, str], dict[str, Any], list[list[Any]]]] = {
    "no_primary_line_and_a_role_of_other_names": (
        {"slot_info": INFO, "slot_states": STATES_FIXED, "moves": MOVES},
        {"metrics": ["moves"], "by": ["why", "target.colour", "target.state"]},
        [["a", "green", "free", 1], ["b", "blue", "shut", 1]],
    ),
    "a_primary_line_of_other_names_and_two_side_tables": (
        {"slots": SLOTS, "slot_info": INFO, "slot_states": STATES_FIXED},
        {"metrics": ["slots"], "by": ["kind", "slot.colour", "slot.state"]},
        [["one-two", "green", "free", 1], ["two-one", "blue", "shut", 1]],
    ),
}


def _loaded(folder: Any, models: dict[str, str], package_writer: Any) -> Any:
    return package_writer(folder, "duckdb", "slotted", graph="entities: [slot]\n", models=models)


@pytest.mark.parametrize(("models", "file", "problem", "fix"), REFUSED.values(), ids=REFUSED)
def test_two_lines_in_two_orders_that_pair_in_the_order_written_are_refused(
    tmp_path, package_writer, models, file, problem, fix
):
    with pytest.raises(PackageInvalid) as raised:
        _loaded(tmp_path, models, package_writer)
    found = [
        (f.code, f.severity, f.file, f.line, f.problem, f.fix)
        for f in raised.value.report.static.findings
    ]
    assert found == [("key_column_order", "error", file, 3, problem, fix)]


@pytest.mark.parametrize(("models", "tables", "call", "rows"), LOADS.values(), ids=LOADS)
def test_lines_whose_pairing_one_rule_decides_load_and_answer(
    tmp_path, duckdb_built, models, tables, call, rows
):
    built = duckdb_built(
        tmp_path, graph="entities: [slot]\n", models=models, tables=tables, name="slotted"
    )
    result = query(built.package, call, connection=built.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows


@pytest.mark.parametrize(("models", "call", "rows"), FOLLOWED.values(), ids=FOLLOWED)
def test_following_the_fix_gives_a_package_that_answers_as_its_author_means(
    tmp_path, duckdb_built, models, call, rows
):
    tables = {name: FOLLOWED_TABLES[name] for name in models}
    built = duckdb_built(
        tmp_path, graph="entities: [slot]\n", models=models, tables=tables, name="slotted"
    )
    result = query(built.package, call, connection=built.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows


# id: (models, tables, [(call, the same rows by hand)]): with no primary line, two lines in two
# orders that never meet a line of other columns together pair by name with each other and in the
# order written with that line, and load
PLACES: dict[str, Any] = {
    "slot_info": (
        [("site_no", "int"), ("slot_no", "int"), ("colour", "text")],
        [(1, 2, "green"), (2, 1, "blue")],
    ),
    "visits": ([("site_no", "int"), ("slot_no", "int")], [(1, 2), (2, 1), (2, 1)]),
    "moves": ([("site_no", "int"), ("slot_no", "int")], [(1, 2), (3, 3)]),
}
OTHER_NAMES: dict[str, Any] = {
    "visits": ([("v_site", "int"), ("v_no", "int")], [(1, 2), (2, 1), (2, 1)]),
    "moves": ([("to_site", "int"), ("to_no", "int")], [(1, 2), (2, 1), (3, 3)]),
}
VISITS = "table: visits\nkeys:\n  {line}: foreign slot\nmeasures:\n  visits: count()\n"
TARGETS = "table: moves\nkeys:\n  {line}: foreign slot as target\nmeasures:\n  moves: count()\n"
BY_COLOUR = (
    "SELECT i.colour, COUNT(*) FROM slotted.{table} AS t LEFT JOIN slotted.slot_info AS i "
    "ON {on} GROUP BY 1 ORDER BY 1"
)
APART: dict[str, tuple[dict[str, str], dict[str, Any], list[tuple[dict[str, Any], str]]]] = {
    "a_side_table_and_a_foreign_line_with_only_a_role_of_other_names": (
        {
            "slot_info": INFO,
            "visits": VISITS.format(line="slot_no + site_no"),
            "moves": TARGETS.format(line="to_site + to_no"),
        },
        {
            "slot_info": PLACES["slot_info"],
            "visits": PLACES["visits"],
            "moves": OTHER_NAMES["moves"],
        },
        [
            (
                {"metrics": ["visits"], "by": ["slot.colour"]},
                BY_COLOUR.format(
                    table="visits", on="i.site_no = t.site_no AND i.slot_no = t.slot_no"
                ),
            ),
            (
                {"metrics": ["moves"], "by": ["target.colour"]},
                BY_COLOUR.format(table="moves", on="i.site_no = t.to_site AND i.slot_no = t.to_no"),
            ),
        ],
    ),
    "a_side_table_and_a_role_with_only_a_foreign_line_of_other_names": (
        {
            "slot_info": INFO,
            "moves": TARGETS.format(line="slot_no + site_no"),
            "visits": VISITS.format(line="v_site + v_no"),
        },
        {
            "slot_info": PLACES["slot_info"],
            "moves": PLACES["moves"],
            "visits": OTHER_NAMES["visits"],
        },
        [
            (
                {"metrics": ["moves"], "by": ["target.colour"]},
                BY_COLOUR.format(
                    table="moves", on="i.site_no = t.site_no AND i.slot_no = t.slot_no"
                ),
            ),
            (
                {"metrics": ["visits"], "by": ["slot.colour"]},
                BY_COLOUR.format(table="visits", on="i.site_no = t.v_site AND i.slot_no = t.v_no"),
            ),
        ],
    ),
    "a_foreign_line_and_a_role_with_a_side_table_of_other_names": (
        {
            "slot_info": INFO.replace("site_no + slot_no", "sid + sno"),
            "visits": VISITS.format(line="site_no + slot_no"),
            "moves": TARGETS.format(line="slot_no + site_no"),
        },
        {
            "slot_info": (
                [("sid", "int"), ("sno", "int"), ("colour", "text")],
                [(1, 2, "green"), (2, 1, "blue")],
            ),
            "visits": PLACES["visits"],
            "moves": PLACES["moves"],
        },
        [
            (
                {"metrics": ["visits"], "by": ["slot.colour"]},
                BY_COLOUR.format(table="visits", on="i.sid = t.site_no AND i.sno = t.slot_no"),
            ),
            (
                {"metrics": ["moves"], "by": ["target.colour"]},
                BY_COLOUR.format(table="moves", on="i.sid = t.slot_no AND i.sno = t.site_no"),
            ),
        ],
    ),
}


def _by_hand(built: Any, sql: str) -> list[list[Any]]:
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect(built.connection["path"], read_only=True) as con:
        return [list(row) for row in con.execute(sql).fetchall()]


@pytest.mark.parametrize(("models", "tables", "calls"), APART.values(), ids=APART)
def test_lines_in_two_orders_that_meet_no_line_of_other_columns_together_load_and_answer(
    tmp_path, duckdb_built, models, tables, calls
):
    built = duckdb_built(
        tmp_path, graph="entities: [slot]\n", models=models, tables=tables, name="slotted"
    )
    for call, sql in calls:
        result = query(built.package, call, connection=built.connection)
        assert result.verdict == "defined", result.message
        assert result.rows == _by_hand(built, sql)


def test_a_unique_line_with_a_role_beside_lines_in_two_orders_loads(tmp_path, duckdb_built):
    built = duckdb_built(
        tmp_path,
        graph="entities: [slot]\n",
        models={
            "slots": SLOTS,
            "slot_info": "table: slot_info\nkeys:\n  slot_no + site_no: unique slot as spot\n",
            "visits": VISITS.format(line="site_no + slot_no"),
        },
        tables={
            "slots": FOLLOWED_TABLES["slots"],
            "slot_info": ([("site_no", "int"), ("slot_no", "int")], [(1, 2)]),
            "visits": PLACES["visits"],
        },
        name="slotted",
    )
    result = query(
        built.package, {"metrics": ["visits"], "by": ["slot.kind"]}, connection=built.connection
    )
    assert result.verdict == "defined", result.message
    assert result.rows == [["one-two", 1], ["two-one", 2]]


# id: (models, tables, [(call, the same rows by hand)]): a line that names one column twice pairs
# with each other line directly, by name when the two name the same columns, else in the order
# written
REPEATED: dict[str, tuple[dict[str, str], dict[str, Any], list[tuple[dict[str, Any], str]]]] = {
    "a_foreign_line_that_names_a_column_twice": (
        {
            "slots": "table: slots\nkeys:\n  a + b: primary slot\ndimensions: [kind]\n",
            "slot_info": "table: slot_info\nkeys:\n  v + u: unique slot\ndimensions: [colour]\n",
            "visits": VISITS.format(line="u + u"),
        },
        {
            "slots": (
                [("a", "int"), ("b", "int"), ("kind", "text")],
                [(1, 1, "k11"), (1, 2, "k12")],
            ),
            "slot_info": (
                [("u", "int"), ("v", "int"), ("colour", "text")],
                [(1, 1, "c11"), (2, 1, "c-v1-u2"), (2, 2, "c22")],
            ),
            "visits": ([("u", "int?")], [(1,), (2,), (2,), (3,), (None,)]),
        },
        [
            (
                {"metrics": ["visits"], "by": ["slot.colour"]},
                "SELECT i.colour, COUNT(*) FROM slotted.visits AS t LEFT JOIN slotted.slot_info "
                "AS i ON i.v = t.u AND i.u = t.u GROUP BY 1 ORDER BY 1",
            ),
        ],
    ),
    "a_side_table_whose_line_names_a_column_twice": (
        {
            "slots": "table: slots\nkeys:\n  a + b: primary slot\ndimensions: [kind]\n",
            "slot_info": (
                "table: slot_info\nkeys:\n  u + u: unique slot\ndimensions: [colour]\n"
                "measures:\n  infos: count()\n"
            ),
            "visits": VISITS.format(line="a + b"),
        },
        {
            "slots": (
                [("a", "int"), ("b", "int"), ("kind", "text")],
                [(1, 1, "k11"), (1, 2, "k12"), (2, 2, "k22")],
            ),
            "slot_info": ([("u", "int"), ("colour", "text")], [(1, "c1"), (2, "c2")]),
            "visits": ([("a", "int"), ("b", "int")], [(1, 1), (1, 2), (2, 2), (2, 2)]),
        },
        [
            (
                {"metrics": ["visits"], "by": ["slot.colour"]},
                "SELECT i.colour, COUNT(*) FROM slotted.visits AS t LEFT JOIN slotted.slot_info "
                "AS i ON i.u = t.a AND i.u = t.b GROUP BY 1 ORDER BY 1",
            ),
            (
                {"metrics": ["infos"], "by": ["slot.kind"]},
                "SELECT p.kind, COUNT(*) FROM slotted.slot_info AS i LEFT JOIN slotted.slots AS p "
                "ON p.a = i.u AND p.b = i.u GROUP BY 1 ORDER BY 1",
            ),
        ],
    ),
    "no_primary_line_and_a_side_table_whose_line_names_a_column_twice": (
        {
            "slot_info": "table: slot_info\nkeys:\n  u + u: unique slot\ndimensions: [colour]\n",
            "visits": VISITS.format(line="u + v"),
        },
        {
            "slot_info": ([("u", "int"), ("colour", "text")], [(1, "c1"), (2, "c2")]),
            "visits": ([("u", "int"), ("v", "int")], [(1, 1), (1, 2), (2, 2)]),
        },
        [
            (
                {"metrics": ["visits"], "by": ["slot.colour"]},
                "SELECT i.colour, COUNT(*) FROM slotted.visits AS t LEFT JOIN slotted.slot_info "
                "AS i ON i.u = t.u AND i.u = t.v GROUP BY 1 ORDER BY 1",
            ),
        ],
    ),
}


@pytest.mark.parametrize(("models", "tables", "calls"), REPEATED.values(), ids=REPEATED)
def test_a_line_that_names_a_column_twice_pairs_with_each_line_directly(
    tmp_path, duckdb_built, models, tables, calls
):
    built = duckdb_built(
        tmp_path, graph="entities: [slot]\n", models=models, tables=tables, name="slotted"
    )
    for call, sql in calls:
        result = query(built.package, call, connection=built.connection)
        assert result.verdict == "defined", result.message
        assert result.rows == _by_hand(built, sql)


@pytest.mark.parametrize(("models", "tables", "calls"), REPEATED.values(), ids=REPEATED)
def test_a_package_with_a_line_that_names_a_column_twice_gives_its_contract(
    tmp_path, duckdb_built, models, tables, calls
):
    built = duckdb_built(
        tmp_path, graph="entities: [slot]\n", models=models, tables=tables, name="slotted"
    )
    contract = export_contract(built.package, physical_types=False)
    assert contract.contract_format_version == 1


# ------------------------------------------------------------ live warehouses


@pytest.fixture(scope="module")
def live(live_warehouse):
    """The yard package on one live warehouse, and the connection the engine is given."""
    package = live_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, name="yard")
    return package, live_warehouse.connection


@pytest.mark.parametrize(("call", "rows", "unmatched"), CASES.values(), ids=CASES)
def test_a_key_in_another_order_is_joined_through_the_primary_line_on_a_live_warehouse(
    live, plain, call, rows, unmatched
):
    package, connection = live
    result = query(package, call, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain(rows)
    assert _unmatched(result) == unmatched


@pytest.mark.parametrize(("call", "rows", "unmatched"), CONTROLS.values(), ids=CONTROLS)
def test_a_key_that_names_the_primary_lines_columns_pairs_by_name_on_a_live_warehouse(
    live, plain, call, rows, unmatched
):
    package, connection = live
    result = query(package, call, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain(rows)
    assert _unmatched(result) == unmatched
