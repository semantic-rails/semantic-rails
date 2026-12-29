"""Converted packages answer as plain SQL does.

The shop (`build_shop`) holds the rows that make two correct-looking definitions disagree: blank and
unknown keys, months with no row, balances that stop, versions with gaps. Each question of
`edge_questions.yml` is a MetricFlow request on `manifests/edge.json`; the converter turns it into a
call, the engine answers it, and the rows must be those of the question's own SQL.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml

from semantic_rails import load_package, query

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "tools" / "metricflow_converter"))

from mfconv.report import Conversion, dump  # noqa: E402
from mfconv.requests import convert_requests  # noqa: E402

QUESTIONS = yaml.safe_load((HERE / "edge_questions.yml").read_text(encoding="utf-8"))
# What the converter declines, with a word of its reason. Declining more is a choice, not an accident.
DECLINED = {"revenue_outside_eu": "LEFT JOIN"}

JAN1 = date(2026, 1, 1)
VISIT_OUTCOME = """
select
    visits.visit_id,
    visits.visited_at,
    visits.source,
    exists (
        select 1
        from fct_signup as signups
        where
            signups.visitor_id = visits.visitor_id
            and signups.signed_up_at >= visits.visited_at
            and signups.signed_up_at < visits.visited_at + interval 7 day
    ) as is_signed_up_within_7_days
from fct_visit as visits
"""


def build_shop(path: Path) -> None:
    """Hand-placed rows sit on the edges their comments name; seeded random rows fill in volume."""
    rng = random.Random(20261224)

    # 1-24 tidy; region is blank for 25 and 26. Customer 99 appears in orders and refunds only (an orphan key).
    customers = [
        (i, f"Customer {i:02d}", ["EU", "US", "APAC"][i % 3], JAN1 - timedelta(days=30 * i))
        for i in range(1, 25)
    ]
    customers += [
        (25, "Customer 25", None, date(2025, 6, 1)),
        (26, "Customer 26", None, date(2025, 7, 1)),
    ]
    customers += [
        (27, "Customer 27", "LATAM", date(2025, 8, 1))
    ]  # LATAM has refunds in 2026 and no orders

    orders = []

    def order(customer, when, amount, status="paid", is_test=False):
        orders.append((len(orders) + 1, customer, when, amount, status, is_test))

    for _ in range(400):
        month = rng.choice([1, 2, 3, 5, 6])  # April 2026 has no orders at all
        when = datetime(2026, month, rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59))
        order(
            rng.randint(1, 26),
            when,
            round(rng.uniform(5, 500), 2),
            rng.choice(["paid", "paid", "open"]),
        )
    for _ in range(12):
        order(
            None, datetime(2026, 2, rng.randint(1, 28), 12), round(rng.uniform(5, 500), 2)
        )  # no customer
    for _ in range(7):
        order(
            99, datetime(2026, 3, rng.randint(1, 28), 9), round(rng.uniform(5, 500), 2)
        )  # unknown customer
    for _ in range(5):
        order(rng.randint(1, 24), None, round(rng.uniform(5, 500), 2))  # no order date
    for _ in range(9):
        order(rng.randint(1, 24), datetime(2026, 5, rng.randint(1, 28), 10), None)  # amount unknown
    order(3, datetime(2026, 1, 31, 0, 0), 100.00)  # the last day of January: midnight,
    order(4, datetime(2026, 1, 31, 15, 30), 200.00)  # mid afternoon
    order(5, datetime(2026, 1, 31, 23, 59, 59), 300.00)  # and its last second
    order(6, datetime(2026, 2, 1, 0, 0), 400.00)  # the first moment of February
    for i, flag in enumerate([True, True, True, None, None, None, None]):
        order(
            7 + i, datetime(2026, 6, 10 + i, 8), 50.00 + i, "paid", flag
        )  # test orders, and not known
    for i in range(4):
        order(10 + i, datetime(2026, 6, 20, 8), 0.00, "open")  # free orders

    refunds = [
        (
            i + 1,
            rng.randint(1, 24),
            datetime(2026, rng.choice([1, 2, 3, 4]), rng.randint(1, 28), 11),
            round(rng.uniform(1, 90), 2),
        )
        for i in range(40)
    ]  # April has refunds and no orders; May and June have orders and no refunds
    refunds += [(41, 27, datetime(2026, 2, 5, 9), 75.00), (42, 27, datetime(2026, 4, 9, 9), 25.00)]
    refunds += [
        (43, 99, datetime(2026, 3, 9, 9), 10.00),
        (44, None, datetime(2026, 3, 10, 9), 5.00),
    ]

    # Daily balances of six accounts, January to March. Account 2 stops on 20 February. Account 3 misses the last
    # day of January and of March. Account 4 opens on 15 February. Account 6 has a blank balance on 28 February.
    balances = []
    for account in range(1, 7):
        level = 1000.0 * account
        for offset in range(90):
            day = JAN1 + timedelta(days=offset)
            level = round(level + rng.uniform(-50, 60), 2)
            if account == 2 and day > date(2026, 2, 20):
                continue
            if account == 3 and day in (date(2026, 1, 31), date(2026, 3, 31)):
                continue
            if account == 4 and day < date(2026, 2, 15):
                continue
            balances.append(
                (account, day, None if account == 6 and day == date(2026, 2, 28) else level)
            )

    # Plan history of customers 1-24: a version holds from valid_from (included) to valid_to (excluded).
    history = []
    for i in range(1, 25):
        first = datetime(2025, 1, 1)
        change = datetime(2026, 2, 1) + timedelta(days=i % 5)
        if i == 8:  # a gap: no version from 1 to 10 March
            history += [
                (i, first, datetime(2026, 3, 1), "free"),
                (i, datetime(2026, 3, 10), None, "pro"),
            ]
        elif i % 4 == 0:
            history += [(i, first, None, "free")]
        else:
            history += [(i, first, change, "free"), (i, change, None, "pro" if i % 2 else "team")]

    # Visits and signups for one conversion question: "a signup of the same visitor within 7 days of the visit".
    visits, signups = [], []

    def visit(visitor, when, source="ad"):
        visits.append((len(visits) + 1, visitor, when, source))

    def signup(visitor, when):
        signups.append((len(signups) + 1, visitor, when))

    T = datetime(2026, 3, 2, 10, 0)
    visit(1, T), signup(1, T + timedelta(days=3))  # plain success
    visit(2, T), signup(2, T + timedelta(days=7) - timedelta(seconds=1))  # one second inside
    visit(3, T), signup(3, T + timedelta(days=7))  # exactly seven days later
    visit(4, T), signup(4, T + timedelta(days=8))  # outside
    visit(5, T), signup(5, T - timedelta(hours=1))  # before the visit
    visit(6, T), signup(6, T)  # the same moment
    (
        visit(7, T),
        visit(7, T + timedelta(days=1)),
        signup(7, T + timedelta(days=2)),
    )  # two visits, one signup
    (
        visit(8, T),
        signup(8, T + timedelta(days=1)),
        signup(8, T + timedelta(days=2)),
    )  # one visit, two signups
    visit(None, T), signup(None, T + timedelta(days=1))  # nobody known
    (
        visit(9, T, "mail"),
        visit(9, T, "mail"),
        signup(9, T + timedelta(hours=5)),
    )  # two visits at one moment
    for v in range(20, 60):
        at = T + timedelta(hours=rng.randint(0, 400))
        visit(v, at, rng.choice(["ad", "mail", None]))
        if rng.random() < 0.5:
            signup(v, at + timedelta(hours=rng.randint(-30, 300)))

    tables = {
        "dim_customer": (
            "customer_id int, customer_name varchar, region varchar, signed_up_on date",
            customers,
        ),
        "fct_order": (
            "order_id int, customer_id int, ordered_at timestamp, amount decimal(12,2), status varchar, "
            "is_test boolean",
            orders,
        ),
        "fct_refund": (
            "refund_id int, customer_id int, refunded_at timestamp, amount decimal(12,2)",
            refunds,
        ),
        "fct_balance_day": ("account_id int, balance_day date, balance decimal(12,2)", balances),
        "dim_customer_plan": (
            "customer_id int, valid_from timestamp, valid_to timestamp, plan varchar",
            history,
        ),
        "fct_visit": ("visit_id int, visitor_id int, visited_at timestamp, source varchar", visits),
        "fct_signup": ("signup_id int, visitor_id int, signed_up_at timestamp", signups),
    }
    with duckdb.connect(str(path)) as con:
        for name, (columns, rows) in tables.items():
            con.execute(f"create table {name} ({columns})")
            con.executemany(f"insert into {name} values ({','.join('?' * len(rows[0]))})", rows)
        con.execute(
            "create table dim_date as select cast(d as date) as date_day "
            "from range(date '2025-01-01', date '2027-01-01', interval 1 day) t(d)"
        )
        con.execute(f"create table fct_visit_outcome as {VISIT_OUTCOME}")


# ---------------------------------------------------------------------------- the comparison
def cell(value: Any) -> Any:
    """A moment at midnight as its day, and a number as a float."""
    if isinstance(value, str) and value[10:] in ("T00:00:00", " 00:00:00"):
        return value[:10]
    if isinstance(value, dt.datetime):
        return value.date().isoformat() if value.time() == dt.time(0) else value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return value if value is None or isinstance(value, (bool, str)) else float(value)


def same(ours: Any, theirs: Any) -> bool:
    """A reply gives a DECIMAL as text, so text is read as a number where plain SQL has one."""
    if isinstance(theirs, float) and isinstance(ours, (float, str)):
        return math.isclose(float(ours), theirs, rel_tol=1e-9, abs_tol=1e-9)
    return type(ours) is type(theirs) and ours == theirs


def in_order(rows: list[Any]) -> list[list[Any]]:
    """Every question groups by its first column at most, so that column puts the rows in order."""
    return sorted(([cell(v) for v in row] for row in rows), key=lambda row: str(row[0]))


def package_of(
    name: str, requests: dict[str, Any], folder: Path, more: Any = ()
) -> tuple[Any, dict[str, Any]]:
    """The converted package and calls. `more` holds a new metric's name, the one it copies and its filter."""
    manifest = json.loads((HERE / "manifests" / f"{name}.json").read_text(encoding="utf-8"))
    for new, base, where in more:
        metric = copy.deepcopy(next(m for m in manifest["metrics"] if m["name"] == base))
        metric |= {"name": new, "filter": {"where_filters": [{"where_sql_template": where}]}}
        manifest["metrics"].append(metric)
    conversion = Conversion(manifest, name=name)
    calls = convert_requests(conversion.builder, requests)
    conversion.write(folder, {"calls.yml": dump(calls)})
    return load_package(folder / "package"), calls


@pytest.fixture(scope="module")
def shop(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any, dict[str, Any]]:
    """The folder with the data and the conversion, the loaded package, and the converted calls."""
    folder = tmp_path_factory.mktemp("shop")
    build_shop(folder / "shop.duckdb")
    requests = {name: question["request"] for name, question in QUESTIONS.items()}
    return folder, *package_of("edge", requests, folder / "converted")


@pytest.mark.parametrize("name", [n for n in QUESTIONS if n not in DECLINED])
def test_a_converted_call_answers_as_plain_sql(
    name: str, shop: tuple[Path, Any, dict[str, Any]]
) -> None:
    folder, package, calls = shop
    with duckdb.connect(str(folder / "shop.duckdb"), read_only=True) as con:
        found = con.execute(QUESTIONS[name]["sql"])
        columns = [c[0] for c in found.description]
        expected = in_order(found.fetchall())
    assert expected
    call = calls[name]
    reply = query(package, call["call"], connection={"path": str(folder / "shop.duckdb")})
    assert reply.rows is not None, reply.model_dump_json()
    held = [c.name for c in reply.columns]
    at = {asked: held.index(ours) for ours, asked in call["columns"].items()}
    rows = in_order([[row[at[c]] for c in columns] for row in reply.rows])
    assert len(rows) == len(expected), (rows, expected)
    for ours, theirs in zip(rows, expected, strict=True):
        assert all(same(a, b) for a, b in zip(ours, theirs, strict=True)), (ours, theirs)


def declined(calls: dict[str, Any]) -> dict[str, str]:
    return {name: c["not_expressible"] for name, c in calls.items() if "not_expressible" in c}


def test_only_the_known_request_is_declined(shop: tuple[Path, Any, dict[str, Any]]) -> None:
    reasons = declined(shop[2])
    assert set(reasons) == set(DECLINED)
    assert all(word in reasons[name] for name, word in DECLINED.items()), reasons


def test_a_conversion_metric_is_declined_with_the_reason(tmp_path: Path) -> None:
    _, calls = package_of("edge", {"rate": {"metrics": ["visit_to_signup_rate"]}}, tmp_path)
    assert "count conversions differently" in declined(calls)["rate"]


@pytest.mark.parametrize("filtered", ["the request", "the metric"])
def test_a_check_query_names_the_period_where_an_assumption_fails(
    filtered: str,
    shop: tuple[Path, Any, dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """MetricFlow filters a balance and then finds the closing day, the engine the other way round.
    Account 3 has no row on the last day of January and of March, and has one on that of February."""
    from run_checks import main

    folder = shop[0]
    account_3 = "{{ Entity('account') }} = 3"
    asked: dict[str, Any] = {
        "metrics": ["balance"],
        "group_by": ["metric_time__month"],
        "start": "2026-01-01",
        "end": "2026-03-31",
    }
    more = []
    if filtered == "the request":
        asked["where"] = [account_3]
    else:
        asked["metrics"] = ["balance_of_3"]
        more = [("balance_of_3", "balance", account_3)]
    _, calls = package_of("edge", {"account_3": asked}, tmp_path, more)
    assert calls["account_3"]["check"]
    assert main(str(tmp_path / "calls.yml"), str(folder / "shop.duckdb")) == 1
    said = capsys.readouterr().out
    assert "2026-01" in said and "2026-03" in said and "2026-02" not in said, said
