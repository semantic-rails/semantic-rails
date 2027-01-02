"""A measure that is the `min` or the `max` of a boolean.

PostgreSQL has no MIN or MAX of a boolean, and a package does not say a column's type. So a call is
first written with them, as for a column of any other type, and once PostgreSQL has said that it has
none, it is written again with the first value in the type's own order. On DuckDB and ClickHouse the
first statement runs. What each answer should hold is worked out by hand from the rows below.
Each test that only PostgreSQL runs has "postgres" in its name, since CI allows a skip only by that
name."""

from __future__ import annotations

import csv

import pytest

from semantic_rails import CallerView, RowCondition, export, query
from semantic_rails._answer import bounds_of_any_type, no_bound
from semantic_rails.loader import load_package_texts
from semantic_rails.result import WarehouseError

NOW = "2026-04-01T00:00:00Z"
GRAPH = "entities: [door, alarm, site]\n"
DOORS = """\
table: doors
keys: {door_id: primary door, site_id: foreign site}
clocks: [checked_at]
dimensions: [kind]
measures:
  doors: count()
  any_open: max(is_open)
  all_open: min(is_open)
  widest: max(width)
  widest_mm: max(cast(width, 'integer'))
  last_kind: max(kind)
"""
ALARMS = """\
table: alarms
keys: {alarm_id: primary alarm, site_id: foreign site}
clocks: [rang_at]
measures: {any_loud: max(loud)}
"""
TABLES = {
    "doors": (
        [
            ("door_id", "int"),
            ("site_id", "int"),
            ("checked_at", "timestamp"),
            ("kind", "text"),
            ("is_open", "bool?"),
            ("width", "int"),
        ],
        [
            (1, 1, "2026-01-05 10:00:00", "gate", True, 80),
            (2, 1, "2026-01-20 10:00:00", "gate", False, 90),
            (3, 2, "2026-02-03 10:00:00", "hatch", None, 70),
            (4, 2, "2026-02-04 10:00:00", "gate", None, 75),
            (5, 1, "2026-02-09 10:00:00", "hatch", False, 60),
            (6, 3, "2026-02-10 10:00:00", "gate", True, 65),
            (7, 1, "2026-01-11 10:00:00", "lift", True, 50),
            (8, 1, "2026-03-11 10:00:00", "lift", False, 55),
        ],
    ),
    "alarms": (
        [("alarm_id", "int"), ("site_id", "int"), ("rang_at", "timestamp"), ("loud", "bool")],
        [
            (1, 1, "2026-01-09 08:00:00", False),
            (2, 2, "2026-02-11 08:00:00", True),
            (3, 1, "2026-02-12 08:00:00", False),
        ],
    ),
}
BOTH = ["any_open", "all_open"]
BY_MONTH = {"grain": "month", "from": "2026-01", "to": "2026-03"}
SITE_ONE = CallerView(row_conditions={"site": RowCondition(where="site = :s", params={"s": 1})})
# What was asked, and its rows for every caller and for one who sees site 1 alone.
ANSWERS = {
    "alone": ({"metrics": BOTH}, [[True, False]], [[True, False]]),
    "by a key": (
        {"metrics": BOTH, "by": ["site"]},
        [[1, True, False], [2, None, None], [3, True, True]],
        [[1, True, False]],
    ),
    "beside a number": (
        {"metrics": ["doors", "any_open", "widest", "widest_mm"], "by": ["kind"]},
        [["gate", 4, True, 90, 90], ["hatch", 2, False, 70, 70], ["lift", 2, True, 55, 55]],
        [["gate", 2, True, 90, 90], ["hatch", 1, False, 60, 60], ["lift", 2, True, 55, 55]],
    ),
    "in each month": (
        {"metrics": BOTH, "time": BY_MONTH},
        [["2026-01-01", True, False], ["2026-02-01", True, False], ["2026-03-01", False, False]],
        [["2026-01-01", True, False], ["2026-02-01", False, False], ["2026-03-01", False, False]],
    ),
    "in a month with no rows": (
        {"metrics": BOTH, "time": {**BY_MONTH, "fill": "zero"}, "where": ["kind = 'lift'"]},
        [["2026-01-01", True, True], ["2026-02-01", None, None], ["2026-03-01", False, False]],
        [["2026-01-01", True, True], ["2026-02-01", None, None], ["2026-03-01", False, False]],
    ),
    "beside another table's": (
        {"metrics": ["any_open", "any_loud"], "by": ["site"]},
        [[1, True, False], [2, None, True], [3, True, None]],
        [[1, True, False]],
    ),
    "of the month before": (
        {
            "metrics": ["any_open", {"before": "previous(any_open)"}],
            "time": {**BY_MONTH, "from": "2026-02", "to": "2026-02"},
        },
        [["2026-02-01", True, True]],
        [["2026-02-01", False, True]],
    ),
    "over the sites": (
        {
            "metrics": [
                {"one_shut": "max(all_open per site)"},
                {"each_has_one": "min(any_open per site)"},
            ]
        },
        [[True, True]],
        [[False, True]],
    ),
    "a statistic of the rows": (
        {"metrics": [{"most": "max(all_open)"}], "by": ["kind"]},
        [["gate", True], ["hatch", False], ["lift", True]],
        [["gate", True], ["hatch", False], ["lift", True]],
    ),
    "where and having": (
        {
            "metrics": BOTH,
            "by": ["site"],
            "where": ["kind = 'gate'"],
            "having": ["any_open = true"],
        },
        [[1, True, False], [3, True, True]],
        [[1, True, False]],
    ),
}


@pytest.fixture(scope="module")
def site(verifier_warehouse):
    package = verifier_warehouse.build(
        graph=GRAPH, models={"doors": DOORS, "alarms": ALARMS}, tables=TABLES
    )

    def ask(call, **options):
        asked = {**call, "time": {"now": NOW, **call.get("time", {})}}
        return query(package, asked, connection=verifier_warehouse.connection, **options)

    ask.package = package
    ask.connection = verifier_warehouse.connection
    return ask


@pytest.mark.parametrize("asked", ANSWERS)
@pytest.mark.parametrize("view", [None, SITE_ONE], ids=["every row", "the rows of one site"])
def test_the_least_and_the_greatest_of_a_boolean(site, asked, view):
    call, everyone, one_site = ANSWERS[asked]
    reply = site(call, caller_view=view)
    assert reply.verdict in ("defined", "composed"), reply.warehouse_error or reply.message
    rows = [
        [v if v is None or isinstance(v, bool | int) else str(v) for v in r] for r in reply.rows
    ]
    assert rows == (everyone if view is None else one_site)
    assert reply.not_measured == []


only_postgres = pytest.mark.parametrize("verifier_warehouse", ["postgres"], indirect=True)


@only_postgres
def test_postgres_keeps_its_max_of_what_is_no_boolean(site):
    alone = site({"metrics": ["widest"]})
    assert "MAX(" in alone.sql and "ARRAY_AGG" not in alone.sql
    beside = site({"metrics": ["any_open", "widest_mm"]})  # the package says that this is a number
    assert "MAX(CAST(" in beside.sql and "ARRAY_AGG" in beside.sql
    assert beside.rows == [[True, 90]]


@only_postgres
def test_postgres_exports_the_greatest_of_a_boolean(site, tmp_path):
    file = tmp_path / "sites.csv"
    call = {"metrics": BOTH, "by": ["site"]}
    for view, rows in ((None, 3), (SITE_ONE, 1)):
        report = export(site.package, call, file, connection=site.connection, caller_view=view)
        assert (report.verdict, report.rows) == ("defined", rows), report.message
        assert "ARRAY_AGG" in report.sql
        with file.open(newline="") as written:
            assert next(row for row in csv.reader(written) if row[0] == "1")[1:] == [
                "True",
                "False",
            ]


# ---------------------------------------------------------------- what is sent, with no server
NO_MAX = "ERROR:  function max(boolean) does not exist\nLINE 2:   MAX(doors_1.is_open) AS any_open"


class Server:
    """Stands in for a server: it raises each of `faults` in turn, then answers every statement."""

    supports_parameters = True

    def __init__(self, *faults):
        self.faults, self.sent = list(faults), []

    def execute(self, sql, params=()):
        self.sent.append(sql)
        if self.faults:
            raise RuntimeError(self.faults.pop(0))
        return [{"any_open": True}]


def doors(warehouse="postgres"):
    texts = {
        "package.yml": f"warehouse: {warehouse}\nschema: shop\n",
        "graph.yml": GRAPH,
        "models/doors.yml": DOORS,
    }
    return load_package_texts(texts, root="shop").package


def ask(server, **options):
    return query(doors(), {"metrics": ["any_open"]}, connection=server, **options)


def test_the_call_is_written_again_once_the_server_has_no_max_of_the_type():
    server = Server(NO_MAX)
    reply = ask(server)
    assert (reply.verdict, reply.rows) == ("defined", [[True]])
    first, second = server.sent[:2]
    assert "MAX(" in first and "ARRAY_AGG" not in first
    assert "MAX(" not in second and "ARRAY_AGG" in second
    assert second.startswith(reply.sql)  # the page's own limit stands after it


@pytest.mark.parametrize("measure", ["last_kind", "max(last_kind per site)"])
def test_a_text_is_picked_in_the_order_of_its_own_max(measure):
    # PostgreSQL's MAX of a text follows the database's collation: a measure keeps one value,
    # alone and beside a boolean.
    call = {"metrics": [{"last": measure}]}
    again = query(bounds_of_any_type(doors()), call, dry_run=True)
    assert "ARRAY_AGG(doors_1.kind ORDER BY doors_1.kind DESC)" in again.sql
    assert "MAX(" not in again.sql and "COLLATE" not in again.sql


def test_an_executor_whose_transaction_has_ended_shows_the_first_refusal():
    server = Server(NO_MAX, "current transaction is aborted")
    reply = ask(server)
    assert (reply.verdict, len(server.sent)) == ("failed", 2)
    assert reply.warehouse_error.message == NO_MAX


# a statement with a MAX in it that is refused for another function
NO_SUM = NO_MAX.replace("max(", "sum(")


def test_another_refusal_is_the_answer():
    server = Server(NO_SUM)
    reply = ask(server)
    assert (reply.verdict, len(server.sent)) == ("failed", 1)
    assert reply.warehouse_error.message == NO_SUM


@pytest.mark.parametrize(
    ("warehouse", "code", "words", "found"),
    [
        ("postgres", "42883", NO_MAX, True),
        ("postgres", "42883", "FEHLER:  Funktion min(uuid) existiert nicht", True),
        ("postgres", None, NO_MAX, True),
        ("postgres", "42883", NO_SUM, False),
        ("postgres", "42601", NO_MAX, False),
        ("postgres", "42883", None, False),
        ("duckdb", None, NO_MAX, False),
    ],
)
def test_the_words_of_a_server_with_no_min_or_max_of_a_type(warehouse, code, words, found):
    error = WarehouseError(kind="warehouse_error", message=words, code=code)
    package = doors(warehouse)
    assert no_bound(package._loaded, error) is found
    assert not no_bound(bounds_of_any_type(package)._loaded, error)


def test_a_dry_run_shows_the_call_as_it_is_first_written():
    server = Server()
    reply = ask(server, dry_run=True)
    assert server.sent == [] and "MAX(" in reply.sql
