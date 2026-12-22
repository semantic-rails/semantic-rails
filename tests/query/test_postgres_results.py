"""PostgreSQL columns whose values are not plain scalars: JSON, network addresses and arrays.

The driver hands each over in an Arrow type of its own. JSON and network addresses come back as
the text PostgreSQL casts them to. Any other such type is refused by name, never returned as text the
engine made up. The first tests give the adapter Arrow batches built by hand; the last ones ask
a warehouse. Each test's name holds "postgres", since CI allows a skip only by that name."""

from __future__ import annotations

import csv
from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_rails import CallerView, _connection, export, profile, query, values
from semantic_rails.db_parts import adbc
from semantic_rails.dialects import dialect_for_warehouse
from semantic_rails.errors import SemanticLayerError

JSON_TEXT = '{"size": 1.10, "tags": ["a", null]}'
AS_TEXT = "cast(<column>, 'varchar')"


@pytest.fixture
def pa():
    return pytest.importorskip("pyarrow")


def opaque(pa, name, stored):
    return pa.opaque(pa.binary() if stored is None else stored, name, "PostgreSQL")


def batch(pa, **columns):
    """One batch of columns, each (Arrow type, values as the driver stores them)."""
    arrays, fields = [], []
    for name, (kind, stored) in columns.items():
        if isinstance(kind, pa.BaseExtensionType):
            array = pa.ExtensionArray.from_storage(kind, pa.array(stored, type=kind.storage_type))
        else:
            array = pa.array(stored, type=kind)
        arrays.append(array)
        fields.append(pa.field(name, kind))
    return pa.record_batch(arrays, schema=pa.schema(fields))


def cursor_of(pa, found):
    cursor = Mock(fetchone=lambda: (None,))  # no table holds a type returned as an integer
    cursor.fetch_record_batch.side_effect = lambda: pa.RecordBatchReader.from_batches(
        found.schema, [found]
    )
    return cursor


def read(pa, **columns):
    return adbc.AdbcAdapter._rows(cursor_of(pa, batch(pa, **columns)), None, "UTC")


def test_postgres_json_is_its_own_text(pa):
    """json and jsonb both arrive as Arrow's JSON type over the text: nothing is parsed, so a
    number keeps its digits; a JSON null is the text null and a missing value stays missing."""
    stored = [JSON_TEXT, "12345678901234567890.10", "null", '"é"', None]
    assert [row["doc"] for row in read(pa, doc=(pa.json_(), stored))] == stored


@pytest.mark.parametrize(
    ("kind", "stored", "text"),
    [
        ("inet", "02 20 00 04 0a000001", "10.0.0.1/32"),
        ("inet", "02 18 00 04 0a000001", "10.0.0.1/24"),
        ("cidr", "02 08 01 04 0a000000", "10.0.0.0/8"),
        ("cidr", "02 20 01 04 0a000001", "10.0.0.1/32"),
        ("inet", "03 80 00 10 20010db8000000000000000000000001", "2001:db8::1/128"),
        ("cidr", "03 20 01 10 20010db8000000000000000000000000", "2001:db8::/32"),
        ("inet", "03 80 00 10 00000000000000000000000000000001", "::1/128"),
        ("inet", "03 00 00 10 00000000000000000000000000000000", "::/0"),
        ("inet", "03 80 00 10 00000000000000000000ffff01020304", "::ffff:1.2.3.4/128"),
        ("inet", "03 18 00 10 00000000000000000000000004030201", "::4.3.2.1/24"),
        ("macaddr", "08002b010203", "08:00:2b:01:02:03"),
        ("macaddr8", "08002bfffe010203", "08:00:2b:ff:fe:01:02:03"),
    ],
)
def test_postgres_network_values_are_their_text(pa, kind, stored, text):
    rows = read(pa, address=(opaque(pa, kind, None), [bytes.fromhex(stored), None]))
    assert [row["address"] for row in rows] == [text, None]


@pytest.mark.parametrize(
    ("kind", "stored"),
    [
        ("inet", "0a000001"),  # an address alone
        ("inet", "02 21 00 04 0a000001"),  # 33 bits of 32
        ("inet", "03 20 00 04 0a000001"),  # four bytes called IPv6
        ("cidr", "02 08 01 04 0a00"),
        ("macaddr", "08002bfffe010203"),
        ("macaddr8", "08002b010203"),
        ("inet", ""),
    ],
)
def test_postgres_network_bytes_of_another_form_are_refused(pa, kind, stored):
    with pytest.raises(SemanticLayerError) as refused:
        read(pa, address=(opaque(pa, kind, None), [bytes.fromhex(stored)]))
    assert refused.value.code == "RESULT_VALUE_UNSUPPORTED" and kind in str(refused.value)


@pytest.mark.parametrize(
    ("kind", "named"),
    [
        (lambda pa: pa.list_(pa.int32()), "a PostgreSQL array type"),
        (lambda pa: pa.list_(opaque(pa, "numeric", pa.string())), "a PostgreSQL array type"),
        (lambda pa: pa.list_(pa.json_()), "a PostgreSQL array type"),
        (lambda pa: pa.struct([("a", pa.int32())]), "a PostgreSQL composite type"),
        (lambda pa: opaque(pa, "unnamed<oid:3904>", None), "type the driver has no name for"),
        (lambda pa: opaque(pa, "tsvector", None), "the PostgreSQL type tsvector"),
        # the same names from elsewhere, or over another storage, are not the types known here
        (lambda pa: opaque(pa, "inet", pa.string()), "the PostgreSQL type inet"),
        (lambda pa: pa.opaque(pa.binary(), "inet", "Other"), "Arrow extension<arrow.opaque"),
        (lambda pa: pa.json_(pa.large_string()), "Arrow extension<arrow.json"),
    ],
)
def test_postgres_refuses_other_types_by_name(pa, kind, named):
    """Refused from the schema, so also with no row, and the sentence says what to write."""
    schema = pa.schema([pa.field("short", kind(pa))])
    cursor = Mock()
    cursor.fetch_record_batch.return_value = pa.RecordBatchReader.from_batches(schema, [])
    with pytest.raises(SemanticLayerError) as refused:
        adbc.AdbcAdapter._rows(cursor, None, "UTC", names={"short": "device.long_name"})
    message = str(refused.value)
    assert refused.value.code == "RESULT_TYPE_UNSUPPORTED"
    assert "'device.long_name'" in message and named in message and AS_TEXT in message


def test_postgres_scalars_are_read_as_before(pa):
    row = read(
        pa,
        amount=(opaque(pa, "numeric", pa.string()), ["1.10"]),
        note=(pa.string(), ['{"a": 1}']),
        raw=(pa.binary(), [b"\x01"]),
        n=(pa.int64(), [7]),
    )[0]
    assert row == {"amount": Decimal("1.10"), "note": '{"a": 1}', "raw": b"\x01", "n": 7}


# ---------------------------------------------------------------- through the public functions


@pytest.fixture
def answers(pa, shop_for, tmp_path, monkeypatch):
    """The shop on PostgreSQL, its warehouse a driver that answers every statement with the
    batch given, or raises the error given."""

    def on(answer):
        cursor = Mock(adbc_statement=Mock())
        if isinstance(answer, Exception):
            cursor.execute.side_effect = answer
        else:
            cursor = cursor_of(pa, answer)
        adapter = adbc.AdbcAdapter()
        connection = SimpleNamespace(cursor=lambda: nullcontext(cursor), close=lambda: None)
        monkeypatch.setattr(adapter, "_connection", lambda: connection)
        monkeypatch.setattr(_connection, "open_adapter", lambda *a, **kw: adapter)
        return shop_for(tmp_path / "package", "postgres", "shop")

    return on


OPTIONS = {"host": "unused", "user": "reader"}


@pytest.mark.parametrize("form", ["csv", "parquet"])
def test_postgres_json_and_address_export(pa, answers, tmp_path, form):
    address = [bytes.fromhex("02 18 00 04 0a000001"), None]
    package = answers(
        batch(
            pa,
            **{
                "region.name": (pa.json_(), [JSON_TEXT, None]),
                "customer.tier": (opaque(pa, "inet", None), address),
            },
        )
    )
    path = tmp_path / f"out.{form}"
    call = {"by": ["region.name", "customer.tier"]}
    report = export(package, call, path, connection=OPTIONS)
    assert report.verdict == "defined", report.message
    assert report.preview == [[JSON_TEXT, "10.0.0.1/24"], [None, None]]
    assert [c.type for c in report.columns] == ["string", "string"]
    if form == "parquet":
        table = pytest.importorskip("pyarrow.parquet").read_table(path)
        assert table.schema.types == [pa.string(), pa.string()]
        assert table.to_pylist()[0] == {"region.name": JSON_TEXT, "customer.tier": "10.0.0.1/24"}
    else:
        assert "10.0.0.1/24" in path.read_text()


def test_postgres_json_values_page(pa, answers):
    package = answers(
        batch(
            pa,
            value=(pa.json_(), [JSON_TEXT]),
            count=(pa.int64(), [2]),
            total=(pa.int64(), [1]),
        )
    )
    page = values(package, "region.name", connection=OPTIONS)
    assert page.warehouse_error is None
    assert [(v.value, v.count) for v in page.values] == [(JSON_TEXT, 2)]


def test_postgres_refusal_reaches_the_caller_unless_withheld(pa, answers):
    package = answers(batch(pa, **{"region.name": (pa.list_(pa.string()), [["a"]])}))
    call = {"by": ["region.name"]}
    shown = query(package, call, connection=OPTIONS)
    assert (shown.verdict, shown.rows) == ("failed", None)
    assert "'region.name' has a PostgreSQL array type" in shown.warehouse_error.message
    assert AS_TEXT in shown.warehouse_error.message
    kept = query(package, call, caller_view=CallerView(sees_sql=False), connection=OPTIONS)
    assert kept.verdict == "failed" and kept.warehouse_error.message is None


def test_postgres_json_without_equality_says_what_to_write(answers):
    class DriverError(Exception):
        sqlstate = "42883"

    words = "ERROR:  could not identify an equality operator for type {}\nLINE 3: ..."
    call = {"by": ["region.name"]}
    refused = query(answers(DriverError(words.format("json"))), call, connection=OPTIONS)
    assert refused.verdict == "failed"
    assert "type json, which has no equality" in refused.warehouse_error.message
    assert AS_TEXT in refused.warehouse_error.message
    # any other type's error stays the warehouse's own
    other = query(answers(DriverError(words.format("point"))), call, connection=OPTIONS)
    assert other.warehouse_error.message == words.format("point")


# ---------------------------------------------------------------- on a warehouse
# The warehouses with these column types: a test on any other is not collected, never skipped.
json_warehouses = pytest.mark.parametrize(
    "verifier_warehouse", ["duckdb", "postgres"], indirect=True
)
only_postgres = pytest.mark.parametrize("live_warehouse", ["postgres"], indirect=True)

DEVICES = """table: devices
keys: {id: primary device}
derived: {plain_text: "cast(plain, 'varchar')", ports_text: "cast(ports, 'varchar')"}
dimensions: [doc, plain, plain_text, ports, ports_text, site]
measures: {devices: count()}
"""


@pytest.fixture(scope="module")
def device_package(verifier_warehouse):
    return built_devices(verifier_warehouse)


@pytest.fixture(scope="module")
def device_live(live_warehouse):
    return built_devices(live_warehouse)


def built_devices(wh):
    doc = "jsonb" if wh.name == "postgres" else "json"
    wh.run(
        f"CREATE TABLE {wh.schema}.devices (id integer, doc {doc}, plain json, "
        "ports integer[], site text)"
    )
    rows = (
        f"(1, '{JSON_TEXT}', '{{\"b\":  2.50}}', ARRAY[80, 443], 'x')",
        f"(2, '{JSON_TEXT}', '[1]', ARRAY[22], 'x')",
        "(3, NULL, NULL, NULL, 'y')",
    )
    wh.run(f"INSERT INTO {wh.schema}.devices VALUES {', '.join(rows)}")
    return wh.build(graph="entities: [device]", models={"devices": DEVICES}, tables={})


@json_warehouses
def test_json_column_is_its_text(verifier_warehouse, device_package, tmp_path):
    options = dict(connection=verifier_warehouse.connection)
    listed = query(device_package, {"by": ["device", "device.doc"]}, **options)
    assert listed.verdict == "defined", (listed.message, listed.warehouse_error)
    assert listed.rows == [[1, JSON_TEXT], [2, JSON_TEXT], [3, None]]
    assert [c.type for c in listed.columns] == ["integer", "string"]
    grouped = query(device_package, {"metrics": ["devices"], "by": ["device.doc"]}, **options)
    assert sorted(grouped.rows, key=str) == sorted([[JSON_TEXT, 2], [None, 1]], key=str)
    assert grouped.column_summaries["device.doc"].values == 1
    page = values(device_package, "device.doc", **options)
    assert [(v.value, v.count) for v in page.values] == [(JSON_TEXT, 2)], page.warehouse_error
    path = tmp_path / "devices.csv"
    report = export(device_package, {"by": ["device", "device.doc"]}, path, **options)
    assert report.verdict == "defined", report.message
    assert report.preview == listed.rows
    view = CallerView(hidden_names=frozenset(["site"]), sees_sql=False)
    seen = query(device_package, {"by": ["device.doc"]}, caller_view=view, **options)
    assert seen.verdict == "defined" and [JSON_TEXT] in seen.rows
    assert "doc" in profile(device_package, "devices", **options).not_profiled


@json_warehouses
def test_a_search_reads_the_text_of_a_json_column(verifier_warehouse, device_package):
    """A search folds case by PostgreSQL's ICU collation: a server built without ICU refuses every
    search, on a text column too."""
    options = dict(connection=verifier_warehouse.connection)
    for word in ("size", "SIZE", '"tags": ["a"', "1.10"):
        page = values(device_package, "device.doc", search=word, **options)
        assert [(v.value, v.count) for v in page.values] == [(JSON_TEXT, 2)], page.warehouse_error
    assert values(device_package, "device.doc", search="absent", **options).total == 0


@json_warehouses
def test_columns_cast_to_text(verifier_warehouse, device_package):
    """What the refusal says to write: a derived column cast to text."""
    options = dict(connection=verifier_warehouse.connection)
    listed = query(device_package, {"by": ["device", "device.plain_text"]}, **options)
    assert listed.rows == [[1, '{"b":  2.50}'], [2, "[1]"], [3, None]], listed.warehouse_error
    ports = query(device_package, {"by": ["device", "device.ports_text"]}, **options)
    assert ports.verdict == "defined", ports.warehouse_error
    if verifier_warehouse.name == "postgres":
        assert ports.rows == [[1, "{80,443}"], [2, "{22}"], [3, None]]


@pytest.fixture(scope="module")
def postgres_addresses(live_warehouse):
    wh = live_warehouse
    wh.run(
        f"CREATE TABLE {wh.schema}.hosts "
        "(id integer, address inet, block cidr, mac macaddr, mac8 macaddr8, plain json, ports int[])"
    )
    addresses = (
        "10.0.0.1",
        "10.0.0.1/24",
        "2001:db8::1",
        "::1",
        "::",
        "::ffff:1.2.3.4",
        "::4.3.2.1/24",
        "::5",
        "1:0:0:2::3",
        "2001:db8:0:1:1:1:1:1",
        "fe80::1/64",
    )
    rows = ", ".join(
        f"({i}, '{a}', network('{a}'::inet), '08:00:2b:01:02:03', '08:00:2b:01:02:03:04:05', "
        f"'{{}}', '{{1,2}}')"
        for i, a in enumerate(addresses)
    )
    wh.run(f"INSERT INTO {wh.schema}.hosts VALUES {rows}, (99, NULL, NULL, NULL, NULL, NULL, NULL)")
    return wh.build(
        graph="entities: [host]",
        models={
            "hosts": "table: hosts\nkeys: {id: primary host}\n"
            "derived: {address_text: \"cast(address, 'varchar')\"}\n"
            "dimensions: [address, address_text, block, mac, mac8, plain, ports]\n"
            "measures: {hosts: count()}\n"
        },
        tables={},
    )


ADDRESSES = ("address", "block", "mac", "mac8")


@pytest.fixture
def cast_rows(live_warehouse):
    """Each row's id and its addresses as PostgreSQL casts them to text."""
    texts = ", ".join(f"{name}::text" for name in ADDRESSES)
    return [
        list(row)
        for row in live_warehouse.run(
            f"SELECT id, {texts} FROM {live_warehouse.schema}.hosts ORDER BY id"
        )
    ]


@only_postgres
def test_postgres_addresses_are_the_text_of_their_cast(
    live_warehouse, postgres_addresses, cast_rows, tmp_path
):
    """One text everywhere: a query, `values`, both files, and a column cast to text."""
    options = dict(connection=live_warehouse.connection)
    call = {"by": ["host", *(f"host.{name}" for name in ADDRESSES)]}
    result = query(postgres_addresses, call, **options)
    assert result.verdict == "defined", (result.message, result.warehouse_error)
    assert result.rows == cast_rows and result.rows[0][1] == "10.0.0.1/32"
    derived = query(postgres_addresses, {"by": ["host", "host.address_text"]}, **options)
    assert derived.rows == [row[:2] for row in cast_rows]
    for place, name in enumerate(ADDRESSES, 1):
        page = values(postgres_addresses, f"host.{name}", limit=50, **options)
        assert page.warehouse_error is None
        listed = {(v.value, v.count) for v in page.values}
        held = [row[place] for row in cast_rows if row[place] is not None]
        assert listed == {(text, held.count(text)) for text in held}
    for form in ("csv", "parquet"):
        report = export(postgres_addresses, call, tmp_path / f"hosts.{form}", **options)
        assert report.verdict == "defined", report.message
        assert report.preview == cast_rows[: len(report.preview)]
        assert [c.type for c in report.columns][1:] == ["string"] * 4
    table = pytest.importorskip("pyarrow.parquet").read_table(tmp_path / "hosts.parquet")
    assert [list(row.values()) for row in table.to_pylist()] == cast_rows
    with (tmp_path / "hosts.csv").open(newline="") as file:
        assert [row[1] for row in csv.reader(file)][1:] == [row[1] or "" for row in cast_rows]


@only_postgres
def test_postgres_finds_an_address_by_the_text_it_shows(
    live_warehouse, postgres_addresses, cast_rows
):
    def found(condition):
        call = {"by": ["host"], "where": [condition]}
        result = query(postgres_addresses, call, connection=live_warehouse.connection)
        assert result.verdict == "defined", (condition, result.warehouse_error)
        return [row[0] for row in result.rows]

    for number, *texts in cast_rows[:-1]:
        for name, text in zip(ADDRESSES, texts, strict=True):
            same = [row[0] for row in cast_rows if text in row[1:]]
            assert number in found(f"host.{name} = '{text}'")
            assert set(found(f"host.{name} in ('{text}')")) <= set(same)
        assert found(f"host.address_text = '{texts[0]}'") == [number]
    # PostgreSQL reads an address without its length as the same single address
    assert found("host.address = '10.0.0.1'") == found("host.address = '10.0.0.1/32'") == [0]


@only_postgres
def test_postgres_summaries_of_these_columns_are_the_warehouses(
    live_warehouse, postgres_addresses, device_live
):
    """A page that holds every row is summarised here, a shorter one by the server."""
    for package, name, entity in (
        (postgres_addresses, "address", "host"),
        (postgres_addresses, "block", "host"),
        (device_live, "doc", "device"),
    ):
        call = {"by": [f"{entity}.{name}"]}
        options = dict(connection=live_warehouse.connection)
        page = query(package, {**call, "limit": 50}, **options)
        asked = query(package, {**call, "limit": 1}, **options)
        assert "column_summaries" not in [s.for_ for s in page.sql_also]
        assert "column_summaries" in [s.for_ for s in asked.sql_also]
        assert page.not_measured == asked.not_measured == []
        assert page.column_summaries == asked.column_summaries
        assert page.rows_total == asked.rows_total


@only_postgres
def test_postgres_json_text_is_the_servers(live_warehouse):
    """Digits, spaces, letters and the JSON null, as PostgreSQL casts each document to text."""
    wh = live_warehouse
    documents = (
        "null",
        "12345678901234567890.10",
        "1e2",
        '"é \\u0001 \\" "',
        "[]",
        ' {"b":1,"a":2} ',
    )
    wh.run(f"CREATE TABLE {wh.schema}.notes (id integer, doc jsonb)")
    rows = ", ".join(f"({i}, '{text}')" for i, text in enumerate(documents))
    wh.run(f"INSERT INTO {wh.schema}.notes VALUES {rows}, (99, NULL)")
    package = wh.build(
        graph="entities: [note]",
        models={"notes": "table: notes\nkeys: {id: primary note}\ndimensions: [doc]\n"},
        tables={},
    )
    result = query(package, {"by": ["note", "note.doc"]}, connection=wh.connection)
    held = wh.run(f"SELECT id, doc::text FROM {wh.schema}.notes ORDER BY id")
    assert result.rows == [list(row) for row in held], result.warehouse_error


# Longer with its entity than the 63 bytes PostgreSQL keeps of a column's name.
LONG = "a_column_whose_name_is_as_long_as_postgres_lets_a_name_be_here"
REFUSED_TYPES = {
    LONG: ("int[]", "'{1,2}'", "a PostgreSQL array type"),
    "nets": ("inet[]", "'{10.0.0.1}'", "a PostgreSQL array type"),
    "span": ("int4range", "'[1,5)'", "a PostgreSQL type the driver has no name for"),
    "words": ("tsvector", "'a b'", "the PostgreSQL type tsvector"),
    "at": ("timetz", "'10:00+00'", "the PostgreSQL type timetz"),
    "spot": ("spot", "'(1,2)'", "a PostgreSQL composite type"),
    "plain": ("json", "'{}'", "type json, which has no equality"),
}


@only_postgres
def test_postgres_gives_back_a_name_longer_than_it_can_hold(live_warehouse, tmp_path):
    wh = live_warehouse
    package = wh.build(
        graph="entities: [thing]",
        models={"long": f"table: long\nkeys: {{id: primary thing}}\ndimensions: [{LONG}]\n"},
        tables={"long": ([("id", "int"), (LONG, "text")], [(1, "x")])},
    )
    call, names = {"by": ["thing", f"thing.{LONG}"]}, ["thing", f"thing.{LONG}"]

    embedder = adbc.AdbcAdapter({key: str(value) for key, value in wh.connection.items()})
    prepared = dialect_for_warehouse("postgres").prepare_query
    executor = SimpleNamespace(
        execute=lambda sql, params=(): embedder.query_prepared(prepared(sql))
    )
    try:
        for connection in (wh.connection, executor):
            result = query(package, call, connection=connection)
            assert result.rows == [[1, "x"]], result.warehouse_error
            assert [c.name for c in result.columns] == names
    finally:
        embedder.close()
    export(package, call, tmp_path / "long.csv", connection=wh.connection)
    assert (tmp_path / "long.csv").read_text().splitlines()[0] == ",".join(names)


@only_postgres
def test_postgres_names_each_type_it_cannot_return_and_what_to_write(live_warehouse):
    """And what it says to write, a derived column cast to text, answers with the server's text."""
    wh = live_warehouse
    wh.run(f"CREATE TYPE {wh.schema}.spot AS (x integer, y integer)")
    kinds = {name: kind for name, (kind, _, _) in REFUSED_TYPES.items()}
    kinds["spot"] = f"{wh.schema}.spot"
    columns = ", ".join(f"{name} {kind}" for name, kind in kinds.items())
    wh.run(f"CREATE TABLE {wh.schema}.odd (id integer, {columns})")
    held = ", ".join(value for _, value, _ in REFUSED_TYPES.values())
    wh.run(f"INSERT INTO {wh.schema}.odd VALUES (1, {held})")
    derived = "".join(
        f"  text_{i}: \"cast({name}, 'varchar')\"\n" for i, name in enumerate(REFUSED_TYPES)
    )
    package = wh.build(
        graph="entities: [thing]",
        models={
            "odd": f"table: odd\nkeys: {{id: primary thing}}\nderived:\n{derived}"
            f"dimensions: [{', '.join(REFUSED_TYPES)}, "
            f"{', '.join(f'text_{i}' for i in range(len(REFUSED_TYPES)))}]\n"
        },
        tables={},
    )
    options = dict(connection=wh.connection)
    kept = CallerView(sees_sql=False)
    for place, (name, (_, _, words)) in enumerate(REFUSED_TYPES.items()):
        call = {"by": ["thing", f"thing.{name}"]}
        shown = query(package, call, **options)
        assert (shown.verdict, shown.rows) == ("failed", None), name
        assert words in shown.warehouse_error.message and AS_TEXT in shown.warehouse_error.message
        if name != "plain":  # refused by the server, which names the type and not the column
            assert f"'thing.{name}'" in shown.warehouse_error.message
        withheld = query(package, call, caller_view=kept, **options)
        assert withheld.verdict == "failed" and withheld.warehouse_error.message is None
        ((text,),) = wh.run(f"SELECT {name}::text FROM {wh.schema}.odd")
        written = query(package, {"by": ["thing", f"thing.text_{place}"]}, **options)
        assert written.rows == [[1, text]], (name, written.warehouse_error)
