"""Two calls whose answers must agree, with no expected number written down.

Each relation asks one question twice, in two ways that the documents say come to the same: beside
another column or alone, over a window or over its two parts, by group or as a whole. The calls are
drawn from fixed seeds, so every run asks the same ones. A relation can't tell which of its two
answers is right: the tests that compare with plain SQL do that. It holds for any data, so it finds
a wrong number in calls that nobody wrote an answer for.
"""

import datetime as dt
import random

import pytest

from semantic_rails import query

GRAPH = "entities: [sale, refund, member]\n"
MODELS = {
    "sales": """table: sales
keys: {id: primary sale, member_id: foreign member}
clocks: [on_day]
dimensions: [region]
measures:
  amount: sum(x)
  sold: count()
  average: avg(x)
  largest: max(x)
  priced: {is: sum(price), empty: blank}
""",
    "refunds": """table: refunds
keys: {id: primary refund, member_id: foreign member}
clocks: [refunded_at]
measures:
  refunds_n: count()
  returned: {is: sum(price), empty: blank}
""",
    "members": """table: members
keys: {member_id: primary member}
dimensions: [team]
measures: {members_n: count()}
""",
}
METRICS = "same_sold: sold\nsold_and_refunded: sold + refunds_n\n"
FIRST = dt.date(2025, 1, 1)
GRAINS = ["week", "month", "quarter", "year"]
TEAMS = ["red", "blue", "green"]


def _day(draw, days=730):
    return (FIRST + dt.timedelta(days=draw.randrange(days))).isoformat()


def _tables():
    """120 sales over two years, so that most cut periods hold a row from before the window, and
    refunds that end half a year earlier. Half of the refunds are within an hour of a month's start,
    where another time zone reads another month. Members 25 to 30 have no row of either kind."""
    draw = random.Random(20261224)
    sales = [
        (
            number,
            draw.randrange(1, 25),
            _day(draw),
            draw.choice(["east", "west", "north"]),
            draw.choice([None, *range(-9, 90)]),
            draw.randrange(1, 50),
        )
        for number in range(120)
    ]
    starts = [dt.datetime(2025 + month // 12, month % 12 + 1, 1) for month in range(1, 18)]
    near = [draw.choice(starts) + dt.timedelta(minutes=draw.choice([-30, 30])) for _ in range(15)]
    moments = [f"{at.isoformat(' ')}+00:00" for at in near]
    moments += [f"{_day(draw, 550)} 12:00:00+00:00" for _ in range(15)]
    refunds = [
        (number, draw.randrange(1, 25), moment, draw.randrange(1, 50))
        for number, moment in enumerate(moments)
    ]
    key = [("id", "int"), ("member_id", "int")]
    return {
        "sales": (
            [*key, ("on_day", "date"), ("region", "text"), ("x", "int?"), ("price", "int")],
            sales,
        ),
        "refunds": ([*key, ("refunded_at", "instant"), ("price", "int")], refunds),
        "members": (
            [("member_id", "int"), ("team", "text")],
            [(number, draw.choice(TEAMS)) for number in range(1, 31)],
        ),
    }


@pytest.fixture(scope="module")
def shop(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("agree")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, metrics=METRICS, tables=_tables())


def _reply(shop, metrics, **call):
    reply = query(
        shop.package, {"metrics": metrics, "limit": 1000, **call}, connection=shop.connection
    )
    assert reply.rows is not None, f"not answered: {reply.message}"
    assert reply.rows_total == len(reply.rows)  # the whole answer, not a page of it
    return reply


def _rows(shop, metrics, **call):
    """The numbers of each row, by its period and its group."""
    reply = _reply(shop, metrics, **call)
    keys = len(reply.columns) - len(metrics)
    return {tuple(row[:keys]): list(row[keys:]) for row in reply.rows}


def _window(draw, grain):
    first = FIRST + dt.timedelta(days=draw.randrange(200, 600))
    last = first + dt.timedelta(days=draw.randrange(200))
    return {"grain": grain, "from": first.isoformat(), "to": last.isoformat()}


PLAIN = ["amount", "sold", "average", "largest"]
NO_ROWS = [0, 0, None, None]
READS_OTHER_PERIODS = [
    "previous(sold)",
    "previous(amount, 2 {grain}s)",
    "rolling(amount, 3 {grain}s)",
    "ytd(amount)",
    "qtd(sold)",
    "mtd(amount)",
    "running(amount)",
    "running(amount over all time)",
    "previous(ytd(sold))",
    "amount / previous(amount)",
]
# Totals to date are refused by a period in which their year, quarter or month can start anywhere.
NOT_BY = {"ytd": {"week"}, "qtd": {"week", "year"}, "mtd": {"week", "quarter", "year"}}


def _besides(draw, grain, count):
    """Columns that read other periods than the ones shown, of those that the grain allows."""
    allowed = [
        written
        for written in READS_OTHER_PERIODS
        if not any(f"{name}(" in written and grain in out for name, out in NOT_BY.items())
    ]
    return [{"beside": written.format(grain=grain)} for written in draw.sample(allowed, count)]


@pytest.mark.parametrize("by", [[], ["region"]], ids=["whole", "split"])
@pytest.mark.parametrize("grain", GRAINS)
def test_a_column_reads_the_same_beside_another(shop, grain, by):
    """A total such as `ytd` also lists a period or a group that has no row in the window
    (docs/QUERY_CALL.md, `fill`). There a count or a sum reads 0, and any other column is blank."""
    draw = random.Random(f"{grain} {by}")
    call = {"time": _window(draw, grain), "by": by}

    alone = _rows(shop, PLAIN, **call)
    for beside in _besides(draw, grain, 3):
        together = {row: told[:-1] for row, told in _rows(shop, [*PLAIN, beside], **call).items()}
        assert {row: together.pop(row, None) for row in alone} == alone, f"beside {beside}"
        assert all(numbers == NO_ROWS for numbers in together.values()), f"beside {beside}"


@pytest.mark.parametrize("seed", range(4))
def test_two_parts_of_a_window_add_up_to_it(shop, seed):
    """The parts meet on any day, so a period can lie in both."""
    draw = random.Random(1000 + seed)
    grain = GRAINS[seed]
    (beside,) = _besides(draw, grain, 1)
    first = FIRST + dt.timedelta(days=draw.randrange(200, 400))
    cut = first + dt.timedelta(days=draw.randrange(20, 150))
    last = cut + dt.timedelta(days=draw.randrange(20, 150))
    by = draw.choice([[], ["region"]])

    def counted(start, end):
        time = {"grain": grain, "from": start.isoformat(), "to": end.isoformat()}
        rows = _rows(shop, ["amount", "sold", beside], time=time, by=by)
        return {row: (amount or 0, sold) for row, (amount, sold, _) in rows.items() if sold}

    added: dict = {}
    for part in (counted(first, cut - dt.timedelta(days=1)), counted(cut, last)):
        for row, numbers in part.items():
            held = added.get(row, (0, 0))
            added[row] = (held[0] + numbers[0], held[1] + numbers[1])
    assert added == counted(first, last), f"beside {beside}, cut on {cut}"


@pytest.mark.parametrize("seed", range(1, 5))
def test_an_earlier_period_twice_is_the_one_before_it(shop, seed):
    draw = random.Random(2000 + seed)
    grain = draw.choice(["month", "quarter"])
    one, two = draw.randrange(1, 3), draw.randrange(1, 3)
    measure = draw.choice(["amount", "sold"])
    call = {"time": _window(draw, grain), "by": ["region"]}
    at_once = f"previous({measure}, {one + two} {grain}s)"
    in_turn = f"previous(previous({measure}, {one} {grain}s), {two} {grain}s)"

    # Beside the count of the same rows, a group without a row in the period shown is left out.
    first = _rows(shop, ["sold", {"x": at_once}], **call)
    second = _rows(shop, ["sold", {"x": in_turn}], **call)
    shown = {row for row, numbers in first.items() if numbers[0]}
    assert {row: second.get(row) for row in shown} == {row: first[row] for row in shown}


@pytest.mark.parametrize(
    ("grain", "measure"), [("week", "sold"), ("month", "amount"), ("quarter", "sold")]
)
def test_a_rolling_total_is_the_sum_of_the_periods_it_covers(shop, grain, measure):
    """`rolling` over one period is the period's own total, and over two it adds the one before."""
    metrics = [
        {"own": measure},
        {"before": f"previous({measure}, 1 {grain})"},
        {"one": f"rolling({measure}, 1 {grain})"},
        {"two": f"rolling({measure}, 2 {grain}s)"},
    ]
    rows = _rows(shop, metrics, time={"grain": grain}, by=["region"])
    there = {row: told for row, told in rows.items() if None not in told[:2]}
    assert there
    assert {row: (one, two) for row, (_, _, one, two) in there.items()} == {
        row: (own, own + before) for row, (own, before, _, _) in there.items()
    }


def test_a_share_of_an_earlier_month_is_that_months_share(shop):
    def shares(first, last, written):
        time = {"grain": "month", "from": f"2025-{first:02}", "to": f"2025-{last:02}"}
        rows = _rows(shop, [{"x": written}], time=time, by=["region"])
        return {(int(day[5:7]), group): told[0] for (day, group), told in rows.items() if told[0]}

    own = shares(3, 10, "share(sold across region)")
    for month in range(4, 12):
        moved = shares(month, month, "share(previous(sold, 1 month) across region)")
        earlier = {(month, group): told for (at, group), told in own.items() if at == month - 1}
        assert moved == pytest.approx(earlier)


TESTS = ["= 0", "< 2", "!= 2", "<= 3"]


@pytest.mark.parametrize("test", TESTS)
def test_a_metric_selects_the_members_that_its_measure_selects(shop, test):
    by_name = {
        name: _rows(shop, ["members_n"], by=["member"], **{"for": [f"member with {name} {test}"]})
        for name in ("sold", "same_sold")
    }
    assert by_name["same_sold"] == by_name["sold"]


ADDED = [
    "amount",
    "priced - returned",
    "previous(sold, 1 month)",
    "previous(sold, 1 month) - sold",
]


@pytest.mark.parametrize("fill", ["none", "zero"])
@pytest.mark.parametrize("written", ADDED)
def test_the_groups_add_up_to_the_whole_where_the_reply_says_so(shop, written, fill):
    """`may_be_added_up` is the reply's own word on whether its groups may be summed."""
    split = "member" if "re" in written.replace("previous", "") else "region"
    time = {"grain": "month", "from": "2025-02", "to": "2026-12", "fill": fill}
    groups = _reply(shop, [{"x": written}], time=time, by=[split])
    if not groups.columns[-1].may_be_added_up.across_groups:
        assert written != "amount"  # a sum always may be
        return
    added: dict = {}
    for period, _, value in groups.rows:
        added[period] = added.get(period, 0) + (value or 0)
    whole = _rows(shop, [{"x": written}], time=time)
    assert added == {period: value or 0 for (period,), (value,) in whole.items()}


@pytest.mark.parametrize("seed", [0, 1, 2, 5])
def test_a_fill_leaves_the_rows_that_were_there(shop, seed):
    draw = random.Random(3000 + seed)
    grain = draw.choice(["month", "quarter"])
    first = FIRST + dt.timedelta(days=draw.randrange(200, 600))
    time = {"grain": grain, "from": first.isoformat()[:7], "to": "2026-12"}
    count = draw.randrange(2, 4)
    metrics = [
        {"x": f"rolling(sold - refunds_n, {count} {grain}s)"},
        {"y": draw.choice(["running(sold)", "rolling(refunds_n, 2 {0}s)"]).format(grain)},
    ]
    by = [draw.choice(["member.team", "member"])]
    plain = _rows(shop, metrics, time=time, by=by)
    filled = _rows(shop, metrics, time={**time, "fill": "zero"}, by=by)
    assert {row: filled.get(row) for row in plain} == plain


# ------------------------------------------------------------------ the edges of a version
DATED = {
    "orders": """table: orders
keys: {order_id: primary order, account_id: foreign account}
clocks: [ordered_on]
measures: {orders: count(), paid: sum(price)}
""",
    "plans": """table: plans
keys: {account_id: unique account}
valid: [valid_from, valid_to]
dimensions: [plan]
""",
}


def test_a_version_holds_from_its_first_day_and_not_on_its_last(duckdb_built, tmp_path):
    """All orders of an account are of the day on which its plan began. A plan that ended on that
    very day changes nothing, and neither does an earlier beginning of the one that began."""
    draw = random.Random(4)
    began = {account: _day(draw, 120) for account in range(1, 9)}
    orders = [
        (number, account, began[account], draw.randrange(1, 50))
        for number, account in enumerate(draw.choices(list(began), k=40))
    ]
    key = ("account_id", "int")
    order = [("order_id", "int"), key, ("ordered_on", "date"), ("price", "int")]
    plan = [key, ("valid_from", "date"), ("valid_to", "date?"), ("plan", "text")]

    def told(name, plans):
        built = duckdb_built(
            tmp_path / name,
            graph="entities: [order, account]\n",
            models=DATED,
            tables={"orders": (order, orders), "plans": (plan, plans)},
        )
        return _rows(built, ["orders", "paid"], by=["account.plan"])

    plans = [(account, day, None, "ab"[account % 2]) for account, day in began.items()]
    ended = [(account, "2024-01-01", day, "old") for account, day in began.items()]
    earlier = [(account, "2024-01-01", None, name) for account, _, _, name in plans]
    plain = told("plain", plans)
    assert told("ended", plans + ended) == plain
    assert told("earlier", earlier) == plain


# ------------------------------------------------------------------ the package's zone
@pytest.mark.parametrize(
    ("zone", "hours"), [("America/Los_Angeles", -8), ("Pacific/Kiritimati", 14)]
)
def test_a_zone_reads_a_moment_as_utc_reads_it_moved(duckdb_built, tmp_path, zone, hours):
    """A timestamp with a zone is shown in the package's own. In winter, without a clock change,
    that is what a package in UTC shows of the same moments moved by the zone's hours."""
    draw = random.Random(6)
    first = dt.datetime(2025, 1, 6)
    visits = [
        (number, first + dt.timedelta(minutes=draw.randrange(40 * 24 * 60)), draw.randrange(1, 50))
        for number in range(60)
    ]

    def told(name, moved):
        built = duckdb_built(
            tmp_path / name.replace("/", "-"),
            graph="entities: [visit]\n",
            models={
                "visits": "table: visits\nkeys: {id: primary visit}\nclocks: [seen_at]\n"
                "measures: {visits: count(), spent: sum(x)}\n"
            },
            tables={
                "visits": (
                    [("id", "int"), ("seen_at", "instant"), ("x", "int")],
                    [
                        (number, f"{(at + dt.timedelta(hours=moved)).isoformat(' ')}+00:00", x)
                        for number, at, x in visits
                    ],
                )
            },
            timezone=name,
        )
        window = {"from": "2025-01-10", "to": "2025-02-09"}
        return [
            _rows(built, ["visits", "spent"], time={"grain": "day", **window}),
            _rows(
                built,
                ["visits", {"x": "rolling(spent, 2 weeks)"}],
                time={"grain": "week", **window},
            ),
        ]

    assert told(zone, 0) == told("UTC", hours)
