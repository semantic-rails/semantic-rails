"""What the Snowflake fixture of conftest.py sends, on a stand-in for the connector: no account is
needed, and nothing leaves the machine."""

from __future__ import annotations

import sys
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from semantic_rails import query

SETTINGS = {
    "SR_SNOWFLAKE_ACCOUNT": "an_account",
    "SR_SNOWFLAKE_USER": "a_user",
    "SR_SNOWFLAKE_PRIVATE_KEY_FILE": "a_key.p8",
    "SR_SNOWFLAKE_ROLE": "a_role",
    "SR_SNOWFLAKE_WAREHOUSE": "a_warehouse",
    "SR_SNOWFLAKE_DATABASE": "a_database",
}


class Connector:
    """Keeps every connection's options and every statement; `refuse` names what one fails on."""

    def __init__(self) -> None:
        self.size, self.refuse = "X-Small", ""
        self.options: list[dict] = []
        self.sent: list[str] = []
        self.closed = 0

    def connect(self, **options):
        self.options.append(options)
        cursor = MagicMock(description=[], fetchmany=MagicMock(return_value=[]))
        cursor.fetchone.return_value = ("STATEMENT_TIMEOUT_IN_SECONDS", "60")
        cursor.__enter__.return_value = cursor
        cursor.execute.side_effect = lambda sql, *_: self._execute(cursor, sql)
        return SimpleNamespace(cursor=lambda: cursor, close=self._close)

    def _execute(self, cursor, sql):
        self.sent.append(sql)
        if self.refuse and self.refuse in sql:
            raise RuntimeError(f"refused {self.refuse}")
        cursor.fetchall.return_value = (
            [("A_WAREHOUSE", "SUSPENDED", "STANDARD", self.size)] if "WAREHOUSES" in sql else []
        )
        return cursor

    def _close(self):
        self.closed += 1


@pytest.fixture
def connector(monkeypatch):
    stand_in = Connector()
    module = SimpleNamespace(connect=stand_in.connect)
    monkeypatch.setitem(sys.modules, "snowflake", SimpleNamespace(connector=module))
    monkeypatch.setitem(sys.modules, "snowflake.connector", module)
    _set_variables(monkeypatch)
    return stand_in


def _set_variables(monkeypatch):
    for name in ("SR_SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", "SR_SNOWFLAKE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def open_snowflake(open_hosted):
    return lambda: open_hosted("snowflake")


@pytest.fixture
def with_token(monkeypatch):
    """Called by a test to log in with a token in place of the key."""

    def use():
        monkeypatch.delenv("SR_SNOWFLAKE_PRIVATE_KEY_FILE")
        monkeypatch.setenv("SR_SNOWFLAKE_TOKEN", "a_secret_token")

    return use


MODEL = {
    "graph": "entities: []\n",
    "models": {"items": "table: items\nmeasures: {items: count()}\n"},
}
ITEMS = {**MODEL, "tables": {"items": ([("id", "int")], [(1,)])}}
# What the engine is given with a token: the name of its variable, never its value.
TOKEN_MAP = {
    "account_env": "SR_SNOWFLAKE_ACCOUNT",
    "user_env": "SR_SNOWFLAKE_USER",
    "token_env": "SR_SNOWFLAKE_TOKEN",
    "authenticator": "PROGRAMMATIC_ACCESS_TOKEN",
    "role": "a_role",
    "warehouse": "a_warehouse",
    "database": "a_database",
}


def test_a_missing_setting_fails_and_connects_to_nothing(connector, monkeypatch, open_snowflake):
    monkeypatch.delenv("SR_SNOWFLAKE_ACCOUNT")
    monkeypatch.setenv("SR_SNOWFLAKE_DATABASE", "")
    missing = "need SR_SNOWFLAKE_ACCOUNT, SR_SNOWFLAKE_DATABASE$"
    with pytest.raises(pytest.fail.Exception, match=missing), open_snowflake():
        pass
    assert connector.options == []


@pytest.mark.parametrize("given", ["neither", "both"])
def test_one_login_is_set_and_no_more(connector, monkeypatch, open_snowflake, given):
    if given == "both":
        monkeypatch.setenv("SR_SNOWFLAKE_TOKEN", "a_secret_token")
    else:
        monkeypatch.setenv("SR_SNOWFLAKE_TOKEN", "")  # as an environment without the secret gives
        monkeypatch.delenv("SR_SNOWFLAKE_PRIVATE_KEY_FILE")
    with pytest.raises(pytest.fail.Exception) as failed, open_snowflake():
        pass
    said = str(failed.value)
    assert "exactly one of SR_SNOWFLAKE_TOKEN and SR_SNOWFLAKE_PRIVATE_KEY_FILE" in said
    assert given in said and "a_secret_token" not in said and "a_key.p8" not in said
    assert connector.options == []


def test_a_token_logs_in_the_fixture_and_the_engine(connector, open_snowflake, with_token):
    with_token()
    with open_snowflake() as warehouse:
        package = warehouse.build(**ITEMS)
        query(package, {"metrics": ["items"]}, connection=warehouse.connection)
    assert len(connector.options) == 2
    for options in connector.options:
        assert options["token"] == "a_secret_token"
        assert options["authenticator"] == "PROGRAMMATIC_ACCESS_TOKEN"
        assert (options["user"], options["role"]) == ("a_user", "a_role")
        assert not {"password", "private_key_file", "private_key_file_pwd"} & set(options)
    assert {**warehouse.connection, **TOKEN_MAP} == warehouse.connection
    assert "a_secret_token" not in str(warehouse) + "".join(connector.sent)


def test_the_installed_connector_sends_the_token_at_login(
    monkeypatch, open_snowflake, package_writer, tmp_path, with_token, caplog
):
    """From the options of both connections. The login itself is replaced by one that fails with
    all it was given, so nothing leaves the machine, and no message or log may repeat the token."""
    caplog.set_level("DEBUG")
    from snowflake.connector import connection

    _set_variables(monkeypatch)
    with_token()
    sent = []

    def authenticate(_auth, *, auth_instance, user, role, **_rest):
        body = {"data": {}}
        auth_instance.update_body(body)
        sent.append((user, role, body["data"]["AUTHENTICATOR"], body["data"]["TOKEN"]))
        raise RuntimeError(f"refused {body}")

    monkeypatch.setattr(connection.Auth, "authenticate", authenticate)
    with pytest.raises(pytest.fail.Exception) as failed, open_snowflake():
        pass
    package = package_writer(tmp_path / "items", "snowflake", "a_schema", **MODEL)
    result = query(package, {"metrics": ["items"]}, connection=TOKEN_MAP)
    assert sent == [("a_user", "a_role", "PROGRAMMATIC_ACCESS_TOKEN", "a_secret_token")] * 2
    assert result.warehouse_error is not None
    printed = failed.getrepr(style="long")
    assert "a_secret_token" not in f"{printed} {result!r} {caplog.text}"


if find_spec("snowflake") is None:  # CI allows no such skip, and its Python 3.12 job has the driver
    del test_the_installed_connector_sends_the_token_at_login


def test_a_run_stays_in_one_new_schema_under_a_tag_and_a_timeout(
    connector, monkeypatch, open_snowflake
):
    monkeypatch.setenv("SR_SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", "a_passphrase")
    with open_snowflake() as warehouse:
        package = warehouse.build(**ITEMS)
        query(package, {"metrics": ["items"]}, connection=warehouse.connection, timeout_s=120)
    schema = warehouse.schema
    fixture, engine = connector.options
    for options in (fixture, engine):
        assert options["session_parameters"]["QUERY_TAG"] == f"semantic-rails live test {schema}"
        assert (options["private_key_file"], options["private_key_file_pwd"]) == (
            "a_key.p8",
            "a_passphrase",
        )
        assert (options["role"], options["warehouse"]) == ("a_role", "a_warehouse")
        assert "password" not in options
    assert fixture["session_parameters"]["STATEMENT_TIMEOUT_IN_SECONDS"] == 60
    assert "alter session set statement_timeout_in_seconds = 120" in connector.sent
    assert "a_passphrase" not in str(warehouse.connection)
    assert connector.sent[0] == "SHOW WAREHOUSES LIKE 'a_warehouse'"
    assert connector.sent[1].startswith(f"CREATE TRANSIENT SCHEMA {schema} ")
    assert connector.sent[-1] == f"DROP SCHEMA IF EXISTS {schema} CASCADE"
    session = ("SHOW ", "show ", "alter session ")
    assert all(schema in sql for sql in connector.sent if not sql.startswith(session))
    assert connector.closed == 2


def test_two_runs_at_once_share_no_schema(connector, open_snowflake):
    with open_snowflake() as one, open_snowflake() as other:
        assert one.schema != other.schema
    drops = [sql for sql in connector.sent if sql.startswith("DROP ")]
    assert drops == [f"DROP SCHEMA IF EXISTS {run.schema} CASCADE" for run in (other, one)]


@pytest.mark.parametrize("refuse", ["", "CREATE TRANSIENT SCHEMA"])
def test_a_failure_still_drops_the_schema_and_closes(connector, open_snowflake, refuse):
    connector.refuse = refuse
    with (
        pytest.raises(RuntimeError, match=refuse or "a test failed"),
        open_snowflake(),
    ):
        raise RuntimeError("a test failed")
    assert connector.sent[-1].startswith("DROP SCHEMA IF EXISTS sr_query_")
    assert connector.closed == 1


def test_a_larger_warehouse_is_refused_before_anything_is_made(connector, open_snowflake):
    connector.size = "Large"
    with (
        pytest.raises(pytest.fail.Exception, match="one X-Small warehouse"),
        open_snowflake(),
    ):
        pass
    assert len(connector.sent) == connector.closed == 1


def test_a_refused_connection_does_not_repeat_the_settings(connector, monkeypatch, open_snowflake):
    def refused(**options):
        raise RuntimeError(f"no such account {options['account']}")

    monkeypatch.setattr(sys.modules["snowflake.connector"], "connect", refused)
    with (
        pytest.raises(pytest.fail.Exception, match="could not connect") as failed,
        open_snowflake(),
    ):
        pass
    # nor does the error it came from, which pytest would print too
    assert "an_account" not in str(failed.getrepr(style="long"))
