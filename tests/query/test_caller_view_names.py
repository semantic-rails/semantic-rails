"""A caller's view never fails open on a name.

Three rules, on the shop package and on a small package of its own:

- A hidden name the package does not define (a misspelling, a path no catalog entry has) is a
  fault of the view: `query` answers `invalid_request` at `caller_view.hidden_names`, and
  `catalog` and `values`, which have no verdict, raise `ArgumentInvalid`. Nothing runs.
- A hidden entity is hidden in every spelling a call can write: alone, as the last step of a
  chain (`customer.store` reads the key of `store`), and by each of its roles (`manager` is a
  `customer`). A refusal that names nothing hidden also lists no routing entry or closest name
  for it.
- A `derived:` column that reads a hidden column of its own table is hidden with it, as a metric
  is hidden by what its formula reads: a cleaned or bucketed copy of a column shows that column.
- A call by time (a window, a grain, a `for` entry over a period) is dated by the clock the
  router chose for each measure, which the call never wrote. When that clock is hidden the call
  is refused, instead of cutting the rows by it and saying how far its data runs.
- What a reply says of the warehouse names no column a hidden name stands for. A measure of a
  snapshot table is read at a day of its clock even with no time, so with that clock hidden it
  is refused; where a statement reads a hidden column the call never named (the key of a hidden
  entity on the way), the answer is given and its SQL and lineage are withheld. The warehouse's
  own error text is withheld where it holds such a column, which DuckDB may offer in place of a
  missing one.
- A new name in `metrics` is compared with the definitions the caller may use. Any other name is
  free: the reply is the one an unused name gets, and its column is `composed`.
- A hidden name in a call is refused before any check of the rest that turns on what it is. The
  dates an error lists are those the caller may use, of the measures the caller may use.
- A row condition tested through a dated table (`valid:`) is tested at the row's own moment in
  the package's time zone, as the version's dates are read: the same rows are shown whatever
  zone the package names.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from semantic_rails import (
    ArgumentInvalid,
    CallerView,
    RowCondition,
    catalog,
    query,
    render_text,
    values,
)
from semantic_rails._hidden import _holds_a_name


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
    "hidden_rhs_attribute": (
        {"metrics": ["orders"], "where": ["status = customer.tier"]},
        _hides("customer.tier"),
        "customer.tier",
    ),
    "hidden_rhs_entity": (
        {"by": ["status"], "where": ["status = customer.country"]},
        HIDDEN_CUSTOMER,
        "customer.country",
    ),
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


def test_a_clock_borrowed_through_a_hidden_entity_is_hidden(tmp_path, duckdb_built):
    """`order.ordered_at` is read through `order`: with the entity hidden, a call may not name
    the clock, and the catalog lists it for no measure of `items`."""
    built = duckdb_built(
        tmp_path, graph=BORROWED_GRAPH, models=BORROWED_MODELS, tables=BORROWED_TABLES, name="lent"
    )
    view = _hides("order")
    call = {"metrics": ["items"], "time": {"clock": "order.ordered_at", "grain": "month"}}
    result = query(built.package, call, caller_view=view, connection=built.connection)
    assert (result.verdict, result.reason) == ("not_available", "not_permitted")
    assert result.not_permitted is not None
    assert result.not_permitted.names == ["order.ordered_at"]
    entries = {entry.name: entry for entry in catalog(built.package, caller_view=view).entries}
    assert entries["items"].clocks == []


# ---------------------------------------------------------------- the clock no call wrote
BY_TIME: dict[str, dict[str, Any]] = {
    "a_grain": {"metrics": ["items"], "time": {"grain": "month"}},
    "a_window": {"metrics": ["items"], "time": {"from": "2026-01", "to": "2026-01"}},
    "a_window_and_a_grain": {
        "metrics": ["items"],
        "time": {"from": "2026-01", "to": "2026-02", "grain": "month"},
    },
    "a_composed_column": {"metrics": [{"twice": "items * 2"}], "time": {"grain": "month"}},
}


@pytest.fixture(scope="module")
def lent(tmp_path_factory, duckdb_built):
    """`items` dated by `order.ordered_at`, the only clock it has; `orders` by `ordered_at`."""
    root = tmp_path_factory.mktemp("lent")
    return duckdb_built(
        root, graph=BORROWED_GRAPH, models=BORROWED_MODELS, tables=BORROWED_TABLES, name="lent"
    )


@pytest.mark.parametrize("hidden", ["ordered_at", "order.ordered_at", "order"])
@pytest.mark.parametrize("call", BY_TIME.values(), ids=BY_TIME)
def test_a_call_by_time_is_refused_when_its_only_clock_is_hidden(lent, call, hidden):
    """The call names no clock: the router dates `items` by the one clock its table has. Hidden
    by its own name, by the name `items` borrows it under, or through the entity that lends it,
    the rows are not cut by it and no `data_through` is read from it, on a run as on a dry run."""
    for dry_run in (True, False):
        result = query(
            lent.package,
            call,
            caller_view=_hides(hidden),
            connection=lent.connection,
            dry_run=dry_run,
        )
        assert (result.verdict, result.reason) == ("not_available", "not_permitted")
        assert result.not_permitted is not None
        assert result.not_permitted.cause == "hidden_name"
        # the measure as the call wrote it, in a composed column too
        assert result.not_permitted.names == ["items"]
        assert result.message == "items is not available to you by time."
        assert result.not_permitted.fix == "Ask for items without time."
        assert result.rows is None and result.sql is None
        assert result.time is not None and result.time.data_through is None
        assert "ordered_at" not in result.model_dump_json(exclude={"call"})


def test_the_same_calls_by_time_answer_with_no_view(lent):
    """A control: each is a call the package answers, and its reply says how far the data runs."""
    for call in BY_TIME.values():
        result = query(lent.package, call, connection=lent.connection)
        assert result.verdict in ("defined", "composed"), (call, result.message)
        assert result.time is not None and result.time.data_through is not None


def test_with_no_time_a_measure_of_a_hidden_clock_still_answers(lent):
    """With no window and no grain the clock decides nothing: the count is every row's, and the
    reply names no clock."""
    for hidden in ("ordered_at", "order"):
        result = query(
            lent.package,
            {"metrics": ["items"]},
            caller_view=_hides(hidden),
            connection=lent.connection,
        )
        assert result.verdict == "defined", result.message
        assert result.rows == [[3]]
        assert "ordered_at" not in result.model_dump_json()


def test_a_measure_of_another_clock_is_still_read_by_time(shop):
    """`returns` has two clocks. With `requested_at` hidden, a call that names `closed_at` is
    dated by a clock the caller may see, and answers."""
    call = {"metrics": ["returns"], "time": {"grain": "month", "clock": "closed_at"}}
    result = query(
        shop.package, call, caller_view=_hides("requested_at"), connection=shop.connection
    )
    assert result.verdict == "defined", result.message
    assert result.rows == [["2026-02-01", 1]]


def test_a_for_entry_over_a_period_is_refused_when_its_measures_clock_is_hidden(shop):
    """A `for` entry over a period of its own reads its measure's clock with no `time` in the
    call; over all time it reads none."""
    view = _hides("ordered_at")
    over_a_month = {"metrics": ["customers"], "for": ["customer with orders > 0 over 2026-01"]}
    result = query(shop.package, over_a_month, caller_view=view, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", "not_permitted")
    assert result.not_permitted is not None and result.not_permitted.names == ["orders"]
    over_all_time = {"metrics": ["customers"], "for": ["customer with orders > 0 over all time"]}
    result = query(shop.package, over_all_time, caller_view=view, connection=shop.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == [[4]]


# ---------------------------------------------------------------- a new name in metrics
UNUSED = "zq_unused"
NOW = "2026-03-01T00:00:00Z"  # both calls of a pair read the same moment
A_NEW_NAME: dict[str, dict[str, Any]] = {
    "beside_a_measure": {"metrics": ["orders", {"NEW": "orders * 2"}], "by": ["channel"]},
    "named_by_a_later_one": {"metrics": [{"NEW": "orders * 2"}, {"later": "NEW / orders"}]},
    "sorted_filtered_and_shown": {
        "metrics": ["orders", {"NEW": "orders * 2"}],
        "by": ["channel"],
        "having": ["NEW > 1"],
        "order": ["NEW desc"],
        "show": ["NEW"],
    },
    "a_distinct_count": {"metrics": [{"NEW": "count_distinct(customer)"}], "by": ["channel"]},
    "naming_itself": {"metrics": [{"NEW": "NEW + orders"}]},
    "given_twice": {"metrics": ["NEW", {"NEW": "orders * 2"}]},
    "in_a_refusal_with_offers": {"metrics": [{"NEW": "avg(orders)"}], "order": ["NEW"]},
    "in_a_refusal_that_names_it": {
        "metrics": [{"NEW": "count_distinct(customer)"}],
        "by": ["customer.level", "customer.store.city"],
    },
}
HIDDEN_HERE = ["revenue", "revenue_per_order", "customers", "status", "store", "ordered_at"]


def _named(call: Any, name: str) -> Any:
    return json.loads(json.dumps(call).replace("NEW", name))


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry_run"])
@pytest.mark.parametrize("hidden", HIDDEN_HERE)
@pytest.mark.parametrize("call", A_NEW_NAME.values(), ids=A_NEW_NAME)
def test_a_new_name_the_caller_may_not_use_is_answered_as_an_unused_one(
    shop, call, hidden, dry_run
):
    call = {**call, "time": {"now": NOW}}
    replies = [
        query(
            shop.package,
            _named(call, name),
            caller_view=_hides(hidden),
            connection=shop.connection,
            dry_run=dry_run,
        ).model_dump_json()
        for name in (hidden, UNUSED)
    ]
    assert replies[0] == replies[1].replace(UNUSED, hidden)


def test_a_column_under_such_a_name_is_composed_and_never_the_definition(shop):
    call = {"metrics": ["orders", {"revenue": "orders * 2"}]}
    result = query(shop.package, call, caller_view=_hides("revenue"), connection=shop.connection)
    assert result.verdict == "composed", result.message
    named = {c.name: c for c in result.columns}["revenue"]
    assert (named.basis, named.definition, named.unit) == ("composed", None, None)
    assert [(c.name, c.expr) for c in result.composed_columns] == [("revenue", "orders * 2")]
    assert [d.name for d in result.definitions_used] == ["orders"]
    assert "revenue" in render_text(result) and "composed in this query" in render_text(result)


@pytest.mark.parametrize("view", [None, CallerView(), _hides("customers")], ids=str)
def test_a_new_name_the_caller_may_use_is_still_the_name_of_a_definition(shop, view):
    call = {"metrics": [{"revenue": "orders * 2"}]}
    result = query(shop.package, call, caller_view=view, dry_run=True)
    assert [(e.at, e.problem) for e in result.errors] == [
        ("metrics[0]", "revenue is the name of a definition.")
    ]


def test_a_formula_that_reads_a_hidden_name_is_refused_whatever_its_column_is_named(shop):
    call = {"metrics": [{"revenue": "orders"}, {"x": "orders where status = 'paid'"}]}
    result = query(shop.package, call, caller_view=_hides("revenue", "status"), dry_run=True)
    assert result.not_permitted is not None and result.not_permitted.names == ["status"]


def test_sql_that_reads_a_hidden_column_is_withheld_when_a_new_name_is_that_column(shop):
    """The name is the call's own after AS; read off the table it is still the hidden column."""
    call = {"metrics": [{"customer_id": "orders"}], "by": ["region.name"]}
    result = query(shop.package, call, caller_view=_hides("customer"), dry_run=True)
    assert result.verdict == "composed", result.message
    assert result.sql is None and result.null_reasons["sql"] == "withheld_from_caller"


# ---------------------------------------------------------------- the dates an error lists
DATED_GRAPH = """\
entities: [order, return, customer]
"""
DATED_METRICS = """\
returns_per_order: returns / orders
"""

DATED_MODELS = {
    "orders": """\
table: orders
keys:
  order_id: primary order
  customer_id: foreign customer
clocks: [ordered_at]
measures:
  orders: count()
""",
    "returns": """\
table: returns
keys:
  return_id: primary return
  customer_id: foreign customer
clocks: [requested_at, closed_at]
measures:
  returns: count()
""",
}

DATED_TABLES: dict[str, Any] = {
    "orders": (
        [("order_id", "int"), ("customer_id", "int"), ("ordered_at", "timestamp")],
        [(1, 1, "2026-01-05 10:00:00")],
    ),
    "returns": (
        [
            ("return_id", "int"),
            ("customer_id", "int"),
            ("requested_at", "timestamp"),
            ("closed_at", "timestamp"),
        ],
        [(1, 1, "2026-01-06 10:00:00", "2026-02-07 10:00:00")],
    ),
}
DATES = ("ordered_at", "requested_at", "closed_at")
NO_SUCH_DATE = {"clock": "shipped_at", "now": NOW}


@pytest.fixture(scope="module")
def dated(tmp_path_factory, duckdb_built):
    """`returns` has two dates and `orders` one; `returns_per_order` reads both measures."""
    root = tmp_path_factory.mktemp("dated")
    return duckdb_built(
        root,
        graph=DATED_GRAPH,
        models=DATED_MODELS,
        tables=DATED_TABLES,
        metrics=DATED_METRICS,
        name="dated",
    )


def _date_errors(result) -> list[tuple[str, str]]:
    return [(e.problem, e.fix) for e in result.errors if e.at == "time.clock"]


ASKS_FOR_RETURNS: dict[str, dict[str, Any]] = {
    "alone": {"metrics": ["returns"]},
    "beside_a_measure": {"metrics": ["orders", "returns"]},
    "a_metric_that_reads_it": {"metrics": ["returns_per_order"]},
    "in_a_formula": {"metrics": [{"x": "returns * 2"}]},
    "in_a_for_entry": {"metrics": ["orders"], "for": ["customer with returns > 0"]},
    "in_order": {"metrics": ["orders"], "by": ["customer"], "order": ["returns desc"]},
}


@pytest.mark.parametrize("call", ASKS_FOR_RETURNS.values(), ids=ASKS_FOR_RETURNS)
def test_a_hidden_measure_is_refused_the_same_with_any_date_beside_it(dated, call):
    view = _hides("returns")
    alone = query(dated.package, {**call, "time": {"now": NOW}}, caller_view=view, dry_run=True)
    beside = query(dated.package, {**call, "time": NO_SUCH_DATE}, caller_view=view, dry_run=True)
    assert (beside.verdict, beside.reason) == ("not_available", "not_permitted")
    assert beside.errors == [] and beside.message == alone.message
    assert beside.not_permitted == alone.not_permitted
    assert not any(date in beside.model_dump_json() for date in DATES)


def test_another_fault_of_the_call_is_still_told_beside_a_hidden_measure(dated):
    call = {"metrics": ["returns"], "time": NO_SUCH_DATE, "limit": 0}
    result = query(dated.package, call, caller_view=_hides("returns"), dry_run=True)
    assert result.verdict == "invalid_request"
    assert [error.at for error in result.errors] == ["limit"]


# (what is hidden, the metrics of the call, the fix)
LISTED = {
    "no_view": ((), ["returns"], "requested_at, closed_at"),
    "one_of_two": (("closed_at",), ["returns"], "requested_at"),
    "the_other": (("requested_at",), ["returns"], "closed_at"),
    "of_two_measures": (("closed_at",), ["orders", "returns"], "ordered_at, requested_at"),
    "through_a_metric": (("closed_at",), ["returns_per_order"], "requested_at, ordered_at"),
    "both": (
        ("requested_at", "closed_at"),
        ["returns"],
        "leave out clock: these measures have none",
    ),
}


@pytest.mark.parametrize(("hidden", "metrics", "fix"), LISTED.values(), ids=LISTED)
def test_an_unknown_date_lists_the_dates_the_caller_may_use(dated, hidden, metrics, fix):
    call = {"metrics": metrics, "time": NO_SUCH_DATE}
    result = query(dated.package, call, caller_view=_hides(*hidden), dry_run=True)
    assert result.verdict == "invalid_request"
    assert _date_errors(result) == [("No measure of the call is dated by shipped_at.", fix)]


@pytest.mark.parametrize("hidden", ["closed_at", "returns", "returns_per_order"])
@pytest.mark.parametrize(
    "metrics",
    [["orders", {"NEW": "orders * 2"}], [{"NEW": "NEW + orders"}], [{"NEW": "orders"}, "NEW"]],
    ids=["a_new_name", "naming_itself", "given_twice"],
)
def test_the_name_of_a_new_column_adds_no_date_to_the_list(dated, hidden, metrics):
    call = {"metrics": metrics, "time": NO_SUCH_DATE}
    replies = [
        query(dated.package, _named(call, name), caller_view=_hides(hidden), dry_run=True)
        for name in (hidden, UNUSED)
    ]
    assert [fix for _, fix in _date_errors(replies[0])] == ["ordered_at"]
    assert replies[0].model_dump_json() == replies[1].model_dump_json().replace(UNUSED, hidden)


def test_a_new_column_named_like_a_date_leaves_it_out_of_the_list(dated):
    call = {"metrics": ["returns", {"closed_at": "returns * 2"}], "time": NO_SUCH_DATE}
    result = query(dated.package, call, caller_view=_hides("closed_at"), dry_run=True)
    assert [fix for _, fix in _date_errors(result)] == ["requested_at"]


def test_a_hidden_date_the_call_names_is_refused_as_not_permitted(dated):
    call = {"metrics": ["returns"], "time": {"clock": "closed_at"}}
    result = query(dated.package, call, caller_view=_hides("closed_at"), dry_run=True)
    assert result.not_permitted is not None and result.not_permitted.names == ["closed_at"]


HIDDEN_IN_A_CONDITION = {
    "where": {"metrics": ["orders"], "where": ["returns > 1"]},
    "the_where_of_a_for_entry": {
        "metrics": ["orders"],
        "for": ["customer with (orders where returns > 1) > 0"],
    },
}


@pytest.mark.parametrize("call", HIDDEN_IN_A_CONDITION.values(), ids=HIDDEN_IN_A_CONDITION)
def test_a_hidden_measure_in_a_condition_is_refused_as_not_permitted(dated, call):
    open_reply = query(dated.package, call, dry_run=True)
    assert [e.problem for e in open_reply.errors] == ["returns is a measure or a metric."]
    result = query(dated.package, call, caller_view=_hides("returns"), dry_run=True)
    assert result.errors == []
    assert result.not_permitted is not None and result.not_permitted.names == ["returns"]


# ---------------------------------------------------------------- a derived column
# ---------------------------------------------------------------- no hidden column in the SQL
TABLE_NAMING = ("sql", "sql_also", "tables_read", "physical_lineage")

# (a call that names nothing hidden, what is hidden, a column of the warehouse it stands for)
READS_A_HIDDEN_COLUMN = {
    "the_key_of_a_hidden_entity_on_the_way": (
        {"metrics": ["orders"], "by": ["region.name"]},
        "customer",
        "customer_id",
    ),
}
READS_NO_HIDDEN_COLUMN = {
    "an_event_count_with_its_clock_hidden": ({"metrics": ["orders"]}, "ordered_at", "ordered_at"),
    "a_group_beside_a_hidden_dimension": (
        {"metrics": ["orders"], "by": ["status"]},
        "channel",
        "channel",
    ),
    "a_table_no_hidden_entity_touches": ({"metrics": ["sensors"]}, "customer", "customer_id"),
    "a_lookup_beside_a_hidden_attribute": (
        {"metrics": ["orders"], "by": ["customer.country"]},
        "customer.tier",
        "tier",
    ),
}


def _said_of_the_warehouse(result) -> str:
    dumped = result.model_dump(mode="json")
    return repr([dumped[field] for field in TABLE_NAMING] + [dumped["warehouse_error"]])


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry_run"])
@pytest.mark.parametrize(
    "call, hidden, column", READS_A_HIDDEN_COLUMN.values(), ids=READS_A_HIDDEN_COLUMN
)
def test_sql_that_reads_a_hidden_column_is_withheld_and_the_answer_given(
    shop, plain, call, hidden, column, dry_run
):
    """The call names nothing hidden, so it is answered; the statement reads the key of a hidden
    entity, so the reply's SQL and lineage are withheld as they are with `sees_sql` false."""
    open_reply = query(shop.package, call, connection=shop.connection, dry_run=dry_run)
    assert column in _said_of_the_warehouse(open_reply)
    result = query(
        shop.package, call, caller_view=_hides(hidden), connection=shop.connection, dry_run=dry_run
    )
    assert result.verdict == open_reply.verdict == "defined", result.message
    assert plain(result.rows) == plain(open_reply.rows)
    for field in TABLE_NAMING:
        assert getattr(result, field) is None, field
        assert result.null_reasons[field] == "withheld_from_caller"
    assert column not in result.model_dump_json()
    assert result.caller_view is not None and result.caller_view.sees_sql is True


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry_run"])
@pytest.mark.parametrize(
    "call, hidden, column", READS_NO_HIDDEN_COLUMN.values(), ids=READS_NO_HIDDEN_COLUMN
)
def test_sql_that_reads_no_hidden_column_is_shown_and_names_none(
    shop, call, hidden, column, dry_run
):
    result = query(
        shop.package, call, caller_view=_hides(hidden), connection=shop.connection, dry_run=dry_run
    )
    assert result.verdict == "defined", result.message
    assert result.sql is not None and result.tables_read is not None
    assert column not in result.model_dump_json()


# The package reads a column `kind` that the table does not have, and DuckDB's error offers the one
# spelled most like it: `Table "visits_1" does not have a column named "kind"`, then `Candidate
# bindings: : "client_kind"`.
OFFERED_MODELS = {
    "visits": """\
table: visits
keys: {visit_id: primary visit}
dimensions: [kind, client_kind, note]
measures: {visits: count()}
""",
}


def _offered(duckdb_built, folder, column: str):
    columns = [("visit_id", "int"), (column, "text"), ("note", "text")]
    tables = {"visits": (columns, [(1, "a", "b")])}
    return duckdb_built(
        folder, graph="entities: [visit]\n", models=OFFERED_MODELS, tables=tables, name="offered"
    )


def _both_replies(built, view: CallerView | None):
    """The reply to a query and to `values`, both of the missing column."""
    call = {"metrics": ["visits"], "by": ["kind"]}
    options = {"caller_view": view, "connection": built.connection}
    return query(built.package, call, **options), values(built.package, "kind", **options)


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
@pytest.mark.parametrize("hidden", ["client_kind", "visit.client_kind"])
@pytest.mark.parametrize("column", ["client_kind", "Client_Kind"])
def test_a_hidden_column_the_warehouse_offers_in_its_error_is_not_told(
    tmp_path, duckdb_built, column, hidden, hidden_as
):
    built = _offered(duckdb_built, tmp_path, column)
    for reply in _both_replies(built, None):
        assert f'"{column}"' in reply.warehouse_error.message
    view = CallerView(hidden_names=frozenset({hidden}), hidden_as=hidden_as)
    result, page = _both_replies(built, view)
    assert result.verdict == "failed" and page.values == []
    assert result.null_reasons["warehouse_error.message"] == "withheld_from_caller"
    for reply, text in ((result, render_text(result)), (page, "")):
        assert reply.warehouse_error.kind == "warehouse_error"
        assert reply.warehouse_error.message is None
        assert "client_kind" not in (reply.model_dump_json() + text).casefold()


@pytest.mark.parametrize("column", ["client-kind", "client kind", "Client Kind (old)"])
def test_a_hidden_column_of_several_words_is_not_told(tmp_path, duckdb_built, column):
    """The package reads the column under a name of one word, and the error has the column's own."""
    model = OFFERED_MODELS["visits"] + f"derived: {{client_kind: '\"{column}\"'}}\n"
    columns = [("visit_id", "int"), (f'"{column}"', "text"), ("note", "text")]
    built = duckdb_built(
        tmp_path,
        graph="entities: [visit]\n",
        models={"visits": model},
        tables={"visits": (columns, [(1, "a", "b")])},
        name="offered",
    )
    plain = _both_replies(built, None)
    for reply in plain:
        assert column in reply.warehouse_error.message
    for hidden in ("client_kind", "visit.client_kind"):
        for reply in _both_replies(built, _hides(hidden)):
            assert reply.warehouse_error.kind == "warehouse_error"
            assert reply.warehouse_error.message is None
            assert column not in reply.model_dump_json()
    for reply, told in zip(_both_replies(built, _hides("note")), plain, strict=True):
        assert reply.warehouse_error == told.warehouse_error


def test_a_name_is_looked_for_whole():
    """Part of a longer name is another name, with a sign or a space in it too."""
    for name in ("client-kind", "client kind", "client_kind"):
        for around in ('"{}"', "{}", "offers.{}, or", "({})"):
            assert _holds_a_name(around.format(name), {name})
        for around in ("my{}", "{}s", "{}_2", "old_{}"):
            assert not _holds_a_name(around.format(name), {name})
    assert not _holds_a_name("client and kind", {"client-kind", "client kind"})
    assert not _holds_a_name("client_kind", {"kind", "client", ""})


def test_an_error_that_holds_no_hidden_name_is_told(tmp_path, duckdb_built):
    built = _offered(duckdb_built, tmp_path, "client_kind")
    replies = zip(_both_replies(built, _hides("note")), _both_replies(built, None), strict=True)
    for reply, plain in replies:
        assert reply.warehouse_error == plain.warehouse_error


SNAPSHOT_GRAPH = """\
entities: [account]
"""

SNAPSHOT_MODELS = {
    "accounts": """\
table: accounts
keys:
  account_id: primary account
dimensions: [plan]
measures:
  accounts: count()
""",
    "balances": """\
table: balances
keys:
  account_id: foreign account
clocks: [as_of]
snapshot: {of: account, every: as_of}
measures:
  balance: last(amount)
""",
}

SNAPSHOT_TABLES: dict[str, Any] = {
    "accounts": ([("account_id", "int"), ("plan", "text")], [(1, "free"), (2, "pro")]),
    "balances": (
        [("account_id", "int"), ("as_of", "date"), ("amount", "int")],
        [(1, "2026-01-01", 10), (1, "2026-01-02", 12), (2, "2026-01-01", 5), (2, "2026-01-02", 7)],
    ),
}

SNAPSHOT_CALLS = {
    "alone": {"metrics": ["balance"]},
    "by_a_group": {"metrics": ["balance"], "by": ["account.plan"]},
    "beside_another_measure": {"metrics": ["accounts", "balance"]},
}


@pytest.fixture(scope="module")
def balances(tmp_path_factory, duckdb_built):
    """`balance`, the last amount of a daily snapshot dated by `as_of`, its only clock."""
    root = tmp_path_factory.mktemp("balances")
    return duckdb_built(
        root, graph=SNAPSHOT_GRAPH, models=SNAPSHOT_MODELS, tables=SNAPSHOT_TABLES, name="held"
    )


@pytest.mark.parametrize("call", SNAPSHOT_CALLS.values(), ids=SNAPSHOT_CALLS)
def test_a_snapshot_measure_is_refused_with_no_time_when_its_clock_is_hidden(balances, call):
    """A snapshot is read at a day of its clock whatever the call asks, and the reply says which
    day: with the clock hidden the measure is refused, time or no time."""
    result = query(
        balances.package, call, caller_view=_hides("as_of"), connection=balances.connection
    )
    assert (result.verdict, result.reason) == ("not_available", "not_permitted"), result.message
    assert result.not_permitted is not None
    assert (result.not_permitted.cause, result.not_permitted.names) == ("hidden_name", ["balance"])
    assert result.not_permitted.fix == "Ask without balance."
    assert result.rows is None and result.sql is None
    assert "as_of" not in result.model_dump_json()
    assert "2026-01-02" not in result.model_dump_json()


def test_the_snapshot_answers_with_no_view_and_beside_it_under_the_view(balances, plain):
    """A control: the snapshot answers with no view, and names the day it read; a measure of
    another table still answers under the view."""
    open_reply = query(balances.package, {"metrics": ["balance"]}, connection=balances.connection)
    assert open_reply.verdict == "defined", open_reply.message
    assert plain(open_reply.rows) == [[19]]
    assert "as_of" in open_reply.model_dump_json()
    under = query(
        balances.package,
        {"metrics": ["accounts"], "by": ["account.plan"]},
        caller_view=_hides("as_of"),
        connection=balances.connection,
    )
    assert under.verdict == "defined", under.message
    assert plain(under.rows) == [["free", 1], ["pro", 1]]


DERIVED_GRAPH = """\
entities: [customer, store]
links:
  customer -> store: customers
"""

DERIVED_MODELS = {
    "customers": """\
table: customers
keys:
  customer_id: primary customer
  store_id: foreign store
derived:
  tier_group: if(tier = 'gold', 'top', 'rest')
  is_home_tier: if(country = tier, 1, 0)
  home: upper(country)
  store_band: if(store_id = 1, 'one', 'other')
dimensions: [country, tier, tier_group, is_home_tier, home, store_band]
measures:
  customers: count()
""",
    "stores": """\
table: stores
keys:
  store_id: primary store
  manager_id: foreign customer as manager
dimensions: [city]
measures:
  stores: count()
""",
    "orders": """\
table: orders
keys:
  customer_id: foreign customer
derived:
  state: upper(status)
  order_day: date_trunc('day', ordered_at)
dimensions: [status, state, order_day]
clocks: [ordered_at]
measures:
  orders: count()
""",
}

DERIVED_METRICS = """\
top_customers: customers where tier_group = 'top'
"""

DERIVED_TABLES: dict[str, Any] = {
    "stores": (
        [("store_id", "int"), ("manager_id", "int"), ("city", "text")],
        [(1, 10, "Oslo"), (2, 11, "Lima")],
    ),
    "customers": (
        [("customer_id", "int"), ("store_id", "int"), ("country", "text"), ("tier", "text")],
        [(10, 1, "no", "gold"), (11, 2, "pe", "basic"), (12, 2, "pe", "gold")],
    ),
    "orders": (
        [("customer_id", "int"), ("ordered_at", "timestamp"), ("status", "text")],
        [(10, "2026-01-05 10:00:00", "paid"), (11, "2026-01-06 10:00:00", "void")],
    ),
}


@pytest.fixture(scope="module")
def derived(tmp_path_factory, duckdb_built):
    """Three derived columns on `customers` (`tier_group` reads `tier`, `home` reads `country`,
    `store_band` reads the key of `store`) and two on `orders` (`state` reads `status`,
    `order_day` reads the clock)."""
    root = tmp_path_factory.mktemp("derived")
    return duckdb_built(
        root,
        graph=DERIVED_GRAPH,
        models=DERIVED_MODELS,
        tables=DERIVED_TABLES,
        metrics=DERIVED_METRICS,
        name="derived",
    )


# what is hidden -> the spellings of a derived column that go with it
HIDES_DERIVED: dict[str, tuple[str, list[dict[str, Any]]]] = {
    "a_dimension_by_its_bare_name": (
        "tier",
        [
            {"metrics": ["customers"], "by": ["tier_group"]},
            {"metrics": ["customers"], "by": ["customer.tier_group"]},
            {"metrics": ["orders"], "by": ["customer.tier_group"]},
            {"metrics": ["stores"], "by": ["manager.tier_group"]},
            {"metrics": ["customers"], "where": ["tier_group = 'top'"]},
            {"metrics": ["customers"], "where": ["is_home_tier = 1"]},
            {"by": ["customer.tier_group"]},
            {"metrics": ["top_customers"]},
        ],
    ),
    "an_attribute_with_its_entity": (
        "customer.tier",
        [
            {"metrics": ["customers"], "by": ["tier_group"]},
            {"metrics": ["customers"], "by": ["customer.tier_group"]},
            {"metrics": ["stores"], "by": ["manager.tier_group"]},
            {"metrics": ["top_customers"]},
        ],
    ),
    "the_key_of_a_hidden_entity": (
        "store",
        [
            {"metrics": ["customers"], "by": ["store_band"]},
            {"metrics": ["customers"], "by": ["customer.store_band"]},
            {"metrics": ["stores"], "by": ["manager.store_band"]},
        ],
    ),
    "a_dimension_of_a_table_that_lists_no_entity": (
        "status",
        [{"metrics": ["orders"], "by": ["state"]}, {"by": ["state"]}],
    ),
    "a_clock": ("ordered_at", [{"metrics": ["orders"], "by": ["order_day"]}]),
}


@pytest.mark.parametrize(("hidden", "calls"), HIDES_DERIVED.values(), ids=HIDES_DERIVED)
def test_a_derived_column_that_reads_a_hidden_column_is_hidden(derived, hidden, calls):
    view = _hides(hidden)
    for call in calls:
        open_reply = query(derived.package, call, connection=derived.connection)
        assert open_reply.verdict == "defined", (call, open_reply.message)
        result = query(derived.package, call, caller_view=view, connection=derived.connection)
        assert (result.verdict, result.reason) == ("not_available", "not_permitted"), call
        assert result.not_permitted is not None
        assert result.not_permitted.cause == "hidden_name"
        assert result.rows is None and result.sql is None


def test_a_derived_column_that_reads_no_hidden_column_stays(derived):
    """`home` reads `country` only: hiding `tier` leaves it, bare, with its entity and through a
    role."""
    view = _hides("tier")
    for call, rows in (
        ({"metrics": ["customers"], "by": ["home"]}, [["NO", 1], ["PE", 2]]),
        ({"metrics": ["customers"], "by": ["customer.home"]}, [["NO", 1], ["PE", 2]]),
        ({"metrics": ["stores"], "by": ["manager.home"]}, [["NO", 1], ["PE", 1]]),
    ):
        result = query(derived.package, call, caller_view=view, connection=derived.connection)
        assert result.verdict == "defined", result.message
        assert result.rows == rows


@pytest.mark.parametrize("hidden", ["tier", "customer.tier"])
def test_the_catalog_and_values_hide_the_derived_column_too(derived, hidden):
    view = _hides(hidden)
    listed = {entry.name for entry in catalog(derived.package, caller_view=view).entries}
    assert not {name for name in listed if "tier" in name}
    assert {"customer.home", "manager.home", "customer.store_band"} <= listed
    for entry in catalog(derived.package, caller_view=view).entries:
        assert "tier_group" not in getattr(entry, "dimensions", [])
    for name in ("customer.tier_group", "manager.tier_group", "tier_group"):
        page = values(derived.package, name, connection=derived.connection, caller_view=view)
        assert page.refusal is not None and page.refusal.code == "not_permitted", name
        assert page.values == []
    page = values(derived.package, "customer.home", connection=derived.connection, caller_view=view)
    assert [value.value for value in page.values] == ["NO", "PE"]


# ---------------------------------------------------------------- a column two entities give
TRIAL = """\
table: trials
keys:
  trial_id: primary trial
  sponsor_id: unique sponsor
dimensions: [phase]
measures:
  trials: count()
"""


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
def test_hiding_a_column_for_one_entity_leaves_its_name_for_the_other(
    package_writer, tmp_path, hidden_as
):
    package = package_writer(
        tmp_path / "study",
        "duckdb",
        "study",
        graph="entities: [trial, sponsor]\n",
        models={"trials": TRIAL},
        name="study",
    )
    view = CallerView(hidden_names=frozenset({"sponsor.phase"}), hidden_as=hidden_as)

    def told(name: str) -> list[str]:
        calls: list[dict[str, Any]] = [
            {"metrics": ["trials"], "by": [name]},
            {"metrics": ["trials"], "where": [f"{name} = 'two'"]},
            {"metrics": ["trials", {"phases": f"count_distinct({name})"}]},
        ]
        return [query(package, call, caller_view=view, dry_run=True).verdict for call in calls]

    assert told("trial.phase") == ["defined", "defined", "composed"]
    for hidden in ("sponsor.phase", "phase"):
        assert "defined" not in told(hidden) and "composed" not in told(hidden)
    listed = {entry.name for entry in catalog(package, caller_view=view).entries}
    assert "trial.phase" in listed and "sponsor.phase" not in listed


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
def test_clickhouse_verifies_a_required_dated_member_at_the_rows_moment(
    tmp_path, package_writer, zone
):
    package = package_writer(
        tmp_path,
        "clickhouse",
        "zoned",
        graph=ZONED_GRAPH,
        models=ZONED_MODELS,
        name="zoned",
        timezone=zone,
    )
    for call in (BY_LABEL, {"metrics": ["trips"]}, {"by": ["label"]}):
        result = query(package, call, caller_view=ZONE_ONE, dry_run=True)
        assert result.verdict == "defined", result.message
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
def test_a_view_through_a_dated_table_in_any_zone_on_live_warehouses(live_zoned, plain, zone):
    _, packages, connection = live_zoned
    result = query(packages[zone], BY_LABEL, caller_view=ZONE_ONE, connection=connection)
    assert result.verdict == "defined", result.message
    assert plain(result.rows) == plain(SHOWN)
