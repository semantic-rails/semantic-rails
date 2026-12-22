"""PostgreSQL's money, oid and regproc columns, which its driver returns as plain integers.

money comes back as a decimal with the places its currency has, oid as a number that is never
negative, and regproc is refused by name. A call that reads no such column sends nothing more than
it did. The expected values are the server's own casts. Each test's name holds "postgres", since
CI allows a skip only by that name."""

from __future__ import annotations

import csv
from decimal import Decimal

import pytest

from semantic_rails import CallerView, RowCondition, export, query, values
from semantic_rails.db_parts import adbc

# The other warehouses' cases are not collected, never skipped.
only_postgres = pytest.mark.parametrize("live_warehouse", ["postgres"], indirect=True)
AS_DECIMAL = "cast(<column>, 'decimal(19,2)')"
TICKETS = """table: tickets
keys: {id: primary ticket}
clocks: [sold_at]
derived:
  fare_amount: "cast(fare, 'decimal(19,2)')"
  fare_or_tip: "coalesce(fare, tip)"
dimensions: [zone, seats, fare, tip, photo, reader, mark, fare_amount, fare_or_tip]
measures:
  tickets: count()
  fares: sum(fare)
  mean_fare: avg(fare)
  cheapest: min(fare)
  dearest: max(fare)
  last_photo: max(photo)
  amount: sum(fare_amount)
  ridden: sum(ride_time)
"""
DOUBLED = "table: doubled\nkeys: {id: primary doubled}\ndimensions: [fare]\n"
STOPS = "table: stops\nkeys: {id: primary stop}\ndimensions: [riders]\n"


@pytest.fixture(scope="module")
def tickets(live_warehouse):
    """Tickets with a fare in money, a tip in a domain over a domain over it, and an oid above and
    below the largest 32-bit integer; a view that computes a money; and a table with neither."""
    wh, schema = live_warehouse, live_warehouse.schema
    wh.run(f"CREATE DOMAIN {schema}.fee AS money")
    wh.run(f"CREATE DOMAIN {schema}.small_fee AS {schema}.fee")
    wh.run(
        f"CREATE TABLE {schema}.tickets (id bigint, zone integer, seats bigint, fare money, "
        f'tip {schema}.small_fee, photo oid, reader regproc, mark "char", '
        "sold_at timestamp, ride_time interval)"
    )
    wh.run(
        f"INSERT INTO {schema}.tickets SELECT id, zone, seats, fare::numeric::money, "
        'tip::numeric::money, photo::text::oid, reader::regproc, mark::"char", '
        "sold_at::timestamp, ride_time::interval FROM (VALUES "
        "(1, 1, 2, 5, 1.25, 4294967295, 'now', 'a', '2026-01-05', '1:00'), "
        "(2, 1, 1, 2.5, NULL, 7, 'now', '', '2026-03-05', '0:45'), "
        "(3, 2, 4, -1234.125, 0, 2147483648, 'now', 'b', '2026-03-06', '2:00'), "
        "(4, 2, 1, NULL, 3, NULL, NULL, NULL, '2026-03-07', NULL)"
        ") AS t(id, zone, seats, fare, tip, photo, reader, mark, sold_at, ride_time)"
    )
    wh.run(f"CREATE VIEW {schema}.doubled AS SELECT id, fare * 2 AS fare FROM {schema}.tickets")
    return wh.build(
        graph="entities: [ticket, doubled, stop]",
        models={"tickets": TICKETS, "doubled": DOUBLED, "stops": STOPS},
        tables={"stops": ([("id", "int"), ("riders", "int")], [(1, 500), (2, 250)])},
    )


@pytest.fixture
def ask(live_warehouse, tickets):
    def asked(**call):
        result = query(tickets, call, connection=live_warehouse.connection)
        assert result.verdict == "defined", result.warehouse_error or result.message
        return result

    return asked


@pytest.fixture
def cast(live_warehouse):
    """The server's own decimals and numbers, as a reply writes them."""

    def read(columns, table="tickets", rest="ORDER BY id"):
        rows = live_warehouse.run(f"SELECT {columns} FROM {live_warehouse.schema}.{table} {rest}")
        return [[str(v) if isinstance(v, Decimal) else v for v in row] for row in rows]

    return read


@only_postgres
def test_postgres_money_is_a_decimal_wherever_it_is_read(ask, cast):
    listed = ask(by=["ticket", "ticket.fare", "ticket.tip"])
    held = cast("id, fare::numeric, tip::money::numeric")
    assert listed.rows == held and held[0] == [1, "5.00", "1.25"]
    assert [c.type for c in listed.columns] == ["integer", "decimal", "decimal"]
    assert listed.column_summaries["ticket.fare"].max == "5.00"
    short = ask(by=["ticket", "ticket.fare", "ticket.tip"], limit=1)  # summarised by the server
    assert "column_summaries" in [s.for_ for s in short.sql_also]
    assert short.column_summaries == listed.column_summaries

    grouped = ask(metrics=["tickets"], by=["ticket.fare"]).rows
    assert grouped == cast("fare::numeric, count(*)", rest="GROUP BY fare ORDER BY fare")
    extremes = ask(metrics=["cheapest", "dearest"], by=["ticket.zone"]).rows
    assert extremes == cast(
        "zone, min(fare)::numeric, max(fare)::numeric", rest="GROUP BY zone ORDER BY zone"
    )
    either = ask(by=["ticket", "ticket.fare_or_tip"]).rows
    assert either == cast("id, coalesce(fare, tip)::numeric")
    assert ask(by=["doubled", "doubled.fare"]).rows == cast("id, fare::numeric", "doubled")


@only_postgres
def test_postgres_money_values_and_an_empty_page(ask, cast, tickets, live_warehouse):
    page = values(tickets, "ticket.fare", connection=live_warehouse.connection)
    known = cast("fare::numeric", rest="WHERE fare IS NOT NULL ORDER BY fare")
    assert [[v.value] for v in page.values] == known and page.total == 3
    empty = ask(by=["ticket", "ticket.fare", "ticket.photo"], where=["ticket = 99"])
    assert empty.rows == []
    assert [c.type for c in empty.columns] == ["integer", "decimal", "integer"]


@only_postgres
def test_postgres_money_is_read_under_a_row_condition_with_a_bound_value(
    cast, tickets, live_warehouse
):
    view = CallerView(row_conditions={"ticket": RowCondition(where="zone = :z", params={"z": 2})})
    result = query(
        tickets,
        {"by": ["ticket", "ticket.fare"]},
        caller_view=view,
        connection=live_warehouse.connection,
    )
    held = cast("id, fare::numeric", rest="WHERE zone = 2 ORDER BY id")
    assert result.rows == held, result.warehouse_error


@only_postgres
@pytest.mark.parametrize("form", ["csv", "parquet"])
def test_postgres_money_and_oid_export(cast, tickets, live_warehouse, tmp_path, form):
    path, names = tmp_path / f"t.{form}", ["ticket", "ticket.fare", "ticket.photo"]
    report = export(tickets, {"by": names}, path, connection=live_warehouse.connection)
    assert report.verdict == "defined", report.message
    assert [c.type for c in report.columns] == ["int64", "decimal128(19, 2)", "uint32"]
    held = cast("id, fare::numeric, photo::bigint")
    if form == "csv":
        with path.open(newline="") as file:
            assert list(csv.reader(file))[1:] == [
                ["" if v is None else str(v) for v in row] for row in held
            ]
    else:
        read = pytest.importorskip("pyarrow.parquet").read_table(path).to_pylist()
        assert [[str(v) if isinstance(v, Decimal) else v for v in r.values()] for r in read] == held


@only_postgres
@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["mean_fare"]},
        {"metrics": ["mean_fare", "tickets"], "by": ["ticket.zone"]},
        {"metrics": [{"part": "share(fares)"}], "by": ["ticket.zone"]},
        {"metrics": [{"each": "fares / tickets"}]},
        {"metrics": ["tickets"], "where": ["ticket.fare > 3"]},
        {"metrics": ["tickets"], "where": ["ticket.fare = 5.00"]},
        {"metrics": ["tickets"], "where": ["ticket.fare in (5, 2)"]},
    ],
    ids=["avg", "avg by zone", "share", "ratio", "above", "equal", "listed"],
)
def test_postgres_money_that_does_not_divide_or_compare_says_what_to_write(
    tickets, live_warehouse, call
):
    result = query(tickets, call, connection=live_warehouse.connection)
    assert (result.verdict, result.rows) == ("failed", None)
    assert AS_DECIMAL in result.warehouse_error.message
    assert "SELECT" not in result.warehouse_error.message


MONTHS = {"from": "2026-01", "to": "2026-04", "grain": "month"}


@only_postgres
@pytest.mark.parametrize(
    "call",
    [
        {},
        {"by": ["ticket.zone"]},
        {"by": ["ticket.zone"], "limit": 1},
        {"time": MONTHS},
        {"time": MONTHS, "by": ["ticket.zone"]},
        {"where": ["ticket.zone = 9"]},
        {"time": {"from": "2020-01", "to": "2020-02"}},
    ],
    ids=["whole", "by zone", "one row", "by month", "by both", "no row", "another year"],
)
def test_postgres_money_adds_up_as_its_decimal_does(ask, call):
    """With and without groups, over months with no row and over no row at all, and no other
    measure of the call loses its total."""

    def read(name):
        reply = ask(metrics=[name, "tickets"], **call)
        assert reply.not_measured == []
        *groups, _, _ = range(len(reply.columns))
        rows = [[*(row[i] for i in groups), Decimal(row[-2] or 0), row[-1]] for row in reply.rows]
        return (
            rows,
            [row[-2] is None for row in reply.rows],
            [Decimal(c.total) for c in reply.columns[-2:]],
        )

    assert read("fares") == read("amount")


@only_postgres
def test_postgres_intervals_add_up_with_and_without_groups(ask):
    whole = ask(metrics=["ridden"])
    by_zone = ask(metrics=["ridden", "tickets"], by=["ticket.zone"])
    assert by_zone.not_measured == [] and by_zone.columns[1].total == whole.rows[0][0]
    assert by_zone.columns[2].total == 4
    none = ask(metrics=["ridden"], where=["ticket.zone = 9"])
    assert none.rows[0][0] is not None and none.rows != whole.rows


@only_postgres
def test_postgres_money_cast_to_a_decimal_adds_up_and_compares(ask, cast):
    assert ask(metrics=["amount"]).rows == cast("sum(fare)::numeric", rest="")
    above = ask(metrics=["tickets"], where=["ticket.fare_amount > 3"]).rows
    assert above == cast("count(*)", rest="WHERE fare > 3::money")
    # beside money itself, a text in the database's own way of writing it, or another money
    assert ask(metrics=["tickets"], where=["ticket.fare = '2.50'"]).rows == [[1]]
    assert ask(metrics=["tickets"], where=["ticket.fare > ticket.tip"]).rows == [[1]]


@only_postgres
def test_postgres_money_has_the_places_of_its_currency(
    ask, cast, live_warehouse, monkeypatch, tmp_path, tickets
):
    """One of the server's locales for each number of places it knows: a yen has none and a dinar
    three. PostgreSQL reads the amount it stored anew in each, and so does a reply. A server with
    few locales knows only two places."""
    one_each = {}
    names = live_warehouse.run(
        "SELECT DISTINCT collcollate::text FROM pg_catalog.pg_collation "
        "WHERE collprovider = 'c' AND collcollate <> '' ORDER BY 1"
    )
    here = "SELECT set_config('lc_monetary', '{}', false)"
    try:
        for (name,) in names:
            live_warehouse.run(here.format(name))
            ((places,),) = live_warehouse.run("SELECT scale(1::integer::money::numeric)")
            one_each.setdefault(places, name)
        assert 2 in one_each
        made = adbc.AdbcAdapter.__init__
        for places, name in one_each.items():
            live_warehouse.run(here.format(name))

            def init(self, *args, _name=name, **kwargs):
                made(self, *args, **kwargs)
                self._always["lc_monetary"] = _name

            monkeypatch.setattr(adbc.AdbcAdapter, "__init__", init)
            held = cast("id, fare::numeric")
            assert len(held[0][1].partition(".")[2]) == places
            assert ask(by=["ticket", "ticket.fare"]).rows == held
            path = tmp_path / f"{places}.csv"
            report = export(
                tickets, {"by": ["ticket.fare"]}, path, connection=live_warehouse.connection
            )
            assert report.columns[0].type == f"decimal128(19, {places})"
    finally:
        live_warehouse.run("RESET lc_monetary")


@only_postgres
def test_postgres_oid_regproc_and_an_empty_char(ask, cast, tickets, live_warehouse):
    assert ask(by=["ticket", "ticket.photo"]).rows == cast("id, photo::bigint")
    assert ask(metrics=["last_photo"]).rows == [[4294967295]]
    assert ask(by=["ticket", "ticket.mark"]).rows == cast("id, mark::text")
    refused = query(tickets, {"by": ["ticket.reader"]}, connection=live_warehouse.connection)
    assert (refused.verdict, refused.rows) == ("failed", None)
    assert "'ticket.reader' has the PostgreSQL type regproc" in refused.warehouse_error.message


@only_postgres
def test_postgres_is_asked_of_types_only_where_a_table_has_one(ask, monkeypatch):
    """A table of plain numbers costs no statement more; the names of the others are asked for
    once, with the call's settings."""
    dbapi = pytest.importorskip("adbc_driver_manager.dbapi")
    sent, described = [], []
    execute, describe = dbapi.Cursor.execute, dbapi.Cursor.adbc_execute_schema
    monkeypatch.setattr(
        dbapi.Cursor, "execute", lambda self, sql, *a, **k: sent.append(sql) or execute(self, sql, *a, **k)
    )  # fmt: skip
    monkeypatch.setattr(
        dbapi.Cursor, "adbc_execute_schema", lambda self, sql, *a, **k: described.append(sql) or describe(self, sql, *a, **k)
    )  # fmt: skip
    plain = ask(by=["stop", "stop.riders"])
    assert plain.rows == [[1, 500], [2, 250]] and described == []
    assert sum("set_config" not in sql for sql in sent) == 1 + len(plain.sql_also)
    assert sum(adbc._INTEGER_TABLES in sql for sql in sent) == 1
    sent.clear()
    money = ask(by=["ticket", "ticket.fare"])
    assert len(described) == 1 + len(money.sql_also)
    assert sum(adbc._INTEGER_TABLES in sql for sql in sent) == 1


@only_postgres
def test_postgres_money_of_a_table_made_after_the_adapter_connected(live_warehouse):
    """An adapter somebody else made goes on to later tables in the same session."""
    schema = live_warehouse.schema
    adapter = adbc.AdbcAdapter({k: str(v) for k, v in live_warehouse.connection.items()})
    try:
        assert adapter.query("SELECT 1::bigint AS a") == [{"a": 1}]
        live_warehouse.run(f"CREATE TABLE {schema}.refunds AS SELECT 2.5::numeric::money AS paid")
        found = adapter.query(f"SELECT paid FROM {schema}.refunds")
        assert found == [{"paid": Decimal("2.50")}]
    finally:
        adapter.close()
