"""What the installed BigQuery client sends for a statement with values, with nothing sent."""

import pytest

from semantic_rails.db_parts.bigquery import BigQueryNativeAdapter
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery


def test_a_value_goes_beside_the_statement_and_into_no_log(monkeypatch, caplog):
    bigquery = pytest.importorskip("google.cloud.bigquery")
    from google.auth.credentials import AnonymousCredentials

    caplog.set_level("DEBUG")
    adapter = BigQueryNativeAdapter({"project": "example"})
    adapter._client = bigquery.Client(project="example", credentials=AnonymousCredentials())
    sent = []

    def api_request(**request):
        sent.append(request["data"]["configuration"])
        raise RuntimeError("nothing is sent")

    monkeypatch.setattr(adapter._client._connection, "api_request", api_request)
    slots = tuple(
        ParameterSlot(n, t) for n, t in (("a", "string"), ("b", "integer"), ("c", "boolean"))
    )
    sql = "SELECT 1 FROM t WHERE x LIKE '50%?' AND a = ? AND b = ? AND c = ?"
    with pytest.raises(SemanticLayerError):
        adapter.query_prepared(
            PreparedQuery(sql, parameters=slots),
            parameters=("a_secret' OR ", 7, True),
            limits={"statement_timeout_ms": 1500},
        )
    [job] = sent
    assert job["query"]["query"] == sql and job["query"]["parameterMode"] == "POSITIONAL"
    assert job["query"]["queryParameters"] == [
        {"parameterType": {"type": kind}, "parameterValue": {"value": value}}
        for kind, value in (("STRING", "a_secret' OR "), ("INT64", "7"), ("BOOL", "true"))
    ]
    assert job["jobTimeoutMs"] == "2000"
    assert "a_secret" not in caplog.text
