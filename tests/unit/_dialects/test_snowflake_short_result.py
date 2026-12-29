"""A Snowflake result with fewer rows than the server counted fails the call.

The driver checks that from 4.7.4 on. An older one hands over the rows that arrived, and an answer
would lack the others without a word.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from packaging.requirements import Requirement

from semantic_rails._connection import opened
from semantic_rails._warehouse_errors import StatementFailed
from semantic_rails.sql_ast import RenderedStatement

try:
    from snowflake.connector.network import SnowflakeRestful
except ImportError:  # the driver is an extra
    SnowflakeRestful = None

PYPROJECT = Path(__file__).parents[3] / "pyproject.toml"
BARE = SimpleNamespace(warehouse="snowflake", schema="main", root="", connection=None)
LOGIN = {"account": "a", "user": "u", "password": "p"}


def test_every_extra_asks_for_a_driver_that_checks() -> None:
    extras = tomllib.loads(PYPROJECT.read_text("utf-8"))["project"]["optional-dependencies"]
    asked = [
        Requirement(line)
        for lines in extras.values()
        for line in lines
        if line.startswith("snowflake-connector-python")
    ]
    assert len(asked) == 2  # `snowflake` and `all`
    assert not any(one.specifier.contains("4.7.3") for one in asked)


@pytest.mark.parametrize("arrived", [0, 2, 3])
def test_a_short_page_fails_the_statement(monkeypatch: pytest.MonkeyPatch, arrived: int) -> None:
    def fetch(self: Any, method: str, url: str, *_: Any, **__: Any) -> dict[str, Any]:
        data: dict[str, Any] = {"token": "t", "masterToken": "m", "sessionId": 1, "parameters": []}
        if "/login-request" not in url:
            column = {"name": "n", "type": "text", "nullable": True, "length": 9}
            column |= {"precision": None, "scale": None, "byteLength": None}
            data = {"queryId": "1", "rowtype": [column], "parameters": [], "total": 3}
            data |= {"rowset": [["x"]] * arrived, "queryResultFormat": "json"}
        return {"success": True, "code": None, "message": None, "data": data}

    # without it a login asks AWS, Azure and Google for the machine it runs on
    monkeypatch.setenv("SNOWFLAKE_DISABLE_PLATFORM_DETECTION", "true")
    monkeypatch.setattr(SnowflakeRestful, "fetch", fetch)
    with opened(BARE, LOGIN) as conn:
        assert conn is not None
        if arrived == 3:
            assert len(conn.run(RenderedStatement("select n", ()), purpose="answer").rows) == 3
            return
        with pytest.raises(StatementFailed) as failed:
            conn.run(RenderedStatement("select n", ()), purpose="answer")
    assert f"{arrived} row(s) but the server reported 3" in failed.value.error.message


if SnowflakeRestful is None:
    del test_a_short_page_fails_the_statement
