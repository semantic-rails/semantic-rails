"""A label shared by two accounts still identifies two separate rows in a governed dataset."""

import datetime as dt
import hashlib

import duckdb
import pytest

from semantic_rails import ArgumentInvalid, CallerView, ExportReport, RowCondition, export, query
from semantic_rails.dialects import supported_warehouses

GRAPH = "entities: [account]\n"
MODELS = {
    "accounts": """table: accounts
keys: {id: primary account}
dimensions: [label]
measures:
  balance: sum(amount)
"""
}
TABLES = {
    "accounts": (
        [("id", "int"), ("label", "text"), ("amount", "int")],
        [(1, "Twin", 9), (2, "Twin", 9), (3, "First", 15), (4, "Last", 3)],
    )
}
CALL = {
    "metrics": ["balance"],
    "by": ["account", "label"],
    "show": ["balance", "label"],
    "order": ["account desc"],
}
ROWS = [[3, "Last"], [15, "First"], [9, "Twin"], [9, "Twin"]]


@pytest.fixture(scope="module")
def accounts(verifier_warehouse):
    return verifier_warehouse, verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


def test_show_identity_groups(accounts):
    warehouse, package = accounts
    result = query(package, CALL, connection=warehouse.connection)
    expected = warehouse.run(
        f"SELECT sum(amount), label FROM {warehouse.schema}.accounts "
        "GROUP BY id, label ORDER BY id DESC"
    )
    assert result.rows == [list(row) for row in expected] == ROWS
    assert [col.name for col in result.columns] == CALL["show"]


def test_tied_winners_with_parent(accounts):
    warehouse, package = accounts
    result = query(
        package,
        {
            **CALL,
            "metrics": ["balance", {"total": "at(balance)"}, {"r": "rank(balance desc)"}],
            "having": ["balance < 15", "r = 1"],
            "show": ["label", "total"],
        },
        connection=warehouse.connection,
    )
    assert result.verdict == "composed", result.message
    assert result.rows == [["Twin", 36], ["Twin", 36]]


def test_stream_csv_receipt(accounts, tmp_path):
    warehouse, package = accounts
    target = tmp_path / "accounts.csv"
    report = export(package, CALL, target, connection=warehouse.connection, row_chunk_size=1)
    assert isinstance(report, ExportReport)
    data = b"balance,label\r\n3,Last\r\n15,First\r\n9,Twin\r\n9,Twin\r\n"
    assert target.read_bytes() == data
    assert (report.rows, report.bytes, report.sha256) == (
        4,
        len(data),
        hashlib.sha256(data).hexdigest(),
    )
    assert report.package_revision == package.revision
    assert [col.name for col in report.columns] == CALL["show"]
    assert all(col.type for col in report.columns)
    assert report.preview == ROWS

    empty = export(
        package, {**CALL, "where": ["account > 4"]}, target, connection=warehouse.connection
    )
    assert empty.verdict == "defined", empty.message
    assert empty.rows == 0 and empty.preview == []
    assert target.read_bytes() == b"balance,label\r\n"
    assert empty.columns == report.columns


def test_export_offset_without_limit(accounts, tmp_path):
    """Every row after the offset, with no row cap written by the caller."""
    warehouse, package = accounts
    target = tmp_path / "rest.csv"
    report = export(package, {**CALL, "offset": 1}, target, connection=warehouse.connection)
    assert report.verdict == "defined", report.message
    assert (report.rows, report.preview) == (3, ROWS[1:])
    assert target.read_bytes() == b"balance,label\r\n15,First\r\n9,Twin\r\n9,Twin\r\n"


@pytest.mark.parametrize(("limit", "cap", "expected"), [(None, None, 65), (7, 4, 4), (2, 6, 2)])
@pytest.mark.parametrize("fmt", ["parquet", "csv"])
def test_export_row_bounds_and_native_parquet(duckdb_built, tmp_path, limit, cap, expected, fmt):
    table = (TABLES["accounts"][0], [(i, "Twin", 1) for i in range(1, 68)])
    built = duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables={"accounts": table})
    call = {
        "by": ["account", "label"],
        "distinct": False,
        "order": ["account"],
        "show": ["account"],
    }
    if limit:
        call["limit"] = limit
    view = CallerView(
        sees_sql=False, row_conditions={"account": RowCondition(where="id > :n", params={"n": 2})}
    )
    out = tmp_path / "owner's files"
    out.mkdir()
    target = out / f"features.{fmt}"
    report = export(
        built.package,
        call,
        target,
        connection=built.connection,
        max_rows=cap,
        caller_view=view,
        row_chunk_size=3,
    )
    assert report.verdict == "defined", report.message
    assert report.rows == expected
    assert "sql" not in report.model_dump(mode="json")
    assert report.preview == [[i] for i in range(3, 3 + min(5, expected))]
    assert report.sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
    if fmt == "parquet":
        with duckdb.connect() as db:
            assert db.execute("SELECT * FROM read_parquet(?)", [str(target)]).fetchall() == [
                (i,) for i in range(3, 3 + expected)
            ]
    else:
        assert target.read_text().splitlines() == ["account", *map(str, range(3, 3 + expected))]


def test_native_parquet_keeps_an_integer_sum_exact(duckdb_built, tmp_path):
    big = 2**53 + 1  # no DOUBLE holds it, or twice it
    columns = [*TABLES["accounts"][0][:2], ("amount", "bigint")]
    tables = {"accounts": (columns, [(1, "Twin", big), (2, "Twin", big)])}
    built = duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables=tables)
    call = {"metrics": ["balance"], "by": ["label"]}
    target = tmp_path / "sum.parquet"
    report = export(built.package, call, target, connection=built.connection)
    assert report.verdict == "defined", report.message
    with duckdb.connect() as db:
        written = db.execute("SELECT * FROM read_parquet(?)", [str(target)]).fetchall()
    assert written == [("Twin", 2 * big)]
    assert query(built.package, call, connection=built.connection).rows == [list(written[0])]


@pytest.mark.parametrize(
    ("call", "view", "verdict"),
    [
        ({"by": ["customer"], "dry_run": True}, None, "defined"),
        ({"by": ["customer"], "show": []}, None, "invalid_request"),
        (
            {"by": ["customer.tier"]},
            CallerView(hidden_names=frozenset({"customer.tier"})),
            "not_available",
        ),
    ],
)
def test_no_file_for_refusal_or_dry_run(shop, tmp_path, call, view, verdict):
    result = export(
        shop.package, call, tmp_path / "answer.csv", caller_view=view, connection=shop.connection
    )
    assert result.verdict == verdict
    assert list(tmp_path.iterdir()) == []


def test_export_failure_preserves_existing_target(shop, tmp_path, monkeypatch):
    import os

    target = tmp_path / "answer.csv"
    target.write_bytes(b"previous dataset")

    def disk_error(*args, **kwargs):
        raise OSError("disk error")

    monkeypatch.setattr(os, "replace", disk_error)
    try:
        report = export(shop.package, {"metrics": ["orders"]}, target, connection=shop.connection)
    except OSError:
        pass
    else:
        assert report.verdict == "failed"
    assert target.read_bytes() == b"previous dataset"
    assert list(tmp_path.iterdir()) == [target]


def test_parquet_preserves_nullable_types(verifier_warehouse, tmp_path):
    warehouse = verifier_warehouse
    package = warehouse.build(
        graph="entities: [sample]\n",
        models={
            "samples": "table: samples\nkeys: {id: primary sample}\ndimensions: [observed_on]\n"
        },
        tables={
            "samples": (
                [("id", "int"), ("observed_on", "date?")],
                [(1, None), (2, "2026-01-15"), (3, None)],
            )
        },
    )
    call = {"by": ["sample", "observed_on"], "show": ["observed_on"], "order": ["sample asc"]}
    for filters, expected in [
        ([], [(None,), (dt.date(2026, 1, 15),), (None,)]),
        (["sample > 3"], []),
    ]:
        target = tmp_path / "days.parquet"
        selected = {**call, "where": filters}
        answer = query(package, selected, connection=warehouse.connection)
        assert answer.verdict == "defined", (filters, answer.message, answer.warehouse_error)
        assert answer.rows_total == len(expected)
        result = export(
            package,
            selected,
            target,
            connection=warehouse.connection,
            row_chunk_size=1,
        )
        assert result.verdict == "defined", (filters, result.message)
        with duckdb.connect() as db:
            rows = db.execute("SELECT * FROM read_parquet(?)", [str(target)])
            assert str(rows.description[0][1]) == "DATE"
            assert rows.fetchall() == expected


def test_export_timeout_preserves_destination(shop, tmp_path):
    target = tmp_path / "features.csv"
    target.write_text("previous")
    report = export(
        shop.package, {"by": ["customer"]}, target, connection=shop.connection, timeout_s=0.000001
    )
    assert report.verdict == "failed" and report.path is None
    assert target.read_text() == "previous"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    "warehouse", [w for w in supported_warehouses() if w != "duckdb"], ids="offline-{}".format
)
def test_remote_parquet_without_arrow(shop_for, tmp_path, monkeypatch, warehouse):
    from semantic_rails import _export

    package = shop_for(tmp_path / "package", warehouse, "shop")

    def missing_arrow(name):
        assert name == "pyarrow"
        raise ImportError

    monkeypatch.setattr(_export, "import_module", missing_arrow)
    with pytest.raises(ArgumentInvalid, match='pyarrow.*format="csv"'):
        export(package, {"by": ["customer"]}, tmp_path / "answer.parquet")
    assert list(tmp_path.iterdir()) == [tmp_path / "package"]


@pytest.mark.parametrize("name", ["answer.xls", "missing/answer.csv", "."])
def test_invalid_format_or_folder_creates_no_output(shop, tmp_path, name):
    with pytest.raises(ArgumentInvalid):
        export(shop.package, {"metrics": ["orders"]}, tmp_path / name, format=None)
    assert list(tmp_path.iterdir()) == []
