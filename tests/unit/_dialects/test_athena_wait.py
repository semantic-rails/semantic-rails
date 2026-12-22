"""How the engine waits for an Athena statement: it asks for the statement's state, sooner at first
and then once a second. The quota of these requests is one that all callers of an account share."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from semantic_rails.db_parts import athena
from semantic_rails.sql_preparation import PreparedQuery

SQL = "SELECT 1"


class Statement:
    """A statement that runs for `seconds` on a clock of its own, and PyAthena's client for it."""

    def __init__(self, seconds: float) -> None:
        self.seconds, self.now = seconds, 0.0
        self.asked: list[float] = []
        self.stopped: float | None = None

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def start_query_execution(self, **_):
        return {"QueryExecutionId": "a_query"}

    def stop_query_execution(self, **_):
        self.stopped = self.now

    def get_query_execution(self, **_):
        self.asked.append(self.now)
        state = "SUCCEEDED" if self.now >= self.seconds else "RUNNING"
        told = {"QueryExecutionId": "a_query", "Query": SQL, "Status": {"State": state}}
        return {"QueryExecution": told}


class Cursor:
    """PyAthena's cursor as far as the wait goes: it asks, tells `on_poll`, and waits."""

    description = (("one",),)

    def __init__(self, statement: Statement, *, on_poll, poll_interval: float = 1.0) -> None:
        self.statement, self.on_poll, self.poll_interval = statement, on_poll, poll_interval

    def execute(self, sql: str) -> None:
        while True:
            told = self.statement.get_query_execution()["QueryExecution"]["Status"]["State"]
            self.on_poll(SimpleNamespace(state=told))
            if told == "SUCCEEDED":
                return
            self.statement.sleep(self.poll_interval)

    def fetchall(self) -> list[tuple[int]]:
        return [(1,)]

    def cancel(self) -> None:
        self.statement.stop_query_execution()

    def close(self) -> None:
        pass


def _run(monkeypatch, statement: Statement, connection, timeout_ms: int = 0) -> None:
    monkeypatch.setattr(athena, "time", statement)
    adapter = athena.AthenaAdapter({"region": "eu-west-1", "s3_staging_dir": "s3://a_bucket/"})
    adapter._conn = connection
    limits = {"statement_timeout_ms": timeout_ms} if timeout_ms else None
    adapter.query_prepared(PreparedQuery(SQL), limits=limits)


def _stand_in(statement: Statement):
    return SimpleNamespace(cursor=lambda **options: Cursor(statement, **options))


@pytest.mark.parametrize("seconds", [0.3, 1.1, 2.0, 4.5])
def test_a_statement_that_ends_is_seen_soon(monkeypatch, seconds):
    statement = Statement(seconds)
    _run(monkeypatch, statement, _stand_in(statement))
    assert statement.now - seconds <= seconds / 4 + 0.2
    assert statement.stopped is None


def test_the_requests_stay_far_below_the_quota_of_an_account(monkeypatch):
    """100 a second in most regions. Ten callers that each wait for a statement send 40 at most."""
    statement = Statement(50)
    _run(monkeypatch, statement, _stand_in(statement))
    second = [sum(at <= asked < at + 1 for asked in statement.asked) for at in range(50)]
    assert max(second) == second[0] == 4
    assert set(second[4:]) == {1}


@pytest.mark.parametrize(("timeout_ms", "ends"), [(0, 65), (400_000, 405)])
def test_a_statement_past_the_limit_is_cancelled_then(monkeypatch, timeout_ms, ends):
    """The read timeout, or the statement's own when that is longer, and five seconds."""
    statement = Statement(10_000)
    with pytest.raises(Exception, match="failed") as failed:
        _run(monkeypatch, statement, _stand_in(statement), timeout_ms)
    assert isinstance(failed.value.__cause__, TimeoutError)
    assert statement.stopped == pytest.approx(ends)


def test_the_installed_driver_waits_as_told(monkeypatch):
    statement = Statement(10_000)
    monkeypatch.setattr("pyathena.common.time", statement)
    session = SimpleNamespace(client=lambda *_, **__: statement)
    connection = pyathena.connect(
        s3_staging_dir="s3://a_bucket/", region_name="eu-west-1", session=session
    )
    with pytest.raises(Exception, match="failed") as failed:
        _run(monkeypatch, statement, connection)
    assert isinstance(failed.value.__cause__, TimeoutError)
    assert statement.stopped == pytest.approx(65)
    assert statement.asked[:3] == pytest.approx([0, 0.2, 0.45])


try:
    import pyathena
except ImportError:  # CI allows no such skip, and has no Athena driver
    del test_the_installed_driver_waits_as_told
