"""Balances read from each member's own last day (``gaps: carry_forward``), and the unmatched rows
counted beside them, each number worked out by hand from the rows below.

A balance read this way stands once in every group its row reaches, reads every row of the member's
last day as ``gaps: none`` reads every row of the closing day, and its unmatched counts are of the
rows it read. The calls run on DuckDB, and on PostgreSQL and ClickHouse when their host is set.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = """\
entities: [account, user, team, region, agent, segment]
links:
  user -> account: users
  team <-> account: memberships
  agent -> region: agents
  account -> segment: accounts
"""


def _balances(table: str, prefix: str = "") -> str:
    """A snapshot of balances; ``prefix`` starts the names of its measures."""
    return f"""\
table: {table}
keys:
  account_id: foreign account
  region_id: foreign region
clocks: [held_on]
snapshot: {{of: account, every: held_on, gaps: carry_forward}}
dimensions: [status]
measures:
  {prefix}closing: last(amount)
  {prefix}opening: first(amount)
  {prefix}holders: count_distinct(account)
  {prefix}open_closing: last(amount) where status = 'open'
  {prefix}open_or_zero: {{is: "last(amount) where status = 'open'", empty: zero}}
  {prefix}on_the_day: {{is: last(amount), gaps: none}}
  {prefix}open_on_the_day: {{is: "last(amount) where status = 'open'", gaps: none}}
"""


MODELS = {
    "accounts": """\
table: accounts
keys:
  account_id: primary account
  segment_id: foreign segment
dimensions: [title]
""",
    "users": """\
table: users
keys:
  user_id: primary user
  account_id: foreign account
dimensions: [country]
""",
    "teams": "table: teams\nkeys:\n  team_id: primary team\ndimensions: [team_name]\n",
    "memberships": """\
table: memberships
keys:
  team_id: foreign team
  account_id: foreign account
""",
    "agents": """\
table: agents
keys:
  agent_id: primary agent
  region_id: foreign region
dimensions: [agent_name]
""",
    "balances": _balances("balances"),
    "repeated_balances": _balances("repeated_balances", "repeated_"),
    "unlisted_balances": _balances("unlisted_balances", "unlisted_"),
}

BALANCE_COLUMNS = [
    ("account_id", "int?"),
    ("region_id", "int"),
    ("held_on", "date"),
    ("amount", "int"),
    ("status", "text"),
]
TABLES: dict[str, Any] = {
    # account 3 is not listed
    "accounts": (
        [("account_id", "int"), ("segment_id", "int"), ("title", "text")],
        [(1, 1, "a"), (2, 1, "b"), (4, 2, "b")],
    ),
    # account 1 has users in two countries, 2 two users in one, 4 none
    "users": (
        [("user_id", "int"), ("account_id", "int"), ("country", "text")],
        [(1, 1, "DE"), (2, 1, "FR"), (3, 2, "US"), (4, 2, "US")],
    ),
    "teams": ([("team_id", "int"), ("team_name", "text")], [(1, "x"), (2, "y")]),
    "memberships": ([("team_id", "int"), ("account_id", "int")], [(1, 1), (2, 1), (1, 2)]),
    "agents": (
        [("agent_id", "int"), ("region_id", "int"), ("agent_name", "text")],
        [(1, 1, "ann"), (2, 1, "ben"), (3, 2, "cat")],
    ),
    # account 1 moves from region 1 to 2 and closes on its last day; 4 has no row in February
    "balances": (
        BALANCE_COLUMNS,
        [
            (1, 1, "2026-01-10", 5, "open"),
            (1, 1, "2026-01-30", 7, "open"),
            (1, 2, "2026-02-27", 8, "closed"),
            (2, 1, "2026-01-31", 9, "open"),
            (2, 1, "2026-02-28", 4, "open"),
            (4, 1, "2026-01-20", 3, "open"),
        ],
    ),
    # Every account has a row on the closing day, 31 January; 1 and 3 have two there, and two
    # rows name no account.
    "repeated_balances": (
        BALANCE_COLUMNS,
        [
            (1, 1, "2026-01-30", 5, "open"),
            (1, 1, "2026-01-31", 7, "open"),
            (1, 1, "2026-01-31", 8, "closed"),
            (2, 1, "2026-01-31", 9, "open"),
            (3, 1, "2026-01-31", 1, "open"),
            (3, 1, "2026-01-31", 1, "open"),
            (None, 1, "2026-01-31", 2, "open"),
            (None, 1, "2026-01-31", 3, "open"),
        ],
    ),
    # Account 3, not listed, is open on 30 January and in February, closed on 31 January.
    "unlisted_balances": (
        BALANCE_COLUMNS,
        [
            (1, 1, "2026-01-31", 7, "closed"),
            (2, 1, "2026-02-28", 9, "open"),
            (3, 1, "2026-01-30", 5, "open"),
            (3, 1, "2026-01-31", 6, "closed"),
            (3, 1, "2026-02-28", 4, "open"),
        ],
    ),
}

COUNTRY, TEAM = "account.any(user).country", "account.any(team).team_name"
MONTH = {"grain": "month"}
JAN, FEB = "2026-01-01", "2026-02-01"

# id: (call, its rows)
ANSWERS: dict[str, tuple[dict[str, Any], list[list[Any]]]] = {
    "last": (
        {"metrics": ["closing"], "by": [COUNTRY]},
        [["DE", 8], ["FR", 8], ["US", 4], [None, 3]],
    ),
    "first": (
        {"metrics": ["opening"], "by": [COUNTRY]},
        [["DE", 5], ["FR", 5], ["US", 9], [None, 3]],
    ),
    "count_distinct": (
        {"metrics": ["holders"], "by": [COUNTRY]},
        [["DE", 1], ["FR", 1], ["US", 1], [None, 1]],
    ),
    "by_month": (
        {"metrics": ["closing", "opening", "holders"], "by": [COUNTRY], "time": MONTH},
        [
            [JAN, "DE", 7, 5, 1],
            [JAN, "FR", 7, 5, 1],
            [JAN, "US", 9, 9, 1],
            [JAN, None, 3, 3, 1],
            [FEB, "DE", 8, 8, 1],
            [FEB, "FR", 8, 8, 1],
            [FEB, "US", 4, 4, 1],
        ],
    ),
    "two_any": (
        {"metrics": ["closing"], "by": [COUNTRY, TEAM]},
        [
            ["DE", "x", 8],
            ["DE", "y", 8],
            ["FR", "x", 8],
            ["FR", "y", 8],
            ["US", "x", 4],
            [None, None, 3],
        ],
    ),
    # The row's own key to any() differs by day: account 1 is read in region 2, its last, alone.
    "a_key_that_moves": (
        {"metrics": ["closing"], "by": ["region.any(agent).agent_name"]},
        [["ann", 7], ["ben", 7], ["cat", 8]],
    ),
    "beside_for": (
        {"metrics": ["closing"], "by": [COUNTRY], "for": ["account with closing > 3"]},
        [["DE", 8], ["FR", 8], ["US", 4]],
    ),
    # The call's where is applied before the day is chosen, a measure's own after it.
    "where_of_the_call": (
        {"metrics": ["closing"], "by": [COUNTRY], "where": ["status = 'open'"]},
        [["DE", 7], ["FR", 7], ["US", 4], [None, 3]],
    ),
    "where_of_the_measure": (
        {"metrics": ["open_closing", "open_or_zero"], "by": [COUNTRY]},
        [["DE", None, 0], ["FR", None, 0], ["US", 4, 4], [None, 3, 3]],
    ),
    "different_gaps": (
        {"metrics": ["closing", "on_the_day"], "by": [COUNTRY]},
        [["DE", 8, None], ["FR", 8, None], ["US", 4, 4], [None, 3, None]],
    ),
    "per_member": (
        {"metrics": [{"mean": "avg(closing per account)"}], "by": [COUNTRY]},
        [["DE", 8], ["FR", 8], ["US", 4], [None, 3]],
    ),
    "per_month": (
        {"metrics": [{"mean": "avg(closing per month)"}], "by": [COUNTRY]},
        [["DE", 7.5], ["FR", 7.5], ["US", 6.5], [None, 3]],
    ),
}


def _answer(plain, package, connection, call, **options):
    result = query(package, call, connection=connection, **options)
    assert result.verdict in {"defined", "composed"}, (result.message, result.warehouse_error)
    counts = {(u.measure, u.step, u.case): (u.rows, u.keys) for u in result.unmatched}
    kept = {k: v for k, v in counts.items() if v[0] and k[2] != "no_any_member"}
    return sorted(plain(result.rows), key=str), kept


@pytest.fixture(scope="module")
def held(verifier_warehouse):
    package = verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, name="held")
    return package, verifier_warehouse.connection


@pytest.mark.parametrize(("call", "rows"), ANSWERS.values(), ids=ANSWERS)
def test_a_carried_balance_stands_in_every_group_its_row_reaches(held, plain, call, rows):
    found, _ = _answer(plain, *held, call)
    assert [[str(v)[:10] if i == 0 and v else v for i, v in enumerate(row)] for row in found] == (
        sorted(rows, key=str)
    )


def test_a_carried_balance_under_a_view_stands_in_every_group(held, plain):
    view = CallerView(
        row_conditions={"account": RowCondition(where="title = :title", params={"title": "a"})}
    )
    call = {"metrics": ["closing", "holders"], "by": [COUNTRY]}
    found, _ = _answer(plain, *held, call, caller_view=view)
    assert found == [["DE", 8, 1], ["FR", 8, 1]]


# ---------------------------------------------------------------- a repeated day
@pytest.mark.parametrize(
    ("by", "rows"),
    [
        ([], [[31]]),
        (["status"], [["closed", 8], ["open", 23]]),
        ([COUNTRY], [["DE", 15], ["FR", 15], ["US", 9], [None, 7]]),
        (["account.title"], [["a", 15], ["b", 9], [None, 7]]),
    ],
    ids=["total", "status", "any", "title"],
)
def test_every_row_of_a_repeated_day_is_read_whatever_the_gaps(held, plain, by, rows):
    found = {}
    for measure in ("repeated_closing", "repeated_on_the_day"):
        found[measure] = _answer(plain, *held, {"metrics": [measure], "by": by})
        assert found[measure][0] == sorted(rows, key=str)
    if by == ["account.title"]:
        for measure, (_, counts) in found.items():
            assert counts == {
                (measure, "account", "blank_key"): (2, None),
                (measure, "account", "no_member"): (2, 1),
            }


# ---------------------------------------------------------------- the unmatched counts
JANUARY, WINTER = {"from": "2026-01", "to": "2026-01"}, {"from": "2026-01", "to": "2026-02"}
TITLE = ["account.title"]
NO_ROWS: dict[tuple[str, str, str], Any] = {}


def _one(measure: str, rows: int = 1) -> dict[tuple[str, str, str], Any]:
    return {(measure, "account", "no_member"): (rows, 1)}


# id: (call, the counts that are not zero)
COUNTS: dict[str, tuple[dict[str, Any], dict[tuple[str, str, str], Any]]] = {
    # On 31 January account 3 is closed: the row its measure's own where drops is no row of it,
    # and the open row of the day before is not read in its place.
    "where_of_the_measure": (
        {"metrics": ["unlisted_open_closing", "unlisted_closing"], "by": TITLE, "time": JANUARY},
        _one("unlisted_closing"),
    ),
    "where_of_the_measure_on_the_day": (
        {
            "metrics": ["unlisted_open_on_the_day", "unlisted_on_the_day"],
            "by": TITLE,
            "time": JANUARY,
        },
        _one("unlisted_on_the_day"),
    ),
    # So does a where on one column of the call,
    "where_of_a_column": (
        {
            "metrics": [{"n": "unlisted_closing where status = 'open'"}],
            "by": TITLE,
            "time": JANUARY,
        },
        NO_ROWS,
    ),
    # which never moves the closing day, though it reads the clock.
    "where_of_a_column_on_the_clock": (
        {
            "metrics": [{"n": "unlisted_on_the_day where held_on <= '2026-01-30'"}],
            "by": TITLE,
            "time": JANUARY,
        },
        NO_ROWS,
    ),
    "where_of_the_call_on_the_clock": (
        {
            "metrics": ["unlisted_on_the_day", "unlisted_closing"],
            "by": TITLE,
            "where": ["held_on <= '2026-01-30'"],
            "time": JANUARY,
        },
        {**_one("unlisted_on_the_day"), **_one("unlisted_closing")},
    ),
    # A statistic over months reads both months' days, not the last alone.
    "per_month": (
        {
            "metrics": [
                {"n": "avg(unlisted_closing per month)"},
                {"m": "avg(unlisted_on_the_day per month)"},
            ],
            "by": TITLE,
            "time": WINTER,
        },
        {**_one("unlisted_closing", 2), **_one("unlisted_on_the_day", 2)},
    ),
    "by_month": (
        {"metrics": ["unlisted_closing"], "by": TITLE, "time": {**WINTER, "grain": "month"}},
        _one("unlisted_closing", 2),
    ),
    # Account 3's row of 31 January could not be tested; its later one is outside the window.
    "filter_untested": (
        {
            "metrics": ["unlisted_closing", "unlisted_on_the_day"],
            "where": ["account.title = 'a'"],
            "time": JANUARY,
        },
        {
            ("unlisted_closing", "account", "filter_untested"): (1, None),
            ("unlisted_on_the_day", "account", "filter_untested"): (1, None),
        },
    ),
}


@pytest.mark.parametrize(("call", "expected"), COUNTS.values(), ids=COUNTS)
def test_the_unmatched_rows_are_rows_the_balance_was_read_from(held, plain, call, expected):
    _, counts = _answer(plain, *held, call)
    assert counts == expected


def test_a_for_entry_over_the_window_counts_the_days_it_reads(held, plain):
    """The entry reads each account's last day of the window, not of each month of the answer."""
    call = {"metrics": ["holders"], "time": {**WINTER, "grain": "month"}}
    for measure in ("unlisted_closing", "unlisted_on_the_day"):
        for scope, read in ((" over window", 1), ("", 2)):
            entry = [f"segment with {measure} > 1{scope}"]
            _, counts = _answer(plain, *held, {**call, "for": entry})
            assert counts[(measure, "account", "no_member")] == (read, 1)
