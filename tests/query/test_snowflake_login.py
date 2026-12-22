"""What the installed Snowflake connector sends at login for the session, with no login.

The engine gives the connector its `timezone` option, once, when a call opens its connection, and
the day a week starts on. A named profile holds session parameters of its own, and these must reach
the session too, so there the week's day is set after the login.
"""

from __future__ import annotations

from importlib.util import find_spec

import pytest

from semantic_rails.db_parts.snowflake import SnowflakeNativeAdapter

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

    profile = {
        "account": "example",
        "user": "reader",
        "password": "example",
        "session_parameters": {"QUERY_TAG": "of the profile", "TIMEZONE": "Asia/Tokyo"},
    }
    monkeypatch.setattr(connection.Auth, "authenticate", authenticate)
    monkeypatch.setattr(connection, "CONFIG_MANAGER", {"connections": {"reporting": profile}})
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
    sent = at_login(SnowflakeNativeAdapter(options=options), "UTC")
    assert (sent["TIMEZONE"], sent["QUERY_TAG"]) == ("UTC", "of the call")
    assert sent["WEEK_START"] == 1  # Monday, whatever the account's or the user's default


@pytest.mark.parametrize(("zone", "opened_in"), [("UTC", "UTC"), ("", "Asia/Tokyo")])
def test_a_named_profile_keeps_its_other_session_parameters(at_login, zone, opened_in):
    sent = at_login(SnowflakeNativeAdapter("reporting"), zone)
    assert (sent["TIMEZONE"], sent["QUERY_TAG"]) == (opened_in, "of the profile")
