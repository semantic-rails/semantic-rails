"""`any()` over a dated table of members: a row counts once in each value its members hold now.

`seats` says which user sits in which account from when until when. The versions that hold at the
moment asked (`time.now`) are chosen first, and the different values they hold are read once each:
two versions with one value, of two users or of one, are one value. The expected rows are worked
out here from the tables' rows, in plain Python. `seats_now` holds the same members with no dates,
as they stand at NOW, so any call reads the same through either table.
"""

import datetime as dt
import random

import pytest

from semantic_rails import CallerView, RowCondition, query

ENTITIES = "entities: [invoice, account, user, org]\n"
ACCOUNTS = """table: accounts
keys: {account_id: primary account}
dimensions: [plan]
measures:
  accounts: count()
"""
SEATS = """table: {table}
keys: {{user_id: foreign user, account_id: foreign account, org_id: foreign org}}
dimensions: [role]
"""
MODELS = {
    "invoices": """table: invoices
keys:
  invoice_id: primary invoice
  account_id: foreign account
  org_id: foreign org
clocks: [issued_on]
dimensions: [kind]
measures:
  revenue: sum(amount)
  invoices: count()
  billed: count_distinct(account)
  largest: max(amount)
  sales: sum(amount) where kind = 'sale'
""",
    "accounts": ACCOUNTS,
    "account_tiers": """table: account_tiers
keys: {account_id: unique account}
valid: [tier_from, tier_to]
dimensions: [tier]
""",
    "users": "table: users\nkeys: {user_id: primary user}\ndimensions: [country, language]\n",
    "orgs": "table: orgs\nkeys: {org_id: primary org}\ndimensions: [org_name]\n",
    "balances": """table: balances
keys: {account_id: foreign account}
clocks: [balance_on]
snapshot: {of: account, every: balance_on}
measures:
  balance: last(amount)
""",
}
METRICS = """average_invoice: revenue / invoices
busy_revenue: {is: revenue, for: [account with invoices > 5]}
"""
NOW = dt.datetime(2026, 3, 15, 12)
DAY = dt.timedelta(days=1)


def _versions(seed: int) -> list[tuple]:
    """Seats of six accounts: open starts and ends, gaps, repeated and overlapping versions."""
    pick = random.Random(seed)
    made = []
    for _ in range(40):
        start = dt.date(2025, 10, 1) + DAY * pick.randint(0, 200)
        end = start + DAY * pick.randint(1, 160)
        made.append(
            (
                pick.choice([1, 2, 3, 4, 5, 6, 99, None]),
                pick.choice([1, 2, 3, 4, 5, 6, None]),
                pick.choice([1, 2]),
                pick.choice(["admin", "reader"]),
                pick.choice([None, start.isoformat(), start.isoformat()]),
                pick.choice([None, end.isoformat(), end.isoformat()]),
            )
        )
    return [*made, *made[:6]]


FIXED = [
    # Account 7: two users of one country since two days, one seat held twice, one that begins
    # after NOW and one that ended on NOW's day.
    (1, 7, 1, "admin", "2026-01-01", None),
    (2, 7, 1, "admin", "2026-02-01", None),
    (1, 7, 1, "admin", "2026-01-01", None),
    (1, 7, 1, "reader", "2025-06-01", "2026-06-01"),
    (3, 7, 1, "admin", "2026-03-16", None),
    (4, 7, 1, "admin", "2025-01-01", "2026-03-15"),
    # Account 8 had a member once and has none now.
    (1, 8, 1, "admin", "2025-01-01", "2026-01-01"),
    # Account 9's one seat now names no user.
    (None, 9, 1, "admin", "2026-01-01", None),
    (1, 9, 1, "admin", "2025-01-01", "2025-02-01"),
]
VERSIONS = [*_versions(5), *FIXED]
USERS = {
    1: ("US", "en"),
    2: ("US", "es"),
    3: ("DE", "de"),
    4: ("FR", "fr"),
    5: (None, "en"),
    6: ("DE", "en"),
}
PLANS = {n: "pro" if n % 2 else "free" for n in range(1, 11)}


def _invoices(seed: int) -> list[tuple]:
    pick = random.Random(seed)
    return [
        (
            n,
            pick.choice([1, 2, 3, 4, 5, 6, 7, 7, 8, 9, 10, 77, None]),
            pick.choice([1, 2]),
            (dt.date(2025, 12, 1) + DAY * pick.randint(0, 150)).isoformat(),
            pick.choice(["sale", "refund"]),
            pick.randint(1, 100),
        )
        for n in range(90)
    ]


INVOICES = _invoices(11)
BALANCES = [
    (account, f"2026-{month:02d}-{day:02d}", account * 100 + month)
    for account in (1, 2, 3, 7, 8, 9)
    for month in (1, 2, 3)
    for day in (10, 28)
]


def _held(version: tuple, now: dt.datetime) -> bool:
    start, end = (None if d is None else dt.datetime.fromisoformat(d) for d in version[4:6])
    return (start is None or start <= now) and (end is None or end > now)


SEAT_COLUMNS = [
    ("user_id", "int?"),
    ("account_id", "int?"),
    ("org_id", "int"),
    ("role", "text"),
]
TABLES = {
    "invoices": (
        [
            ("invoice_id", "int"),
            ("account_id", "int?"),
            ("org_id", "int"),
            ("issued_on", "date"),
            ("kind", "text"),
            ("amount", "int"),
        ],
        INVOICES,
    ),
    "accounts": ([("account_id", "int"), ("plan", "text")], list(PLANS.items())),
    # Account 1 has two tiers at once from February.
    "account_tiers": (
        [("account_id", "int"), ("tier_from", "date"), ("tier_to", "date?"), ("tier", "text")],
        [
            *((n, "2025-01-01", None, "gold" if n < 6 else "basic") for n in range(1, 11)),
            (1, "2026-02-01", None, "gold"),
        ],
    ),
    "users": (
        [("user_id", "int"), ("country", "text?"), ("language", "text")],
        [(n, *values) for n, values in USERS.items()],
    ),
    "orgs": ([("org_id", "int"), ("org_name", "text")], [(1, "north"), (2, "south")]),
    "balances": (
        [("account_id", "int"), ("balance_on", "date"), ("amount", "int")],
        BALANCES,
    ),
    "seats": ([*SEAT_COLUMNS, ("seat_from", "date?"), ("seat_to", "date?")], VERSIONS),
    "seats_now": (SEAT_COLUMNS, [v[:4] for v in VERSIONS if _held(v, NOW)]),
}
LINK = "links:\n  user <-> account: seats.yml\n"


def _written(dated: bool) -> dict[str, str]:
    seats = SEATS.format(table="seats" if dated else "seats_now")
    if dated:
        seats += "valid: [seat_from, seat_to]\n"
    return {**MODELS, "seats": seats}


@pytest.fixture(scope="module")
def pair(duckdb_built, tmp_path_factory):
    """The package over the dated seats, and the same over the seats as they stand at NOW."""
    return tuple(
        duckdb_built(
            tmp_path_factory.mktemp("seats"),
            graph=ENTITIES + LINK,
            models=_written(dated),
            tables=TABLES,
            metrics=METRICS,
        )
        for dated in (True, False)
    )


@pytest.fixture(scope="module")
def live(live_warehouse):
    package = live_warehouse.build(
        graph=ENTITIES + LINK, models=_written(True), tables=TABLES, metrics=METRICS
    )
    return package, live_warehouse.connection


COUNTRY = "account.any(user).country"


def _asked(package, connection, call, now=NOW, view=None):
    time = {**call.get("time", {}), "now": f"{now.isoformat()}Z"}
    call = {"limit": 1000, **call, "time": time}
    return query(package, call, connection=connection, caller_view=view)


def _values(now, read, shown=lambda version: True) -> dict:
    """Account -> the different values its members at ``now`` hold; blank where it has none."""
    found: dict = {}
    for version in VERSIONS:
        if _held(version, now) and shown(version):
            found.setdefault(version[1], set()).add(read(version))
    found.pop(None, None)
    return found


def _country(version):
    return USERS.get(version[0], (None, None))[:1]


def _grouped(now, read=_country, rows=INVOICES, shown=lambda version: True) -> dict:
    """Each group's rows, every row once in each value of its account."""
    values = _values(now, read, shown)
    found: dict = {}
    for row in rows:
        for value in values.get(row[1], {(None,)}):
            found.setdefault(value, []).append(row)
    return found


def _table(result, keys: int) -> dict:
    assert result.rows is not None, result.message
    found = {
        tuple(row[:keys]): [float(v) if isinstance(v, str) else v for v in row[keys:]]
        for row in result.rows
    }
    assert len(found) == len(result.rows)
    return found


def _numbers(rows) -> list:
    return [sum(row[5] for row in rows), len(rows), len({row[1] for row in rows} - {None})]


MEASURES = ["revenue", "invoices", "billed"]
# The day two seats begin, the last day one holds, days with other gaps, and before every start.
MOMENTS = [NOW, dt.datetime(2026, 3, 14, 23), dt.datetime(2026, 2, 1), dt.datetime(2025, 12, 5)]
MOMENTS += [dt.datetime(2026, 5, 20, 8), dt.datetime(2020, 1, 1)]


@pytest.mark.parametrize("now", MOMENTS, ids=lambda now: now.date().isoformat())
def test_a_row_counts_once_in_each_value_its_members_hold_now(pair, now):
    built = pair[0]
    asked = _asked(*_open(built), {"metrics": MEASURES, "by": [COUNTRY]}, now)
    assert _table(asked, 1) == {key: _numbers(rows) for key, rows in _grouped(now).items()}
    both = [COUNTRY, "account.any(user).language", "account.any(user)"]
    asked = _asked(*_open(built), {"metrics": MEASURES, "by": both}, now)
    held = _grouped(now, lambda v: (*USERS.get(v[0], (None, None)), v[0]))
    # A row whose account has no member now reads blank in every column of any().
    blank = [*held.pop((None,), []), *held.pop((None,) * 3, [])]
    assert _table(asked, 3) == {
        key: _numbers(rows) for key, rows in {**held, (None,) * 3: blank}.items()
    }


@pytest.mark.server
def test_a_row_counts_once_in_each_value_on_live_warehouses(live):
    for now in MOMENTS:
        asked = _asked(*live, {"metrics": MEASURES, "by": [COUNTRY]}, now)
        assert _table(asked, 1) == {key: _numbers(rows) for key, rows in _grouped(now).items()}


def _open(built):
    return built.package, built.connection


def test_two_seats_of_one_country_are_one_group(pair):
    """Account 7's three seats that hold at NOW are of two users, both from the US."""
    call = {"metrics": MEASURES, "by": [COUNTRY], "where": ["account = 7"]}
    rows = [row for row in INVOICES if row[1] == 7]
    assert len(rows) > 1
    for more in ([], ["account.tier"]):
        asked = _asked(*_open(pair[0]), {**call, "by": [COUNTRY, *more]})
        assert [row[-3:] for row in asked.rows] == [_numbers(rows)]
        assert {m.text for t in asked.time.measures for m in t.moments} >= {"as of now"}


def test_an_account_whose_seats_have_ended_has_no_member(pair):
    """The blank group and its counts: account 8 has no member now, account 9 one with no user."""
    call = {"metrics": ["invoices"], "by": [COUNTRY], "where": ["account in (8, 9)"]}
    asked = _asked(*_open(pair[0]), call)
    lost, unnamed = (sum(row[1] == n for row in INVOICES) for n in (8, 9))
    assert lost and unnamed
    assert _table(asked, 1) == {(None,): [lost + unnamed]}
    counts = {(u.step, u.case): u.rows for u in asked.unmatched if u.rows}
    assert counts == {
        ("account.any(user)", "no_any_member"): lost,
        ("account.any(user)", "blank_key"): unnamed,
    }


NORTH = CallerView(row_conditions={"org": RowCondition(where="org = :o", params={"o": 1})})
PRO = CallerView(row_conditions={"account": RowCondition(where="plan = :p", params={"p": "pro"})})


def test_a_seat_that_a_row_condition_hides_gives_no_value(pair):
    built = pair[0]
    for by in ([COUNTRY], ["account.any(user)"]):
        read = _country if by == [COUNTRY] else (lambda version: version[:1])
        for view, sees, seat in (
            (NORTH, lambda row: row[2] == 1, lambda version: version[2] == 1),
            (PRO, lambda row: PLANS.get(row[1]) == "pro", lambda v: PLANS.get(v[1]) == "pro"),
        ):
            rows = [row for row in INVOICES if sees(row)]
            asked = _asked(*_open(built), {"metrics": MEASURES, "by": by}, view=view)
            expected = {k: _numbers(r) for k, r in _grouped(NOW, read, rows, seat).items()}
            assert _table(asked, 1) == expected
            unhidden = {k: _numbers(r) for k, r in _grouped(NOW, read, rows).items()}
            assert view is PRO or expected != unhidden  # a hidden seat would have counted


MONTHS = {"grain": "month", "from": "2026-01", "to": "2026-04"}
COMPOSED = {
    "ratio": ["average_invoice", {"r": "sales / revenue"}],
    "distinct": ["billed", {"n": "count_distinct(account)"}],
    "statistics": ["largest", {"m": "median(revenue)"}, {"p": "avg(revenue per account)"}],
    "previous": ["revenue", {"b": "previous(revenue)"}, {"c": "revenue - previous(revenue)"}],
    "earlier": [{f"b{n}": f"previous(revenue, {n} months)"} for n in range(1, 9)],
    "totals": [
        {"r": "running(revenue)"},
        {"s": "rolling(invoices, 2 months)"},
        {"y": "ytd(sales)"},
    ],
    "shares": [{"s": "share(revenue)"}, {"of": "revenue / at(revenue)"}],
    "earlier_share": [{"p": "previous(share(revenue))"}],
    "own_filter": ["revenue", {"f": "revenue where account.plan = 'pro'"}],
    "own_for": ["busy_revenue", "invoices"],
    "balance": ["balance", {"a": "avg(balance per day)"}],
    "earlier_balance": ["balance", {"b": "previous(balance)"}],
    "two_tables": ["revenue", "balance"],
}
SHAPES = {
    "plain": {"by": [COUNTRY]},
    "by_month": {"by": [COUNTRY], "time": MONTHS},
    "filled": {"by": [COUNTRY], "time": {**MONTHS, "fill": "zero"}},
    "two_values": {"by": [COUNTRY, "account.any(user).language"], "time": MONTHS},
    "beside_a_group": {"by": ["account.plan", COUNTRY], "where": ["account.plan = 'pro'"]},
    "filtered_through_a_dated_table": {"by": [COUNTRY], "where": ["account.tier = 'gold'"]},
    "beside_a_dated_group": {"by": [COUNTRY, "account.tier"], "time": MONTHS},
    "for": {"by": [COUNTRY], "for": ["account with invoices > 5"], "time": MONTHS},
}


CALLERS = {"open": None, "org": NORTH, "account": PRO}
ASKED = [(shape, "open") for shape in SHAPES] + [
    (shape, caller)
    for caller in ("org", "account")
    for shape in ("two_values", "beside_a_dated_group")
]


@pytest.mark.parametrize("shape, caller", ASKED)
def test_every_call_reads_the_dated_seats_as_the_seats_of_now(pair, shape, caller):
    """The same reply, its rows, total and unmatched counts, as over a table of today's seats."""
    dated, plain = pair
    answered = 0
    for metrics in COMPOSED.values():
        call = {"metrics": metrics, **SHAPES[shape]}
        one, other = (_asked(*_open(built), call, view=CALLERS[caller]) for built in (dated, plain))
        assert (one.verdict, one.message) == (other.verdict, other.message)
        if one.rows is None:  # previous() with no grain, a table with no way to the condition
            continue
        answered += 1
        assert sorted(map(repr, one.rows)) == sorted(map(repr, other.rows))
        assert (one.rows_total, one.unmatched) == (other.rows_total, other.unmatched)
        assert one.columns == other.columns
    assert answered >= 6


def test_a_filter_through_a_dated_table_keeps_a_row_once(pair):
    """Account 1 has two gold versions at once from February, and each of its rows stands once."""
    call = {"metrics": MEASURES, "by": [COUNTRY], "where": ["account.tier = 'gold'"]}
    rows = [row for row in INVOICES if row[1] is not None and row[1] < 6]
    expected = {key: _numbers(kept) for key, kept in _grouped(NOW, rows=rows).items()}
    assert _table(_asked(*_open(pair[0]), call), 1) == expected


def test_members_whose_own_table_is_dated(duckdb_built, tmp_path):
    """The dated table lists the users themselves, their account and their country."""
    staff = """table: staff
keys: {user_id: unique user, account_id: foreign account}
valid: [staff_from, staff_to]
dimensions: [country]
"""
    columns = [("user_id", "int"), ("account_id", "int"), ("country", "text")]
    rows = [
        # user 1 moved from account 1 to 2 and has one version twice; user 2 joined 1 in March
        (1, 1, "US", None, "2026-02-01"),
        (1, 2, "US", "2026-02-01", None),
        (1, 2, "US", "2026-02-15", None),
        (2, 1, "US", "2026-03-01", None),
        (3, 2, "US", "2026-01-01", "2026-06-01"),
        (4, 2, "DE", "2026-01-01", "2026-03-01"),
    ]
    invoices = [(1, 1, 1, "2026-01-05", "sale", 10), (2, 2, 1, "2026-01-05", "sale", 5)]
    built = duckdb_built(
        tmp_path,
        graph="entities: [invoice, account, user, org]\nlinks: {user -> account: staff.yml}\n",
        models={"invoices": MODELS["invoices"], "staff": staff},
        tables={
            "invoices": (TABLES["invoices"][0], invoices),
            "staff": ([*columns, ("staff_from", "date?"), ("staff_to", "date?")], rows),
        },
    )
    call = {"metrics": ["revenue"], "by": [COUNTRY]}
    for now, expected in (
        (NOW, {("US",): [15]}),
        (dt.datetime(2026, 2, 20), {("US",): [5], ("DE",): [5], (None,): [10]}),
        (dt.datetime(2026, 1, 10), {("US",): [15], ("DE",): [5]}),
    ):
        asked = _asked(*_open(built), call, now)
        assert _table(asked, 1) == expected
        lost = {(u.step, u.case): u.rows for u in asked.unmatched if u.rows}
        assert lost == ({("account.any(user)", "no_any_member"): 1} if (None,) in expected else {})


def test_seats_with_a_clock_of_their_own_are_refused(duckdb_built, tmp_path):
    """The reply would state each member's own clock, at which no version is chosen."""
    models = _written(True)
    models["seats"] += "clocks: [seat_from]\n"
    built = duckdb_built(
        tmp_path, graph=ENTITIES + LINK, models=models, tables=TABLES, metrics=METRICS
    )
    for metrics in (["revenue"], ["accounts"]):
        for more in ([], ["account.tier"]):
            asked = _asked(*_open(built), {"metrics": metrics, "by": [COUNTRY, *more]})
            assert (asked.verdict, asked.reason, asked.rows) == (
                "not_available",
                "unsupported",
                None,
            )
            assert asked.message == (
                "any(user) reads a dated table, whose members are read as of now only"
            )
