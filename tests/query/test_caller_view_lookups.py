"""A caller's row condition holds on a looked-up row whose key several rows share.

The package, `chain`: a customer's store is held by a dated table, `customer_levels` (`valid:`),
which also names the customer's `referrer`; `store -> region` is held by `stores`. `visits` (no
clock, read as of now) and `trips` (one clock, read at each trip's time) count rows that hold a
customer and a store. Customer 10 was at store 1 (Oslo) until February 2026 and is at store 2
(Lima) since; customer 12 has two versions open at once, at stores 1 and 2.

Under a view that shows only store 1, a looked-up version held at store 2 is a row the view hides:
what it holds reads blank, exactly as if it were not in the warehouse, and the counts beside the
answer count only the versions the view shows. A condition on the dated table's own entity is
tested by the key, as for any looked-up table.

The package `bridge`: `memberships` (user <-> team) also holds the org of each membership. Under a
view on org, a membership the view hides is not counted beside an `any(team)` answer, even when
another membership of the same user is shown.

The live PostgreSQL and ClickHouse tests use the same packages and expected rows.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any

import pytest

from semantic_rails import CallerView, RowCondition, query, values

GRAPH = """\
entities: [customer, store, region]
links:
  customer -> store: customer_levels
  store -> region: stores
"""

MODELS = {
    "customers": """\
table: customers
keys:
  customer_id: primary customer
dimensions: [segment]
measures:
  customers: count()
""",
    "customer_levels": """\
table: customer_levels
keys:
  customer_id: unique customer
  store_id: foreign store
  referrer_id: foreign customer as referrer
valid: [valid_from, valid_to]
dimensions: [note]
""",
    "stores": """\
table: stores
keys:
  store_id: primary store
  region_id: foreign region
dimensions: [city]
measures:
  stores: count()
""",
    "regions": """\
table: regions
keys:
  region_id: primary region
dimensions: [name]
""",
    "visits": """\
table: visits
keys:
  customer_id: foreign customer
  store_id: foreign store
dimensions: [purpose]
measures:
  visits: count()
""",
    "trips": """\
table: trips
keys:
  customer_id: foreign customer
  store_id: foreign store
clocks: [trip_at]
measures:
  trips: count()
""",
}

TABLES: dict[str, Any] = {
    "customers": (
        [("customer_id", "int"), ("segment", "text")],
        [(10, "retail"), (11, "retail"), (12, "trade")],
    ),
    # customer 10 moved from store 1 to store 2; customer 12 has two versions open at once
    "customer_levels": (
        [
            ("customer_id", "int"),
            ("store_id", "int"),
            ("referrer_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("note", "text"),
        ],
        [
            (10, 1, 11, "2025-01-01 00:00:00", "2026-02-01 00:00:00", "n10a"),
            (10, 2, 11, "2026-02-01 00:00:00", None, "n10b"),
            (11, 1, 10, "2025-01-01 00:00:00", None, "n11"),
            (12, 1, 10, "2025-01-01 00:00:00", None, "n12a"),
            (12, 2, 10, "2025-06-01 00:00:00", None, "n12b"),
        ],
    ),
    "stores": (
        [("store_id", "int"), ("region_id", "int"), ("city", "text")],
        [(1, 1, "Oslo"), (2, 2, "Lima")],
    ),
    "regions": ([("region_id", "int"), ("name", "text")], [(1, "North"), (2, "South")]),
    "visits": (
        [("customer_id", "int"), ("store_id", "int"), ("purpose", "text")],
        [(10, 1, "buy"), (11, 1, "look"), (12, 1, "buy")],
    ),
    "trips": (
        [("customer_id", "int"), ("store_id", "int"), ("trip_at", "timestamp")],
        [
            (10, 1, "2025-06-01 00:00:00"),
            (10, 1, "2026-06-01 00:00:00"),
            (11, 1, "2026-06-01 00:00:00"),
        ],
    ),
}

BRIDGE_GRAPH = """\
entities: [user, team, org]
links:
  user -> org: users
  user <-> team: memberships
"""

BRIDGE_MODELS = {
    "users": """\
table: users
keys:
  user_id: primary user
  org_id: foreign org
dimensions: [user_name]
measures:
  users: count()
""",
    "teams": """\
table: teams
keys:
  team_id: primary team
dimensions: [team_name]
""",
    "orgs": """\
table: orgs
keys:
  org_id: primary org
dimensions: [org_name]
""",
    "memberships": """\
table: memberships
keys:
  user_id: foreign user
  team_id: foreign team
  org_id: foreign org
dimensions: [kind]
""",
}

# user 2's only membership is held under org 2; team 20 has no row in teams
BRIDGE_TABLES: dict[str, Any] = {
    "users": (
        [("user_id", "int"), ("org_id", "int"), ("user_name", "text")],
        [(1, 1, "u1"), (2, 1, "u2"), (3, 1, "u3")],
    ),
    "teams": ([("team_id", "int"), ("team_name", "text")], [(10, "ten"), (30, "thirty")]),
    "orgs": ([("org_id", "int"), ("org_name", "text")], [(1, "one"), (2, "two")]),
    "memberships": (
        [("user_id", "int"), ("team_id", "int"), ("org_id", "int"), ("kind", "text")],
        [(1, 10, 1, "a"), (1, 20, 1, "b"), (2, 20, 2, "c"), (3, 30, 2, "d"), (3, 10, 1, "e")],
    ),
}


def _view(**conditions: tuple[str, dict[str, Any]]) -> CallerView:
    return CallerView(
        row_conditions={
            entity: RowCondition(where=where, params=params)
            for entity, (where, params) in conditions.items()
        }
    )


OSLO = ("city = :city", {"city": "Oslo"})
OSLO_VIEW = _view(store=OSLO)
NORTH_VIEW = _view(region=("name = :name", {"name": "North"}))
OSLO_AND_10_11 = _view(store=OSLO, customer=("customer_id = :ids", {"ids": [10, 11]}))
OSLO_AND_10_12 = _view(store=OSLO, customer=("customer_id = :ids", {"ids": [10, 12]}))
ONLY_10_11 = _view(customer=("customer_id = :ids", {"ids": [10, 11]}))
ORG_ONE = _view(org=("org = :ids", {"ids": [1]}))

BY_NOTE = {"metrics": ["visits"], "by": ["customer", "customer.note"]}
ROLE_LISTING = {"by": ["note", "referrer", "referrer.note"]}
BRIDGE_CALL = {"metrics": ["users"], "by": ["user", "any(team).team_name"]}

CASES = {
    # call, view, rows
    "count_as_of_now": (BY_NOTE, OSLO_VIEW, [[10, None, 1], [11, "n11", 1], [12, "n12a", 1]]),
    "count_the_key_the_version_holds": (
        {"metrics": ["visits"], "by": ["customer", "customer.store"]},
        OSLO_VIEW,
        [[10, None, 1], [11, 1, 1], [12, 1, 1]],
    ),
    "count_two_hops": (BY_NOTE, NORTH_VIEW, [[10, None, 1], [11, "n11", 1], [12, "n12a", 1]]),
    "count_two_conditions": (BY_NOTE, OSLO_AND_10_11, [[10, None, 1], [11, "n11", 1]]),
    "count_at_the_row_clock": (
        {"metrics": ["trips"], "by": ["customer", "customer.note"]},
        OSLO_VIEW,
        [[10, "n10a", 1], [10, None, 1], [11, "n11", 1]],
    ),
    "count_where": ({"metrics": ["visits"], "where": ["customer.note = 'n10b'"]}, OSLO_VIEW, [[0]]),
    "count_through_a_role_in_a_chain": (
        {"metrics": ["visits"], "by": ["customer", "customer.referrer.note"]},
        OSLO_VIEW,
        [[10, None, 1], [11, None, 1], [12, None, 1]],
    ),
    "listing_through_a_role": (
        ROLE_LISTING,
        OSLO_VIEW,
        [["n10a", 11, "n11"], ["n11", 10, None], ["n12a", 10, None]],
    ),
    "listing_where": (
        {"by": ["purpose", "customer"], "where": ["customer.note = 'n10b'"]},
        OSLO_VIEW,
        [],
    ),
    # the referrer's version passes the store condition and fails the customer one (11 is
    # hidden), or fails the store one (10's current version is at store 2)
    "listing_through_a_role_under_two_conditions": (
        ROLE_LISTING,
        OSLO_AND_10_12,
        [["n10a", 11, None], ["n12a", 10, None]],
    ),
}

# a condition on the dated table's own entity alone: tested by the key, as before
CONTROLS = {
    "count_as_of_now": (BY_NOTE, [[10, "n10b", 1], [11, "n11", 1]]),
    "count_at_the_row_clock": (
        {"metrics": ["trips"], "by": ["customer", "customer.note"]},
        [[10, "n10a", 1], [10, "n10b", 1], [11, "n11", 1]],
    ),
}


@pytest.fixture(scope="module")
def chain(tmp_path_factory, duckdb_built):
    """The chain package on DuckDB."""
    root = tmp_path_factory.mktemp("chain")
    return duckdb_built(root, graph=GRAPH, models=MODELS, tables=TABLES, name="chain")


@pytest.fixture(scope="module")
def bridge(tmp_path_factory, duckdb_built):
    """The bridge package on DuckDB."""
    root = tmp_path_factory.mktemp("bridge")
    return duckdb_built(
        root, graph=BRIDGE_GRAPH, models=BRIDGE_MODELS, tables=BRIDGE_TABLES, name="bridge"
    )


def _counts(result: Any, step: str) -> dict[str, tuple[int, int | None]]:
    return {u.case: (u.rows, u.keys) for u in result.unmatched if u.step == step}


@pytest.mark.parametrize(("call", "view", "rows"), CASES.values(), ids=CASES)
def test_a_looked_up_version_the_view_hides_reads_blank(chain, call, view, rows):
    result = query(chain.package, call, caller_view=view, connection=chain.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows


@pytest.mark.parametrize("view", [OSLO_VIEW, ONLY_10_11], ids=["store", "customer"])
def test_clickhouse_verifies_optional_dated_lookups_at_the_rows_moment(
    tmp_path, package_writer, view
):
    package = package_writer(
        tmp_path, "clickhouse", "chain", graph=GRAPH, models=MODELS, name="chain"
    )
    result = query(
        package,
        {"metrics": ["trips"], "by": ["customer", "customer.note"]},
        caller_view=view,
        dry_run=True,
    )
    assert result.verdict == "defined", result.message
    assert result.caller_view.row_conditions_applied == list(view.row_conditions)


def test_a_hidden_version_is_counted_as_no_version_not_as_two(chain):
    """Customer 10 has no version the view shows as of now; customer 12's second open version is
    hidden, so it has one."""
    result = query(chain.package, BY_NOTE, caller_view=OSLO_VIEW, connection=chain.connection)
    cases = _counts(result, "customer")
    assert cases["no_version"] == (1, 1)
    assert cases["two_versions"] == (0, 0)


def test_a_lookup_joined_by_a_computed_key_is_not_answered(tmp_path, duckdb_built):
    """A join tests every row a table holds, so nothing in it is computed or converted."""
    model = MODELS["customer_levels"].replace("customer_id: unique", "lookup_customer: unique")
    models = MODELS | {"customer_levels": model + "derived:\n  lookup_customer: customer_id + 0\n"}
    built = duckdb_built(tmp_path, graph=GRAPH, models=models, tables=TABLES, name="chain")
    result = query(built.package, BY_NOTE, caller_view=OSLO_VIEW, connection=built.connection)
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    assert "joins or tests rows by a value that is computed" in result.message
    assert result.sql is None
    plain = query(built.package, BY_NOTE, connection=built.connection)
    assert plain.verdict == "defined"


@pytest.mark.parametrize(("call", "rows"), CONTROLS.values(), ids=CONTROLS)
def test_a_condition_on_the_dated_tables_own_entity_tests_the_key(chain, call, rows):
    """The looked-up version is tested by its key alone, and every version of a member the view
    shows is read."""
    result = query(chain.package, call, caller_view=ONLY_10_11, connection=chain.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows
    assert result.sql is not None
    assert "customer_levels_1.customer_id IN (" in result.sql
    assert "customer_levels_1.store_id IN (" not in result.sql


def test_a_hidden_bridge_row_is_not_counted_beside_an_any_answer(bridge):
    """User 2's only membership is under org 2, which the view hides: user 2 has no member, and
    is not also counted as having one with no row."""
    result = query(bridge.package, BRIDGE_CALL, caller_view=ORG_ONE, connection=bridge.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == [[1, "ten", 1], [1, None, 1], [2, None, 1], [3, "ten", 1]]
    cases = _counts(result, "user.any(team)")
    assert cases["no_member"] == (1, 1)
    assert cases["no_any_member"] == (1, None)


def test_any_diagnostics_count_rows_once_and_keys_across_groups(duckdb_built, tmp_path):
    # Users 1 and 3 share missing team 20. User 1 also has a second missing team,
    # and only a hidden membership exists for user 2.
    models = dict(
        BRIDGE_MODELS,
        visits="""table: visits
keys: {user_id: foreign user, org_id: foreign org}
dimensions: [status]
measures: {visits: count()}
""",
    )
    tables = dict(BRIDGE_TABLES)
    columns, memberships = tables["memberships"]
    tables["memberships"] = (columns, [*memberships, (1, 40, 1, "f"), (3, 20, 1, "g")])
    tables["visits"] = (
        [("user_id", "int"), ("org_id", "int"), ("status", "text")],
        [(1, 1, "ok")] * 5
        + [(2, 1, "ok")] * 3
        + [(3, 1, "ok")] * 2
        + [(1, 1, "out"), (1, 2, "ok")],
    )
    built = duckdb_built(tmp_path, graph=BRIDGE_GRAPH, models=models, tables=tables)
    call = {
        "metrics": ["visits"],
        "by": ["user", "any(team).team_name"],
        "where": ["status = 'ok'"],
    }
    result = query(built.package, call, caller_view=ORG_ONE, connection=built.connection)
    assert result.verdict == "defined", result.message
    cases = _counts(result, "user.any(team)")
    assert cases["no_member"] == (7, 2)
    assert cases["no_any_member"] == (3, None)
    assert "unmatched_inputs_" in next(
        sql.sql for sql in result.sql_also if sql.for_ == "unmatched"
    )


def test_the_same_calls_pass_the_lineage_check_on_live_warehouses(tmp_path, package_writer):
    """As dry runs on PostgreSQL copies of the two packages, every call is defined and sent."""
    package = package_writer(
        tmp_path / "chain", "postgres", "chain", graph=GRAPH, models=MODELS, name="chain"
    )
    bridge = package_writer(
        tmp_path / "bridge",
        "postgres",
        "bridge",
        graph=BRIDGE_GRAPH,
        models=BRIDGE_MODELS,
        name="bridge",
    )
    calls = [(package, call, view) for call, view, _ in CASES.values()]
    calls += [(package, call, ONLY_10_11) for call, _ in CONTROLS.values()]
    calls.append((bridge, BRIDGE_CALL, ORG_ONE))
    for at, call, view in calls:
        result = query(at, call, caller_view=view, dry_run=True)
        assert (result.verdict, result.not_permitted) == ("defined", None), (call, result.message)


def _without_one_test(tree: Any, keep: int) -> tuple[Any, int]:
    """The tree with the join of the looked-up dated table keeping only test `keep` of its two
    view tests; and how many joins were changed."""
    from semantic_rails.seam import _conjuncts
    from semantic_rails.sql_ast import (
        SqlInQuery,
        SqlJoin,
        SqlTableRef,
        boolean_chain,
        field_names,
    )

    changed = [0]

    def rebuild(node: Any) -> Any:
        if isinstance(node, list):
            return [rebuild(n) for n in node]
        if isinstance(node, tuple):
            return tuple(rebuild(n) for n in node)
        names = field_names(node)
        if names is None:
            return node
        node = dataclasses.replace(node, **{n: rebuild(getattr(node, n)) for n in names})
        if (
            isinstance(node, SqlJoin)
            and isinstance(node.table, SqlTableRef)
            and node.table.name.endswith("customer_levels")
            and node.on is not None
        ):
            parts = list(_conjuncts([node.on]))
            tests = [p for p in parts if isinstance(p, SqlInQuery)]
            if len(tests) == 2:
                changed[0] += 1
                kept = [p for p in parts if not isinstance(p, SqlInQuery)] + [tests[keep]]
                return dataclasses.replace(node, on=boolean_chain("AND", kept))
        return node

    return rebuild(tree), changed[0]


@pytest.mark.parametrize("keep", [0, 1])
def test_a_looked_up_version_missing_one_of_its_tests_is_an_unchecked_read(chain, keep):
    """Under a condition on store and one on customer, the looked-up version carries one test per
    column: the statement as built is accepted, and with either test dropped it is not."""
    from semantic_rails.call import Call, parse_call
    from semantic_rails.compiler import build_statements
    from semantic_rails.routing import route_call
    from semantic_rails.seam import bind_view, verify_statement
    from semantic_rails.sql_ast import StatementSet

    loaded = chain.package._loaded
    routed = route_call(loaded, parse_call(Call.model_validate(ROLE_LISTING)))
    bound = bind_view(loaded, routed, OSLO_AND_10_11)
    built = build_statements(loaded, routed, now=dt.datetime(2026, 12, 1), view=bound)
    assert isinstance(built, StatementSet)
    tree = getattr(built.answer, "tree", built.answer)
    assert verify_statement(loaded, tree, bound) is None
    changed, joins = _without_one_test(tree, keep)
    assert joins == 1
    fault = verify_statement(loaded, changed, bound)
    assert fault is not None and fault.cause == "unchecked_read"


@pytest.fixture(scope="module")
def live(live_warehouse):
    """The chain package on one live warehouse, and the connection the engine is given."""
    package = live_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, name="chain")
    return live_warehouse.name, package, live_warehouse.connection


@pytest.fixture(scope="module")
def live_bridge(live_warehouse):
    """The bridge package on one live warehouse, beside the chain's tables in the same schema."""
    package = live_warehouse.build(
        graph=BRIDGE_GRAPH, models=BRIDGE_MODELS, tables=BRIDGE_TABLES, name="bridge"
    )
    return live_warehouse.name, package, live_warehouse.connection


@pytest.mark.parametrize(("call", "view", "rows"), CASES.values(), ids=CASES)
def test_a_looked_up_version_the_view_hides_reads_blank_on_live_warehouses(
    live, plain, call, view, rows
):
    _, package, connection = live
    result = query(package, call, caller_view=view, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain(rows)


def test_a_hidden_version_is_counted_as_no_version_not_as_two_on_live_warehouses(live):
    _, package, connection = live
    result = query(package, BY_NOTE, caller_view=OSLO_VIEW, connection=connection)
    assert result.verdict == "defined", result.message
    cases = _counts(result, "customer")
    assert cases["no_version"] == (1, 1)
    assert cases["two_versions"] == (0, 0)


@pytest.mark.parametrize(("call", "rows"), CONTROLS.values(), ids=CONTROLS)
def test_a_condition_on_the_dated_tables_own_entity_tests_the_key_on_live_warehouses(
    live, plain, call, rows
):
    """A control: the same rows as before the looked-up version was tested by its columns."""
    _, package, connection = live
    result = query(package, call, caller_view=ONLY_10_11, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain(rows)


def test_a_hidden_bridge_row_is_not_counted_beside_an_any_answer_on_live_warehouses(
    live_bridge, plain
):
    _, package, connection = live_bridge
    result = query(package, BRIDGE_CALL, caller_view=ORG_ONE, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain([[1, "ten", 1], [1, None, 1], [2, None, 1], [3, "ten", 1]])
    cases = _counts(result, "user.any(team)")
    assert cases["no_member"] == (1, 1)
    assert cases["no_any_member"] == (1, None)


def _assert_store_visibility(package, connection):
    for city in ("Oslo", "Lima", "Oslo"):
        view = _view(store=("city = :city", {"city": city}))
        answer = query(
            package,
            {"metrics": ["stores"], "by": ["store.city"]},
            caller_view=view,
            connection=connection,
        )
        assert answer.verdict == "defined", answer.message
        assert answer.rows == [[city, 1]]
        assert answer.columns[-1].total == 1
        listed = values(package, "store.city", caller_view=view, connection=connection)
        assert listed.refusal is None and listed.warehouse_error is None
        assert [(entry.value, entry.count) for entry in listed.values] == [(city, 1)]
        assert listed.total == 1


def test_query_and_values_bind_every_callers_own_parameters(chain):
    _assert_store_visibility(chain.package, chain.connection)


def test_query_and_values_bind_every_callers_own_parameters_on_live_warehouses(live):
    _, package, connection = live
    _assert_store_visibility(package, connection)
