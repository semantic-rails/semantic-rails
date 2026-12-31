"""Native Databricks execution hands typed policy values to the connector beside the statement."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from semantic_rails._connection_adapters import binds_parameters
from semantic_rails.db_parts.databricks import DatabricksNativeAdapter
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery

TEXT, WHOLE = ParameterSlot("name", "string"), ParameterSlot("size", "integer")


@pytest.fixture
def adapter(monkeypatch):
    cursor = Mock(description=[("result",)])
    cursor.fetchmany.return_value = [(3,), (5,)]
    driver = SimpleNamespace(
        connect=Mock(return_value=Mock(cursor=Mock(return_value=cursor))),
        StringParameter=lambda value: ("STRING", value),
        BigIntegerParameter=lambda value: ("BIGINT", value),
        BooleanParameter=lambda value: ("BOOLEAN", value),
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.import_driver", lambda *args, **kw: driver
    )
    monkeypatch.setattr(DatabricksNativeAdapter, "_connect_kwargs", lambda _: {})
    return DatabricksNativeAdapter({}), driver.connect, cursor


def test_values_go_as_typed_parameters_in_the_order_of_the_statement(adapter):
    adapter, _, cursor = adapter
    slots = (
        ParameterSlot("regions", "string", 0),
        ParameterSlot("regions", "string", 1),
        WHOLE,
        ParameterSlot("open", "boolean"),
        ParameterSlot("user", "uuid"),
    )
    sql = r"""SELECT '?', "?", `a?`, 'it\'s ?', ?, ?, ?, ?, ? /* ? */ -- ?"""
    rows = adapter.query_prepared(
        PreparedQuery(sql, column_mapping=(("result", "total"),), parameters=slots),
        parameters=("team's west", "%(a)s", -7, True, "F57B33BC-5E9B-4823-AB49-B4386DC1DE92"),
        limits={"statement_timeout_ms": 1900, "max_rows": 1},
    )
    assert binds_parameters("databricks") and adapter.supports_parameters
    typed = [
        ("STRING", "team's west"),
        ("STRING", "%(a)s"),
        ("BIGINT", -7),
        ("BOOLEAN", True),
        ("STRING", "f57b33bc-5e9b-4823-ab49-b4386dc1de92"),
    ]
    assert cursor.execute.call_args_list == [call("SET STATEMENT_TIMEOUT = 2"), call(sql, typed)]
    assert rows == [{"total": 3}] and rows.truncated


def test_a_statement_with_no_values_is_executed_with_its_text_alone(adapter):
    adapter, _, cursor = adapter
    adapter.query_prepared(PreparedQuery("SELECT 'a ? b'"), limits={"max_rows": 1})
    assert cursor.execute.call_args_list == [call("SELECT 'a ? b'")]


@pytest.mark.parametrize(
    ("sql", "slots", "values"),
    [
        ("SELECT ?", (), ()),
        ("SELECT '?'", (TEXT,), ("west",)),
        ("SELECT ?, ?", (TEXT,), ("west",)),
        ("SELECT ?", (TEXT,), ()),
        ("SELECT ?", (TEXT,), ("west", "east")),
        ("SELECT ?", (WHOLE,), ("7",)),
        ("SELECT ?", (WHOLE,), (True,)),
        ("SELECT ?", (WHOLE,), (1 << 63,)),
        ("SELECT ?", (WHOLE,), (-(1 << 63) - 1,)),
    ],
)
def test_what_does_not_fit_the_statement_never_reaches_the_driver(adapter, sql, slots, values):
    adapter, connect, _ = adapter
    with pytest.raises(SemanticLayerError) as denied:
        adapter.query_prepared(PreparedQuery(sql, parameters=slots), parameters=values)
    assert denied.value.code == "POLICY_DENIED"
    connect.assert_not_called()
