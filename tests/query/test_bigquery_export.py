"""Export through the BigQuery adapter with a paged result in place of a network job."""

from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import Mock, patch

import duckdb
import pytest

from semantic_rails import ArgumentInvalid, export
from semantic_rails._export import _Sink
from semantic_rails.sql_preparation import bigquery_quoted_identifier


@pytest.fixture
def bigquery(shop_for, tmp_path, monkeypatch):
    package = shop_for(tmp_path / "package", "bigquery", "shop")
    client = Mock()
    driver = SimpleNamespace(
        Client=lambda **kwargs: client,
        QueryJobConfig=SimpleNamespace,
        ConnectionProperty=lambda key, value: (key, value),
    )
    monkeypatch.setattr("semantic_rails.db_parts.bigquery.import_driver", lambda *a, **kw: driver)
    return package, client


class Rows:
    def __init__(self, field_type, name, values, **metadata):
        self.schema = [
            SimpleNamespace(name=name, field_type=field_type, mode="NULLABLE", **metadata)
        ]
        self.rows = ({name: value} for value in values)

    def __iter__(self):
        return self.rows


@pytest.mark.parametrize(("offset", "limit"), [(0, None), (3, None), (3, 6)])
def test_bigquery_export_pages_and_sql(bigquery, tmp_path, offset, limit):
    package, client = bigquery
    job = client.query.return_value
    alias = bigquery_quoted_identifier("customer.tier")
    job.result.return_value = Rows("STRING", alias, ["same", "same", "other", None])
    call = {
        "by": ["customer", "customer.tier"],
        "show": ["customer.tier"],
        "order": ["customer desc"],
        "distinct": False,
        "offset": offset,
    }
    if limit:
        call["limit"] = limit
    target = tmp_path / "labels.csv"
    with patch.object(_Sink, "write", autospec=True, side_effect=_Sink.write) as writes:
        report = export(package, call, target, connection={"project": "example"}, row_chunk_size=2)
    assert [len(chunk.args[1]) for chunk in writes.call_args_list] == [2, 2]
    assert report.verdict == "defined" and report.rows == 4, report.message
    assert target.read_bytes() == b'customer.tier\r\nsame\r\nsame\r\nother\r\n""\r\n'
    sql = client.query.call_args.args[0]
    assert sql == f"{report.sql}\n/* semantic-rails: export */" and f"`{alias}`" in sql
    if offset:
        assert f"LIMIT {limit or (2**63 - 1)}\nOFFSET {offset}" in sql
    else:
        assert "LIMIT " not in sql and "OFFSET " not in sql
    assert job.result.call_args.kwargs["page_size"] == 2
    client.close.assert_called_once()


def test_bigquery_parquet_keeps_schema_for_nulls(bigquery, tmp_path):
    package, client = bigquery
    client.query.return_value.result.return_value = Rows(
        "NUMERIC", "revenue", [None], precision=20, scale=4
    )
    target = tmp_path / "sales.parquet"
    if find_spec("pyarrow") is None:
        with pytest.raises(ArgumentInvalid, match="pyarrow"):
            export(package, {"metrics": ["revenue"]}, target)
        client.query.assert_not_called()
        return
    report = export(package, {"metrics": ["revenue"]}, target, connection={"project": "example"})
    assert report.verdict == "defined", report.message
    with duckdb.connect() as db:
        rows = db.execute("SELECT typeof(revenue), revenue FROM read_parquet(?)", [str(target)])
        assert rows.fetchall() == [("DECIMAL(20,4)", None)]
