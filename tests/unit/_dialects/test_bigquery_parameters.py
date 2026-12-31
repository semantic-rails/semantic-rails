"""Native BigQuery execution sends typed policy values as the job's query parameters."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_rails._connection_adapters import binds_parameters
from semantic_rails.db_parts.bigquery import BigQueryNativeAdapter
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery

TEXT, WHOLE = ParameterSlot("name", "string"), ParameterSlot("size", "integer")


@pytest.fixture
def adapter(monkeypatch):
    client = Mock()
    client.query.return_value.result.return_value = [{"result": 3}, {"result": 5}]
    driver = SimpleNamespace(
        Client=Mock(return_value=client),
        QueryJobConfig=SimpleNamespace,
        ConnectionProperty=Mock(),
        ScalarQueryParameter=lambda name, kind, value: (name, kind, value),
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.bigquery.import_driver", lambda *args, **kw: driver
    )
    return BigQueryNativeAdapter({"project": "example"}), client.query


def test_values_go_as_typed_parameters_in_the_order_of_the_statement(adapter):
    adapter, sent = adapter
    slots = (
        ParameterSlot("regions", "string", 0),
        ParameterSlot("regions", "string", 1),
        WHOLE,
        ParameterSlot("open", "boolean"),
        ParameterSlot("user", "uuid"),
    )
    sql = r"""SELECT '?', "?", `a?`, 'it\'s ?', ?, ?, ?, ?, ? /* ? */ -- ?"""
    values = ("team's west", "a ? b\\", -7, True, "F57B33BC-5E9B-4823-AB49-B4386DC1DE92")
    rows = adapter.query_prepared(
        PreparedQuery(sql, column_mapping=(("result", "total"),), parameters=slots),
        parameters=values,
        limits={"statement_timeout_ms": 1900, "max_rows": 1},
    )
    [call] = sent.call_args_list
    assert binds_parameters("bigquery") and adapter.supports_parameters
    assert call.args == (sql,)
    assert call.kwargs["job_config"].query_parameters == [
        (None, "STRING", "team's west"),
        (None, "STRING", "a ? b\\"),
        (None, "INT64", -7),
        (None, "BOOL", True),
        (None, "STRING", "f57b33bc-5e9b-4823-ab49-b4386dc1de92"),
    ]
    assert call.kwargs["job_config"].job_timeout_ms == 2000
    assert rows == [{"total": 3}] and rows.truncated


def test_a_statement_with_no_values_has_no_parameters(adapter):
    adapter, sent = adapter
    adapter.query_prepared(PreparedQuery("SELECT 'a ? b'"))
    assert not hasattr(sent.call_args.kwargs["job_config"], "query_parameters")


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
    adapter, sent = adapter
    with pytest.raises(SemanticLayerError) as denied:
        adapter.query_prepared(PreparedQuery(sql, parameters=slots), parameters=values)
    assert denied.value.code == "POLICY_DENIED"
    sent.assert_not_called()
