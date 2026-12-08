"""Fixtures for the router's unit tests (boundary 3).

The packages:

Each fixture asserts its package loads with no error, so a package that the loader refuses shows up
as a fault of this file, not of the router."""

from __future__ import annotations

import calendar
import datetime as dt

import pytest

from semantic_rails.call import ParsedCall, ParsedMetric, ParsedTime
from semantic_rails.grammar import ChainStep, Comparison, ForEntry, Lit, NameRef, Period, Reference


# ---------------------------------------------------------------- building a call by hand
def _ref(text: str) -> Reference:
    """'any(user).country' -> Reference((ChainStep('user', any=True), ChainStep('country')))."""
    steps = []
    for part in text.split("."):
        if part.startswith("any(") and part.endswith(")"):
            steps.append(ChainStep(part[4:-1], any=True))
        else:
            steps.append(ChainStep(part))
    return Reference(tuple(steps))


def _month(text: str) -> Period:
    year, month = (int(x) for x in text.split("-"))
    last = calendar.monthrange(year, month)[1]
    return Period(text, "month", dt.date(year, month, 1), dt.date(year, month, last))


def _time(
    start: str | None = None,
    end: str | None = None,
    *,
    grain: str | None = None,
    clock: str | None = None,
) -> ParsedTime:
    return ParsedTime(
        _month(start) if start else None,
        _month(end) if end else None,
        grain,
        _ref(clock) if clock else None,
        None,
        None,
    )


def _eq(name: str, value: str) -> Comparison:
    return Comparison(_ref(name), "=", Lit("text", value))


def _call(metrics=(), *, by=(), where=(), for_=(), time=None) -> ParsedCall:
    """metrics: a defined name, or (name, formula) for a composition."""
    parsed = []
    for m in metrics:
        if isinstance(m, tuple):
            parsed.append(ParsedMetric(m[0], m[1], True))
        else:
            parsed.append(ParsedMetric(m, NameRef(m), False))
    return ParsedCall(
        metrics=tuple(parsed),
        by=tuple(_ref(b) for b in by),
        where=tuple(where),
        for_=tuple(for_),
        having=(),
        time=time,
        order=(),
        limit=50,
        offset=0,
        dry_run=False,
    )


class Build:
    ref = staticmethod(_ref)
    month = staticmethod(_month)
    time = staticmethod(_time)
    eq = staticmethod(_eq)
    call = staticmethod(_call)
    ForEntry = ForEntry


@pytest.fixture(scope="session")
def build() -> type[Build]:
    return Build


# ---------------------------------------------------------------- loading
def _load(files: dict[str, str], root: str):
    from semantic_rails.loader import load_package_texts

    result = load_package_texts(files, root=root)
    errors = [(f.code, f.file, f.line) for f in result.findings if f.severity == "error"]
    assert not errors and result.loaded is not None, (
        f"the test package {root!r} must load (a fault of tests/unit/router/conftest.py): {errors}"
    )
    return result.loaded


def _header(name: str) -> str:
    return f"package: {name}\nwarehouse: duckdb\nschema: {name}\n"


@pytest.fixture(scope="session")
def pigeon_files(_pigeon_texts_once) -> dict[str, str]:
    return dict(_pigeon_texts_once)


@pytest.fixture(scope="session")
def pigeon(pigeon_load):
    assert pigeon_load.loaded is not None, [(f.code, f.file, f.line) for f in pigeon_load.findings]
    return pigeon_load.loaded


def _without_routes(graph: str) -> str:
    kept = graph.split("\n# Where there is more than one way")[0]
    assert "routes:" not in kept
    return kept + "\n"


@pytest.fixture(scope="session")
def pigeon_no_routes(pigeon_files):
    """Pigeon with `routes:` removed from graph.yml. It loads, with a warning."""
    files = dict(pigeon_files)
    files["graph.yml"] = _without_routes(files["graph.yml"])
    return _load(files, "pigeon")


@pytest.fixture(scope="session")
def pigeon_no_accounts(pigeon_files):
    """Account with no table that holds it as primary or unique."""
    files = dict(pigeon_files)
    del files["models/accounts.yml"]
    return _load(files, "pigeon")


@pytest.fixture(scope="session")
def pigeon_role_routes(pigeon_files):
    """Route lines that end on a role (`as owner`)."""
    files = dict(pigeon_files)
    files["graph.yml"] = files["graph.yml"].rstrip("\n") + (
        "\n  accounts -> user: as owner"
        "\n  sms_sends -> user: through account as owner"
        "\n  campaigns -> user: through account as owner\n"
    )
    return _load(files, "pigeon")


@pytest.fixture(scope="session")
def pigeon_clockless_measure(pigeon_files):
    """A count from a table with no clock (campaigns lists no clock)."""
    files = dict(pigeon_files)
    files["models/campaigns.yml"] = (
        files["models/campaigns.yml"].rstrip("\n") + "\nmeasures:\n  campaigns: count()\n"
    )
    return _load(files, "pigeon")


@pytest.fixture(scope="session")
def pigeon_measure_prefix(pigeon_files):
    """A measure pins another way with a prefix, count_distinct(campaign.account)."""
    files = dict(pigeon_files)
    files["models/email_sends.yml"] = (
        files["models/email_sends.yml"].rstrip("\n")
        + "\n  campaign_accounts: count_distinct(campaign.account)\n"
    )
    return _load(files, "pigeon")


@pytest.fixture(scope="session")
def two_clocks():
    """ "Clocks": a table with two clocks, one measure pinned (`by paid_at`)."""
    return _load(
        {
            "package.yml": _header("shop"),
            "graph.yml": "entities: [customer]\n",
            "models/customers.yml": (
                "table: customers\nkeys:\n  customer_id: primary customer\ndimensions: [segment]\n"
            ),
            "models/orders.yml": (
                "table: orders\nkeys:\n  customer_id: foreign customer\n"
                "clocks: [ordered_at, paid_at]\n"
                "measures:\n  orders: count()\n  paid_orders: count() by paid_at\n"
            ),
        },
        "shop",
    )


@pytest.fixture(scope="session")
def chain():
    """`order_items` borrows `order.ordered_at`; it reaches customer by the one plain way
    `order.customer` and order by its own key."""
    return _load(
        {
            "package.yml": _header("shop"),
            "graph.yml": "entities: [customer, order]\nlinks:\n  order -> customer: orders\n",
            "models/customers.yml": (
                "table: customers\nkeys:\n  customer_id: primary customer\ndimensions: [segment]\n"
            ),
            "models/orders.yml": (
                "table: orders\nkeys:\n  order_id: primary order\n"
                "  customer_id: foreign customer\nclocks: [ordered_at]\n"
                "measures:\n  orders: count()\n"
            ),
            "models/order_items.yml": (
                "table: order_items\nkeys:\n  order_id: foreign order\n"
                "clocks: [order.ordered_at]\ndimensions: [sku]\n"
                "measures:\n  items: count()\n"
            ),
        },
        "shop",
    )


@pytest.fixture(scope="session")
def held_midway():
    """Rule 3: `deliveries` holds plain keys of order and store. `order -> store` and
    `store -> region` are links, so `order.store.region` would pass through store, which the table
    already holds a key of: the one way to region is `store.region`."""
    return _load(
        {
            "package.yml": _header("stores"),
            "graph.yml": (
                "entities: [region, store, order]\nlinks:\n  order -> store: orders\n"
                "  store -> region: stores\n"
            ),
            "models/regions.yml": "table: regions\nkeys:\n  region_id: primary region\ndimensions: [region_name]\n",
            "models/stores.yml": (
                "table: stores\nkeys:\n  store_id: primary store\n"
                "  region_id: foreign region\ndimensions: [store_name]\n"
            ),
            "models/orders.yml": (
                "table: orders\nkeys:\n  order_id: primary order\n"
                "  store_id: foreign store\nclocks: [ordered_at]\n"
            ),
            "models/deliveries.yml": (
                "table: deliveries\nkeys:\n  order_id: foreign order\n"
                "  store_id: foreign store\nclocks: [delivered_at]\n"
                "measures:\n  deliveries: count()\n"
            ),
        },
        "stores",
    )


@pytest.fixture(scope="session")
def role_route_over_single_way():
    """Rule 4: "A `routes` line may name a role key, and it wins over a single plain way." `gift_cards`
    reaches customer by the one plain way `order.customer`; its routes line starts from its role key
    `gift` ("The first name may be a role key of that model")."""
    return _load(
        {
            "package.yml": _header("gifts"),
            "graph.yml": (
                "entities: [customer, order]\nlinks:\n  order -> customer: orders\n"
                "routes:\n  gift_cards -> customer: through gift\n"
            ),
            "models/customers.yml": (
                "table: customers\nkeys:\n  customer_id: primary customer\ndimensions: [segment]\n"
            ),
            "models/orders.yml": (
                "table: orders\nkeys:\n  order_id: primary order\n"
                "  customer_id: foreign customer\nclocks: [ordered_at]\n"
            ),
            "models/gift_cards.yml": (
                "table: gift_cards\nkeys:\n  order_id: foreign order\n"
                "  gift_order_id: foreign order as gift\nclocks: [issued_at]\n"
                "measures:\n  gift_cards: count()\n"
            ),
        },
        "gifts",
    )


@pytest.fixture(scope="session")
def bridge():
    return _load(
        {
            "package.yml": _header("tags"),
            "graph.yml": "entities: [account, tag]\nlinks:\n  tag <-> account: account_tags\n",
            "models/accounts.yml": (
                "table: accounts\nkeys:\n  account_id: primary account\n"
                "dimensions: [plan]\nmeasures:\n  accounts: count()\n"
            ),
            "models/tags.yml": "table: tags\nkeys:\n  tag_id: primary tag\ndimensions: [tag_name]\n",
            "models/account_tags.yml": (
                "table: account_tags\nkeys:\n  account_id: foreign account\n  tag_id: foreign tag\n"
            ),
        },
        "tags",
    )


@pytest.fixture(scope="session")
def one_to_one():
    return _load(
        {
            "package.yml": _header("profiles"),
            "graph.yml": "entities: [account, profile]\nlinks:\n  profile -> account: profiles\n",
            "models/accounts.yml": (
                "table: accounts\nkeys:\n  account_id: primary account\n"
                "measures:\n  accounts: count()\n"
            ),
            "models/profiles.yml": (
                "table: profiles\nkeys:\n  profile_id: primary profile\n"
                "  account_id: unique account\n"
            ),
            "models/events.yml": (
                "table: events\nkeys:\n  account_id: foreign account\n"
                "clocks: [happened_at]\nmeasures:\n  events: count()\n"
            ),
        },
        "profiles",
    )


@pytest.fixture(scope="session")
def two_starts():
    """Rules 5 and 6: from events, account and team both have a role `owner`, and user hangs off both
    account and team by a `->` link."""
    return _load(
        {
            "package.yml": _header("teams"),
            "graph.yml": (
                "entities: [account, team, user]\nlinks:\n  user -> account: users\n"
                "  user -> team: users\n"
            ),
            "models/users.yml": (
                "table: users\nkeys:\n  user_id: primary user\n"
                "  account_id: foreign account\n  team_id: foreign team\n"
                "dimensions: [country]\n"
            ),
            "models/accounts.yml": (
                "table: accounts\nkeys:\n  account_id: primary account\n"
                "  owner_user_id: foreign user as owner\n"
            ),
            "models/teams.yml": (
                "table: teams\nkeys:\n  team_id: primary team\n"
                "  lead_user_id: foreign user as owner\n"
            ),
            "models/events.yml": (
                "table: events\nkeys:\n  account_id: foreign account\n"
                "  team_id: foreign team\nclocks: [happened_at]\n"
                "measures:\n  events: count()\n"
            ),
            # rule 5: a table's own role wins the short name over the reached account's `owner`
            "models/tickets.yml": (
                "table: tickets\nkeys:\n  account_id: foreign account\n"
                "  assignee_user_id: foreign user as owner\nclocks: [opened_at]\n"
                "measures:\n  tickets: count()\n"
            ),
        },
        "teams",
    )


def _dated_files() -> dict[str, str]:
    return {
        "package.yml": _header("dated"),
        "graph.yml": (
            "entities: [account, user, customer, order, store]\nlinks:\n"
            "  user -> account: user_accounts\n  order -> customer: orders\n"
            "  order -> store: orders\n"
        ),
        "models/accounts.yml": (
            "table: accounts\nkeys:\n  account_id: primary account\n"
            "clocks: [created_at]\nmeasures:\n  accounts: count()\n"
        ),
        "models/account_plans.yml": (
            "table: account_plans\nkeys:\n  account_id: unique account\n"
            "valid: [valid_from, valid_to]\ndimensions: [plan]\n"
        ),
        "models/orders.yml": (
            "table: orders\nkeys:\n  order_id: primary order\n"
            "  customer_id: foreign customer\n  store_id: foreign store\n"
            "  account_id: foreign account\nclocks: [ordered_at]\n"
            "measures:\n  orders: count()\n"
        ),
        "models/tickets.yml": (
            "table: tickets\nkeys:\n  account_id: foreign account\nmeasures:\n  tickets: count()\n"
        ),
        "models/balances.yml": (
            "table: balances\nkeys:\n  account_id: foreign account\n"
            "clocks: [balance_date]\nsnapshot: {of: account, every: balance_date}\n"
            "measures:\n  balance: last(balance_usd)\n"
        ),
        "models/user_accounts.yml": (
            "table: user_accounts\nkeys:\n  user_id: unique user\n"
            "  account_id: foreign account\nvalid: [valid_from, valid_to]\n"
        ),
        "models/emails.yml": (
            "table: emails\nkeys:\n  user_id: foreign user\nclocks: [sent_at]\n"
            "measures:\n  emails: count()\n"
        ),
        "models/customers.yml": (
            "table: customers\nkeys:\n  customer_id: primary customer\n"
            "measures:\n  customers: count()\n"
        ),
        "models/store_regions.yml": (
            "table: store_regions\nkeys:\n  store_id: unique store\n"
            "valid: [valid_from, valid_to]\ndimensions: [region]\n"
        ),
    }


@pytest.fixture(scope="session")
def dated():
    """Rule 10: `account_plans` is a dated side table of account (unique + valid:); `user_accounts` a
    dated link; `store_regions` a dated side table of store, read after any(order)."""
    return _load(_dated_files(), "dated")


@pytest.fixture(scope="session")
def dated_members_with_two_clocks():
    """`dated` whose member table, orders, has two clocks of its own."""
    files = _dated_files()
    assert files["models/orders.yml"].count("clocks: [ordered_at]") == 1
    files["models/orders.yml"] = files["models/orders.yml"].replace(
        "clocks: [ordered_at]", "clocks: [ordered_at, shipped_at]"
    )
    return _load(files, "dated")


@pytest.fixture(scope="session")
def dated_members_with_no_clock():
    """`dated` whose member table, orders, has no clock."""
    files = _dated_files()
    assert files["models/orders.yml"].count("clocks: [ordered_at]\n") == 1
    files["models/orders.yml"] = files["models/orders.yml"].replace("clocks: [ordered_at]\n", "")
    return _load(files, "dated")


@pytest.fixture(scope="session")
def key_shapes():
    """A key of several columns (`currency + rate_date: primary daily_rate`), a foreign line naming
    them in the other order (paired by name), and a derived key column (`slot_key`, the change after
    freezing)."""
    return _load(
        {
            "package.yml": _header("keys"),
            "graph.yml": "entities: [daily_rate, slot]\n",
            "models/rates.yml": (
                "table: rates\nkeys:\n  currency + rate_date: primary daily_rate\n"
                "dimensions: [rate]\n"
            ),
            "models/payments.yml": (
                "table: payments\nkeys:\n  rate_date + currency: foreign daily_rate\n"
                "clocks: [paid_at]\nmeasures:\n  payments: count()\n"
            ),
            "models/slots.yml": "table: slots\nkeys:\n  slot_id: primary slot\ndimensions: [slot_name]\n",
            "models/matches.yml": (
                "table: matches\nderived:\n"
                "  slot_key: if(slot_id starts_with 'SLOT-', substr(slot_id, 6), slot_id)\n"
                "keys:\n  slot_key: foreign slot\nclocks: [processed_at]\n"
                "measures:\n  matches: count()\n"
            ),
        },
        "keys",
    )
