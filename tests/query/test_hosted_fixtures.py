"""What the Databricks, MotherDuck, BigQuery and Athena fixtures of conftest.py send, on stand-ins
for their drivers, for the REST API that tells a size and for AWS's own clients: no account is
needed, and nothing leaves the machine. Snowflake's fixture has its own module,
test_snowflake_fixture.py."""

from __future__ import annotations

import http.client
import json
import re
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pytest

from semantic_rails import check_package, query
from semantic_rails.api import profile

SETTINGS = {
    "databricks": {
        "SR_DATABRICKS_HOST": "a-host.example",
        "SR_DATABRICKS_HTTP_PATH": "/sql/1.0/warehouses/0a1b2c",
        "SR_DATABRICKS_TOKEN": "a_secret_token",
        "SR_DATABRICKS_CATALOG": "a_catalog",
    },
    "motherduck": {
        "SR_MOTHERDUCK_TOKEN": "a_secret_token",
        "SR_MOTHERDUCK_DATABASE": "a_database",
    },
    "bigquery": {
        "SR_BIGQUERY_PROJECT": "a_project",
        "SR_BIGQUERY_LOCATION": "a_location",
        "SR_BIGQUERY_CREDENTIALS_FILE": "a_key.json",
    },
    "athena": {
        "SR_ATHENA_WORKGROUP": "a-secret-group",
        "SR_ATHENA_S3_STAGING_DIR": "s3://a-bucket/a-folder",
        "SR_ATHENA_REGION": "eu-west-1",
    },
}
SMALLEST = {"databricks": "2X-Small", "motherduck": "pulse", "bigquery": "", "athena": ""}
CAP = 100 * 1024**2
# What Athena tells of a workgroup that the fixture takes.
WORKGROUP = {
    "EnforceWorkGroupConfiguration": True,
    "BytesScannedCutoffPerQuery": CAP,
    "ResultConfiguration": {"OutputLocation": "s3://a-bucket/a-folder/"},
    "EngineVersion": {
        "SelectedEngineVersion": "AUTO",
        "EffectiveEngineVersion": "Athena engine version 3",
    },
}
ITEMS = {
    "graph": "entities: []\n",
    "models": {"items": "table: items\nmeasures: {items: count()}\n"},
    "tables": {"items": ([("id", "int"), ("price", "money?")], [(1, "1.50"), (2, None)])},
}


class Driver:
    """One warehouse's driver. It keeps the options of each connection, each statement with the
    settings of its job (BigQuery's), each question to the REST API, and what Athena's fixture asks
    of Glue and S3. A login or a statement that holds `refuse` fails, and its error repeats what it
    was given, as a driver's may."""

    def __init__(self, warehouse: str, folder) -> None:
        self.refuse, self.size = "", SMALLEST[warehouse]
        self.options: list[dict] = []
        self.sent: list[str] = []
        self.jobs: list[dict] = []
        self.asked: list[tuple] = []
        self.closed = 0
        self.workgroup: dict = json.loads(json.dumps(WORKGROUP))
        self.made: list[dict] = []
        self.files: list[str] = []
        self.kept: list[str] = []  # the files that S3 does not let the run delete
        # MotherDuck's account: its default database, and beside it the one the settings name
        self._file, self._named = (str(folder / f"{db}.duckdb") for db in ("my_db", "a_database"))
        self._connect = duckdb.connect

    def _login(self, options):
        self.options.append(options)
        if self.refuse == "login":
            raise RuntimeError(f"refused {options}")

    def _send(self, statement, job=None):
        self.sent.append(statement)
        self.jobs.append(job or {})
        if self.refuse and self.refuse in statement:
            raise RuntimeError(f"refused {statement}")

    def close(self):
        self.closed += 1

    def databricks(self, **options):
        self._login(options)
        cursor = MagicMock(description=[], fetchmany=MagicMock(return_value=[]))
        cursor.__enter__.return_value = cursor
        cursor.execute.side_effect = self._send
        return SimpleNamespace(cursor=lambda: cursor, close=self.close)

    def motherduck(self, path, **options):
        self._login({"path": path, **options})
        connection = self._connect(self._file)
        connection.execute(f"ATTACH IF NOT EXISTS '{self._named}' AS a_database")
        return Duck(self, connection, self.close)

    def bigquery(self, **options):
        self._login(options)

        def send(statement, job_config, **_):
            if re.search(r"CAST\([^()]* AS \w+\(", statement):
                raise RuntimeError("Parameterized types are not allowed in CAST expressions.")
            self._send(statement, {**vars(options["default_query_job_config"]), **vars(job_config)})
            return SimpleNamespace(result=lambda **_: [])

        return SimpleNamespace(query=send, close=self.close)

    def athena(self, **options):
        self._login(options)
        cursor = MagicMock(description=None, fetchmany=MagicMock(return_value=[]))
        cursor.__enter__.return_value = cursor
        cursor.execute.side_effect = self._send
        return SimpleNamespace(cursor=lambda **_: cursor, close=self.close)

    def aws(self, service, region_name):
        """The client of one service of AWS: Athena, Glue or S3."""
        assert region_name == "eu-west-1"

        def get_work_group(**asked):
            self.asked.append(asked)
            if self.refuse == "login":
                raise RuntimeError(f"refused {asked}")
            return {"WorkGroup": {"Configuration": self.workgroup}}

        def pages(Bucket, Prefix):  # noqa: N803 - as S3 names them
            found = [file for file in self.files if file.startswith(f"s3://{Bucket}/{Prefix}")]
            keys = [{"Key": file.removeprefix(f"s3://{Bucket}/")} for file in found]
            return [{"Contents": keys[:2]}, {"Contents": keys[2:]}] if keys else [{}]

        def delete_objects(Bucket, Delete):  # noqa: N803
            named = [f"s3://{Bucket}/{file['Key']}" for file in Delete["Objects"]]
            self.files = [file for file in self.files if file not in named or file in self.kept]
            left = [{"Code": "AccessDenied"} for file in named if file in self.kept]
            return {"Errors": left} if left else {}

        return {
            "athena": SimpleNamespace(get_work_group=get_work_group),
            "glue": SimpleNamespace(create_table=lambda **table: self.made.append(table)),
            "s3": SimpleNamespace(
                get_paginator=lambda _: SimpleNamespace(paginate=pages),
                delete_objects=delete_objects,
            ),
        }[service]

    def https(self, host, timeout):
        """The REST API, which refuses to tell a size of None."""
        tells = {"cluster_size": self.size, "read_write": {"instance_size": self.size}}

        def request(method, path, headers):
            self.asked.append((method, host, path, headers))
            if self.refuse == "header":
                raise ValueError(f"refused {headers}")

        reply = SimpleNamespace(status=200 if self.size else 403, read=lambda: json.dumps(tells))
        return SimpleNamespace(request=request, getresponse=lambda: reply, close=lambda: None)


class Duck:
    """A connection to MotherDuck: to DuckDB files, one of them the account's default database."""

    def __init__(self, driver, connection, closed) -> None:
        self._driver, self._connection, self._closed = driver, connection, closed

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def execute(self, statement, *rest):
        self._driver._send(statement)
        if statement.startswith("CREATE DATABASE"):  # which DuckDB alone has not
            return self
        return self._connection.execute(statement.replace("md_user()", "'a user'"), *rest)

    def sql(self, statement, *rest, **options):
        self._driver._send(statement)
        return self._connection.sql(statement, *rest, **options)

    def cursor(self):
        return Duck(self._driver, self._connection.cursor(), lambda: None)

    def close(self):
        self._closed()
        self._connection.close()


@pytest.fixture
def driver_of(monkeypatch, tmp_path):
    """Puts the stand-in for a warehouse's driver in place, and its settings."""

    def put(warehouse: str) -> Driver:
        driver = Driver(warehouse, tmp_path)
        monkeypatch.setattr(http.client, "HTTPSConnection", driver.https)
        if warehouse == "databricks":
            sql = SimpleNamespace(connect=driver.databricks)
            monkeypatch.setitem(sys.modules, "databricks", SimpleNamespace(sql=sql))
            monkeypatch.setitem(sys.modules, "databricks.sql", sql)
        elif warehouse == "motherduck":
            monkeypatch.setattr(duckdb, "connect", driver.motherduck)
        elif warehouse == "athena":
            config = SimpleNamespace(Config=lambda **options: options)
            for name, module in {
                "boto3": SimpleNamespace(client=driver.aws),
                "botocore": SimpleNamespace(config=config),
                "botocore.config": config,
                "pyathena": SimpleNamespace(connect=driver.athena),
            }.items():
                monkeypatch.setitem(sys.modules, name, module)
        else:
            bigquery = SimpleNamespace(
                Client=driver.bigquery,
                QueryJobConfig=SimpleNamespace,
                ConnectionProperty=lambda *pair: pair,
            )
            key = SimpleNamespace(from_service_account_file=lambda path: f"the login of {path}")
            login = SimpleNamespace(Credentials=key)
            for name, module in {
                "google": SimpleNamespace(),
                "google.cloud": SimpleNamespace(bigquery=bigquery),
                "google.cloud.bigquery": bigquery,
                "google.oauth2": SimpleNamespace(service_account=login),
                "google.oauth2.service_account": login,
            }.items():
                monkeypatch.setitem(sys.modules, name, module)
        for name, value in SETTINGS[warehouse].items():
            monkeypatch.setenv(name, value)
        return driver

    return put


def _refusal(opened) -> str:
    """What the fixture says as it fails. All that pytest prints of it, the errors that led to it
    included, holds no setting."""
    with pytest.raises(pytest.fail.Exception) as failed, opened:
        pass
    printed = str(failed.getrepr(style="long"))
    for settings in SETTINGS.values():
        assert not [value for value in settings.values() if value in printed]
    return str(failed.value)


def _ran(driver: Driver, warehouse) -> None:
    """Builds the items on an open warehouse, and asks the engine for their count."""
    package = warehouse.build(**ITEMS)
    call = {"metrics": ["items"]}
    result = query(package, call, connection=warehouse.connection, timeout_s=120)
    assert result.warehouse_error is None, result.warehouse_error
    assert "a_secret_token" not in str(warehouse) + "".join(driver.sent)


@pytest.mark.parametrize(
    ("warehouse", "missing"), [(name, key) for name, keys in SETTINGS.items() for key in keys]
)
def test_a_missing_setting_fails_and_connects_to_nothing(
    driver_of, open_hosted, monkeypatch, warehouse, missing
):
    driver = driver_of(warehouse)
    monkeypatch.setenv(missing, "")  # as an environment without the secret gives
    assert _refusal(open_hosted(warehouse)).endswith(f"tests need {missing}")
    assert driver.options == driver.asked == []


@pytest.mark.parametrize("warehouse", SETTINGS)
def test_two_runs_at_once_share_no_schema(driver_of, open_hosted, warehouse):
    driver = driver_of(warehouse)
    with open_hosted(warehouse) as one, open_hosted(warehouse) as other:
        assert one.schema != other.schema
        _ran(driver, one)
        _ran(driver, other)
    drops = [sql for sql in driver.sent if sql.startswith("DROP ")]
    assert drops == [f"DROP SCHEMA IF EXISTS {run.schema} CASCADE" for run in (other, one)]


# What names no schema: the settings of a session, and what the engine asks of DuckDB as it opens.
SESSION = ("SET ", "RESET ", "USE ", "SELECT 1", "SELECT md_user()", "CREATE DATABASE ")
DUCKDB_OPENS = ("system.main.", "TimeZone")


@pytest.mark.parametrize("warehouse", SETTINGS)
def test_a_run_stays_in_one_new_schema_that_says_it_is_safe_to_drop(
    driver_of, open_hosted, warehouse
):
    driver = driver_of(warehouse)
    with open_hosted(warehouse) as opened:
        _ran(driver, opened)
    schema = opened.schema
    named = [
        sql
        for sql in driver.sent
        if not sql.startswith(SESSION) and not any(part in sql for part in DUCKDB_OPENS)
    ]
    assert all(schema in sql for sql in named), named
    create, *between, drop = named
    assert create.startswith(f"CREATE SCHEMA {schema}")
    assert "safe to drop" in create.replace("_", " ")
    assert any("COUNT(1)" in sql for sql in between)  # the engine's statement
    assert drop == driver.sent[-1] == f"DROP SCHEMA IF EXISTS {schema} CASCADE"
    assert driver.closed == len(driver.options) >= 2  # the fixture's and the engine's


def test_databricks_statements_stop_after_a_time_and_the_engine_has_the_same_login(
    driver_of, open_hosted
):
    driver = driver_of("databricks")
    with open_hosted("databricks") as opened:
        _ran(driver, opened)
    assert driver.sent[0] == "SET STATEMENT_TIMEOUT = 60"
    assert "SET STATEMENT_TIMEOUT = 120" in driver.sent
    for options in driver.options:
        login = [options[key] for key in ("server_hostname", "http_path", "access_token")]
        assert [*login, options["catalog"]] == list(SETTINGS["databricks"].values())
    stored = f"INSERT INTO {opened.schema}.items VALUES (1, CAST('1.50' AS DECIMAL(10, 2))), "
    assert stored + "(2, NULL)" in driver.sent


def test_motherduck_is_opened_by_the_fixture_as_by_the_engine(driver_of, open_hosted):
    """DuckDB refuses a second connection of one process to the same place with other options."""
    driver = driver_of("motherduck")
    with open_hosted("motherduck") as opened:
        _ran(driver, opened)
    fixture, engine = ({"read_only": False, **options} for options in driver.options)
    assert fixture == engine
    assert engine["config"] == {"motherduck_token": "a_secret_token"}


@pytest.mark.parametrize(
    ("named", "total", "statuses", "rows_read"),
    [("a_database", 30, {"ok"}, 2), ("my_db", 3, {"ok", "fail"}, 3), ("A_Database", 30, {"ok"}, 2)],
)
@pytest.mark.parametrize("login", [{"token": "a_token"}, {"token_env": "SR_MOTHERDUCK_TOKEN"}])
def test_motherduck_reads_only_the_database_the_connection_names(
    driver_of, package_writer, tmp_path, login, named, total, statuses, rows_read
):
    """The account's default database holds a table of the same name, whose key repeats."""
    account = driver_of("motherduck").motherduck("md:")
    for database, rows in (("my_db", "(9, 1), (9, 1), (9, 1)"), ("a_database", "(1, 10), (2, 20)")):
        account.execute(f"CREATE SCHEMA {database}.shop")
        account.execute(f"CREATE TABLE {database}.shop.sales (id INT, amount INT)")
        account.execute(f"INSERT INTO {database}.shop.sales VALUES {rows}")
    account.close()
    sales = "table: sales\nkeys: {id: primary sale}\nmeasures: {amount: sum(amount)}\n"
    package = package_writer(
        tmp_path / "shop", "motherduck", "shop", graph="entities: [sale]\n", models={"sales": sales}
    )
    connection = {**login, "database": named}
    assert query(package, {"metrics": ["amount"]}, connection=connection).rows == [[total]]
    checked = check_package(package, live=True, connection=connection)
    assert {item.status for item in checked.live.items} == statuses, checked
    assert profile(package, "sales", connection=connection).rows == rows_read


def test_bigquery_bills_no_statement_past_the_limit(driver_of, open_hosted):
    driver = driver_of("bigquery")
    with open_hosted("bigquery") as opened:
        _ran(driver, opened)
    assert {job["maximum_bytes_billed"] for job in driver.jobs} == {CAP}
    waits = {sql: job["job_timeout_ms"] for sql, job in zip(driver.sent, driver.jobs, strict=True)}
    (create,) = [sql for sql in waits if sql.startswith("CREATE SCHEMA ")]
    assert waits[create] == 60_000
    assert max(wait for sql, wait in waits.items() if "COUNT(1)" in sql) == 120_000  # the engine's
    assert "default_table_expiration_days = 1" in create
    stored = f"INSERT INTO {opened.schema}.items VALUES (1, CAST('1.50' AS NUMERIC)), "
    assert stored + "(2, NULL)" in driver.sent
    # A client made after the run has no limit of the fixture's.
    assert sys.modules["google.cloud.bigquery"].Client == driver.bigquery


def test_the_installed_bigquery_client_sends_the_limit_with_the_engines_own_settings(
    monkeypatch, open_hosted
):
    """A client fills in what a job leaves out, and the limit rests on that. The request itself is
    kept back, so nothing leaves the machine."""
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import bigquery
    from google.oauth2 import service_account

    for name, value in SETTINGS["bigquery"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_file",
        lambda path: AnonymousCredentials(),
    )
    sent = []

    def keep(_client, _retry, *, data, **_):
        sent.append(data["configuration"])
        reply = {"jobReference": {"projectId": "a_project", "jobId": "a_job"}}
        return {**data, **reply, "status": {"state": "DONE"}}

    monkeypatch.setattr(bigquery.Client, "_call_api", keep)
    monkeypatch.setattr(bigquery.QueryJob, "result", lambda _job, **_: [])
    with open_hosted("bigquery") as opened:
        package = opened.build(**ITEMS)
        query(package, {"metrics": ["items"]}, connection=opened.connection, timeout_s=120)
    assert {job["query"]["maximumBytesBilled"] for job in sent} == {str(CAP)}
    engine = [job for job in sent if "COUNT(1)" in job["query"]["query"]]
    assert engine[0]["jobTimeoutMs"] == "120000"
    zone = [{"key": "time_zone", "value": "UTC"}]
    assert all(job["query"]["connectionProperties"] == zone for job in engine)


try:
    import google.cloud.bigquery  # noqa: F401
except ImportError:  # CI allows no such skip, and its Python 3.12 job has the client
    del test_the_installed_bigquery_client_sends_the_limit_with_the_engines_own_settings


@pytest.mark.parametrize("refuse", ["", "CREATE SCHEMA"])
@pytest.mark.parametrize("warehouse", SETTINGS)
def test_a_failure_still_drops_the_schema_and_closes(driver_of, open_hosted, warehouse, refuse):
    driver = driver_of(warehouse)
    driver.refuse = refuse
    failure = pytest.raises(RuntimeError, match=refuse or "a test failed")
    with failure, open_hosted(warehouse):
        raise RuntimeError("a test failed")
    assert driver.sent[-1].startswith("DROP SCHEMA IF EXISTS sr_query_")
    assert driver.closed == 1


def test_a_databricks_warehouse_must_be_the_smallest(driver_of, open_hosted):
    driver = driver_of("databricks")
    for size, told in {"X-Small": "X-Small", None: "not told (403)"}.items():
        driver.size = size
        said = _refusal(open_hosted("databricks"))
        assert "2X-Small SQL warehouse" in said and said.endswith(told)
    header = {"Authorization": "Bearer a_secret_token"}
    question = ("GET", "a-host.example", "/api/2.0/sql/warehouses/0a1b2c", header)
    assert driver.asked == [question] * 2
    assert driver.options == []  # a connection would start the warehouse


def test_databricks_compute_of_another_kind_is_refused(driver_of, open_hosted, monkeypatch):
    driver = driver_of("databricks")
    monkeypatch.setenv("SR_DATABRICKS_HTTP_PATH", "sql/protocolv1/o/123/456-a-cluster")
    said = _refusal(open_hosted("databricks"))
    assert "that of a SQL warehouse" in said and "a-cluster" not in said
    assert driver.options == driver.asked == []


def test_a_motherduck_duckling_must_be_the_smallest(driver_of, open_hosted):
    driver = driver_of("motherduck")
    driver.size = "standard"
    said = _refusal(open_hosted("motherduck"))
    assert "size Pulse" in said and said.endswith("it is standard")
    ((method, host, path, header),) = driver.asked
    assert (method, host) == ("GET", "api.motherduck.com")
    assert path.endswith("/a%20user/instances")
    assert header == {"Authorization": "Bearer a_secret_token"}
    assert driver.sent == ['USE "a_database"', "SELECT md_user()"]
    assert driver.closed == 1


def test_a_duckling_whose_size_is_not_told_is_a_warning(driver_of, open_hosted):
    driver = driver_of("motherduck")
    driver.size = None
    not_told = pytest.warns(UserWarning, match=r"did not tell the Duckling's size \(403\)")
    with not_told, open_hosted("motherduck") as opened:
        _ran(driver, opened)


@pytest.mark.parametrize(
    ("warehouse", "refuse"),
    [
        ("databricks", "login"),
        ("motherduck", "login"),
        ("motherduck", "USE "),  # a database that is not there
        ("bigquery", "login"),
        ("bigquery", "SELECT 1"),  # its client logs in with its first statement
        ("athena", "login"),
    ],
)
def test_a_refused_connection_does_not_repeat_the_settings(
    driver_of, open_hosted, warehouse, refuse
):
    driver = driver_of(warehouse)
    driver.refuse = refuse
    said = _refusal(open_hosted(warehouse))
    assert said.startswith("could not connect to ") and said.endswith("(RuntimeError)")
    assert not [sql for sql in driver.sent if "SCHEMA" in sql]


def test_a_refused_question_does_not_repeat_the_token(driver_of, open_hosted):
    driver = driver_of("databricks")
    driver.refuse = "header"
    assert _refusal(open_hosted("databricks")).endswith("not told (ValueError)")


@pytest.mark.parametrize(
    ("setting", "told", "said"),
    [
        ("EnforceWorkGroupConfiguration", False, "override the settings of a client"),
        ("BytesScannedCutoffPerQuery", None, "limit the data that one query scans"),
        (
            "ResultConfiguration",
            {"OutputLocation": "s3://a-bucket/another-folder/"},
            "write its results to SR_ATHENA_S3_STAGING_DIR",
        ),
        # Athena keeps the results itself, and tells no place of them.
        ("ResultConfiguration", {}, "write its results to SR_ATHENA_S3_STAGING_DIR"),
        (
            "EngineVersion",
            {"EffectiveEngineVersion": "DuckDB engine version 1"},
            "run Athena engine version 3",
        ),
    ],
)
def test_an_athena_workgroup_must_hold_the_run_to_its_limits(
    driver_of, open_hosted, setting, told, said
):
    driver = driver_of("athena")
    driver.workgroup[setting] = told
    assert _refusal(open_hosted("athena")) == f"the workgroup must {said}"
    assert driver.asked == [{"WorkGroup": "a-secret-group"}]
    assert driver.options == driver.sent == driver.made == []


def test_athena_tables_are_made_by_glue_and_filled_by_athena(driver_of, open_hosted):
    """An Iceberg table keeps an instant in a type that no CREATE TABLE of Athena has."""
    driver = driver_of("athena")
    clocks = [("day", "date"), ("at", "timestamp"), ("seen", "instant?")]
    with open_hosted("athena") as opened:
        row = ("2026-01-02", "2026-01-02 03:04:05", "2026-01-02 03:04:05-05:00")
        clocked = {"clocked": ([*clocks, ("kind", "text")], [(*row, "it's")])}
        opened.build(**{**ITEMS, "tables": {**ITEMS["tables"], **clocked}})
    assert [(table["DatabaseName"], table["Name"]) for table in driver.made] == [
        (opened.schema, "items"),
        (opened.schema, "clocked"),
    ]
    iceberg = [table["OpenTableFormatInput"]["IcebergInput"] for table in driver.made]
    tables = [table["CreateIcebergTableInput"] for table in iceberg]
    assert tables[1]["Location"] == f"s3://a-bucket/a-folder/{opened.schema}/clocked"
    types = {f["Name"]: f["Type"] for table in tables for f in table["Schema"]["Fields"]}
    assert types == {
        "id": "int",
        "price": "decimal(10,2)",
        "day": "date",
        "at": "timestamp",
        "seen": "timestamptz",
        "kind": "string",
    }
    create, items, clocked, drop = driver.sent
    assert items == (
        f"INSERT INTO {opened.schema}.items VALUES (1, CAST('1.50' AS DECIMAL(10, 2))), (2, NULL)"
    )
    assert clocked == (
        f"INSERT INTO {opened.schema}.clocked VALUES (CAST('2026-01-02' AS DATE), "
        "CAST('2026-01-02 03:04:05' AS TIMESTAMP(6)), "
        "CAST('2026-01-02 03:04:05-05:00' AS TIMESTAMP(6) WITH TIME ZONE), 'it''s')"
    )


@pytest.mark.parametrize("refuse", ["", "DROP SCHEMA"])
def test_athena_leaves_no_file_of_the_run_and_touches_no_other(driver_of, open_hosted, refuse):
    driver = driver_of("athena")
    driver.refuse = refuse
    others = ["s3://a-bucket/a-folder/a-result.csv", "s3://a-bucket/a-folder/sr_query_0/items/1"]
    failure = pytest.raises(RuntimeError, match=refuse or "a test failed")
    with failure, open_hosted("athena") as opened:
        own = [f"s3://a-bucket/a-folder/{opened.schema}/items/{n}" for n in range(3)]
        driver.files = [*others, *own]
        raise RuntimeError("a test failed")
    assert driver.files == others


def test_a_file_that_athenas_run_may_not_delete_fails_it(driver_of, open_hosted):
    driver = driver_of("athena")
    left = pytest.raises(pytest.fail.Exception, match=r"^1 files are left in S3 \(AccessDenied\)$")
    with left, open_hosted("athena") as opened:
        driver.files = [f"s3://a-bucket/a-folder/{opened.schema}/items/{n}" for n in range(3)]
        driver.kept = driver.files[1:2]


def test_the_installed_aws_clients_take_what_athenas_run_asks(monkeypatch, open_hosted):
    """Each request is held to AWS's own description of it, which botocore carries, and is answered
    here, so nothing leaves the machine."""
    sent = []

    def answer(client, operation, asked):
        described = client.meta.service_model.operation_model(operation).input_shape
        assert not (faults := validate_parameters(asked, described)), faults
        sent.append((operation, asked))
        ended = {"QueryExecutionId": "a_query", "Query": "a text", "Status": {"State": "SUCCEEDED"}}
        column = {"Name": "items", "Type": "bigint", "Precision": 19, "Scale": 0}
        column["Nullable"] = "UNKNOWN"
        rows = [{"Data": [{"VarCharValue": value}]} for value in ("items", "2")]
        return {
            "GetWorkGroup": {"WorkGroup": {"Configuration": WORKGROUP}},
            "StartQueryExecution": {"QueryExecutionId": "a_query"},
            "GetQueryExecution": {"QueryExecution": {**ended, "StatementType": "DML"}},
            "GetQueryResults": {
                "ResultSet": {"Rows": rows, "ResultSetMetadata": {"ColumnInfo": [column]}}
            },
            "ListObjectsV2": {"Contents": [{"Key": "a-folder/a-file"}]},
        }.get(operation, {})

    monkeypatch.setattr(BaseClient, "_make_api_call", answer)
    for name, value in {
        **SETTINGS["athena"],
        "AWS_ACCESS_KEY_ID": "a_key",
        "AWS_SECRET_ACCESS_KEY": "a_secret",
    }.items():
        monkeypatch.setenv(name, value)
    with open_hosted("athena") as opened:
        package = opened.build(**ITEMS)
        call = {"metrics": ["items"]}
        result = query(package, call, connection=opened.connection, timeout_s=120)
    assert result.rows == [[2]], result
    started = [asked for operation, asked in sent if operation == "StartQueryExecution"]
    assert {asked["WorkGroup"] for asked in started} == {"a-secret-group"}
    engine = [asked for asked in started if "COUNT(1)" in asked["QueryString"]]
    assert engine[0]["QueryExecutionContext"]["Database"] == opened.schema
    others = {operation for operation, _ in sent} - {"GetQueryExecution", "GetQueryResults"}
    assert others == {
        "GetWorkGroup",
        "StartQueryExecution",
        "CreateTable",
        "ListObjectsV2",
        "DeleteObjects",
    }


try:
    import pyathena  # noqa: F401
    from botocore.client import BaseClient
    from botocore.validate import validate_parameters
except ImportError:  # CI allows no such skip, and has no Athena driver
    del test_the_installed_aws_clients_take_what_athenas_run_asks
