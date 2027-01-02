"""A measure's `empty:` says what it reads where no row of its matched: `zero` reads 0 there and
nowhere else, so rows that matched with every value blank still read blank.

The package: `accounts` (the members; account 4 has no usage and no subscription row, account 3 a
blank credit limit), `subs` (a daily snapshot; account 2's last January row is two days before the
closing day, account 3's rows hold a blank MRR) and `usage` (events; account 3's one row holds a
blank, account 9 is no member of `accounts`).
"""

from decimal import Decimal, InvalidOperation

import pytest

from semantic_rails import query, render_text

GRAPH = "entities: [account]\n"
MODELS = {
    "accounts": """\
table: accounts
keys: {id: primary account}
dimensions: [plan]
measures:
  accounts: count()
  credit_limit: {is: sum(credit_limit), allow: [], empty: zero}
  limit_plain: {is: sum(credit_limit), allow: []}
""",
    "subs": """\
table: subs
keys: {account_id: foreign account}
clocks: [snap_day]
snapshot: {of: account, every: snap_day}
dimensions: [status]
measures:
  base_mrr: {is: last(mrr), empty: zero}
  mrr_plain: last(mrr)
  active_mrr: {is: "last(mrr) where status = 'active'", empty: zero}
  opening_mrr: {is: first(mrr), empty: zero}
  carried_mrr: {is: last(mrr), gaps: carry_forward}
""",
    "usage": """\
table: usage
keys: {account_id: foreign account}
clocks: [used_at]
dimensions: [kind]
measures:
  credits: sum(credits)
  credits_zero: {is: sum(credits), empty: zero}
  credits_blank: {is: sum(credits), empty: blank}
  trial_credits: {is: "sum(credits) where kind = 'trial'", empty: zero}
  events: count()
""",
}
METRICS = """\
mrr_per_account: sum(base_mrr per account)
plain_per_account: sum(mrr_plain per account)
credits_per_account: sum(credits_zero per account)
"""
TABLES = {
    "accounts": (
        [("id", "int"), ("plan", "text"), ("credit_limit", "int?")],
        [(1, "pro", 500), (2, "pro", 300), (3, "free", None), (4, "free", 10)],
    ),
    "subs": (
        [("account_id", "int"), ("snap_day", "date"), ("status", "text"), ("mrr", "int?")],
        [
            (1, "2026-01-30", "active", 100),
            (1, "2026-01-31", "trial", 120),
            (2, "2026-01-29", "active", 50),
            (3, "2026-01-31", "void", None),
            (1, "2026-03-31", "active", 130),
            (3, "2026-03-31", "void", None),
        ],
    ),
    "usage": (
        [("account_id", "int"), ("used_at", "timestamp"), ("kind", "text"), ("credits", "int?")],
        [
            (1, "2026-01-05 10:00:00", "paid", 7),
            (1, "2026-01-06 10:00:00", "trial", 2),
            (2, "2026-01-07 10:00:00", "paid", 5),
            (3, "2026-01-08 10:00:00", "void", None),
            (1, "2026-03-02 10:00:00", "paid", 4),
            (9, "2026-03-03 10:00:00", "paid", 1),
        ],
    ),
}
SUMS = ["credits", "credits_zero", "credits_blank", "trial_credits"]
BALANCES = ["base_mrr", "mrr_plain", "active_mrr", "opening_mrr"]
PER = ["mrr_per_account", "plain_per_account", "credits_per_account"]
QUARTER = {"grain": "month", "from": "2026-01", "to": "2026-03"}


def _number(value):
    try:
        return Decimal(value) if isinstance(value, str) else value
    except InvalidOperation:
        return value


@pytest.fixture(scope="module")
def saas_package(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, metrics=METRICS)


@pytest.fixture(scope="module")
def saas(verifier_warehouse, saas_package, plain):

    def rows(call):
        result = query(saas_package, call, connection=verifier_warehouse.connection)
        assert result.verdict in ("defined", "composed"), (result.message, result.warehouse_error)
        # PostgreSQL sums a bigint to a numeric, which a reply writes as text: read as a number.
        return plain([[_number(value) for value in row] for row in result.rows])

    return rows


def test_empty_totals_read_zero_only_where_no_row_matched(saas):
    # No row matched: 0 for a sum that may be added up and for empty: zero, blank otherwise.
    assert saas({"metrics": SUMS, "where": ["kind = 'none'"]}) == [[0, 0, None, 0]]
    assert saas({"metrics": BALANCES, "where": ["status = 'none'"]}) == [[0, None, 0, 0]]
    assert saas({"metrics": PER, "where": ["account.plan = 'none'"]}) == [[0, None, 0]]
    window = {"from": "2025-01", "to": "2025-02"}
    assert saas({"metrics": [*SUMS, *BALANCES, *PER], "time": window}) == [
        [0, 0, None, 0, 0, None, 0, 0, 0, None, 0]
    ]
    # Rows matched and every value of theirs is blank: blank, never 0. The measures with a
    # condition of their own matched none of those rows, and read 0.
    assert saas({"metrics": SUMS, "where": ["kind = 'void'"]}) == [[None, None, None, 0]]
    assert saas({"metrics": BALANCES, "where": ["status = 'void'"]}) == [[None, None, 0, 0]]
    assert saas({"metrics": PER, "where": ["account.plan = 'free'"]}) == [[None, None, None]]
    # Rows matched: every setting reads the same value.
    assert saas({"metrics": [*SUMS, *BALANCES, *PER]}) == [
        [19, 19, 19, 2, 130, 130, 130, 50, 130, 130, 19]  # opens on account 2's first day
    ]


def test_total_after_data_through(verifier_warehouse, saas_package):
    call = {
        "metrics": ["events", "credits_zero", "credits_blank"],
        "time": {"from": "2026-04", "to": "2026-04"},
    }
    reply = query(saas_package, call, connection=verifier_warehouse.connection)
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
    # A count keeps 0; empty: zero reads blank past data_through rather than fabricating 0.
    assert [[_number(v) for v in row] for row in reply.rows] == [[0, None, None]]
    assert str(reply.time.data_through) == "2026-03-03"
    assert [(str(p.period), p.why) for p in reply.time.partial_periods] == [
        ("2026-04-01", "data_not_through")
    ]
    assert "last day (2026-03-03) for events, credits_zero, credits_blank." in render_text(reply)

    # A quiet month inside coverage, and a partially overlapping window with an empty filter,
    # still read 0 for empty: zero.
    quiet = query(
        saas_package,
        {
            "metrics": ["credits_zero", "base_mrr", "mrr_per_account", "credits_per_account"],
            "time": {"from": "2026-02", "to": "2026-02"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_number(v) for v in row] for row in quiet.rows] == [[0, 0, 0, 0]]
    partial_empty = query(
        saas_package,
        {
            "metrics": ["credits_zero"],
            "where": ["kind = 'none'"],
            "time": {"from": "2026-03-03", "to": "2026-04-30"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_number(v) for v in row] for row in partial_empty.rows] == [[0]]

    # A window ending on the last day is covered. Starting there and ending later is partial.
    for end, marked in (("2026-03-03", False), ("2026-03-04", True)):
        window = {"from": "2026-03-03", "to": end}
        reply = query(
            saas_package, {**call, "time": window}, connection=verifier_warehouse.connection
        )
        assert [[_number(v) for v in row] for row in reply.rows] == [[1, 1, 1]]
        assert [p.why for p in reply.time.partial_periods] == (
            ["data_not_through"] if marked else []
        )
        assert "window lies after" not in render_text(reply)

    # Usage ends on March 3 but the balance table already has its March 31 row.
    call = {"metrics": ["events", "base_mrr"], "time": {"from": "2026-03-31", "to": "2026-03-31"}}
    reply = query(saas_package, call, connection=verifier_warehouse.connection)
    assert [[_number(v) for v in row] for row in reply.rows] == [[0, 130]]
    assert "last day (2026-03-03) for events." in render_text(reply)
    # Multi-table grouped query on March 31: credits_zero is past usage's data_through -> blank.
    mixed_grouped = query(
        saas_package,
        {
            "metrics": ["credits_zero", "base_mrr"],
            "by": ["account"],
            "time": {"from": "2026-03-31", "to": "2026-03-31"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_number(v) for v in row] for row in mixed_grouped.rows] == [
        [1, None, 130],
        [3, None, None],
    ]
    assert mixed_grouped.columns[1].total is None
    # Single-table grouped query past data_through returns no rows; include_empty returns blank.
    grouped_after = query(
        saas_package,
        {
            "metrics": ["base_mrr"],
            "by": ["account"],
            "time": {"from": "2026-04", "to": "2026-04"},
        },
        connection=verifier_warehouse.connection,
    )
    assert grouped_after.rows == []
    included_after = query(
        saas_package,
        {
            "metrics": ["base_mrr"],
            "by": ["account"],
            "include_empty": True,
            "time": {"from": "2026-04", "to": "2026-04"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_number(v) for v in row] for row in included_after.rows] == [
        [1, None],
        [2, None],
        [3, None],
        [4, None],
    ]
    # After both tables' last days, each measure is named with its own and empty: zero reads blank.
    reply = query(
        saas_package,
        {
            "metrics": ["events", "base_mrr", "mrr_per_account", "credits_per_account"],
            "time": {"from": "2026-04", "to": "2026-04"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_number(v) for v in row] for row in reply.rows] == [[0, None, None, None]]
    text = render_text(reply)
    assert "last day (2026-03-03) for events" in text
    assert "last day (2026-03-31) for base_mrr" in text
    # At month grain with fill: zero, unloaded April is omitted as before.
    grained = query(
        saas_package,
        {
            "metrics": ["base_mrr"],
            "time": {"from": "2026-04", "to": "2026-04", "grain": "month", "fill": "zero"},
        },
        connection=verifier_warehouse.connection,
    )
    assert grained.rows == []


def test_groups_with_no_row_beside_other_tables(saas):
    call = {
        "metrics": ["accounts", "credit_limit", "limit_plain", "credits_zero", "credits_blank"],
        "by": ["account"],
    }
    assert saas(call) == [
        [1, 1, 500, 500, 13, 13],
        [2, 1, 300, 300, 5, 5],
        [3, 1, None, None, None, None],  # a blank limit and a blank credit: rows, so blank
        [4, 1, 10, 10, 0, None],  # no usage row
        [9, 0, 0, None, 1, 1],  # no accounts row
    ]
    # The closing day is 2026-03-31: account 2 has no row that day, account 3 a blank one.
    assert saas(
        {"metrics": ["accounts", "base_mrr", "mrr_plain", "active_mrr"], "by": ["account"]}
    )[:4] == [[1, 1, 130, 130, 130], [2, 1, 0, None, 0], [3, 1, None, None, 0], [4, 1, 0, None, 0]]
    # A for entry reads a member with no row as the measure does: 0 passes, blank does not.
    assert saas({"metrics": ["accounts"], "for": ["account with base_mrr = 0"]}) == [[2]]
    assert saas({"metrics": ["accounts"], "for": ["account with mrr_plain = 0"]}) == [[0]]
    assert saas({"metrics": [*PER, "accounts"], "by": ["account.plan"]}) == [
        ["free", None, None, None, 2],
        ["pro", 130, 130, 18, 2],
        [None, 0, None, 1, 0],
    ]


def test_where_on_the_call_or_on_the_measure(saas):
    # On the call, rows go before grouping: an account with no trial row is not listed.
    assert saas(
        {"metrics": ["credits_zero", "events"], "by": ["account"], "where": ["kind = 'trial'"]}
    ) == [[1, 2, 1]]
    # On one measure, beside another: every account the other has rows for, 0 or blank there.
    written = [
        "events",
        {"trial": "credits_zero where kind = 'trial'"},
        {"blank": "credits_blank where kind = 'trial'"},
        "trial_credits",
    ]
    assert saas({"metrics": written, "by": ["account"]}) == [
        [1, 3, 2, 2, 2],
        [2, 1, 0, None, 0],
        [3, 1, 0, None, 0],
        [9, 1, 0, None, 0],
    ]
    assert saas({"metrics": [written[1]], "by": ["account"]}) == [[1, 2]]  # alone: its own rows
    limits = ["accounts", {"pro": "credit_limit where plan = 'pro'"}, "limit_plain"]
    assert saas({"metrics": limits, "by": ["account"]})[2:] == [[3, 1, 0, None], [4, 1, 0, 10]]
    void = {"void": "base_mrr where status = 'void'"}
    assert saas({"metrics": [void, "mrr_plain"], "by": ["account"]}) == [
        [1, 0, 130],
        [3, None, None],
    ]


def test_filled_periods_and_each_measures_own_gaps(saas):
    filled = {**QUARTER, "fill": "zero"}
    assert saas({"metrics": ["credits_zero", "credits_blank", *BALANCES], "time": filled}) == [
        ["2026-01-01", 14, 14, 120, 120, 0, 50],  # no active row on the 31st; opens on the 29th
        ["2026-02-01", 0, None, 0, None, 0, 0],
        ["2026-03-01", 5, 5, 130, 130, 130, 130],
    ]
    assert saas({"metrics": PER, "time": filled})[1] == ["2026-02-01", 0, None, 0]
    # January closes on the 31st, where account 2 has no row: left out, or carried from the 29th.
    # Each measure keeps its own gaps: beside the other in one call, as alone.
    both = saas({"metrics": ["mrr_plain", "carried_mrr", "base_mrr"], "time": QUARTER})
    assert both == [["2026-01-01", 120, 170, 120], ["2026-03-01", 130, 130, 130]]
    for index, name in enumerate(("mrr_plain", "carried_mrr"), start=1):
        alone = saas({"metrics": [name], "time": QUARTER})
        assert alone == [[row[0], row[index]] for row in both]
    # A where on the call picks rows before a carried row is read; one on the snapshot's own
    # clock moves the closing day.
    active = {"time": QUARTER, "where": ["status = 'active'"]}
    assert saas({"metrics": ["carried_mrr"], **active})[0] == ["2026-01-01", 150]
    assert saas({"metrics": ["mrr_plain", "base_mrr"], **active}) == [["2026-03-01", 130, 130]]
    early = {"time": QUARTER, "where": ["snap_day <= '2026-01-30'"]}
    assert saas({"metrics": ["mrr_plain"], **early}) == [["2026-01-01", 100]]
