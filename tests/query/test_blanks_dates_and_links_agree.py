"""Two calls whose answers must agree, over blank amounts, dated members, other zones and links.

As in `test_two_calls_agree.py`, no expected number is written down. Each relation asks one question
in two ways that the documents say come to the same: beside another table or alone, with a member
that changes nothing or without it, in a package of one zone or another, by a filter or a split.
"""

from __future__ import annotations

import datetime as dt
import random

import pytest

from semantic_rails import query

FIRST = dt.date(2025, 1, 1)


def _day(draw, days):
    return (FIRST + dt.timedelta(days=draw.randrange(days))).isoformat()


def _reply(built, call, **more):
    reply = query(built.package, {"limit": 1000, **call}, connection=built.connection, **more)
    assert reply.rows is not None, f"not answered: {reply.message}"
    assert reply.rows_total == len(reply.rows)  # the whole answer, not a page of it
    return reply


def _rows(built, call, **more):
    """The numbers of each row, by its period and its group."""
    reply = _reply(built, call, **more)
    keys = len(reply.columns) - len(call["metrics"])
    return {tuple(row[:keys]): list(row[keys:]) for row in reply.rows}


# ------------------------------------------------------------------ blank amounts
AMOUNTS = {
    "sales": """table: sales
keys: {id: primary sale}
clocks: [on_day]
dimensions: [region]
measures: {sold: sum(x), sales_n: count()}
""",
    "refunds": """table: refunds
keys: {id: primary refund, sale_id: foreign sale}
clocks: [paid_at]
measures: {refunded: sum(x), refunds_n: count()}
""",
}


@pytest.fixture(scope="module")
def unpriced(duckdb_built, tmp_path_factory):
    """Sales and refunds over eight months, of which two in three have no amount yet. Half of the
    refunds are within an hour of a month's start, where another zone reads another month."""
    draw = random.Random(7)
    sales = [
        (n, draw.choice("abcd"), _day(draw, 240), draw.choice([None, None, draw.randrange(1, 50)]))
        for n in range(40)
    ]
    starts = [dt.datetime(2025, month, 1) for month in range(2, 9)]
    near = [draw.choice(starts) + dt.timedelta(minutes=draw.choice([-30, 30])) for _ in range(15)]
    moments = [f"{at.isoformat(' ')}+00:00" for at in near]
    moments += [f"{_day(draw, 240)} 12:00:00+00:00" for _ in range(15)]
    refunds = [
        (n, draw.randrange(40), moment, draw.choice([None, None, draw.randrange(1, 50)]))
        for n, moment in enumerate(moments)
    ]
    return duckdb_built(
        tmp_path_factory.mktemp("unpriced"),
        graph="entities: [sale, refund]\n",
        models=AMOUNTS,
        tables={
            "sales": (
                [("id", "int"), ("region", "text"), ("on_day", "date"), ("x", "int?")],
                sales,
            ),
            "refunds": (
                [("id", "int"), ("sale_id", "int"), ("paid_at", "instant"), ("x", "int?")],
                refunds,
            ),
        },
    )


OVER_PERIODS = [
    "running(sold)",
    "running(sold over all time)",
    "rolling(sold, 2 months)",
    "ytd(sold)",
    "qtd(sold)",
]


@pytest.mark.parametrize("written", OVER_PERIODS)
def test_a_total_over_periods_reads_the_same_beside_another_table(unpriced, written):
    time = {"grain": "month", "from": "2025-01", "to": "2025-08"}
    call = {"time": time, "by": ["sale.region"]}
    alone = _rows(unpriced, {"metrics": [{"x": written}], **call})
    beside = _rows(unpriced, {"metrics": [{"x": written}, "refunds_n"], **call})
    assert {row: beside[row][:1] for row in alone} == alone


@pytest.mark.parametrize("written", ["sold - refunded", "sold + 2 * refunded", "sold"])
def test_unpriced_groups_add_up_to_the_whole_where_the_reply_says_so(unpriced, written):
    time = {"grain": "month", "from": "2025-01", "to": "2025-08"}
    call = {"metrics": [{"x": written}], "time": time}
    groups = _reply(unpriced, {**call, "by": ["sale.region"]})
    if not groups.columns[-1].may_be_added_up.across_groups:
        assert written != "sold"  # a sum always may be
        return
    for month, whole in _reply(unpriced, call).rows:
        known = [value for at, _, value in groups.rows if at == month and value is not None]
        assert (sum(known) if known else None) == whole, month


# ------------------------------------------------------------------ dated members
SEATS = {
    "invoices": """table: invoices
keys: {invoice_id: primary invoice, account_id: foreign account}
clocks: [issued_on]
measures: {revenue: sum(amount), invoices: count()}
""",
    "accounts": "table: accounts\nkeys: {account_id: primary account}\n",
    "tiers": """table: tiers
keys: {account_id: unique account}
valid: [tier_from, tier_to]
dimensions: [tier]
""",
    "users": "table: users\nkeys: {user_id: primary user}\ndimensions: [country]\n",
    "seats": """table: seats
keys: {user_id: foreign user, account_id: foreign account}
valid: [seat_from, seat_to]
""",
}
TODAY = "2026-03-15"


@pytest.mark.parametrize("seed", range(4))
def test_a_member_with_a_value_already_there_changes_no_count(duckdb_built, tmp_path, seed):
    """Beside each user stands a second one of the same country, whose seat began on another day.
    Half of the first ones' seats began today. A third user's seat ended today, so it is over."""
    draw = random.Random(seed)
    users = [(n, draw.choice(["US", "DE", "FR"])) for n in range(1, 9)]
    twins = [(n + 100, country) for n, country in users]
    seats = [
        (draw.randrange(1, 9), draw.randrange(1, 7), TODAY if n % 2 else _day(draw, 300), None)
        for n in range(12)
    ]
    more = [(user + 100, account, _day(draw, 300), None) for user, account, *_ in seats]
    over = [(user + 200, account, "2025-01-01", TODAY) for user, account, *_ in seats]
    past = [(n + 200, "IT") for n, _ in users]
    invoices = [
        (n, draw.randrange(1, 8), _day(draw, 400), draw.randrange(1, 100)) for n in range(40)
    ]

    def answer(name, held):
        built = duckdb_built(
            tmp_path / name,
            graph="entities: [invoice, account, user]\nlinks:\n  user <-> account: seats.yml\n",
            models=SEATS,
            tables={
                "invoices": (
                    [
                        ("invoice_id", "int"),
                        ("account_id", "int"),
                        ("issued_on", "date"),
                        ("amount", "int"),
                    ],
                    invoices,
                ),
                "accounts": ([("account_id", "int")], [(n,) for n in range(1, 8)]),
                "tiers": (
                    [
                        ("account_id", "int"),
                        ("tier_from", "date"),
                        ("tier_to", "date?"),
                        ("tier", "text"),
                    ],
                    [(n, "2024-01-01", None, "ab"[n % 2]) for n in range(1, 8)],
                ),
                "users": ([("user_id", "int"), ("country", "text")], users + twins + past),
                "seats": (
                    [
                        ("user_id", "int"),
                        ("account_id", "int"),
                        ("seat_from", "date"),
                        ("seat_to", "date?"),
                    ],
                    held,
                ),
            },
        )
        call = {
            "metrics": ["revenue", "invoices"],
            "by": ["account.any(user).country", "account.tier"],
        }
        return _rows(built, {**call, "time": {"now": f"{TODAY}T00:00:00Z"}})

    assert answer("more", seats + more + over) == answer("plain", seats)


# ------------------------------------------------------------------ the package's zone
DAYS = {
    "moved": "date_add('day', 30, due_on)",
    "moved_back": "date_add('week', -2, due_on)",
    "moved_twice": "date_add('day', 1, date_add('month', 1, due_on))",
    "or_paid": "coalesce(due_on, paid_at)",
    "picked": "if(open = 1, due_on, paid_at)",
    "own": "due_on",
}
ZONES = ["UTC", "America/Los_Angeles", "Pacific/Kiritimati"]


@pytest.fixture(scope="module")
def due(duckdb_built, tmp_path_factory):
    """One table of open invoices with a due date each, in a package of each zone."""
    draw = random.Random(11)
    rows = [(n, _day(draw, 90), f"{_day(draw, 90)} 0{n % 10}:30:00", 1) for n in range(30)]
    columns = [("invoice", "int"), ("due_on", "date"), ("paid_at", "timestamp"), ("open", "int")]
    names = [f"{name}_{grain}" for name in DAYS for grain in ("day", "month")]
    model = (
        "table: invoices\nkeys: {invoice: primary invoice}\nderived:\n"
        + "".join(
            f"  {name}_{grain}: \"date_trunc('{grain}', {text})\"\n"
            for name, text in DAYS.items()
            for grain in ("day", "month")
        )
        + f"dimensions: [{', '.join(names)}]\nmeasures: {{invoices: count()}}\n"
    )
    return {
        zone: duckdb_built(
            tmp_path_factory.mktemp("due"),
            graph="entities: [invoice]\n",
            models={"invoices": model},
            tables={"invoices": (columns, rows)},
            timezone=zone,
        )
        for zone in ZONES
    }


@pytest.mark.parametrize("name", DAYS)
def test_a_date_has_the_same_day_in_a_package_of_any_zone(due, name):
    """A date is its own day wherever the package is, also moved or beside a timestamp."""
    call = {"metrics": ["invoices"], "by": [f"{name}_day", f"{name}_month"]}
    first, *others = (_rows(due[zone], call) for zone in ZONES)
    assert others == [first, first]


# ------------------------------------------------------------------ a row without a member
KEYS = {
    "stored": "code",
    "joined": "concat('R-', cast(reader_no, 'varchar'))",
    "or_none": "coalesce(code, 'none')",
}
READERS = {
    "age_group": "if(age >= 18, 'adult', 'child')",
    "letter_text": "coalesce(letter, 'no')",
}


@pytest.fixture(scope="module", params=list(KEYS))
def library(request, duckdb_built, tmp_path_factory):
    """Loans of which some name no reader, linked by a stored key or a derived one."""
    draw = random.Random(8)
    key = "code" if request.param == "stored" else "reader_key"
    line = "" if key == "code" else f'  reader_key: "{KEYS[request.param]}"\n'
    derived = line + "".join(f'  {name}: "{text}"\n' for name, text in READERS.items())
    readers = [
        (n, f"R-{n}", draw.choice([None, 12, 40]), draw.choice([None, "yes", "no"]))
        for n in range(1, 7)
    ]
    loans = [
        (n, draw.choice([*(f"R-{r}" for r in range(1, 7)), "gone", None]), draw.randrange(1, 100))
        for n in range(30)
    ]
    return duckdb_built(
        tmp_path_factory.mktemp("library"),
        graph="entities: [reader, loan]\nlinks:\n  loan ->? reader: loans\n",
        models={
            "readers": f"table: readers\nderived:\n{derived}keys: {{{key}: primary reader}}\n"
            f"dimensions: [{', '.join(READERS)}]\n",
            "loans": "table: loans\nkeys: {loan_no: primary loan, reader: foreign reader}\n"
            "measures: {loans: count(), fees: sum(fee)}\n",
        },
        tables={
            "readers": (
                [("reader_no", "int"), ("code", "text"), ("age", "int?"), ("letter", "text?")],
                readers,
            ),
            "loans": ([("loan_no", "int"), ("reader", "text?"), ("fee", "int")], loans),
        },
    )


@pytest.mark.parametrize(
    ("column", "kept_by_equals", "left_out"),
    [("age_group", "child", "adult"), ("letter_text", "no", "yes")],
)
def test_a_filter_keeps_the_groups_of_the_split_that_pass_it(
    library, column, kept_by_equals, left_out
):
    """A row without a reader is in the blank group, which no comparison keeps."""
    metrics = ["loans", "fees"]
    split = _rows(library, {"metrics": metrics, "by": [f"reader.{column}"]})
    for test, value in (("=", kept_by_equals), ("!=", left_out)):
        kept = [
            numbers
            for (own,), numbers in split.items()
            if own is not None and (own == value) == (test == "=")
        ]
        where = [f"reader.{column} {test} '{value}'"]
        ((loans, fees),) = _reply(library, {"metrics": metrics, "where": where}).rows
        assert [loans, fees] == [sum(told[at] for told in kept) for at in (0, 1)], where
