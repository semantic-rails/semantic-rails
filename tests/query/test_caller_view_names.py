"""A caller's view never fails open on a name.

Three rules, on the shop package and on a small package of its own:

- A hidden name the package does not define (a misspelling, a path no catalog entry has) is a
  fault of the view: `query` answers `invalid_request` at `caller_view.hidden_names`, and
  `catalog` and `values`, which have no verdict, raise `ArgumentInvalid`. Nothing runs.
- A hidden entity is hidden in every spelling a call can write: alone, as the last step of a
  chain (`customer.store` reads the key of `store`), and by each of its roles (`manager` is a
  `customer`). A refusal that names nothing hidden also lists no routing entry or closest name
  for it.
- A row condition tested through a dated table (`valid:`) is tested at the row's own moment in
  the package's time zone, as the version's dates are read: the same rows are shown whatever
  zone the package names.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import ArgumentInvalid, CallerView, RowCondition, catalog, query, values


def _hides(*names: str) -> CallerView:
    return CallerView(hidden_names=frozenset(names))


# ---------------------------------------------------------------- a name that hides nothing
UNKNOWN = {
    "a_misspelling": "revenu",
    "a_path_no_entry_has": "promo.store.city",
    "a_chain_that_ends_on_an_entity": "customer.store",
    "a_table_and_its_column": "orders.status",
    "no_name_at_all": "a b\n",
}


@pytest.mark.parametrize("name", UNKNOWN.values(), ids=UNKNOWN)
def test_a_hidden_name_the_package_does_not_define_is_a_fault_of_the_view(shop, name):
    view = _hides("store", name)
    result = query(shop.package, {"metrics": ["orders"]}, caller_view=view, dry_run=True)
    assert result.verdict == "invalid_request"
    assert [error.at for error in result.errors] == ["caller_view.hidden_names"]
    shown = name if name.replace(".", "").replace("_", "").isalnum() else '"a b\\n"'
    assert result.errors[0].problem == (
        f"{shown} is not a name of the package, so it would hide nothing."
    )
    assert "catalog()" in result.errors[0].fix
    assert result.sql is None and result.rows is None


def test_every_unknown_hidden_name_is_listed_once_in_order_of_name(shop):
    view = _hides("zzz", "store", "aaa")
    result = query(shop.package, {"metrics": ["orders"]}, caller_view=view, dry_run=True)
    assert [error.problem.split()[0] for error in result.errors] == ["aaa", "zzz"]


def test_catalog_and_values_raise_for_a_hidden_name_that_hides_nothing(shop):
    view = _hides("store", "revenu")
    with pytest.raises(ArgumentInvalid) as raised:
        catalog(shop.package, caller_view=view)
    assert "caller_view.hidden_names: revenu is not a name of the package" in str(raised.value)
    with pytest.raises(ArgumentInvalid):
        values(shop.package, "status", connection=shop.connection, caller_view=view)


DEFINED = [
    "orders",  # a measure
    "revenue_per_order",  # a metric
    "store",  # an entity
    "manager",  # a role
    "customer.tier",  # an attribute with its entity
    "manager.tier",  # an attribute with a role of its entity
    "status",  # a dimension
    "ordered_at",  # a clock
]


@pytest.mark.parametrize("name", DEFINED)
def test_every_kind_of_name_the_package_defines_may_be_hidden(shop, name):
    view = _hides(name)
    result = query(shop.package, {"metrics": ["sensors"]}, caller_view=view, dry_run=True)
    assert result.verdict == "defined", result.errors


# ---------------------------------------------------------------- a hidden entity, every spelling
HIDDEN_STORE = _hides("store")
HIDDEN_CUSTOMER = _hides("customer")

REFUSED: dict[str, tuple[dict[str, Any], CallerView, str]] = {
    "the_entity_alone": ({"metrics": ["customers"], "by": ["store"]}, HIDDEN_STORE, "store"),
    "the_last_step_of_a_chain": (
        {"metrics": ["customers"], "by": ["customer.store"]},
        HIDDEN_STORE,
        "customer.store",
    ),
    "the_last_step_from_another_table": (
        {"metrics": ["orders"], "by": ["customer.store"]},
        HIDDEN_STORE,
        "customer.store",
    ),
    "the_last_step_in_a_where": (
        {"metrics": ["customers"], "where": ["customer.store = 1"]},
        HIDDEN_STORE,
        "customer.store",
    ),
    "the_last_step_of_a_listing": ({"by": ["customer.store"]}, HIDDEN_STORE, "customer.store"),
    "a_step_inside_a_chain": (
        {"metrics": ["customers"], "by": ["customer.store.city"]},
        HIDDEN_STORE,
        "customer.store.city",
    ),
    "a_role_of_the_entity_alone": (
        {"metrics": ["stores"], "by": ["manager"]},
        HIDDEN_CUSTOMER,
        "manager",
    ),
    "an_attribute_through_a_role": (
        {"metrics": ["stores"], "by": ["manager.country"]},
        HIDDEN_CUSTOMER,
        "manager.country",
    ),
    "a_chain_through_a_role": (
        {"metrics": ["stores"], "by": ["founder.region.name"]},
        HIDDEN_CUSTOMER,
        "founder.region.name",
    ),
}


@pytest.mark.parametrize(("call", "view", "written"), REFUSED.values(), ids=REFUSED)
def test_a_hidden_entity_is_refused_in_every_spelling(shop, call, view, written):
    """Each of these reads the hidden entity's key or its members; none answers, on a run as on a
    dry run."""
    for dry_run in (True, False):
        result = query(
            shop.package, call, caller_view=view, connection=shop.connection, dry_run=dry_run
        )
        assert (result.verdict, result.reason) == ("not_available", "not_permitted")
        assert result.not_permitted is not None
        assert result.not_permitted.cause == "hidden_name"
        assert result.not_permitted.names == [written]
        assert result.rows is None and result.sql is None


def test_the_same_calls_answer_with_no_view(shop):
    """A control: each call above is one the package answers."""
    for call, _, _ in REFUSED.values():
        result = query(shop.package, call, connection=shop.connection)
        assert result.verdict == "defined", (call, result.message)


def test_hiding_one_role_leaves_the_entitys_other_role(shop):
    result = query(
        shop.package,
        {"metrics": ["stores"], "by": ["founder.country"]},
        caller_view=_hides("manager"),
        connection=shop.connection,
    )
    assert result.verdict == "defined", result.message
    assert result.rows == [["PE", 2]]


def test_the_catalog_lists_no_role_of_a_hidden_entity(shop):
    listed = {entry.name for entry in catalog(shop.package, caller_view=HIDDEN_CUSTOMER).entries}
    assert not {name for name in listed if name.split(".")[0] in {"customer", "manager", "founder"}}
    assert "store.city" in listed


def test_a_refusal_lists_no_routing_entry_for_a_hidden_entity(shop):
    """`city` beside `orders` reaches `store` two ways; with `store` hidden the reply says only
    that the call cannot be answered, and names no way to it."""
    call = {"metrics": ["orders"], "by": ["city"]}
    open_reply = query(shop.package, call, dry_run=True)
    assert [entry.entity for entry in open_reply.routing] == ["store"]
    result = query(shop.package, call, caller_view=HIDDEN_STORE, dry_run=True)
    assert result.verdict != "defined"
    assert result.routing == []
    assert "store" not in result.model_dump_json(exclude={"caller_view", "call"})


def test_a_disallowed_name_does_not_offer_its_hidden_entity(shop):
    call = {"metrics": ["orders"], "by": ["cust_no"]}
    open_reply = query(shop.package, call, dry_run=True)
    assert open_reply.closest[0].name == "customer"
    result = query(shop.package, call, caller_view=HIDDEN_CUSTOMER, dry_run=True)
    assert (result.verdict, result.reason) == ("not_available", "not_defined")
    assert "customer" not in [closest.name for closest in result.closest]


BORROWED_GRAPH = """\
entities: [order]
"""

BORROWED_MODELS = {
    "orders": """\
table: orders
keys:
  order_id: primary order
clocks: [ordered_at]
measures:
  orders: count()
""",
    "items": """\
table: items
keys:
  order_id: foreign order
clocks: [order.ordered_at]
measures:
  items: count()
""",
}

BORROWED_TABLES: dict[str, Any] = {
    "orders": (
        [("order_id", "int"), ("ordered_at", "timestamp")],
        [(1, "2026-01-05 10:00:00"), (2, "2026-02-05 10:00:00")],
    ),
    "items": ([("order_id", "int")], [(1,), (1,), (2,)]),
}


def test_a_hidden_clock_is_hidden_as_another_table_borrows_it(tmp_path, duckdb_built):
    """`items` dates its rows by `order.ordered_at`, the clock of `orders`. Hiding `ordered_at`
    hides it under that name too: the catalog lists it for no measure, and a call that names it
    is refused."""
    built = duckdb_built(
        tmp_path, graph=BORROWED_GRAPH, models=BORROWED_MODELS, tables=BORROWED_TABLES, name="lent"
    )
    call = {"metrics": ["items"], "time": {"clock": "order.ordered_at", "grain": "month"}}
    open_reply = query(built.package, call, connection=built.connection)
    assert open_reply.rows == [["2026-01-01", 2], ["2026-02-01", 1]]
    view = _hides("ordered_at")
    result = query(built.package, call, caller_view=view, connection=built.connection)
    assert (result.verdict, result.reason) == ("not_available", "not_permitted")
    assert result.not_permitted is not None
    assert result.not_permitted.names == ["order.ordered_at"]
    listed = catalog(built.package, caller_view=view).model_dump_json()
    assert "ordered_at" not in listed


# ---------------------------------------------------------------- a dated table, outside UTC
ZONED_GRAPH = """\
entities: [zone]
"""

ZONED_MODELS = {
    "zone_terms": """\
table: zone_terms
keys:
  zone_id: unique zone
valid: [valid_from, valid_to]
dimensions: [tier]
""",
    "trips": """\
table: trips
keys:
  zone_id: foreign zone
clocks: [trip_at]
dimensions: [label]
measures:
  trips: count()
""",
}

# Zone 1 is listed from January 10 to January 20 (plain timestamps, stored in UTC); each trip is
# two hours to one side of an edge. Zone 2 is listed throughout.
ZONED_TABLES: dict[str, Any] = {
    "zone_terms": (
        [
            ("zone_id", "int"),
            ("valid_from", "timestamp"),
            ("valid_to", "timestamp?"),
            ("tier", "text"),
        ],
        [
            (1, "2026-01-10 00:00:00", "2026-01-20 00:00:00", "a"),
            (2, "2025-01-01 00:00:00", None, "b"),
        ],
    ),
    "trips": (
        [("zone_id", "int"), ("trip_at", "timestamp"), ("label", "text")],
        [
            (1, "2026-01-09 22:00:00", "before_start"),
            (1, "2026-01-10 02:00:00", "after_start"),
            (1, "2026-01-19 22:00:00", "before_end"),
            (1, "2026-01-20 02:00:00", "after_end"),
            (2, "2026-01-15 12:00:00", "other_zone"),
        ],
    ),
}

ZONES = ["UTC", "America/New_York", "Asia/Tokyo"]
ZONE_ONE = CallerView(
    row_conditions={"zone": RowCondition(where="zone = :zone", params={"zone": 1})}
)
SHOWN = [["after_start", 1], ["before_end", 1]]
BY_LABEL = {"metrics": ["trips"], "by": ["label"]}


@pytest.mark.parametrize("zone", ZONES)
def test_a_view_through_a_dated_table_is_tested_at_the_rows_moment_in_any_zone(
    tmp_path, duckdb_built, zone
):
    """A trip is shown when zone 1 was listed at the trip's own moment. Read at the stored clock
    against the version's wall times, a zone west of UTC showed the trip before the start and hid
    the one before the end, and a zone east of it did the reverse."""
    built = duckdb_built(
        tmp_path,
        graph=ZONED_GRAPH,
        models=ZONED_MODELS,
        tables=ZONED_TABLES,
        name="zoned",
        timezone=zone,
    )
    for call, rows in (
        (BY_LABEL, SHOWN),
        ({"metrics": ["trips"]}, [[2]]),
        ({"by": ["label"]}, [[label] for label, _ in SHOWN]),
    ):
        result = query(built.package, call, caller_view=ZONE_ONE, connection=built.connection)
        assert result.verdict == "defined", result.message
        assert result.rows == rows, (zone, call)
        assert result.caller_view is not None
        assert result.caller_view.row_conditions_applied == ["zone"]


@pytest.mark.parametrize("zone", ZONES)
def test_with_no_view_every_trip_is_counted_in_any_zone(tmp_path, duckdb_built, zone):
    """A control: the zone moves no row out of an all-time count."""
    built = duckdb_built(
        tmp_path,
        graph=ZONED_GRAPH,
        models=ZONED_MODELS,
        tables=ZONED_TABLES,
        name="zoned",
        timezone=zone,
    )
    result = query(built.package, {"metrics": ["trips"]}, connection=built.connection)
    assert result.rows == [[5]]


@pytest.fixture(scope="module")
def live_zoned(live_warehouse):
    """The zoned tables on one live warehouse, and a package for each zone that reads them."""
    packages = {
        "UTC": live_warehouse.build(
            graph=ZONED_GRAPH, models=ZONED_MODELS, tables=ZONED_TABLES, name="zoned"
        )
    }
    for zone in ZONES[1:]:  # the tables are there: only the package is written again
        packages[zone] = live_warehouse.build(
            graph=ZONED_GRAPH, models=ZONED_MODELS, tables={}, name="zoned", timezone=zone
        )
    return live_warehouse.name, packages, live_warehouse.connection


@pytest.mark.parametrize("zone", ZONES)
def test_a_view_through_a_dated_table_in_any_zone_on_postgres(live_zoned, plain, zone):
    warehouse, packages, connection = live_zoned
    if warehouse != "postgres":
        pytest.skip("a row condition is refused on a warehouse that binds no parameter")
    result = query(packages[zone], BY_LABEL, caller_view=ZONE_ONE, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain(SHOWN)
