"""The day and the month of a moment that `date_add` made, in a package whose zone is not UTC.

Each invoice holds its moment three times: as a DATE in the package's zone, as an instant, and as a
TIMESTAMP that stores UTC. The three name the same day there, so whatever is counted from them does
too. The first test runs on DuckDB and, where its host is set, on PostgreSQL. The second runs
PostgreSQL's SQL on DuckDB, in a session of the package's zone as PostgreSQL's is. The SQL of the
hosted warehouses is read here, not run.
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = "entities: [invoice]\n"
MOVED = {  # what is written in the package, and the day it names for an invoice of ``day``
    "due": ("date_trunc('day', date_add('day', 30, {0}))", 30),
    "due_month": ("date_trunc('month', date_add('day', 30, {0}))", 30),
    "in_steps": ("date_trunc('day', date_add('day', 10, date_add('day', 20, {0})))", 30),
    "before": ("date_trunc('day', date_add('day', -1, {0}))", -1),
    "weeks": ("date_trunc('day', date_add('week', 2, {0}))", 14),
    "own_day": ("date_trunc('day', {0})", 0),
}
CLOCKS = ("issued_on", "issued_at", "issued_utc")
NAMES = [f"{name}_{clock}" for name in MOVED for clock in CLOCKS]
MIXED = {  # the day of an `if` or a `coalesce`, whose parts are of several types
    "either": "if(paid = 1, date_add('day', 30, issued_on), date_add('day', 30, issued_at))",
    "first_of": "coalesce(date_add('day', 30, blank_on), date_add('day', 30, issued_at))",
    "one_more": "date_add('day', 1, if(paid = 1, date_add('day', 29, issued_on), "
    "date_add('day', 29, issued_at)))",
    "or_blank": "coalesce(if(paid = 1, null, date_add('day', 30, issued_on)), "
    "date_add('day', 30, issued_at))",
    "of_two": "date_add('day', 30, if(paid = 1, issued_at, issued_utc))",
    "unless": "nullif(date_add('day', 30, issued_on), blank_on)",
    "unless_moved": "date_add('day', 1, nullif(date_add('day', 29, issued_at), blank_on))",
    "or_of_two": "if(paid = 1, date_add('day', 30, issued_at), "
    "date_add('day', 10, date_add('day', 20, coalesce(issued_utc, issued_at))))",
}
FIXED = {  # the first part is blank in every row, so the second gives the day
    "or_a_day": ("'2026-07-31'", lambda day: dt.date(2026, 7, 31)),
    "or_a_day_moved": (
        "date_add('day', 1, coalesce(blank_on, '2026-07-30'))",
        lambda day: dt.date(2026, 7, 31),
    ),
    "or_a_month": ("date_trunc('month', issued_on)", lambda day: day.replace(day=1)),
    "or_its_own": ("issued_on", lambda day: day),
}
BY_NAME = {  # a day cut from a derived column by its name, and what it is over all invoices
    "first_month": ("min(date_trunc('month', due_at_{0}))", dt.date(2026, 7, 1)),
    "last_day": ("max(date_trunc('day', due_at_{0}))", dt.date(2026, 7, 30)),
    "reminder": ("max(date_trunc('day', date_add('day', 1, due_at_{0})))", dt.date(2026, 7, 31)),
    "due_or_issued": (
        "max(date_trunc('day', coalesce(due_at_{0}, issued_on)))",
        dt.date(2026, 7, 30),
    ),
    "still_open": (
        "max(date_trunc('day', if(paid = 1, issued_on, due_at_{0})))",
        dt.date(2026, 7, 30),
    ),
}
OWN_DAY = {
    "soon": "date_add('hour', 2, issued_on)",
    "until_now": "coalesce(issued_on, now())",
    "or_now": "if(paid = 2, now(), issued_on)",
    "unless_now": "nullif(issued_on, now())",
}
DAYS_OF = [*NAMES, *MIXED, *FIXED, *OWN_DAY]
MODEL = (
    "table: invoices\nkeys: {invoice: primary invoice}\nderived:\n"
    + "".join(
        f'  {name}_{clock}: "{text.format(clock)}"\n'
        for name, (text, _) in MOVED.items()
        for clock in CLOCKS
    )
    + "".join(
        f"  {name}: \"date_trunc('day', {text})\"\n" for name, text in (MIXED | OWN_DAY).items()
    )
    + "".join(
        f"  {name}: \"date_trunc('day', coalesce(date_add('day', 30, blank_on), {text}))\"\n"
        for name, (text, _) in FIXED.items()
    )
    + "".join(f"  due_at_{clock}: date_add('day', 30, {clock})\n" for clock in CLOCKS)
    + f"dimensions: [invoice, {', '.join(DAYS_OF)}]\n"
    + "measures:\n  invoices: count()\n"
    + "".join(
        f"  {name}_{clock}: {text.format(clock)}\n"
        for name, (text, _) in BY_NAME.items()
        for clock in CLOCKS
    )
)
DAYS = [dt.date(2026, 6, 1), dt.date(2026, 6, 10), dt.date(2026, 6, 30)]
TIMES = [dt.time(0, 30), dt.time(3, 30), dt.time(12, 30), dt.time(21, 30), dt.time(23, 30)]
INVOICES = [(day, time) for day in DAYS for time in TIMES]
CALL = {"by": ["invoice", *DAYS_OF], "order": ["invoice"]}
ENDS = {"metrics": [f"{name}_{clock}" for name in BY_NAME for clock in CLOCKS]}
RIGHT_ENDS = [[day for _, day in BY_NAME.values() for _ in CLOCKS]]


def tables(zone: str) -> dict:
    rows = []
    for number, (day, time) in enumerate(INVOICES):
        moment = dt.datetime.combine(day, time, ZoneInfo(zone)).astimezone(dt.UTC)
        plain = moment.replace(tzinfo=None)
        rows.append((number, f"{day}", f"{plain}+00:00", f"{plain}", None, number % 2))
    columns = [
        ("invoice", "int"),
        ("issued_on", "date"),
        ("issued_at", "instant"),
        ("issued_utc", "timestamp"),
        ("blank_on", "date?"),
        ("paid", "int"),
    ]
    return {"invoices": (columns, rows)}


def right() -> list[list]:
    """By the calendar: no zone and no SQL has a part in it."""
    rows = []
    for number, (day, _) in enumerate(INVOICES):
        row: list = [number]
        for name, (_, days) in MOVED.items():
            named = day + dt.timedelta(days=days)
            row += [named.replace(day=1) if name.endswith("month") else named] * len(CLOCKS)
        row += [day + dt.timedelta(days=30)] * len(MIXED)
        row += [second(day) for _, second in FIXED.values()]
        rows.append([*row, *[day] * len(OWN_DAY)])
    return rows


def as_days(rows) -> list[list]:
    return [
        [
            value if isinstance(value, int) else dt.date.fromisoformat(f"{value}"[:10])
            for value in row
        ]
        for row in rows
    ]


ZONES = ["America/New_York", "Asia/Tokyo", "UTC"]


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("verifier_warehouse", ["duckdb", "postgres"], indirect=True)
def test_a_moved_moment_keeps_its_day(verifier_warehouse, zone):
    table = f"invoices_{ZONES.index(zone)}"  # the module's zones share one schema
    package = verifier_warehouse.build(
        graph=GRAPH,
        models={"invoices": MODEL.replace("table: invoices", f"table: {table}")},
        tables={table: tables(zone)["invoices"]},
        timezone=zone,
    )
    result = query(package, CALL, connection=verifier_warehouse.connection)
    assert result.rows is not None, result.message
    assert as_days(result.rows) == right()
    ends = query(package, ENDS, connection=verifier_warehouse.connection)
    assert ends.rows is not None, ends.message
    assert as_days(ends.rows) == RIGHT_ENDS


@pytest.mark.parametrize("zone", ZONES)
def test_a_moved_moment_keeps_its_day_in_the_sql_of_postgres(
    package_writer, table_sql, tmp_path, zone
):
    package = package_writer(
        tmp_path, "postgres", "main", graph=GRAPH, models={"invoices": MODEL}, timezone=zone
    )
    with duckdb.connect() as db:
        db.execute("CREATE TYPE regtype AS VARCHAR")
        for statement in table_sql("duckdb", "main", tables(zone)):
            db.execute(statement)
        db.execute(f"SET TimeZone = '{zone}'")
        rows = db.execute(query(package, CALL, dry_run=True).sql).fetchall()
        ends = db.execute(query(package, ENDS, dry_run=True).sql).fetchall()
    assert as_days(rows) == right()
    assert as_days(ends) == RIGHT_ENDS


@pytest.mark.parametrize(
    ("warehouse", "test"),
    [
        ("bigquery", "TYPEOF(invoices_1.issued_on) = 'DATE'"),
        ("databricks", "TYPEOF(invoices_1.issued_on)), '(', 1) = 'date'"),
        ("snowflake", "TYPEOF(TO_VARIANT(invoices_1.issued_on)) = 'DATE'"),
    ],
)
def test_a_hosted_warehouse_is_asked_for_the_type_of_the_column(
    package_writer, tmp_path, warehouse, test
):
    call = {"metrics": ["invoices"], "by": ["due_issued_on"]}
    models = {"invoices": MODEL}
    package = package_writer(
        tmp_path / "zone", warehouse, "main", graph=GRAPH, models=models, timezone=ZONES[0]
    )
    assert test in query(package, call, dry_run=True).sql
    utc = package_writer(tmp_path / "utc", warehouse, "main", graph=GRAPH, models=models)
    assert "TYPEOF" not in query(utc, call, dry_run=True).sql


# Customers looked up on a key that is never blank, beside dates that were moved. A sale of no
# customer, or of one that is not there, has none of the customer's days, though each of them but
# the first is made of blanks too.
CUSTOMERS = [  # code, area, signed_on
    ("a1", "north", dt.date(2026, 6, 1)),
    ("b2", "south", dt.date(2026, 6, 30)),
    ("c3", None, None),
]
SALES = [  # number, customer, sold_on
    (1, "a1", dt.date(2026, 7, 1)),
    (2, "b2", dt.date(2026, 7, 31)),
    (3, "c3", dt.date(2026, 7, 1)),
    (4, "z9", dt.date(2026, 7, 31)),
    (5, None, dt.date(2026, 7, 1)),
]
KEYS = {"stored": "code", "never_blank": "coalesce(code, 'none')"}
VIEWS = {  # a row condition on the customers, and whom it shows
    "none": (None, None),
    "equal": (RowCondition(where="area = :a", params={"a": "north"}), {"a1"}),
    "not_equal": (RowCondition(where="area != :a", params={"a": "south"}), {"a1", "c3"}),
}
DAYS_SHOWN = ["customer.review", "customer.renewal", "customer.last_seen", "due"]


def sales_models(key: str) -> dict[str, str]:
    return {
        "customers": f"""table: customers
keys: {{customer_key: primary customer}}
derived:
  customer_key: "{KEYS[key]}"
  review: "date_trunc('day', date_add('day', 30, signed_on))"
  renewal: "date_trunc('day', date_add('day', 30, coalesce(signed_on, '2026-01-01')))"
  last_seen: "date_trunc('day', coalesce(signed_on, now()))"
dimensions: [area, review, renewal, last_seen]
""",
        "sales": f"""table: sales
keys: {{number: primary sale, customer_key: foreign customer}}
derived:
  customer_key: "{KEYS[key]}"
  due: "date_trunc('day', date_add('day', 30, sold_on))"
dimensions: [due]
measures:
  sales: count()
  last_due: max(date_trunc('day', date_add('day', 30, sold_on)))
""",
    }


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("seen", VIEWS)
def test_a_moved_date_of_a_customer_who_may_not_be_there(duckdb_built, tmp_path, zone, key, seen):
    built = duckdb_built(
        tmp_path,
        graph="entities: [customer, sale]\nlinks:\n  sale ->? customer: sales\n",
        models=sales_models(key),
        tables={
            "customers": (
                [("code", "text"), ("area", "text?"), ("signed_on", "date?")],
                [(code, area, day and f"{day}") for code, area, day in CUSTOMERS],
            ),
            "sales": (
                [("number", "int"), ("code", "text?"), ("sold_on", "date")],
                [(number, code, f"{day}") for number, code, day in SALES],
            ),
        },
        timezone=zone,
    )
    condition, shown = VIEWS[seen]
    month = dt.timedelta(days=30)
    signed = {code: day for code, _, day in CUSTOMERS}
    right = []
    for number, code, sold_on in SALES:
        if shown is not None and code not in shown:
            continue
        days = [None, None, None]
        if code in signed:
            day = signed[code]
            first = dt.date(2026, 1, 1)
            days = [day and day + month, (day or first) + month, day or dt.date(2026, 8, 15)]
        right.append([number, *days, sold_on + month, 1, sold_on + month])
    call = {
        "metrics": ["sales", "last_due"],
        "by": ["sale", *DAYS_SHOWN],
        "order": ["sale"],
        "time": {"now": "2026-08-15T12:00:00+00:00"},
    }
    view = None if condition is None else CallerView(row_conditions={"customer": condition})
    result = query(built.package, call, caller_view=view, connection=built.connection)
    if key == "never_blank" and view is not None:  # no row condition is tested by a computed key
        assert (result.verdict, result.reason) == ("not_available", "unsupported")
        return
    assert result.rows is not None, result.message
    assert [[v and as_days([[v]])[0][0] for v in row] for row in result.rows] == right
