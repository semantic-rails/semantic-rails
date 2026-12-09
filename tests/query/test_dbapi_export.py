"""Bounded cursor reads on the DB-API connectors, with only the driver connection replaced."""

import hashlib
import sys
from decimal import Decimal
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import Mock, call

import duckdb
import pytest

from semantic_rails import ArgumentInvalid, export
from semantic_rails import _connection_adapters as adapters

OPTIONS = {
    "athena": {},
    "databricks": {},
    "ducklake": {},
    "motherduck": {"database": "shop", "token_env": "UNUSED_TOKEN"},
    "snowflake": {
        "account_env": "UNUSED_ACCOUNT",
        "user_env": "UNUSED_USER",
        "authenticator": "externalbrowser",
    },
}


@pytest.mark.parametrize("warehouse", OPTIONS)
@pytest.mark.parametrize("fmt", ["csv", "parquet"])
def test_dbapi_export_fetches_in_chunks(shop_for, tmp_path, monkeypatch, warehouse, fmt):
    package = shop_for(tmp_path / "package", warehouse, "shop")
    cursor = Mock(spec=["execute", "fetchmany", "description", "close"])
    cursor.description = [("total", "DECIMAL"), ("day", "TIMESTAMP")]
    if warehouse == "snowflake":
        if find_spec("snowflake") is None:
            constants = SimpleNamespace(FIELD_ID_TO_NAME={0: "FIXED", 8: "TIMESTAMP_NTZ"})
            monkeypatch.setitem(sys.modules, "snowflake.connector.constants", constants)
        cursor.description = [
            ("TOTAL", 0, None, None, 12, 2, True),
            ("DAY", 8, None, None, None, 9, True),
        ]
    rows = [(Decimal("1.25"), None)] * 6
    cursor.fetchmany.side_effect = [rows[:2], rows[2:4], rows[4:], []]
    driver = Mock()
    driver.cursor.return_value = cursor

    def connect(adapter):
        assert adapter.engine == warehouse
        adapter._conn = driver

    monkeypatch.setattr(adapters, "_connect_now", connect)
    target = tmp_path / f"customers.{fmt}"
    options = dict(connection=OPTIONS[warehouse], row_chunk_size=2)
    listing = {
        "metrics": [{"total": "revenue"}],
        "time": {"grain": "day", "from": "2026-01", "to": "2026-02"},
        "show": ["total", "day"],
    }
    if fmt == "parquet" and find_spec("pyarrow") is None:
        with pytest.raises(ArgumentInvalid, match="pyarrow"):
            export(package, listing, target, **options)
        assert not target.exists()
        return
    report = export(package, listing, target, **options)
    assert report.verdict == "composed", report.message
    assert report.rows == 6 and report.preview == [["1.25", None]] * 5
    assert [c.name for c in report.columns] == ["total", "day"]
    assert report.sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
    assert cursor.fetchmany.call_args_list == [call(2)] * 4
    cursor.close.assert_called_once()
    driver.close.assert_called_once()
    if fmt == "csv":
        assert target.read_bytes() == b"total,day\r\n" + b"1.25,\r\n" * 6
        if warehouse == "snowflake":
            assert [c.type for c in report.columns] == ["NUMBER(12,2)", "TIMESTAMP_NTZ"]
    else:
        with duckdb.connect() as db:
            data = db.execute("SELECT * FROM read_parquet(?)", [str(target)])
            assert data.fetchall() == rows
            if warehouse == "snowflake":
                assert [str(c[1]) for c in data.description] == ["DECIMAL(12,2)", "TIMESTAMP_NS"]


def test_duckdb_native_copy_needs_no_arrow(shop, tmp_path, monkeypatch):
    original = duckdb.DuckDBPyConnection.execute
    statements = []

    def execute(connection, sql, *args, **kwargs):
        statements.append(sql)
        return original(connection, sql, *args, **kwargs)

    monkeypatch.setattr(duckdb.DuckDBPyConnection, "execute", execute)
    monkeypatch.setattr("semantic_rails._export.import_module", Mock(side_effect=AssertionError))
    result = export(
        shop.package, {"by": ["customer"]}, tmp_path / "ids.parquet", connection=shop.connection
    )
    assert result.verdict == "defined" and result.rows > 0, result.message
    copies = [sql for sql in statements if sql.startswith("COPY (")]
    assert len(copies) == 1 and copies[0].endswith("(FORMAT PARQUET)")
