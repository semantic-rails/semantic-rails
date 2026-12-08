"""Fixtures for the seam's the unit tests tests.

- without its `routes` line;
- with `shared: true` on one model ("shared only tightens");
- with `users` made a dated table (`valid:`, and `unique` for `primary`), so the link `user ->
  account` is dated (dated links and dated attributes under a condition);
- with `internal: true` on the measure `emails_sent` (unchanged);
- with only its `warehouse:` line changed, to `postgres`, which binds parameters, and to
  `clickhouse`, which does not.

Nothing is written; the Pigeon files are only read."""

from __future__ import annotations

import datetime as dt

import pytest

from semantic_rails.call import Call, parse_call
from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.loader import load_package_texts
from semantic_rails.routing import RoutedCall, route_call

ROUTE_LINE = (
    "  email_sends -> account: through user      # the sender's account, not the campaign's"
)

# A moment handed to build_statements (`now` is passed in). Any aware moment will do; no test reads
# a number that depends on it.
NOW = dt.datetime(2026, 6, 30, 12, 0, tzinfo=dt.UTC)


def _texts(texts) -> dict[str, str]:
    return dict(texts)


def _edit(texts: dict[str, str], path: str, old: str, new: str) -> dict[str, str]:
    assert old in texts[path], f"{path} no longer holds {old!r}"
    out = dict(texts)
    out[path] = texts[path].replace(old, new)
    return out


def _load(texts: dict[str, str]):
    result = load_package_texts(texts, root="pigeon")
    assert result.loaded is not None, [(f.code, f.file, f.line) for f in result.findings]
    return result.loaded


@pytest.fixture(scope="session")
def pigeon(pigeon_load):
    """Pigeon as a LoadedPackage."""
    assert pigeon_load.loaded is not None
    return pigeon_load.loaded


@pytest.fixture(scope="session")
def pigeon_no_routes(_pigeon_texts_once):
    """Pigeon without its routes line: it still loads, with the warning route_needed."""
    texts = _texts(_pigeon_texts_once)
    texts = _edit(texts, "graph.yml", "routes:\n" + ROUTE_LINE + "\n", "")
    return _load(texts)


@pytest.fixture(scope="session")
def pigeon_sms_shared(_pigeon_texts_once):
    """Pigeon with `shared: true` on models/sms_sends.yml."""
    texts = _texts(_pigeon_texts_once)
    texts = _edit(texts, "models/sms_sends.yml", "measures:\n", "shared: true\nmeasures:\n")
    return _load(texts)


@pytest.fixture(scope="session")
def pigeon_owner_route(_pigeon_texts_once):
    """Pigeon with the routes line `accounts -> user: as owner` (row_by_name)."""
    texts = _texts(_pigeon_texts_once)
    texts = _edit(texts, "graph.yml", ROUTE_LINE, ROUTE_LINE + "\n  accounts -> user: as owner")
    return _load(texts)


@pytest.fixture(scope="session")
def pigeon_users_dated(_pigeon_texts_once):
    """Pigeon whose users table is dated: `valid: [valid_from, valid_to]`, and `unique` for `primary`
    (primary with valid: is a load error whose fix is unique). The link user -> account, held by
    users, is then a dated link, and user's attributes come from a dated table."""
    texts = _texts(_pigeon_texts_once)
    texts = _edit(texts, "models/users.yml", "user_id: primary user", "user_id: unique user")
    texts = _edit(
        texts,
        "models/users.yml",
        "clocks: [created_at]\n",
        "clocks: [created_at]\nvalid: [valid_from, valid_to]\n",
    )
    return _load(texts)


READING_METRICS = (
    "delivery_rate_change: delivery_rate - previous(delivery_rate)\n"
    "eu_emails: emails_sent where account.region = 'EU'\n"
    "emails_from_sms_accounts:\n"
    "  is: emails_sent\n"
    "  for: [account with sms_sent > 1 over window]\n"
)


@pytest.fixture(scope="session")
def pigeon_reading_metrics(_pigeon_texts_once):
    """Pigeon with metrics/reading.yml: three more metrics that read other definitions."""
    texts = _texts(_pigeon_texts_once)
    texts["metrics/reading.yml"] = READING_METRICS
    return _load(texts)


@pytest.fixture(scope="session")
def pigeon_internal_emails_sent(_pigeon_texts_once):
    """Pigeon whose emails_sent is an `internal: true` helper; delivery_rate still reads it."""
    texts = _texts(_pigeon_texts_once)
    texts = _edit(
        texts,
        "models/email_sends.yml",
        "  emails_sent: count()\n",
        "  emails_sent:\n    is: count()\n    internal: true\n",
    )
    return _load(texts)


@pytest.fixture(scope="session")
def pigeon_postgres(_pigeon_texts_once):
    """Pigeon on PostgreSQL, whose adapter binds parameters."""
    texts = _texts(_pigeon_texts_once)
    return _load(_edit(texts, "package.yml", "warehouse: duckdb", "warehouse: postgres"))


@pytest.fixture(scope="session")
def pigeon_clickhouse(_pigeon_texts_once):
    """Pigeon on ClickHouse, whose adapter binds nothing."""
    texts = _texts(_pigeon_texts_once)
    return _load(_edit(texts, "package.yml", "warehouse: duckdb", "warehouse: clickhouse"))


@pytest.fixture(scope="session")
def parsed():
    def make(call: dict):
        return parse_call(Call.model_validate(call))

    return make


@pytest.fixture(scope="session")
def routed(parsed):
    """A call routed on a package; the test needs a RoutedCall, not a Refusal."""

    def make(package, call: dict) -> RoutedCall:
        out = route_call(package, parsed(call))
        assert isinstance(out, RoutedCall), out
        return out

    return make


@pytest.fixture(scope="session")
def account_view() -> CallerView:
    """A condition on account."""
    return CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})}
    )


@pytest.fixture(scope="session")
def user_view() -> CallerView:
    """A condition on user."""
    return CallerView(
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
    )


@pytest.fixture(scope="session")
def now() -> dt.datetime:
    return NOW
