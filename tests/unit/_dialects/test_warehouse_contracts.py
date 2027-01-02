"""Compiled calls, bound parameters, and native execution controls without a warehouse."""

from __future__ import annotations

import datetime as dt
import re
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from semantic_rails import CallerView, RowCondition, export, profile, query
from semantic_rails._compatibility_data import _counts
from semantic_rails._connection import resolve
from semantic_rails._connection_adapters import binds_parameters, connection_kind
from semantic_rails._view_slots import values_for
from semantic_rails.api import check_package
from semantic_rails.call import Call, parse_call
from semantic_rails.compiler import build_statements
from semantic_rails.dialects import (
    SNOWFLAKE_ADBC_CONNECTION_OPTIONS,
    SNOWFLAKE_NATIVE_CONNECTION_OPTIONS,
    dialect_for_warehouse,
    supported_warehouses,
)
from semantic_rails.errors import SemanticLayerError
from semantic_rails.loader import load_package_texts
from semantic_rails.renderer import render_statement
from semantic_rails.routing import route_call
from semantic_rails.seam import bind_view, verify_statement
from semantic_rails.sql_ast import (
    SqlField,
    SqlIdentifier,
    SqlLiteral,
    SqlSelect,
    SqlTableRef,
    StatementSet,
)
from semantic_rails.sql_preparation import PreparedQuery

WAREHOUSES = ("snowflake", "bigquery", "databricks")
COUNT = {"metrics": ["accounts"]}
TAG = "warehouse-contract"


@pytest.fixture
def package_on(pigeon_texts):
    def load(warehouse):
        pigeon_texts["package.yml"] = (
            f"package: pigeon\nwarehouse: {warehouse}\nschema: pigeon\ntimezone: America/Denver\n"
        )
        loaded = load_package_texts(pigeon_texts)
        assert loaded.package is not None, loaded.findings
        return loaded.package

    return load


@pytest.mark.parametrize(
    ("warehouse", "wall_time", "grain"),
    [
        (
            "snowflake",
            "CONVERT_TIMEZONE('UTC', 'America/Denver', CAST(email_sends_1.sent_at AS TIMESTAMP_NTZ)) END",
            "DATE_TRUNC('day'",
        ),
        (
            "bigquery",
            "DATETIME(CAST(email_sends_1.sent_at AS TIMESTAMP), 'America/Denver') END",
            "DATETIME_TRUNC(",
        ),
        (
            "databricks",
            "CONVERT_TIMEZONE('UTC', 'America/Denver', CAST(email_sends_1.sent_at AS TIMESTAMP)) END",
            "DATE_TRUNC('day'",
        ),
    ],
    ids=WAREHOUSES,
)
def test_daily_sql_groups_and_filters_by_local_wall_time(package_on, warehouse, wall_time, grain):
    out = query(
        package_on(warehouse),
        {
            "metrics": ["emails_sent"],
            "time": {
                "from": "2026-03",
                "to": "2026-03",
                "grain": "day",
                "now": "2026-04-01T12:00:00Z",
            },
        },
        dry_run=True,
    )
    assert out.verdict == "defined" and out.time.timezone == "America/Denver"
    assert wall_time in out.sql.partition("FROM")[0] and grain in out.sql
    assert f"{wall_time} >= '2026-03-01'" in out.sql
    assert f"{wall_time} < '2026-04-01'" in out.sql


@pytest.fixture
def regional_view():
    return CallerView(
        row_conditions={
            "account": RowCondition(
                where="region = :region and plan = :plan",
                params={"plan": "subscriber-plan", "region": "O'Brien region"},
            )
        }
    )


@pytest.mark.parametrize("warehouse", supported_warehouses())
@pytest.mark.parametrize("word", ("contains", "starts_with", "ends_with"))
def test_a_text_word_of_a_row_condition_has_a_value_for_each_placeholder(
    package_on, warehouse, word
):
    statements = []

    def execute(sql, values):  # the type of the column compared, and else no rows
        statements.append((sql, values))
        return [{"takes0": "String"}] if "takes0" in sql else []

    text = "50%_o'k"
    where = f"region {word} :a or not region {word} :b"
    view = CallerView(
        row_conditions={"account": RowCondition(where=where, params={"a": text, "b": "z"})}
    )
    executor = Mock(supports_parameters=True, execute=execute)
    out = query(package_on(warehouse), COUNT, caller_view=view, connection=executor)
    assert out.verdict == "defined" and out.warehouse_error is None
    places = dialect_for_warehouse(warehouse).case_fold.count("{")
    condition = [text] * places + ["z"] * places  # as often as the statement holds it
    for sql, values in statements:
        assert len(re.findall(r"\?|\$\d+", sql)) == len(values) > 0
        assert list(values) == condition * (len(values) // len(condition))
        assert text not in sql


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_parameterized_executor_keeps_values_separate_and_in_sql_order(
    package_on, warehouse, regional_view
):
    executor = Mock(supports_parameters=True)
    # the first statement reads the types of the columns that the view compares with its values
    executor.execute.side_effect = lambda sql, values: (
        [dict.fromkeys(re.findall(r"takes\d+", sql), "STRING")] if "takes0" in sql else []
    )
    out = query(package_on(warehouse), COUNT, caller_view=regional_view, connection=executor)
    assert out.verdict == "defined" and out.warehouse_error is None
    assert out.caller_view.row_conditions_applied == ["account"]
    assert executor.execute.call_args_list
    for call in executor.execute.call_args_list:
        sql, values = call.args
        assert sql.count("?") == len(values)
        assert sql.index(".region END = ?") < sql.index(".plan END = ?")
        expected = {"region": "O'Brien region", "plan": "subscriber-plan"}
        slots = re.findall(r"\.(region|plan) END = \?", sql)
        assert tuple(values) == tuple(expected[slot] for slot in slots)
        assert all(value not in sql for value in values)


def test_native_connection_without_binding_refuses_before_open(
    package_on, regional_view, monkeypatch
):
    open_adapter = Mock(side_effect=AssertionError("refused call reached a driver"))
    monkeypatch.setattr("semantic_rails._connection.open_adapter", open_adapter)
    out = query(package_on("athena"), COUNT, caller_view=regional_view, connection={})
    assert (out.verdict, out.reason, out.sql) == ("not_available", "unsupported", None)
    open_adapter.assert_not_called()


@pytest.mark.parametrize("warehouse", WAREHOUSES)
def test_timeout_and_tag_belong_to_the_executor(package_on, warehouse):
    executor = Mock(supports_parameters=True)
    out = query(package_on(warehouse), COUNT, connection=executor, timeout_s=3, query_tag=TAG)
    assert out.verdict == "invalid_request"
    assert {error.at for error in out.errors} == {"timeout_s", "query_tag"}
    executor.execute.assert_not_called()


def unlimited(sql: str) -> str:
    """The page as the reply's `sql` holds it: without the row limit."""
    return sql.replace("\nLIMIT 50", "")


@pytest.mark.parametrize("tag", [None, TAG], ids=["untagged", "tagged"])
@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_every_statement_ends_with_what_it_is_for_on_a_connection_the_engine_opens(
    package_on, monkeypatch, warehouse, tag
):
    adapter = Mock(supports_parameters=True)
    adapter.query_prepared.return_value = []
    monkeypatch.setattr("semantic_rails._connection.open_adapter", Mock(return_value=adapter))
    call = {"metrics": ["emails_sent"], "by": ["account.plan"]}
    options = {"path": "x.duckdb"} if warehouse == "duckdb" else {}
    package = package_on(warehouse)
    query(package, call, connection=options, query_tag=tag)
    out = query(package, call, dry_run=True)
    beside = [(s.for_, s.sql) for s in out.sql_also if s.for_ != "rows_total"]
    assert {word for word, _ in beside} == {"total", "unmatched", "column_summaries"}
    sent = [unlimited(call.args[0].sql) for call in adapter.query_prepared.call_args_list]
    own_tag = warehouse in ("clickhouse", "snowflake")
    lead = f"/* semantic-rails: {tag} */\n" if tag and not own_tag else ""
    assert sorted(sent) == sorted(
        f"{lead}{sql}\n/* semantic-rails: {purpose} */"
        for purpose, sql in [("answer", out.sql), *beside]
    )
    assert "semantic-rails:" not in out.sql + "".join(s.sql for s in out.sql_also)


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_an_executor_is_sent_the_text_the_reply_holds(package_on, warehouse):
    executor = Mock(supports_parameters=True)
    executor.execute.return_value = []
    out = query(package_on(warehouse), COUNT, connection=executor)
    sent = [unlimited(call.args[0]) for call in executor.execute.call_args_list]
    assert sorted(sent) == sorted([out.sql, *(s.sql for s in out.sql_also)])


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_an_executors_rows_are_read_by_the_names_in_the_statement(package_on, warehouse):
    """A name the warehouse cannot hold is written another way in the text, and the rows come
    back under that one."""

    class Executor:
        supports_parameters = True

        def execute(self, sql, params=()):
            select = sql.rpartition("\nFROM")[0].rpartition("SELECT\n")[2]
            return [dict.fromkeys(re.findall(r'AS ["`]([^"`]+)["`]', select), 1)]

    call = {"metrics": ["emails_sent"], "by": ["account.plan"], "limit": 1}
    out = query(package_on(warehouse), call, connection=Executor())
    assert out.verdict == "defined" and out.not_measured == [], out.warehouse_error
    assert ([c.name for c in out.columns], out.rows) == (["account.plan", "emails_sent"], [[1, 1]])


@pytest.mark.parametrize(
    "value",
    [
        "rolling(emails_sent, 2 months)",
        "running(emails_sent)",
        "ytd(emails_sent)",
        "previous(qtd(emails_sent), 1 month)",
        "share(emails_sent across account.region)",
    ],
)
def test_bigquery_takes_a_total_or_a_share_by_a_column_of_any_type(package_on, value):
    """GoogleSQL partitions a window by no FLOAT64: each group column is one as text."""
    call = {
        "metrics": [{"value": value}],
        "by": ["account.plan", "account.region"],
        "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
    }
    sql = query(package_on("bigquery"), call, dry_run=True).sql
    assert re.search(r"PARTITION BY (\S+, )?CAST\(\w+\.k1 AS STRING\)", sql)
    assert not re.search(r"PARTITION BY ([^()]*, )?\w+\.k[12]\b", sql)


@pytest.fixture
def snowflake_native(monkeypatch):
    """The connector's `connect`, and the cursor of the one connection it gives."""
    cursor = Mock(description=[], fetchall=Mock(return_value=[]), fetchmany=Mock(return_value=[]))
    connection = Mock(_network_timeout=60, _socket_timeout=60)
    connection.cursor.return_value = cursor
    connector = SimpleNamespace(connect=Mock(return_value=connection))
    monkeypatch.setitem(sys.modules, "snowflake", SimpleNamespace(connector=connector))
    monkeypatch.setitem(sys.modules, "snowflake.connector", connector)
    monkeypatch.setenv("SR_TEST_ACCOUNT", "example")
    monkeypatch.setenv("SR_TEST_USER", "reader")
    return connector.connect, cursor


SNOWFLAKE_CONNECTION = {
    "account_env": "SR_TEST_ACCOUNT",
    "user_env": "SR_TEST_USER",
    "authenticator": "externalbrowser",
}


def _sent(cursor):
    return [call.args[0] for call in cursor.execute.call_args_list]


@pytest.mark.parametrize("zone", ["UTC", "America/Denver"])
def test_snowflake_native_opens_its_session_in_the_package_zone(
    pigeon_texts, snowflake_native, zone
):
    """The account's or the user's zone would cut a TIMESTAMP_LTZ into days. The zone is sent at
    login, so no statement sets it; the ones beside the call's own set the checks' time limit."""
    connect, cursor = snowflake_native
    pigeon_texts["package.yml"] = (
        f"package: pigeon\nwarehouse: snowflake\nschema: pigeon\ntimezone: {zone}\n"
    )
    package = load_package_texts(pigeon_texts).package
    out = query(package, COUNT, connection=SNOWFLAKE_CONNECTION)
    assert out.verdict == "defined", out.warehouse_error
    assert connect.call_count == 1 and connect.call_args.kwargs["timezone"] == zone
    assert any("SELECT" in sql for sql in _sent(cursor))
    beside = [sql for sql in _sent(cursor) if "SELECT" not in sql]
    assert all("statement_timeout_in_seconds" in sql.lower() for sql in beside), beside


def test_snowflake_native_opens_a_check_in_the_package_zone(package_on, snowflake_native):
    connect, cursor = snowflake_native
    cursor.fetchall.return_value = cursor.fetchmany.return_value = []
    check_package(package_on("snowflake"), live=True, connection=SNOWFLAKE_CONNECTION)
    assert any("SELECT" in sql for sql in _sent(cursor))
    assert all(c.kwargs["timezone"] == "America/Denver" for c in connect.call_args_list)
    assert not any("timezone" in sql.lower().split("select")[0] for sql in _sent(cursor))


def _native_adapter(**options):
    from semantic_rails.db_parts.snowflake import SnowflakeNativeAdapter

    return SnowflakeNativeAdapter({**SNOWFLAKE_CONNECTION, **options})


@pytest.mark.parametrize(
    ("options", "settings"),
    [
        ({}, "WEEK_START = 1"),
        ({"query_tag": "it's weekly"}, "WEEK_START = 1 QUERY_TAG = 'it''s weekly'"),
    ],
)
def test_snowflake_adbc_starts_the_week_on_monday(monkeypatch, options, settings):
    from semantic_rails.db_parts import adbc

    driver = MagicMock()
    cursor = driver.connect.return_value.cursor.return_value.__enter__.return_value
    monkeypatch.setattr(adbc, "import_driver", lambda *args, **kw: driver)
    monkeypatch.setenv("SR_TEST_PASSWORD", "example")
    account = {"account": "example", "user": "reader", "password_env": "SR_TEST_PASSWORD"}
    adapter = adbc.AdbcAdapter({**account, **options}, profile=adbc.SNOWFLAKE_PROFILE)
    adapter._connection()
    adapter._connection()
    assert _sent(cursor) == [f"ALTER SESSION SET {settings}"]


def test_snowflake_native_gives_a_session_its_zone_back(snowflake_native):
    connect, cursor = snowflake_native
    cursor.fetchone.return_value = ("TIMEZONE", "Asia/Tokyo")
    adapter = _native_adapter()
    adapter.query_prepared(PreparedQuery("SELECT 1"), limits={"time_zone": "America/Denver"})
    adapter.query_prepared(PreparedQuery("SELECT 2"))
    assert "timezone" not in connect.call_args.kwargs and connect.call_count == 1
    assert _sent(cursor) == [
        "show parameters like 'TIMEZONE' in session",
        "alter session set timezone = 'America/Denver'",
        "SELECT 1",
        "alter session set timezone = 'Asia/Tokyo'",
        "SELECT 2",
    ]


def test_snowflake_native_drops_a_session_whose_zone_cannot_be_restored(snowflake_native):
    connect, cursor = snowflake_native
    cursor.fetchone.return_value = ("TIMEZONE", "Asia/Tokyo")

    def execute(sql):
        if "Tokyo" in sql:
            raise RuntimeError("lost")

    cursor.execute.side_effect = execute
    adapter = _native_adapter()
    with pytest.raises(SemanticLayerError):
        adapter.query_prepared(PreparedQuery("SELECT 1"), limits={"time_zone": "America/Denver"})
    connect.return_value.close.assert_called_once()
    adapter.query_prepared(PreparedQuery("SELECT 2"))
    assert connect.call_count == 2


WHO = {"account": "a", "user": "u"}
NAMED = {"account_env": "A", "user_env": "U"}
NATIVE_ONLY = [
    "token",
    "token_env",
    "token_file",
    "authenticator",
    "connect_timeout_seconds",
    "read_timeout_seconds",
    "cert_revocation_check_mode",
]
ADBC = {"use_high_precision": "true"}
# Every way of writing who connects, and every secret of a package.yml.
NAMES = [
    WHO,
    NAMED,
    {"account": "a", "user_env": "U"},
    {"account_env": "A", "user": "u"},
    {**WHO, **NAMED},
]
SECRETS = [
    {"password_env": "P"},
    {"password_file": "f"},
    {"private_key_env": "K"},
    {"private_key_file": "f"},
    {"private_key_file": "f", "private_key_passphrase_env": "P"},
    {"private_key_file": "f", "private_key_passphrase_file": "f"},
    {"token_env": "T"},
    {"token_file": "f"},
    {"authenticator": "externalbrowser"},
]
REST = {"database": "d", "schema": "s", "warehouse": "w", "role": "r", "query_tag": "q"}


@pytest.mark.parametrize(
    ("options", "kind"),
    [
        *(({**WHO, key: "x"}, "snowflake_native") for key in NATIVE_ONLY),
        *(({**who, **secret}, "snowflake_native") for who in NAMES for secret in SECRETS),
        *(({**who, **secret, **REST}, "snowflake_native") for who in NAMES for secret in SECRETS),
        *(({**who, **SECRETS[0], **ADBC}, "snowflake_adbc") for who in NAMES),
        ({**WHO, "password": "p", **ADBC}, "snowflake_adbc"),
        ({**WHO, "password": "p"}, "snowflake_native"),
        ({**WHO, "private_key": "k"}, "snowflake_native"),
        ({**WHO, "private_key_file": "f", "private_key_passphrase": "p"}, "snowflake_native"),
        ({}, "snowflake_native"),
    ],
)
def test_the_options_pick_the_snowflake_connector_that_takes_them(options, kind):
    assert connection_kind("snowflake", options) == kind
    assert binds_parameters("snowflake", options)


def test_only_an_option_the_native_connector_does_not_take_picks_adbc():
    """An option added to either list later has to be given a side here."""
    every = {*SNOWFLAKE_NATIVE_CONNECTION_OPTIONS, *SNOWFLAKE_ADBC_CONNECTION_OPTIONS}
    picked = {key for key in every if connection_kind("snowflake", {key: "x"}) == "snowflake_adbc"}
    assert picked == set(ADBC)
    assert not picked & set(SNOWFLAKE_NATIVE_CONNECTION_OPTIONS)


@pytest.mark.parametrize(
    ("line", "kind"),
    [("", "snowflake_native"), ("  use_high_precision: true\n", "snowflake_adbc")],
)
@pytest.mark.parametrize("secret", SECRETS[:-1])
def test_a_package_file_gets_the_tested_connector_unless_it_asks_for_adbc(
    pigeon_texts, secret, line, kind
):
    pigeon_texts["package.yml"] = (
        "package: pigeon\nwarehouse: snowflake\nschema: pigeon\nconnection:\n"
        "  account: my_org-my_account\n  user: reporting\n  database: shop\n  warehouse: small\n"
        + "".join(f"  {key}: {value}\n" for key, value in secret.items())
        + line
    )
    loaded = load_package_texts(pigeon_texts)
    assert loaded.package is not None, loaded.findings
    assert resolve(loaded.package, None).kind == kind


@pytest.mark.parametrize(
    "secret",
    [{"password": "given"}, {"password_env": "SR_TEST_PASSWORD", "read_timeout_seconds": 9}],
)
def test_snowflake_native_logs_in_with_an_account_and_user_as_written(
    package_on, snowflake_native, monkeypatch, secret
):
    connect, _ = snowflake_native
    monkeypatch.setenv("SR_TEST_PASSWORD", "given")
    out = query(package_on("snowflake"), COUNT, connection={**WHO, **secret})
    assert out.verdict == "defined", out.warehouse_error
    login = connect.call_args.kwargs
    assert (login["account"], login["user"], login["password"]) == ("a", "u", "given")


def test_snowflake_native_sends_the_values_of_a_row_condition_beside_the_statement(
    package_on, snowflake_native, regional_view
):
    _, cursor = snowflake_native

    def execute(sql, values=()):  # the types of the two columns compared, and else no rows
        types = [("VARCHAR(16777216)[LOB]",) * 2] if "takes0" in sql else []
        cursor.description = [("takes0",), ("takes1",)] if types else []
        cursor.fetchall.return_value = cursor.fetchmany.return_value = types

    cursor.execute.side_effect = execute
    out = query(
        package_on("snowflake"),
        COUNT,
        connection={**WHO, "password": "p"},
        caller_view=regional_view,
    )
    assert out.verdict == "defined", out.warehouse_error
    bound = [call.args for call in cursor.execute.call_args_list if len(call.args) == 2]
    assert any("/* semantic-rails: answer */" in sql for sql, _ in bound)
    for sql, values in bound:
        assert sql.count("?") == len(values) > 0
        assert set(values) <= {"O'Brien region", "subscriber-plan"}
        assert not any(value in sql for value in values)


def test_a_snowflake_map_with_no_login_says_what_it_needs(package_on, snowflake_native):
    connect, _ = snowflake_native
    out = query(package_on("snowflake"), COUNT, connection={**WHO, "read_timeout_seconds": 9})
    assert out.warehouse_error is not None
    assert "one of password, token, private_key" in out.warehouse_error.message
    connect.assert_not_called()


def test_blanks_around_a_written_account_are_no_part_of_it(package_on, snowflake_native):
    connect, _ = snowflake_native
    written = {"account": " a ", "user": " u ", "password": " p "}
    query(package_on("snowflake"), COUNT, connection=written)
    login = connect.call_args.kwargs
    assert (login["account"], login["user"], login["password"]) == ("a", "u", " p ")


@pytest.mark.parametrize("with_defaults", [False, True])
def test_snowflake_native_applies_session_tag_and_timeout(
    package_on, snowflake_native, with_defaults
):
    connect, cursor = snowflake_native
    out = query(
        package_on("snowflake"),
        COUNT,
        timeout_s=3,
        query_tag=TAG,
        connection={
            **SNOWFLAKE_CONNECTION,
            **(
                {"account": "local", "user": "default", "token": "example"} if with_defaults else {}
            ),
        },
    )
    assert out.verdict == "defined", out.warehouse_error
    assert connect.call_args.kwargs["account"] == "example"
    assert connect.call_args.kwargs["user"] == "reader"
    session = connect.call_args.kwargs["session_parameters"]
    assert (session["QUERY_TAG"], session["WEEK_START"]) == (TAG, 1)
    statements = _sent(cursor)
    assert statements[0] == "alter session set statement_timeout_in_seconds = 3"
    assert "COUNT(1)" in statements[1] and TAG not in statements[1]
    assert statements[1].endswith("\n/* semantic-rails: answer */")


def test_bigquery_native_tags_job_sql_and_sets_job_timeout(package_on, monkeypatch):
    client = Mock()
    client.query.return_value.result.return_value = []
    driver = SimpleNamespace(
        Client=Mock(return_value=client),
        QueryJobConfig=SimpleNamespace,
        ConnectionProperty=lambda key, value: (key, value),
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.bigquery.import_driver", lambda *args, **kw: driver
    )
    out = query(
        package_on("bigquery"), COUNT, connection={"project": "example"}, timeout_s=3, query_tag=TAG
    )
    assert out.verdict == "defined", out.warehouse_error
    assert client.query.call_args_list
    assert client.query.call_args_list[0].kwargs["job_config"].job_timeout_ms == 3000
    for call in client.query.call_args_list:
        assert call.args[0].startswith(f"/* semantic-rails: {TAG} */\n")
        assert 0 < call.kwargs["job_config"].job_timeout_ms <= 3000
        # The package is in Denver, and its SQL reads a DATETIME in UTC by the job's default zone.
        assert call.kwargs["job_config"].connection_properties == [("time_zone", "UTC")]


def test_bigquery_native_sends_the_values_of_a_row_condition_beside_the_statement(
    package_on, monkeypatch, regional_view
):
    client = Mock()

    def job(sql, **_):  # the types of the two columns compared, and else no rows
        rows = [{"takes0": "STRING", "takes1": "STRING"}] if "takes0" in sql else []
        return Mock(result=Mock(return_value=rows))

    client.query.side_effect = job
    driver = SimpleNamespace(
        Client=Mock(return_value=client),
        QueryJobConfig=SimpleNamespace,
        ConnectionProperty=Mock(),
        ScalarQueryParameter=lambda name, kind, value: (name, kind, value),
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.bigquery.import_driver", lambda *args, **kw: driver
    )
    connection = {"project": "example"}
    out = query(package_on("bigquery"), COUNT, connection=connection, caller_view=regional_view)
    assert out.verdict == "defined", out.warehouse_error
    assert any("/* semantic-rails: answer */" in c.args[0] for c in client.query.call_args_list)
    expected = {"region": "O'Brien region", "plan": "subscriber-plan"}
    for call in client.query.call_args_list:
        sql, bound = call.args[0], call.kwargs["job_config"].query_parameters
        slots = re.findall(r"\.(region|plan) END = \?", sql)
        assert bound == [(None, "STRING", expected[slot]) for slot in slots]
        assert bound and sql.count("?") == len(bound)
        assert not any(value in sql for value in expected.values())


def test_databricks_native_tags_statement_and_sets_timeout(package_on, monkeypatch):
    cursor = Mock(description=[], fetchall=Mock(return_value=[]), fetchmany=Mock(return_value=[]))
    driver = Mock()
    driver.connect.return_value.cursor.return_value = cursor
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.import_driver", lambda *args, **kw: driver
    )
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.DatabricksNativeAdapter._connect_kwargs",
        lambda self: {},
    )
    out = query(package_on("databricks"), COUNT, connection={}, timeout_s=3, query_tag=TAG)
    assert out.verdict == "defined", out.warehouse_error
    statements = [call.args[0] for call in cursor.execute.call_args_list]
    assert statements[0] == "SET STATEMENT_TIMEOUT = 3"
    assert statements[1].startswith(f"/* semantic-rails: {TAG} */\nSELECT")
    # The package is in Denver, and its SQL is written for a session in UTC, set as it opens.
    assert driver.connect.call_args_list
    for call in driver.connect.call_args_list:
        assert call.kwargs["session_configuration"] == {"timezone": "UTC"}
    assert not any("zone" in sql.split("SELECT")[0].lower() for sql in statements)


def test_databricks_native_sends_the_values_of_a_row_condition_beside_the_statement(
    package_on, monkeypatch, regional_view
):
    cursor, driver = Mock(), Mock(StringParameter=lambda value: ("STRING", value))

    def execute(sql, values=()):  # the types of the two columns compared, and else no rows
        types = [("string", "string")] if "takes0" in sql else []
        cursor.description = [("takes0",), ("takes1",)] if types else []
        cursor.fetchall.return_value = cursor.fetchmany.return_value = types

    cursor.execute.side_effect = execute
    driver.connect.return_value.cursor.return_value = cursor
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.import_driver", lambda *args, **kw: driver
    )
    connection = {"host": "h", "http_path": "p", "token": "t"}
    out = query(package_on("databricks"), COUNT, connection=connection, caller_view=regional_view)
    assert out.verdict == "defined", out.warehouse_error
    bound = [call.args for call in cursor.execute.call_args_list if len(call.args) == 2]
    assert any("/* semantic-rails: answer */" in sql for sql, _ in bound)
    expected = {"region": "O'Brien region", "plan": "subscriber-plan"}
    for sql, values in bound:
        slots = re.findall(r"\.(region|plan) END = \?", sql)
        assert values == [("STRING", expected[slot]) for slot in slots]
        assert values and sql.count("?") == len(values)
        assert not any(value in sql for value in expected.values())


def test_databricks_with_a_literal_token_opens_in_utc_too(package_on, monkeypatch):
    driver = Mock()
    cursor = Mock(description=[], fetchall=Mock(return_value=[]), fetchmany=Mock(return_value=[]))
    driver.connect.return_value.cursor.return_value = cursor
    monkeypatch.setattr(
        "semantic_rails.db_parts.databricks.import_driver", lambda *args, **kw: driver
    )
    connection = {"host": "example.test", "http_path": "/sql/1.0/warehouses/1", "token": "example"}
    out = query(package_on("databricks"), COUNT, connection=connection)
    assert out.verdict == "defined", out.warehouse_error
    assert driver.connect.call_args.kwargs["session_configuration"] == {"timezone": "UTC"}


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_governed_ranked_projection_in_each_dialect(package_on, regional_view, warehouse):
    package = package_on(warehouse)._loaded
    call = Call(
        by=["account", "account.region"],
        metrics=[
            "sms_sent",
            {"parent": "at(sms_sent, account.region)"},
            {"r": "rank(sms_sent desc)"},
            {"d": "dense_rank(sms_sent desc)"},
        ],
        having=["sms_sent > 2", "r <= 3 or d = 1"],
        order=["account desc"],
        show=["parent", "account.region"],
        limit=4,
        offset=2,
    )
    routed = route_call(package, parse_call(call))
    bound = bind_view(package, routed, regional_view, connection=Mock(supports_parameters=True))
    statements = build_statements(
        package, routed, now=dt.datetime(2026, 6, 1, tzinfo=dt.UTC), view=bound
    )
    assert isinstance(statements, StatementSet)
    (page,) = (s.tree for s in statements.statements if "page" in s.purposes)
    assert verify_statement(package, page, bound) is None
    rendered = render_statement(page, warehouse)
    sql = rendered.sql

    # The independently grouped parent keeps the caller's policy. The rank windows
    # read the groups surviving the ordinary filter; their aliases can only be
    # filtered by a later SELECT. Paging belongs to the selected winners.
    assert statements.governed_names == (*call.by, "sms_sent", "parent", "r", "d")
    bindings = values_for(regional_view, rendered.parameters)
    assert tuple(bindings) == ("O'Brien region", "subscriber-plan") * (len(bindings) // 2)
    assert len(bindings) >= 4
    assert sql.count("?") == len(bindings) and all(v not in sql for v in bindings)
    assert sql.count("GROUP BY") == 2
    assert re.search(r"GROUP BY\s+sms_sends_\d+\.account_id,", sql)
    # The grouped CTE leaves "parent" free for the selected result column.
    assert "parent_2 AS (" in sql
    join = next(line for line in sql.splitlines() if line.startswith("LEFT JOIN parent_2 AS"))
    null_equality = {"snowflake": "EQUAL_NULL(", "databricks": "<=>", "clickhouse": "<=>"}
    assert null_equality.get(warehouse, "IS NOT DISTINCT FROM") in join
    ranks = sql.index("RANK() OVER")
    assert sql.index(join) < ranks < sql.index("DENSE_RANK() OVER")
    assert sql.index(".a0 > 2", ranks) < sql.index(".r <= 3 OR") < sql.index("LIMIT 4")
    assert ("OFFSET 2\nLIMIT 4" if warehouse == "athena" else "LIMIT 4\nOFFSET 2") in sql

    # Dotted output names are quoted, with a legal physical alias on BigQuery.
    outer = sql.rsplit("\nSELECT\n", 1)[1]
    select, order = outer.split("\nFROM", 1)
    quote = "`" if warehouse in {"databricks", "bigquery"} else '"'
    region = r"account_region_[0-9a-f]{10}" if warehouse == "bigquery" else r"account\.region"
    aliases = [line.rsplit(" AS ", 1)[1].rstrip(",") for line in select.splitlines()]
    assert aliases[0] == f"{quote}parent{quote}"
    assert re.fullmatch(f"{quote}{region}{quote}", aliases[1])
    assert [field.expression.parts[-1] for field in page.select] == call.show
    assert ".account DESC NULLS LAST" in order
    assert [field.alias for field in page.select] == call.show


INT64_MAX = 2**63 - 1
OFFSET_ONLY = {
    "athena": "OFFSET 3",
    "bigquery": f"LIMIT {INT64_MAX}\nOFFSET 3",
    "clickhouse": f"LIMIT {INT64_MAX}\nOFFSET 3",
    "databricks": "LIMIT ALL\nOFFSET 3",
    "duckdb": "OFFSET 3",
    "ducklake": "OFFSET 3",
    "motherduck": "OFFSET 3",
    "postgres": "OFFSET 3",
    "snowflake": "LIMIT NULL\nOFFSET 3",
}


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_offset_without_limit_in_each_dialect(package_on, warehouse):
    """An export pages past rows with no row cap. Where OFFSET cannot stand alone, the dialect
    writes its unbounded LIMIT; a max_rows is written as given. A dry run writes no file."""
    call = {"metrics": ["sms_sent"], "by": ["account"], "offset": 3, "dry_run": True}
    report = export(package_on(warehouse), call, "rows.csv")
    assert report.verdict == "defined" and report.sql is not None, report.message
    paging = report.sql[report.sql.index("ORDER BY") :].split("\nSETTINGS")[0]
    assert paging.endswith("NULLS LAST\n" + OFFSET_ONLY[warehouse])
    capped = export(package_on(warehouse), call, "rows.csv", max_rows=7).sql
    assert capped is not None and capped.count("LIMIT") == 1
    assert ("OFFSET 3\nLIMIT 7" if warehouse == "athena" else "LIMIT 7\nOFFSET 3") in capped


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_empty_zero_guards_the_balance_by_its_row_count(pigeon_texts, package_on, warehouse):
    """A balance with empty: zero reads 0 where its SELECT counted no row, on every dialect; the
    same balance without it is written with no guard. PostgreSQL's 0 is in quotes, so it takes the
    type of the balance beside it."""
    call = {"metrics": ["credit_balance"], "where": ["account.plan = 'pro'"]}
    plain = query(package_on(warehouse), call, dry_run=True)
    line = "  credit_balance: last(balance_usd) as usd\n"
    model = pigeon_texts["models/credit_balances_daily.yml"]
    assert line in model
    pigeon_texts["models/credit_balances_daily.yml"] = model.replace(
        line, "  credit_balance: {is: last(balance_usd) as usd, empty: zero}\n"
    )
    zero = query(package_on(warehouse), call, dry_run=True)
    assert plain.verdict == zero.verdict == "defined", (plain.message, zero.message)
    assert plain.sql is not None and zero.sql is not None
    guard = "= 0 THEN '0'" if warehouse == "postgres" else "= 0 THEN 0"
    assert guard in zero.sql and "= 0 THEN" not in plain.sql


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_unknown_extremum_requires_a_numeric_warehouse_type(warehouse):
    loaded = load_package_texts(
        {
            "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop",
            "graph.yml": "entities: []",
            "models/orders.yml": "table: orders\nmeasures: {peak: 'max(amount)'}",
        }
    )
    assert loaded.package, loaded.findings
    executor = Mock(supports_parameters=True)
    executor.execute.return_value = [{"numeric0": "timestamp"}]
    result = query(loaded.package, {"metrics": [{"value": "peak * 2"}]}, connection=executor)
    assert result.reason == "forbidden_by_rule" and result.warehouse_error is None
    sql, _ = executor.execute.call_args.args
    assert executor.execute.call_count == 1
    function = {
        "postgres": "PG_TYPEOF",
        "duckdb": "PG_TYPEOF",
        "ducklake": "PG_TYPEOF",
        "motherduck": "PG_TYPEOF",
        "clickhouse": "toTypeName",
        "snowflake": "SYSTEM$TYPEOF",
    }.get(warehouse, "TYPEOF")
    assert function + "(" in sql and "FALSE" in sql.upper()
    if warehouse == "postgres":
        assert "PG_TYPEOF(CASE WHEN TRUE THEN" in sql and "ELSE NULL END)" in sql
        assert "'pg_catalog.int8'" in sql and "'pg_catalog.numeric'" in sql


@pytest.mark.parametrize(
    ("warehouse_type", "numeric"),
    [
        ("Nullable(Decimal(20, 3))", True),
        ("NUMBER(38,0)[SB16]", True),
        ("FLOAT[DOUBLE]", True),
        ("DECFLOAT", True),
        ("DECFLOAT(38)", True),
        ("BIGNUM", False),
        ("BIGNUMERIC", True),
        ("int64", True),
        ("DOUBLE PRECISION", True),
        ("UInt128", True),
        ("float64", True),
        ("INTERVAL", False),
        ("INTEGER[3]", False),
        ("integer_code", False),
        ("ARRAY<INT64>", False),
        ("variant", False),
        ("bool", False),
        ("VARCHAR", False),
        (None, False),
    ],
)
def test_only_recognized_numeric_types_pass_an_extremum_probe(warehouse_type, numeric):
    from semantic_rails._comparison_types import probe_problem

    assert (probe_problem(((warehouse_type,),), ("numeric0",)) is None) is numeric


# Each warehouse's form of a value column as a number or blank, legal for a column of any type.
NUMBER_OR_BLANK = {
    "snowflake": "COALESCE(AS_DOUBLE(TO_VARIANT({x})), TRY_CAST(CAST({x} AS VARCHAR) AS DOUBLE))",
    "bigquery": "LAX_FLOAT64(TO_JSON({x}, stringify_wide_numbers => TRUE))",
    "databricks": (
        "CASE WHEN SUBSTRING_INDEX(LOWER(TYPEOF({x})), '(', 1) = 'float' "
        "THEN CAST(TRY_CAST(CAST({x} AS STRING) AS FLOAT) AS DOUBLE) "
        "ELSE TRY_CAST(CAST({x} AS STRING) AS DOUBLE) END"
    ),
    "athena": "TRY_CAST(CAST({x} AS VARCHAR) AS DOUBLE)",
}


@pytest.mark.parametrize("warehouse", NUMBER_OR_BLANK)
def test_summaries_try_cast_only_text(warehouse):
    """Snowflake takes TRY_CAST from a string alone, Databricks and Athena refuse one from a date
    to a number as the statement compiles, and BigQuery has no TRY_CAST and no DOUBLE. A value
    column may hold a number, a ratio, a date or a text, so each median reads its column in one
    form that is legal for all."""
    loaded = load_package_texts(
        {
            "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop",
            "graph.yml": "entities: []",
            "models/orders.yml": (
                "table: orders\nclocks: [ordered_at]\nmeasures:\n  orders: count()\n"
                "  revenue: sum(amount) as usd\n  last_day: max(ordered_on)\n"
                "  last_note: max(note)\n"
            ),
        }
    )
    assert loaded.package, loaded.findings
    metrics = ["orders", "revenue", {"mean": "revenue / orders"}, "last_day", "last_note"]
    out = query(loaded.package, {"metrics": metrics}, dry_run=True)
    assert out.verdict == "composed" and out.sql_also is not None, out.message
    summaries = next(s.sql for s in out.sql_also if s.for_ == "column_summaries")
    for column in ("orders", "revenue", "mean", "last_day", "last_note"):
        assert NUMBER_OR_BLANK[warehouse].format(x=f"answer.{column}") in summaries
    refused = r"TRY_CAST\((?!CAST\(\S+ AS (VARCHAR|STRING)\))"
    if warehouse == "bigquery":
        refused = r"TRY_CAST|\bDOUBLE\b"
    assert not any(re.search(refused, sql) for sql in [out.sql, *(s.sql for s in out.sql_also)])


# `concat(name, ' ', floor)`. DuckDB and PostgreSQL skip a blank part. Elsewhere CONCAT is blank when a
# part is, so a blank part is written as ''. A part's text is CONCAT's own, since a cast drops a
# column's collation on Snowflake. Athena's CONCAT takes nothing but texts, and has no collations.
_SKIPS_A_BLANK = "CONCAT(s.name, ' ', s.floor)"
_BLANK_WITH_A_PART = (
    "CONCAT(COALESCE(CONCAT(s.name, ''), ''), ' ', COALESCE(CONCAT(s.floor, ''), ''))"
)
JOINED = {
    "duckdb": _SKIPS_A_BLANK,
    "motherduck": _SKIPS_A_BLANK,
    "ducklake": _SKIPS_A_BLANK,
    "postgres": _SKIPS_A_BLANK,
    "snowflake": _BLANK_WITH_A_PART,
    "bigquery": _BLANK_WITH_A_PART,
    "databricks": _BLANK_WITH_A_PART,
    "athena": (
        "CONCAT(COALESCE(CAST(s.name AS VARCHAR), ''), ' ', COALESCE(CAST(s.floor AS VARCHAR), ''))"
    ),
    "clickhouse": (
        "CONCAT(COALESCE(toString(s.name), ''), COALESCE(toString(' '), ''), "
        "COALESCE(toString(s.floor), ''))"
    ),
}


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_a_joined_text_reads_a_blank_part_as_no_text(warehouse):
    parts = [SqlIdentifier(["s", "name"]), SqlLiteral(" "), SqlIdentifier(["s", "floor"])]
    joined = dialect_for_warehouse(warehouse).scalar_call("CONCAT", parts)
    read = SqlSelect([SqlField(joined, "door")], SqlTableRef("mail.stays", "s"))
    assert JOINED[warehouse] in render_statement(read, warehouse).sql


def test_compared_routes_number_their_rows_in_an_order():
    """Snowflake refuses ROW_NUMBER() with no ORDER BY in its window."""
    seen = []

    def one(statement):
        seen.append(render_statement(statement, "snowflake").sql)
        return {field.alias: 0 for field in statement.select}

    def side(name):
        found = [SqlIdentifier([name])], SqlLiteral(1), SqlLiteral(False)
        run = Mock(expr=lambda model, column: SqlIdentifier([column]))
        run.endpoints.return_value = found
        return name, run, SimpleNamespace(model="events", hops=[SimpleNamespace(columns=["user"])])

    sides = [side("old"), side("new")]
    assert set(_counts(SimpleNamespace(one=one), sides, SqlTableRef("events"), 3).values()) == {0}
    assert "ROW_NUMBER() OVER (ORDER BY old0 ASC) AS source_id" in seen[0]
    assert "OVER ()" not in seen[0]


class _BigQueryCatalog:
    """An executor over a project whose dataset holds one table, `letters`, with one column."""

    def __init__(self):
        self.read = []

    def execute(self, sql, params=()):
        self.read.append(re.search(r"FROM (\S+)", sql)[1])
        place = {"catalog": "mail-prod", "schema": "pigeon"}
        if self.read[-1].endswith(".TABLES"):
            return [{**place, "name": "letters", "kind": "BASE TABLE"}]
        if self.read[-1].endswith(".COLUMNS"):
            column = {"name": "letters", "column": "letter_id", "type": "INT64"}
            return [{**place, **column}]
        return []


@pytest.mark.parametrize(
    ("schema", "dataset"), [("pigeon", "pigeon"), ("mail-prod.pigeon", "`mail-prod`.pigeon")]
)
def test_bigquery_reads_the_catalog_of_the_package_dataset(pigeon_texts, schema, dataset):
    """BigQuery refuses a read of INFORMATION_SCHEMA that names neither a dataset nor a region. The
    table is then read in the project that the catalog names."""
    pigeon_texts["package.yml"] = f"package: pigeon\nwarehouse: bigquery\nschema: {schema}\n"
    package = load_package_texts(pigeon_texts).package
    catalog = [f"{dataset}.INFORMATION_SCHEMA.{view}" for view in ("TABLES", "COLUMNS")]
    executor = _BigQueryCatalog()
    assert [t.name for t in profile(package, connection=executor).tables] == ["letters"]
    assert executor.read == catalog
    executor = _BigQueryCatalog()
    profile(package, "letters", connection=executor)
    assert executor.read == [*catalog, "`mail-prod`.pigeon.letters"]


def test_snowflake_finds_the_columns_of_its_own_catalog(pigeon_texts):
    """It holds them under names in capitals, which a quoted name in small letters does not find:
    so only an output name is quoted."""
    pigeon_texts["package.yml"] = "package: pigeon\nwarehouse: snowflake\nschema: pigeon\n"
    package = load_package_texts(pigeon_texts).package
    sent = []
    executor = SimpleNamespace(execute=lambda sql, params=(): sent.append(sql) or [])
    profile(package, connection=executor)
    views = [re.search(r"FROM (\S+)", sql)[1] for sql in sent]
    assert views == ["information_schema.tables", "information_schema.columns"]
    assert [re.findall(r'(?<! AS )"\w+"', sql) for sql in sent] == [[], []]


def test_a_bigquery_call_reads_a_project_by_its_own_name(pigeon_texts):
    """A project's id may hold a dash. No field's may, so a field's name is made legal, and mapped
    back in the reply; a table's is written as it is."""
    pigeon_texts["package.yml"] = "package: pigeon\nwarehouse: bigquery\nschema: mail-prod.pigeon\n"
    package = load_package_texts(pigeon_texts).package
    out = query(package, {"metrics": ["emails_sent"], "by": ["account.plan"]}, dry_run=True)
    assert "FROM `mail-prod`.pigeon.email_sends AS" in out.sql
    assert "JOIN `mail-prod`.pigeon.accounts AS" in out.sql
    assert "mail_prod" not in out.sql


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("plain", "'plain'"),
        ("it's", "'it''s'"),
        ("C:\\new", "E'C:\\\\new'"),
        ("it\\'s", "E'it\\\\''s'"),
    ],
)
def test_postgres_writes_a_text_that_reads_the_same_in_either_string_setting(text, written):
    read = SqlSelect([SqlField(SqlLiteral(text), "note")], SqlTableRef("shop.notes"))
    assert render_statement(read, "postgres").sql.startswith(f"SELECT\n  {written} AS ")


# Words each warehouse reserves and the others do not, as its own documentation lists them.
RESERVED = {
    "bigquery": ("`", ("groups", "hash", "window")),
    "databricks": ("`", ("anti", "minus", "semi")),
    "athena": ('"', ("first", "skip", "table")),
}


@pytest.mark.parametrize("warehouse", supported_warehouses())
def test_a_word_the_warehouse_reserves_is_quoted_as_a_name(warehouse):
    quote, reserved = RESERVED.get(warehouse, ("", ()))
    for word in (word for _, words in RESERVED.values() for word in words):
        read = SqlSelect(
            [SqlField(SqlIdentifier([word, "id"]), "id"), SqlField(SqlIdentifier([word]), "n")],
            SqlTableRef(f"mail.{word}", word),
        )
        name = f"{quote}{word}{quote}" if word in reserved else word
        written = re.findall(rf"[`\"]?\b{word}\b[`\"]?", render_statement(read, warehouse).sql)
        assert written == [name] * 4


@pytest.mark.parametrize("warehouse", RESERVED)
def test_a_table_and_a_column_with_a_reserved_name_are_read(warehouse):
    """Quoted, and in the letters the package gives. Databricks and Athena ignore the case of a name,
    and BigQuery that of a column. A table's counts on BigQuery, so its letters may not change."""
    quote, (table, column, group) = RESERVED[warehouse]
    table, column = table.title(), column.title()
    loaded = load_package_texts(
        {
            "package.yml": f"package: shop\nwarehouse: {warehouse}\nschema: shop",
            "graph.yml": "entities: []",
            "models/orders.yml": (
                f"table: {table}\ndimensions: [{group}]\nmeasures:\n  total: sum({column})\n"
            ),
        }
    )
    assert loaded.package, loaded.findings
    out = query(loaded.package, {"metrics": ["total"], "by": [group]}, dry_run=True)
    assert out.verdict == "defined" and out.sql_also, out.message
    assert f"FROM shop.{quote}{table}{quote} AS" in out.sql
    for sql in (out.sql, *(also.sql for also in out.sql_also)):
        code = re.sub(r"'[^']*'", "", sql)
        for name in (table, column, group):
            assert not re.search(rf"(?<![`\"\w]){name}(?![`\"\w])", code, re.IGNORECASE), sql
    for name in (column, group):
        assert f"{quote}{name}{quote}" in out.sql


def test_bigquery_quotes_the_groups_a_call_fills(package_on):
    """The periods with no rows are filled in for each group, listed in a CTE named `groups`."""
    months = {"grain": "month", "fill": "zero", "now": "2026-04-01T12:00:00Z"}
    call = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": months}
    out = query(package_on("bigquery"), call, dry_run=True)
    assert "\n`groups` AS (" in out.sql and "CROSS JOIN `groups`" in out.sql
    assert not re.search(r"(?<!`)\bgroups\b(?!`)", out.sql)
