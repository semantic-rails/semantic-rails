"""The unmatched counts over dirty lookups, each number worked out by hand from the rows below.

Rows that agree on every value a count can read are counted together, a table looked up may hold a
key twice, a blank key or no row for it, and a step's key may have to be read from two rows. None
of that may count a row twice or lose one. The calls run on DuckDB, and on PostgreSQL and
ClickHouse when their host is set.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import query

GRAPH = """\
entities: [user, account, region, team, club, league, shelf, aisle, item, emp, dept, user_account]
links:
  user -> account: users
  account -> region: accounts
  user <-> team: memberships
  user <-> club: joinings
  club -> league: clubs
  shelf -> aisle: shelves
  emp -> dept: emps
"""

MODELS = {
    "visits": """\
table: visits
keys:
  user_id: foreign user
  slot_id: foreign user_account
clocks: [visited_at]
dimensions: [channel]
measures:
  visits: count()
""",
    "users": "table: users\nkeys:\n  user_id: primary user\n  account_id: foreign account\n",
    "accounts": """\
table: accounts
keys:
  account_id: primary account
  region_id: foreign region
dimensions: [title]
""",
    "regions": "table: regions\nkeys:\n  region_id: primary region\ndimensions: [label]\n",
    "memberships": "table: memberships\nkeys:\n  user_id: foreign user\n  team_id: foreign team\n",
    "teams": "table: teams\nkeys:\n  team_id: primary team\ndimensions: [team_name]\n",
    "joinings": """\
table: joinings
keys:
  user_id: foreign user
  club_id: foreign club
clocks: [joined_at]
""",
    "clubs": "table: clubs\nkeys:\n  club_id: primary club\n  league_id: foreign league\n",
    "league_ranks": """\
table: league_ranks
keys:
  league_id: unique league
valid: [valid_from, valid_to]
dimensions: [rank]
""",
    "user_levels": """\
table: user_levels
keys:
  user_id: unique user
valid: [valid_from, valid_to]
dimensions: [level]
""",
    "slots": "table: slots\nkeys:\n  slot_id: primary user_account\ndimensions: [slot_name]\n",
    "moves": """\
table: moves
keys:
  to_site + to_no: foreign shelf
measures:
  moves: count()
""",
    "shelves": """\
table: shelves
keys:
  site + no: primary shelf
  aisle_id: foreign aisle
""",
    "aisles": "table: aisles\nkeys:\n  aisle_id: primary aisle\ndimensions: [aisle_name]\n",
    "stock": """\
table: stock
keys:
  item_id: foreign item
clocks: [counted_on]
snapshot: {of: item, every: counted_on}
measures:
  held: last(quantity)
  held_carried: {is: last(quantity), gaps: carry_forward}
""",
    "items": "table: items\nkeys:\n  item_id: primary item\ndimensions: [brand]\n",
    "emps": """\
table: emps
keys:
  emp_id: primary emp
  manager_id: foreign emp as manager
  dept_id: foreign dept
measures:
  emps: count()
""",
    "depts": "table: depts\nkeys:\n  dept_id: primary dept\ndimensions: [dept_name]\n",
}

JAN, FEB, MAR = "2026-01-10 00:00:00", "2026-02-10 00:00:00", "2026-03-10 00:00:00"

TABLES: dict[str, Any] = {
    # user 1 three times, 2 twice, 9 (in no table) twice, a blank user, 3, and 4 with no time
    "visits": (
        [
            ("user_id", "int?"),
            ("slot_id", "int?"),
            ("visited_at", "timestamp?"),
            ("channel", "text"),
        ],
        [
            (1, 70, JAN, "web"),
            (1, 70, FEB, "web"),
            (1, 70, MAR, "shop"),
            (2, 70, JAN, "web"),
            (2, 70, JAN, "web"),
            (9, 70, JAN, "web"),
            (9, 70, FEB, "web"),
            (None, 79, JAN, "web"),
            (3, None, FEB, "web"),
            (4, 70, None, "web"),
        ],
    ),
    # user 1 is held twice, at accounts 10 and 20; 2 has no account, 3 one that is not listed
    "users": (
        [("user_id", "int?"), ("account_id", "int?")],
        [(1, 10), (1, 20), (2, None), (3, 99), (None, 10), (4, 20)],
    ),
    # account 10 is held twice; region 1 is not listed
    "accounts": (
        [("account_id", "int?"), ("region_id", "int?"), ("title", "text")],
        [(10, 5, "ten"), (10, 5, "ten again"), (20, 1, "twenty")],
    ),
    "regions": ([("region_id", "int?"), ("label", "text")], [(5, "north"), (None, "none")]),
    # user 1 is in 7, twice in 8, and in 81; 3 in a team with no name; teams 8 and 81 not listed
    "memberships": (
        [("user_id", "int?"), ("team_id", "int?")],
        [(1, 7), (1, 8), (1, 8), (1, 81), (3, None), (None, 7)],
    ),
    "teams": ([("team_id", "int?"), ("team_name", "text")], [(7, "seven"), (None, "none")]),
    # user 1 joined club 3 in January, a row held twice, and again in March
    "joinings": (
        [("user_id", "int"), ("club_id", "int"), ("joined_at", "timestamp")],
        [(1, 3, JAN), (1, 3, JAN), (1, 3, MAR), (2, 4, FEB), (3, 4, JAN)],
    ),
    "clubs": ([("club_id", "int"), ("league_id", "int")], [(3, 6), (4, 7)]),
    # league 6 always has one rank from January; league 7 has two from 5 February, none before it
    "league_ranks": (
        [
            ("league_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("rank", "text"),
        ],
        [
            (6, "2026-01-01 00:00:00", "2026-02-01 00:00:00", "a"),
            (6, "2026-02-01 00:00:00", None, "b"),
            (7, "2026-02-01 00:00:00", None, "a"),
            (7, "2026-02-05 00:00:00", None, "b"),
        ],
    ),
    # user 1 has one level in January and two from 5 February; user 2's ended in 2025
    "user_levels": (
        [
            ("user_id", "int?"),
            ("valid_from", "timestamp?"),
            ("valid_to", "timestamp?"),
            ("level", "text"),
        ],
        [
            (1, "2026-01-01 00:00:00", "2026-02-01 00:00:00", "a"),
            (1, "2026-02-01 00:00:00", None, "b"),
            (1, "2026-02-05 00:00:00", None, "c"),
            (2, "2025-01-01 00:00:00", "2026-01-01 00:00:00", "a"),
            (3, None, None, "a"),
        ],
    ),
    "slots": ([("slot_id", "int?"), ("slot_name", "text")], [(70, "a")]),
    "moves": (
        [("to_site", "int?"), ("to_no", "int?")],
        [(1, 1), (1, 1), (1, 2), (1, None), (None, 2), (3, 3), (3, 3), (3, 4)],
    ),
    # shelf (1, 1) is held twice, once with a blank aisle; aisle 1 is not listed
    "shelves": (
        [("site", "int?"), ("no", "int?"), ("aisle_id", "int?")],
        [(1, 1, None), (1, 1, 1), (1, 2, None), (None, 2, 2)],
    ),
    "aisles": ([("aisle_id", "int?"), ("aisle_name", "text")], [(2, "two")]),
    # items 8 and 9 are not listed; 8 has no row on the last day of the month
    "stock": (
        [("item_id", "int?"), ("counted_on", "date"), ("quantity", "int")],
        [
            (1, "2026-01-30", 3),
            (1, "2026-01-31", 4),
            (8, "2026-01-30", 5),
            (9, "2026-01-30", 6),
            (9, "2026-01-31", 7),
        ],
    ),
    "items": ([("item_id", "int?"), ("brand", "text")], [(1, "x"), (1, "y")]),
    # 1 and 4 report to 2, who is in a department that is not listed; 3's manager has no row
    "emps": (
        [("emp_id", "int?"), ("manager_id", "int?"), ("dept_id", "int?")],
        [(1, 2, 5), (2, None, 6), (3, 9, 5), (4, 2, None)],
    ),
    "depts": ([("dept_id", "int?"), ("dept_name", "text")], [(5, "five")]),
}

# id: (call, the counts that are not zero: (measure, step, case) -> (rows, keys))
CASES: dict[str, tuple[dict[str, Any], dict[tuple[str, str, str], Any]]] = {
    # User 1 reads accounts 10 and 20, so regions 5 and 1: the lowest key read is counted, 1,
    # which is not listed, for its three rows and user 4's one.
    "three_hops": (
        {"metrics": ["visits"], "by": ["user.account.region.label"]},
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user", "no_member"): (2, 1),
            ("visits", "user.account", "blank_key"): (2, None),
            ("visits", "user.account", "no_member"): (1, 1),
            ("visits", "user.account.region", "no_member"): (4, 1),
        },
    ),
    # Only January's rows; the row with no time is counted whatever the window.
    "window": (
        {
            "metrics": ["visits"],
            "by": ["user.account.title"],
            "time": {"from": "2026-01-01", "to": "2026-01-31"},
        },
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user", "no_member"): (1, 1),
            ("visits", "user.account", "blank_key"): (2, None),
            ("visits", "visited_at", "blank_clock"): (1, None),
        },
    ),
    # The six rows whose way to an account broke are counted once, as untested.
    "filter": (
        {"metrics": ["visits"], "where": ["user.account.title = 'ten'"]},
        {("visits", "user.account", "filter_untested"): (6, None)},
    ),
    # Two columns, each with its own condition: a row is counted when one of them counts it.
    "conditioned_columns": (
        {
            "metrics": [{"twos": "visits where user = 2"}, {"nines": "visits where user = 9"}],
            "by": ["user.account.title"],
        },
        {
            ("visits", "user", "no_member"): (2, 1),
            ("visits", "user.account", "blank_key"): (2, None),
        },
    ),
    # User 1's three rows count once each though two of its teams are not listed, one held twice;
    # users 2, 4 and 9 are in no team, user 3 in one with a blank key.
    "any": (
        {"metrics": ["visits"], "by": ["user.any(team).team_name"]},
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user.any(team)", "no_member"): (3, 2),
            ("visits", "user.any(team)", "blank_key"): (1, None),
            ("visits", "user.any(team)", "no_any_member"): (5, None),
        },
    ),
    # User 1's rows of February and March meet two versions, the one of January one.
    "dated": (
        {"metrics": ["visits"], "by": ["user.level"]},
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user", "no_member"): (3, 2),
            ("visits", "user", "no_version"): (2, 1),
            ("visits", "user", "two_versions"): (2, 1),
        },
    ),
    # User 1's January row still meets one version, though one of its teams is held twice.
    "dated_beside_any": (
        {"metrics": ["visits"], "by": ["user.any(team)", "user.level"]},
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user", "no_member"): (3, 2),
            ("visits", "user", "no_version"): (2, 1),
            ("visits", "user", "two_versions"): (2, 1),
            ("visits", "user.any(team)", "blank_key"): (1, None),
            ("visits", "user.any(team)", "no_any_member"): (5, None),
        },
    ),
    # Each joining reads the rank of its own day: user 1's meet one each, user 2's meets two and
    # user 3's none.
    "dated_past_any": (
        {"metrics": ["visits"], "by": ["user.any(club).league.rank"]},
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user.any(club)", "no_any_member"): (3, None),
            ("visits", "user.any(club).league", "no_version"): (1, 1),
            ("visits", "user.any(club).league", "two_versions"): (2, 1),
        },
    ),
    # A key of two columns is blank when either is; shelf (1, 1) reads aisle 1 from one row.
    "two_columns": (
        {"metrics": ["moves"], "by": ["shelf.aisle.aisle_name"]},
        {
            ("moves", "shelf", "blank_key"): (2, None),
            ("moves", "shelf", "no_member"): (3, 2),
            ("moves", "shelf.aisle", "blank_key"): (1, None),
            ("moves", "shelf.aisle", "no_member"): (2, 1),
        },
    ),
    # The closing day's rows alone, or each item's last row of the month.
    "snapshot": (
        {"metrics": ["held", "held_carried"], "by": ["item.brand"], "time": {"grain": "month"}},
        {
            ("held", "item", "no_member"): (1, 1),
            ("held", "item", "snapshot_missing"): (None, 1),
            ("held_carried", "item", "no_member"): (2, 2),
            ("held_carried", "item", "snapshot_missing"): (None, 1),
        },
    ),
    # The manager's department is read from another row of the same table.
    "same_table": (
        {"metrics": ["emps"], "by": ["manager.dept.dept_name"]},
        {
            ("emps", "manager", "blank_key"): (1, None),
            ("emps", "manager.dept", "blank_key"): (1, None),
            ("emps", "manager.dept", "no_member"): (2, 1),
        },
    ),
    # `user.account` and the entity `user_account` are two steps, each counted on its own key.
    "steps_named_alike": (
        {"metrics": ["visits"], "by": ["user.account.title", "user_account.slot_name"]},
        {
            ("visits", "user", "blank_key"): (1, None),
            ("visits", "user", "no_member"): (2, 1),
            ("visits", "user.account", "blank_key"): (2, None),
            ("visits", "user.account", "no_member"): (1, 1),
            ("visits", "user_account", "blank_key"): (1, None),
            ("visits", "user_account", "no_member"): (1, 1),
        },
    ),
}


def _check(package, connection, call, expected) -> None:
    result = query(package, call, connection=connection)
    assert result.verdict in {"defined", "composed"}, (result.message, result.warehouse_error)
    found = {(u.measure, u.step, u.case): (u.rows, u.keys) for u in result.unmatched}
    assert {k: v for k, v in found.items() if v[0] or v[1]} == expected


@pytest.fixture(scope="module")
def dirty(tmp_path_factory, duckdb_built):
    root = tmp_path_factory.mktemp("dirty")
    return duckdb_built(root, graph=GRAPH, models=MODELS, tables=TABLES, name="dirty")


@pytest.mark.parametrize(("call", "expected"), CASES.values(), ids=CASES)
def test_each_row_is_counted_once_over_dirty_lookups(dirty, call, expected):
    _check(dirty.package, dirty.connection, call, expected)


@pytest.fixture(scope="module")
def live(live_warehouse):
    package = live_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, name="dirty")
    return package, live_warehouse.connection


@pytest.mark.parametrize(("call", "expected"), CASES.values(), ids=CASES)
def test_each_row_is_counted_once_over_dirty_lookups_on_a_live_warehouse(live, call, expected):
    _check(*live, call, expected)


@pytest.mark.parametrize(
    ("by", "expected"),
    [
        # both rows of user A are at account 5, which is not listed
        ("user.account.title", {("visits", "user.account", "no_member"): (1, 1)}),
        # one version of user A holds the moment, met by one of its two spellings
        ("user.level", {}),
        ("user.any(team).team_name", {("visits", "user.any(team)", "no_member"): (1, 1)}),
    ],
)
def test_a_key_equal_to_two_of_the_looked_up_keys_is_one_row(tmp_path, duckdb_built, by, expected):
    """A carried key can equal two different keys of the table it is looked up in, where the two
    columns' types differ: here 'A' is compared without case, and `a` and `A` are both listed."""
    duckdb = pytest.importorskip("duckdb")
    tables = {
        "visits": (
            [
                ("user_id", "text"),
                ("slot_id", "int?"),
                ("visited_at", "timestamp"),
                ("channel", "text"),
            ],
            [("A", None, JAN, "web")],
        ),
        "users": ([("user_id", "text"), ("account_id", "int")], [("a", 5), ("A", 5)]),
        "accounts": TABLES["accounts"],
        "memberships": ([("user_id", "text"), ("team_id", "int")], [("a", 8), ("A", 8)]),
        "teams": TABLES["teams"],
        "user_levels": (
            [("user_id", "text"), *TABLES["user_levels"][0][1:]],
            [("a", "2025-01-01 00:00:00", "2025-06-01 00:00:00", "x"), ("A", None, None, "y")],
        ),
    }
    built = duckdb_built(
        tmp_path,
        graph=GRAPH,
        models=MODELS,
        tables={**TABLES, **tables},
        name="dirty",
    )
    with duckdb.connect(built.connection["path"]) as con:
        con.execute("ALTER TABLE dirty.visits ALTER user_id TYPE VARCHAR COLLATE NOCASE")
    _check(built.package, built.connection, {"metrics": ["visits"], "by": [by]}, expected)
