"""Exercise native adapter streaming and binding without warehouse credentials or drivers."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_rails import CallerView, RowCondition, _connection, export
from semantic_rails.db_parts import adbc
from semantic_rails.db_parts.clickhouse import ClickHouseAdapter

VALUES = (4219, 4220, 4221, 4222, 4223)


def write_customers(adapter, options, shop_for, tmp_path, monkeypatch):
    monkeypatch.setattr(_connection, "open_adapter", lambda *a, **kw: adapter)
    # the type of the column that the view compares with its value is read first, by itself
    exported = adapter.query_prepared

    def sent(*args, limits=None, **options):
        if "export_sink" in (limits or {}):
            return exported(*args, limits=limits, **options)
        return [{"takes0": "BIGINT"}]

    monkeypatch.setattr(adapter, "query_prepared", sent)
    package = shop_for(tmp_path / "package", adapter.engine, "shop")
    target = tmp_path / "customers.csv"
    predicate = RowCondition(where="customer_id > :n", params={"n": 4218})
    view = CallerView(row_conditions={"customer": predicate})
    call = {"by": ["customer"]}
    report = export(package, call, target, caller_view=view, connection=options, row_chunk_size=2)
    assert report.verdict == "defined", report.message
    assert target.read_text().splitlines() == ["customer", *map(str, VALUES)]


class Batch:
    schema = [SimpleNamespace(name="customer", type="int64")]

    def __init__(self, values):
        self.values = values
        self.num_rows = len(values)

    def slice(self, start, count):
        assert count == 2
        return Batch(self.values[start : start + count])

    def to_pylist(self):
        assert self.num_rows <= 2
        return [{"customer": n} for n in self.values]


@pytest.mark.parametrize(
    "profile,slot,options",
    [
        (adbc.POSTGRES_PROFILE, "$1", {"host": "unused", "user": "reader"}),
        (adbc.SNOWFLAKE_PROFILE, "?", {"account": "unused", "user": "reader"}),
    ],
)
def test_adbc_export_batches(profile, slot, options, shop_for, tmp_path, monkeypatch):
    class Reader(list):
        schema = Batch.schema

    # Only the scalar type predicates run in this CSV export. No Arrow import is needed.
    types = SimpleNamespace(
        is_integer=lambda t: t == "int64", is_timestamp=lambda t: False, is_time64=lambda t: False
    )
    arrow = SimpleNamespace(OpaqueType=(), types=types, time64=lambda unit: "time64")
    monkeypatch.setattr(adbc, "import_driver", lambda *a, **kw: arrow)
    cursor = Mock(fetchone=lambda: (None,))
    cursor.fetch_record_batch.return_value = nullcontext(Reader([Batch(VALUES)]))
    adapter = adbc.AdbcAdapter(profile=profile)
    connection = SimpleNamespace(cursor=lambda: nullcontext(cursor))
    monkeypatch.setattr(adapter, "_connection", lambda: connection)
    write_customers(adapter, options, shop_for, tmp_path, monkeypatch)
    # The session first gets the call's zone. PostgreSQL is asked in the same statement which
    # tables hold a type its driver returns as an integer.
    (settings, *_), (sql, bound) = [call.args for call in cursor.execute.call_args_list]
    assert "TIMEZONE" in settings
    assert (adbc._INTEGER_TABLES in settings) == (profile is adbc.POSTGRES_PROFILE)
    assert slot in sql and "4218" not in sql and bound == (4218,)
    cursor.fetch_record_batch.assert_called_once_with()


def test_clickhouse_export_streams_bound_blocks(shop_for, tmp_path, monkeypatch):
    blocks = [[(v,) for v in VALUES[i : i + 2]] for i in range(0, len(VALUES), 2)]
    stream = nullcontext(blocks)
    stream.source = SimpleNamespace(
        column_names=["customer"], column_types=[SimpleNamespace(name="UInt64")]
    )
    client = Mock(
        timeout=SimpleNamespace(connect_timeout=1, read_timeout=5), form_encode_query_params=False
    )

    def row_blocks(sql, *, parameters, settings):
        assert client.form_encode_query_params and parameters == {"sr_p0": 4218}
        assert "{sr_p0:Int64}" in sql and "4218" not in sql
        assert settings["max_block_size"] == 2
        return stream

    client.query_row_block_stream.side_effect = row_blocks
    adapter = ClickHouseAdapter()
    monkeypatch.setattr(adapter, "_client_handle", lambda: client)
    write_customers(adapter, {"host": "unused"}, shop_for, tmp_path, monkeypatch)
    assert not client.form_encode_query_params
