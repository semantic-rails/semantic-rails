"""A fault beside another one: the loader lists the findings of each and never raises.

"Pure; never raises, whatever the texts hold", and "a file that fails steps R to G is left out of
the cross-file rules", so that one fault is not reported again as a fault of what depends on it
(`load_package_texts`). Each case gives every finding of the package: its code, file and line.
"""

from __future__ import annotations

import pytest

ACCOUNTS = """\
table: accounts
keys: {id: primary account}
measures: {accounts: count()}
"""
REFUSED = """\
table: orders
keys: {account_id: foreign account}
measures: {spent: sum(}
"""
OWNED = """\
table: orders
keys: {owner_id: foreign account as owner}
measures: {spent: sum(amount)}
"""
BY_OWNER = "of_a: spent where owner.name = 'a'\n"
GRAPH = "entities: [account]\n"
LOOP = "one: two\ntwo: one\n"
CASES = {
    # A metric whose own formula names what did not load, and whose for: entry reads the loop.
    "a loop of metrics and a refused measure": (
        {
            "graph.yml": GRAPH,
            "models/accounts.yml": ACCOUNTS,
            "models/orders.yml": REFUSED,
            "metrics/all.yml": LOOP + "both: {is: spent, for: [account with one > 0]}\n",
        },
        [("metric_cycle", "metrics/all.yml", 1), ("bad_call", "models/orders.yml", 3)],
    ),
    "a metric that reads a loop, and a refused measure": (
        {
            "graph.yml": GRAPH,
            "models/accounts.yml": ACCOUNTS,
            "models/orders.yml": REFUSED,
            "metrics/all.yml": LOOP
            + "three: one + accounts\nboth: {is: spent, for: [account with three > 0]}\n",
        },
        [("metric_cycle", "metrics/all.yml", 1), ("bad_call", "models/orders.yml", 3)],
    ),
    "a number as a key of routes": (
        {"graph.yml": GRAPH + "routes:\n  1: through account\n", "models/accounts.yml": ACCOUNTS},
        [("bad_name", "graph.yml", 3)],
    ),
    "a date, a fraction and nothing as keys of routes": (
        {
            "graph.yml": GRAPH + "routes:\n  2026-01-01: a\n  1.5: b\n  ~: c\n",
            "models/accounts.yml": ACCOUNTS,
        },
        [("bad_name", "graph.yml", 2)] * 3,
    ),
    "a role of an entity that an unreadable graph.yml does not give": (
        {"graph.yml": "entities: 1\n", "models/orders.yml": OWNED, "metrics/all.yml": BY_OWNER},
        [("bad_value", "graph.yml", 1)],
    ),
    "a role of an entity that graph.yml does not list": (
        {
            "graph.yml": GRAPH,
            "models/accounts.yml": ACCOUNTS,
            "models/orders.yml": OWNED.replace("foreign account", "foreign acount"),
            "metrics/all.yml": BY_OWNER,
        },
        [("unknown_entity", "models/orders.yml", 2)],
    ),
    "a role with no graph.yml, beside a name nothing defines": (
        {
            "models/orders.yml": OWNED,
            "metrics/all.yml": "of_a: spent where owner.name = 'a' and nobody.name = 'b'\n",
        },
        [("unknown_name", "metrics/all.yml", 1), ("unknown_entity", "models/orders.yml", 2)],
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_each_fault_is_reported_once(name, load, show):
    files, expected = CASES[name]
    result = load({"package.yml": "warehouse: duckdb\nschema: main\n", **files})
    assert [(f.code, f.file, f.line) for f in result.findings] == expected, show(result)
    assert result.loaded is None


def test_a_metric_that_only_a_for_entry_names_is_read_for_its_ways(load, show):
    """A for: entry on a loop is left out of the census. One on a sound metric is not, also when no
    formula names that metric."""
    result = load(
        {
            "package.yml": "warehouse: duckdb\nschema: main\n",
            "graph.yml": "entities: [account, page]\n",
            "models/accounts.yml": ACCOUNTS,
            "models/visits.yml": "table: visits\nkeys: {page_id: foreign page}\nmeasures: {visits: count()}\n",
            "metrics/all.yml": "two: accounts + 2\nvisited: {is: visits / 2, for: [page with two > 3]}\n",
        }
    )
    errors = [(f.code, f.file, f.line, f.problem) for f in result.findings if f.severity == "error"]
    problem = "visited reads accounts by page, which accounts reaches by no way."
    assert errors == [("no_way", "metrics/all.yml", 2, problem)], show(result)
