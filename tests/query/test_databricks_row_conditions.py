"""What the installed Databricks connector sends for a statement with values, with nothing sent."""

from unittest.mock import Mock

import pytest

from semantic_rails.db_parts.databricks import DatabricksNativeAdapter
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery


def test_a_value_goes_beside_the_statement_as_a_typed_parameter():
    client = pytest.importorskip("databricks.sql.client")
    backend = Mock(**{"execute_command.side_effect": RuntimeError("nothing is sent")})
    connection = Mock(open=True, use_inline_params=False)
    connection.cursor = lambda: client.Cursor(connection, backend)
    adapter = DatabricksNativeAdapter({})
    adapter._conn = connection
    slots = tuple(
        ParameterSlot(n, t) for n, t in (("a", "string"), ("b", "integer"), ("c", "boolean"))
    )
    sql = "SELECT 1 FROM t WHERE x LIKE '50%?' AND a = ? AND b = ? AND c = ?"
    with pytest.raises(SemanticLayerError):
        adapter.query_prepared(
            PreparedQuery(sql, parameters=slots), parameters=("a_secret' OR ", 7, True)
        )
    request = backend.execute_command.call_args.kwargs
    assert request["operation"] == sql
    assert [(p.type, p.value.stringValue, p.name, p.ordinal) for p in request["parameters"]] == [
        ("STRING", "a_secret' OR ", None, True),
        ("BIGINT", "7", None, True),
        ("BOOLEAN", "True", None, True),
    ]
