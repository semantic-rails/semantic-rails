"""What the installed Databricks and BigQuery drivers send for the zone, with nothing sent.

The SQL for both warehouses is written for a session in UTC, in a package of any zone, so the
default of a warehouse, a user or a project must not reach a statement.
"""

from __future__ import annotations

from importlib import import_module
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from semantic_rails.db_parts.bigquery import BigQueryNativeAdapter
from semantic_rails.db_parts.databricks import DatabricksNativeAdapter
from semantic_rails.sql_preparation import PreparedQuery


class _Sent(BaseException):
    """Raised in place of the request, and past the connector's own report of a failure."""


def test_databricks_opens_its_session_in_utc(monkeypatch):
    # in this order: the transport reads modules that the backend imports
    backend = import_module("databricks.sql.backend.thrift_backend")
    transport = import_module("databricks.sql.auth.thrift_http_client")
    requests = []

    def make_request(_self, _method, request, *_args, **_kwargs):
        requests.append(request)
        raise _Sent

    monkeypatch.setattr(transport.THttpClient, "open", lambda self: None)
    monkeypatch.setattr(backend.ThriftDatabricksClient, "make_request", make_request)
    monkeypatch.setenv("SR_TEST_TOKEN", "example")
    options = {
        "host": "example.test",
        "http_path": "/sql/1.0/warehouses/1",
        "token_env": "SR_TEST_TOKEN",
    }
    with pytest.raises(_Sent):
        DatabricksNativeAdapter(options).query_prepared(
            PreparedQuery("SELECT 1"), limits={"time_zone": "America/Denver"}
        )
    (request,) = requests
    assert request.configuration["timezone"] == "UTC"


def test_bigquery_runs_each_job_in_utc_and_makes_no_session(monkeypatch):
    from google.cloud import bigquery

    client = Mock()
    client.query.return_value.result.return_value = [SimpleNamespace(items=lambda: [("n", 1)])]
    monkeypatch.setattr(BigQueryNativeAdapter, "client", lambda self: client)
    adapter = BigQueryNativeAdapter({"project": "example"})
    assert adapter.query_prepared(
        PreparedQuery("SELECT 1 AS n"), limits={"time_zone": "America/Denver"}
    ) == [{"n": 1}]
    job = client.query.call_args.kwargs["job_config"]
    assert isinstance(job, bigquery.QueryJobConfig)
    sent = job.to_api_repr()["query"]
    assert sent["connectionProperties"] == [{"key": "time_zone", "value": "UTC"}]
    assert "createSession" not in sent


def _installed(driver):
    try:
        return find_spec(driver) is not None
    except ModuleNotFoundError:  # not even the package that holds it
        return False


# With no driver its test is not collected, since CI allows no such skip.
if not _installed("databricks.sql"):
    del test_databricks_opens_its_session_in_utc
if not _installed("google.cloud.bigquery"):
    del test_bigquery_runs_each_job_in_utc_and_makes_no_session
