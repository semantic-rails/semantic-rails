"""Native ClickHouse execution sends typed policy values in request form fields."""

from types import SimpleNamespace
from typing import NamedTuple

import pytest

from semantic_rails._connection_adapters import binds_parameters
from semantic_rails._warehouse_errors import warehouse_code
from semantic_rails.db_parts.clickhouse import ClickHouseAdapter, _query_in_parts
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery


class Timeout(NamedTuple):
    connect: int
    read: int

    @property
    def connect_timeout(self):
        return self.connect

    @property
    def read_timeout(self):
        return self.read


class RecordingClient:
    def __init__(self):
        self.timeout = Timeout(4, 3)
        self.form_encode_query_params = False
        self.calls = []
        self.failure = None

    def query(self, sql, *, settings, parameters=None):
        self.calls.append((sql, parameters, settings, self.form_encode_query_params, self.timeout))
        if self.failure is not None:
            raise self.failure
        return SimpleNamespace(column_names=["result"], result_rows=[(3,), (5,)])


@pytest.fixture
def adapter():
    client = RecordingClient()
    adapter = ClickHouseAdapter()
    adapter._client = client
    return adapter, client


def test_native_slots_bind_in_order_and_restore_timeout_and_transport(adapter):
    adapter, client = adapter
    original = client.timeout
    slots = (
        ParameterSlot("regions", "string", 0),
        ParameterSlot("regions", "string", 1),
        ParameterSlot("member", "integer"),
        ParameterSlot("verified", "boolean"),
        ParameterSlot("user", "uuid"),
    )
    source = """SELECT '?' AS "?", `?`, 'a''?b', ?, ?, ?, ?, ? /* ? */ -- ?"""
    query = PreparedQuery(source, column_mapping=(("result", "total"),), parameters=slots)
    uuid = "F57B33BC-5E9B-4823-AB49-B4386DC1DE92"
    values = ("team's west", "south?sector", 237, True, uuid)
    rows = adapter.query_prepared(
        query, parameters=values, limits={"statement_timeout_ms": 1900, "max_rows": 1}
    )
    [(sql, bound, settings, form, timeout)] = client.calls
    assert binds_parameters("clickhouse") and adapter.supports_parameters
    assert (
        sql
        == """SELECT '?' AS "?", `?`, 'a''?b', {sr_p0:String}, {sr_p1:String}, {sr_p2:Int64}, {sr_p3:Bool}, {sr_p4:UUID} /* ? */ -- ?"""
    )
    assert bound == dict(sr_p0=values[0], sr_p1=values[1], sr_p2=237, sr_p3=1, sr_p4=uuid.lower())
    assert form is True
    assert settings["max_execution_time"] == 2 and timeout == Timeout(4, 7)
    assert rows == [{"total": 3}] and rows.truncated
    assert client.timeout is original and client.form_encode_query_params is False
    adapter.query_prepared(PreparedQuery("SELECT 1"))
    assert client.calls[-1] == ("SELECT 1", None, None, False, original)


@pytest.mark.parametrize(
    ("sql", "slots", "values"),
    [
        ("SELECT ?", (), ()),
        ("SELECT '?'", (ParameterSlot("name", "string"),), ("west",)),
        ("SELECT ?", (ParameterSlot("name", "string"),), ()),
        ("SELECT ?", (ParameterSlot("name", "string"),), ("west", "east")),
        ("SELECT ?", (ParameterSlot("name", "integer"),), ("123",)),
        ("SELECT ?", (ParameterSlot("name", "uuid"),), ("wrong",)),
        ("SELECT ?", (ParameterSlot("name", "integer"),), (1 << 256,)),
        ("SELECT ?, {other:String}", (ParameterSlot("name", "string"),), ("west",)),
        # `//` is no comment ClickHouse documents: refused, not read as one or as code
        ("SELECT 4 // 2, ?", (ParameterSlot("name", "string"),), ("west",)),
        ("SELECT ? // a note", (ParameterSlot("name", "string"),), ("west",)),
    ],
)
def test_invalid_prepared_statements_never_reach_the_driver(adapter, sql, slots, values):
    adapter, client = adapter
    with pytest.raises(SemanticLayerError, match="could not be bound"):
        adapter.query_prepared(PreparedQuery(sql, parameters=slots), parameters=values)
    assert client.calls == []


def test_parameterized_driver_failures_keep_values_out_of_the_error(adapter):
    adapter, client = adapter
    client.failure = ValueError("a diagnostic mentioning the bound region")
    with pytest.raises(SemanticLayerError) as caught:
        adapter.query_prepared(
            PreparedQuery("SELECT ?", parameters=(ParameterSlot("region", "string"),)),
            parameters=("bound region",),
        )
    assert caught.value.__cause__ is None and "bound region" not in str(caught.value)
    assert caught.value.__context__ is None  # the driver's error is not kept behind this one


def test_a_parameterized_failure_keeps_the_servers_number_and_none_of_its_text(adapter):
    adapter, client = adapter
    client.failure = ValueError("Code: 386. No supertype for 'bound region' and 56")
    client.failure.code = 386
    with pytest.raises(SemanticLayerError) as caught:
        adapter.query_prepared(
            PreparedQuery("SELECT ?", parameters=(ParameterSlot("region", "string"),)),
            parameters=("bound region",),
        )
    assert warehouse_code(caught.value, "clickhouse") == "386"
    assert "bound region" not in f"{caught.value} {caught.value.details}"
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_a_driver_failure_with_no_bound_value_keeps_the_drivers_error_as_its_cause(adapter):
    adapter, client = adapter
    client.failure = ValueError("no such table")
    with pytest.raises(SemanticLayerError) as caught:
        adapter.query_prepared(PreparedQuery("SELECT 1"))
    assert caught.value.__cause__ is client.failure
    assert client.timeout == Timeout(4, 3) and client.form_encode_query_params is False


def test_a_long_statement_is_sent_in_fields_the_server_takes():
    """One field of a form holds at most 128 KiB, and the server joins the `query` fields."""
    text = "SELECT '" + "é漢🙂x" * 50_000 + "'"
    form = _query_in_parts({"param_sr_p0": "EU", "query": text})
    parts = [value for name, value in form if name == "query"]
    assert "".join(parts) == text and len(parts) > 1
    assert max(len(part.encode()) for part in parts) <= 128 * 1024
    assert form[len(parts) :] == [("param_sr_p0", "EU")]
    assert _query_in_parts({"query": "SELECT 1"}) == [("query", "SELECT 1")]
