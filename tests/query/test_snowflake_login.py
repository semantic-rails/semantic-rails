"""What the installed Snowflake connector sends at login and with a statement, with no login.

The engine gives the connector its `timezone` option, once, when a call opens its connection, and
the day a week starts on. A private key written as PEM text opens a login, and the values a
statement binds go beside its text.
"""

from __future__ import annotations

from importlib.util import find_spec
from unittest.mock import Mock

import pytest

from semantic_rails._connection_adapters import open_adapter
from semantic_rails.db_parts.snowflake import SnowflakeNativeAdapter
from semantic_rails.errors import SemanticLayerError
from semantic_rails.sql_preparation import ParameterSlot, PreparedQuery

# With no connector nothing here is collected: CI allows no such skip, and its Python 3.12 job has it.
__test__ = find_spec("snowflake") is not None


class _Login(Exception):
    """Raised in place of the login, so nothing is sent."""


@pytest.fixture
def at_login(monkeypatch):
    from snowflake.connector import connection

    sent = {}

    def authenticate(*_args, session_parameters=None, **_kwargs):
        sent.update(session_parameters or {})
        raise _Login

    monkeypatch.setattr(connection.Auth, "authenticate", authenticate)
    monkeypatch.setenv("SR_TEST_ACCOUNT", "example")
    monkeypatch.setenv("SR_TEST_USER", "reader")
    monkeypatch.setenv("SR_TEST_PASSWORD", "example")

    def login(adapter, zone):
        adapter.time_zone = zone
        with pytest.raises(_Login):
            adapter._connection()
        return sent

    return login


def test_the_zone_joins_the_session_parameters_of_the_options(at_login):
    options = {
        "account_env": "SR_TEST_ACCOUNT",
        "user_env": "SR_TEST_USER",
        "password_env": "SR_TEST_PASSWORD",
        "query_tag": "of the call",
    }
    sent = at_login(SnowflakeNativeAdapter(options), "UTC")
    assert (sent["TIMEZONE"], sent["QUERY_TAG"]) == ("UTC", "of the call")
    assert sent["WEEK_START"] == 1  # Monday, whatever the account's or the user's default


ACCOUNT = {"account": "example", "user": "reader"}


def _open(secrets, **options):
    return open_adapter(
        "snowflake", {**ACCOUNT, **options}, secrets, base=None, query_tag=None, time_zone="UTC"
    )


def test_a_password_and_a_passphrase_are_read_from_their_files(tmp_path, monkeypatch):
    import snowflake.connector

    connect = Mock()  # in place of the connector's own, so nothing is sent
    monkeypatch.setattr(snowflake.connector, "connect", connect)

    def sent(**options):
        _open({}, **options)
        return connect.call_args.kwargs

    password, passphrase = tmp_path / "password", tmp_path / "passphrase"
    password.write_text("from a file\n")
    passphrase.write_text(" spaces kept \n")
    login = sent(password_file=str(password))
    assert (login["account"], login["user"]) == ("example", "reader")
    assert login["password"] == "from a file"
    login = sent(private_key_file="key.p8", private_key_passphrase_file=str(passphrase))
    assert (login["private_key_file"], login["private_key_file_pwd"]) == ("key.p8", " spaces kept ")
    # A variable that holds text comes before the file, as for every other secret.
    both = {"password_env": "SR_TEST_PASSWORD", "password_file": str(password)}
    monkeypatch.setenv("SR_TEST_PASSWORD", "from a variable")
    assert sent(**both)["password"] == "from a variable"
    monkeypatch.setenv("SR_TEST_PASSWORD", "")
    assert sent(**both)["password"] == "from a file"
    with pytest.raises(SemanticLayerError, match="secret file for option 'password'"):
        sent(password_file=str(tmp_path / "absent"))


def _pem(passphrase):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    lock = (
        serialization.BestAvailableEncryption(passphrase.encode())
        if passphrase
        else serialization.NoEncryption()
    )
    text = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, lock
    ).decode()
    return key.public_key(), text


@pytest.mark.parametrize("given", ["value", "variable"])
@pytest.mark.parametrize("passphrase", [None, "a passphrase"])
def test_a_private_key_in_pem_text_signs_the_login(monkeypatch, given, passphrase):
    from cryptography.hazmat.primitives import serialization
    from snowflake.connector import connection

    used = []

    def authenticate(_auth, *, auth_instance, **_rest):
        used.append(auth_instance)
        raise _Login

    monkeypatch.setattr(connection.Auth, "authenticate", authenticate)
    public, text = _pem(passphrase)
    secrets = {
        "private_key": text,
        **({"private_key_passphrase": passphrase} if passphrase else {}),
    }
    monkeypatch.setenv("SR_TEST_KEY", text)
    monkeypatch.setenv("SR_TEST_KEY_PASSPHRASE", passphrase or "")
    monkeypatch.setenv("SR_TEST_ACCOUNT", "example")
    monkeypatch.setenv("SR_TEST_USER", "reader")
    named = {"account_env": "SR_TEST_ACCOUNT", "user_env": "SR_TEST_USER"}
    named["private_key_env"] = "SR_TEST_KEY"
    if passphrase:
        named["private_key_passphrase_env"] = "SR_TEST_KEY_PASSPHRASE"
    with pytest.raises(_Login):
        if given == "value":
            _open(secrets)
        else:
            SnowflakeNativeAdapter(named)._connection()
    der = used[0]._private_key  # what the connector signs with
    signs = serialization.load_der_private_key(der, None) if isinstance(der, bytes) else der
    assert signs.public_key().public_numbers() == public.public_numbers()


@pytest.mark.parametrize("passphrase", ["", "wrong"])
def test_a_key_its_passphrase_does_not_open_is_refused_without_its_text(passphrase):
    _, text = _pem("right")
    with pytest.raises(SemanticLayerError, match="PEM private key") as refused:
        _open({"private_key": text, "private_key_passphrase": passphrase})
    said = str(refused.value)
    assert refused.value.__cause__ is None and text[40:80] not in said and "wrong" not in said


def test_a_bound_value_goes_beside_the_statement_and_into_no_log(monkeypatch, caplog):
    from snowflake.connector import connection, network

    caplog.set_level("DEBUG")
    sent = []

    def request(_rest, url, body=None, **_kwargs):
        sent.append(body or {})
        raise RuntimeError("nothing is sent")

    monkeypatch.setattr(connection.SnowflakeConnection, "authenticate_with_retry", lambda *_: None)
    monkeypatch.setattr(network.SnowflakeRestful, "request", request)
    adapter = _open({"password": "a_secret_password"}, connect_timeout_seconds="2")
    slots = tuple(
        ParameterSlot(n, t) for n, t in (("a", "string"), ("b", "integer"), ("c", "boolean"))
    )
    sql = "SELECT 1 WHERE x LIKE '50%?' AND a = ? AND b = ? AND c = ?"
    with pytest.raises(SemanticLayerError):
        adapter.query_prepared(
            PreparedQuery(sql, parameters=slots), parameters=("a_secret", 7, True)
        )
    body = next(body for body in sent if "bindings" in body)
    assert body["sqlText"] == sql
    assert body["bindings"] == {
        "1": {"type": "TEXT", "value": "a_secret"},
        "2": {"type": "FIXED", "value": "7"},
        "3": {"type": "BOOLEAN", "value": "true"},
    }
    assert "a_secret" not in caplog.text


def test_a_statement_whose_placeholders_and_values_differ_is_not_sent(monkeypatch):
    monkeypatch.setattr("snowflake.connector.connect", Mock(side_effect=AssertionError("dialed")))
    adapter = SnowflakeNativeAdapter(credentials={**ACCOUNT, "password": "p"})
    slot = ParameterSlot("a", "string")
    for sql, slots, values in (
        ("SELECT 1", (slot,), ("x",)),
        ("SELECT ?", (), ()),
        ("SELECT ?", (slot,), ()),
    ):
        with pytest.raises(SemanticLayerError) as denied:
            adapter.query_prepared(PreparedQuery(sql, parameters=slots), parameters=values)
        assert denied.value.code == "POLICY_DENIED"


def test_the_base64_text_of_a_key_reaches_the_connector_as_it_is():
    adapter = SnowflakeNativeAdapter(credentials={**ACCOUNT, "private_key": "TUlJRXZR"})
    assert adapter._connect_kwargs()["private_key"] == "TUlJRXZR"


def test_blank_lines_before_a_pem_key_are_no_part_of_it():
    _, text = _pem(None)
    adapter = SnowflakeNativeAdapter(credentials={**ACCOUNT, "private_key": f"\n\n{text}"})
    assert isinstance(adapter._connect_kwargs()["private_key"], bytes)


def test_a_key_file_keeps_its_passphrase_beside_a_key_in_a_variable(monkeypatch):
    """The connector reads the file before the key, and opens it with the passphrase."""
    _, text = _pem("a passphrase")
    monkeypatch.setenv("SR_TEST_KEY", text)
    monkeypatch.setenv("SR_TEST_KEY_PASSPHRASE", "of the file")
    options = {
        "private_key_file": "a_key.p8",
        "private_key_env": "SR_TEST_KEY",
        "private_key_passphrase_env": "SR_TEST_KEY_PASSPHRASE",
    }
    login = SnowflakeNativeAdapter(options, credentials=ACCOUNT)._connect_kwargs()
    assert (login["private_key_file"], login["private_key_file_pwd"]) == ("a_key.p8", "of the file")
