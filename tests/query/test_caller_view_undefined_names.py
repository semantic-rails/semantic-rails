"""A caller's view may answer a hidden name as a name the package does not define.

`CallerView(hidden_as="not_defined")`. The rules, on the shop package and on a small package that
is also written without each name:

- Every reply about a hidden name is the reply the same package gives where the name was never
  defined: the verdict, the reason, the message, the fixes, the options and the text, for `query`,
  `values`, `catalog` and `export`. A hidden name and an unused one get the same reply.
- A call the view answers keeps its answer and its rows, whichever way hidden names are answered.
- What is left answers: a measure with one date the caller may use is dated by it, and an entity
  with one way the caller may use is reached by it.
- A call only a hidden clock could date is refused as `not_permitted`, and names no clock.
- The row conditions hold as they do without the setting, on a hidden entity too.
- The setting takes one of two words. Any other is refused, and never read as the default.
"""

from __future__ import annotations

import dataclasses
import difflib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from semantic_rails import (
    CallerView,
    RowCondition,
    catalog,
    export,
    query,
    render_text,
    values,
)
from semantic_rails import _undefined as _undefined_names
from semantic_rails._hidden import hidden_names
from semantic_rails._undefined import edition
from semantic_rails.call import Call, parse_call
from semantic_rails.seam import permit

NOW = "2026-03-01T00:00:00Z"


def _undefined(*names: str, **more: Any) -> CallerView:
    return CallerView(hidden_names=frozenset(names), hidden_as="not_defined", **more)


def _named(call: Any, name: str) -> Any:
    return json.loads(json.dumps(call).replace("NAME", name))


def _dump(reply: Any, *apart: str) -> dict[str, Any]:
    """The reply but for the moment it was made, which no two share."""
    dumped: dict[str, Any] = reply.model_dump(mode="json", exclude={"seconds", *apart})
    if dumped.get("time") is not None:
        dumped["time"].pop("now", None)
    return dumped


def _as(dumped: Any, unused: str, name: str) -> Any:
    return json.loads(json.dumps(dumped).replace(unused, name))


# ---------------------------------------------------------------- a hidden name and an unused one
UNUSED = "zq_unused"

HIDDEN = [
    "revenue",  # a measure
    "customers",  # a measure spelled like its table
    "revenue_per_order",  # a metric
    "customer",  # an entity
    "store",  # an entity a role and two ways lead to
    "manager",  # a role
    "status",  # a dimension
    "ordered_at",  # the only clock of a table
    "closed_at",  # one clock of two
]

PLACES: dict[str, dict[str, Any]] = {
    "a_metric": {"metrics": ["NAME"]},
    "a_metric_beside_another": {"metrics": ["orders", "NAME"]},
    "a_formula": {"metrics": [{"x": "NAME * 2"}]},
    "a_ratio": {"metrics": [{"x": "orders / NAME"}]},
    "a_statistic": {"metrics": [{"x": "avg(orders per NAME)"}]},
    "a_statistic_of_it": {"metrics": [{"x": "avg(NAME per region)"}]},
    "a_distinct_count": {"metrics": [{"x": "count_distinct(NAME)"}]},
    "a_share": {"metrics": [{"x": "share(orders across NAME)"}], "by": ["channel"]},
    "a_total_at": {"metrics": [{"x": "at(orders, NAME)"}]},
    "a_period_before": {
        "metrics": [{"x": "previous(NAME, 1 month)"}],
        "time": {"grain": "month", "now": NOW},
    },
    "a_filter_in_a_formula": {"metrics": [{"x": "orders where NAME = 'a'"}]},
    "a_new_name": {"metrics": [{"NAME": "orders * 2"}]},
    "a_group": {"metrics": ["orders"], "by": ["NAME"]},
    "a_group_of_another_table": {"metrics": ["returns"], "by": ["NAME"]},
    "a_first_step": {"metrics": ["orders"], "by": ["NAME.city"]},
    "a_last_step": {"metrics": ["orders"], "by": ["region.NAME"]},
    "a_member_step": {"metrics": ["regions"], "by": ["any(NAME).country"]},
    "a_condition": {"metrics": ["orders"], "where": ["NAME = 'a'"]},
    "the_other_side_of_a_condition": {"metrics": ["orders"], "where": ["channel = NAME"]},
    "an_entity_filter": {"metrics": ["orders"], "for": ["NAME with orders > 1"]},
    "a_measure_of_an_entity_filter": {"metrics": ["orders"], "for": ["region with NAME > 1"]},
    "a_result_condition": {"metrics": ["orders"], "having": ["NAME > 1"]},
    "an_order": {"metrics": ["orders"], "by": ["channel"], "order": ["NAME desc"]},
    "a_shown_column": {"metrics": ["orders"], "by": ["channel"], "show": ["NAME"]},
    "a_listing": {"by": ["NAME"]},
    "a_date": {"metrics": ["returns"], "time": {"grain": "month", "clock": "NAME", "now": NOW}},
    "a_date_beside_a_window": {
        "metrics": ["orders"],
        "time": {"from": "2026-01", "to": "2026-02", "clock": "NAME", "now": NOW},
    },
    "a_date_of_a_count": {
        "metrics": [{"x": "count_distinct(status)"}],
        "time": {"grain": "month", "clock": "NAME", "now": NOW},
    },
    "a_date_of_a_member_count": {
        "metrics": [{"x": "count_distinct(customer.country)"}],
        "time": {"grain": "month", "clock": "NAME", "now": NOW},
    },
    "two_faults": {"metrics": ["NAME"], "where": ["NAME = 1"], "order": ["NAME"], "limit": 0},
}


def _untimed(text: str) -> list[str]:
    return [line for line in text.splitlines() if "now" not in line.lower()]


@pytest.fixture
def one_spelling(monkeypatch):
    """The closest names are those spelled like the name asked for, so an unused name is matched
    as if it were spelled as the hidden one it is compared with."""
    real = difflib.get_close_matches

    def spelled(hidden: str) -> None:
        def matches(word: str, *args: Any, **kwargs: Any) -> list[str]:
            return real(word.replace(UNUSED, hidden), *args, **kwargs)

        monkeypatch.setattr(difflib, "get_close_matches", matches)

    return spelled


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry_run"])
@pytest.mark.parametrize("hidden", HIDDEN)
@pytest.mark.parametrize("place", PLACES)
def test_a_hidden_name_is_answered_as_an_unused_one(shop, one_spelling, place, hidden, dry_run):
    view = _undefined(hidden)
    one_spelling(hidden)
    replies = [
        query(
            shop.package,
            _named(PLACES[place], name),
            caller_view=view,
            connection=shop.connection,
            dry_run=dry_run,
        )
        for name in (hidden, UNUSED)
    ]
    assert _dump(replies[0]) == _as(_dump(replies[1]), UNUSED, hidden)
    assert replies[0].not_permitted is None
    if replies[0].verdict not in ("defined", "composed"):  # an answer's text writes the moment
        texts = [render_text(reply).replace(UNUSED, hidden) for reply in replies]
        assert _untimed(texts[0]) == _untimed(texts[1])


@pytest.mark.parametrize("name", [*HIDDEN, "customer.tier", "manager.tier", "manager.country"])
def test_the_listings_answer_a_hidden_name_as_an_unused_one(shop, one_spelling, name, tmp_path):
    view = _undefined(name)
    head, _, last = name.rpartition(".")
    unused = f"{head}.{UNUSED}" if head else UNUSED
    one_spelling(last)
    for asked in (
        lambda n: values(shop.package, n, connection=shop.connection, caller_view=view),
        lambda n: catalog(shop.package, name=n, caller_view=view),
        lambda n: export(
            shop.package,
            {"by": [n]},
            tmp_path / "rows.csv",
            connection=shop.connection,
            caller_view=view,
        ),
    ):
        reply = asked(name)
        assert _dump(reply) == _as(_dump(asked(unused)), UNUSED, last)
        assert "is not available to you" not in reply.model_dump_json()
    assert not (tmp_path / "rows.csv").exists()


VISITS = {
    "visit_rows": """\
table: visit_rows
keys:
  visit_id: primary visit
  tenant_id: foreign tenant
clocks: [seen_at, left_at]
derived:
  is_long: "if(kind = 'long', 1, 0)"
dimensions: [tenant_id, kind, note]
measures:
  visits: count()
  leavers: count() by left_at
  long_visits: count() where kind = 'long'
  kinds: count_distinct(kind)
  long_total: sum(is_long)
  noted: count() where note = 'x'
""",
    "tenant_rows": """\
table: tenant_rows
keys:
  tenant_id: primary tenant
dimensions: [plan]
measures:
  tenants: count()
  noted_tenants: count() where note = 'y'
""",
}
READ_KIND = ("long_visits", "kinds", "long_total")  # the measures whose line reads `kind`


@pytest.fixture(scope="module")
def visits(tmp_path_factory, package_writer):
    """`tenant_id` is a dimension and the key of `tenant`, `kind` is an attribute of `visit` that
    three measures and a derived column read, both tables have a column `note`, and `leavers` is
    always dated by `left_at`."""
    return package_writer(
        tmp_path_factory.mktemp("visits"),
        "duckdb",
        "main",
        graph="entities: [visit, tenant]\n",
        models=VISITS,
        name="visits",
    )


def _of_visits(place: str, name: str) -> dict[str, Any]:
    """The call of one place, asked of the visits package."""
    called = json.dumps(PLACES[place])
    for shops, own in (
        ("orders", "visits"),
        ("returns", "visits"),
        ("channel", "plan"),
        ("status", "plan"),
    ):
        called = called.replace(shops, own)
    called = called.replace("customer.country", "tenant.plan").replace("region", "tenant")
    return json.loads(called.replace("NAME", name))


@pytest.mark.parametrize(
    ("hidden", "column"),
    [
        ("tenant_id", "tenant_id"),
        ("kind", "kind"),
        ("visit.kind", "kind"),
        ("visit", "kind"),
        ("kind", "is_long"),
        ("visit.kind", "is_long"),
        ("visit", "is_long"),
    ],
)
@pytest.mark.parametrize("place", PLACES)
def test_a_hidden_column_the_package_reads_is_answered_as_an_unused_one(
    visits, one_spelling, place, hidden, column
):
    """The column stays in the warehouse, as a key, in a measure's own condition or in a derived
    column, whichever way the view names it."""
    one_spelling(column)
    replies = [
        query(visits, _of_visits(place, name), caller_view=_undefined(hidden), dry_run=True)
        for name in (column, UNUSED)
    ]
    assert _dump(replies[0]) == _as(_dump(replies[1]), UNUSED, column)
    assert replies[0].reason != "raw_column"


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
@pytest.mark.parametrize("column", ["kind", "is_long"])
@pytest.mark.parametrize("place", PLACES)
def test_a_column_has_one_reply_however_the_view_names_it(visits, place, column, hidden_as):
    """`visit.kind` and `kind` are one column, and `is_long` is hidden with it."""
    replies = [
        query(
            visits,
            _of_visits(place, column),
            caller_view=CallerView(hidden_names=frozenset({hidden}), hidden_as=hidden_as),
            dry_run=True,
        )
        for hidden in ("visit.kind", "kind")
    ]
    assert _dump(replies[0]) == _dump(replies[1])
    assert replies[0].verdict not in ("defined", "composed")


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
@pytest.mark.parametrize("hidden", ["kind", "visit.kind", "visit"])
def test_no_reply_shows_a_line_that_reads_the_hidden_column(visits, hidden, hidden_as):
    """The measure answers; its line is left out of the answer and of the closest names."""
    view = CallerView(hidden_names=frozenset({hidden}), hidden_as=hidden_as)
    seen = {"clock": "seen_at", "now": NOW}
    for measure in READ_KIND:
        result = query(visits, {"metrics": [measure], "time": seen}, caller_view=view, dry_run=True)
        assert result.verdict == "defined"
        assert result.definitions_used == []
    for misspelled in ("long_visit", "kindz", "long_totals"):
        result = query(visits, {"metrics": [misspelled]}, caller_view=view, dry_run=True)
        assert result.closest
        assert not {c.name for c in result.closest}.intersection(READ_KIND)


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
def test_a_column_of_that_name_in_another_table_is_another_column(visits, hidden_as):
    """Both tables have a column `note`. The view hides the one of `visit`."""
    view = CallerView(hidden_names=frozenset({"visit.note"}), hidden_as=hidden_as)
    seen = {"clock": "seen_at", "now": NOW}
    shown = query(visits, {"metrics": ["noted_tenants"]}, caller_view=view, dry_run=True)
    assert [d.expr for d in shown.definitions_used] == ["count() where note = 'y'"]
    hidden = query(visits, {"metrics": ["noted"], "time": seen}, caller_view=view, dry_run=True)
    assert (hidden.verdict, hidden.definitions_used) == ("defined", [])
    asked = {"metrics": ["visits"], "by": ["note"], "time": seen}
    refused = query(visits, asked, caller_view=view, dry_run=True)
    assert (refused.verdict, refused.reason) == ("not_available", hidden_as)


# ---------------------------------------------------------------- the package without the name
GRAPH = """\
entities: [buyer, branch, area, sale_line]
links:
  buyer -> branch: buyer_rows
  buyer -> area: buyer_rows
"""
# no table is spelled like a definition
MODELS = {
    "sale_rows": """\
table: sale_rows
keys:
  sale_id: primary sale_line
  buyer_id: foreign buyer
clocks: [sold_at, paid_at]
dimensions: [state, medium]
measures:
  sales: count()
  taken: sum(amount) as usd
""",
    "buyer_rows": """\
table: buyer_rows
keys:
  buyer_id: primary buyer
  branch_id: foreign branch
  area_id: foreign area
dimensions: [land, grade]
measures:
  buyers: count()
""",
    "branch_rows": """\
table: branch_rows
keys:
  branch_id: primary branch
  chief_id: foreign buyer as chief
dimensions: [town]
measures:
  branches: count()
""",
    "area_rows": """\
table: area_rows
keys:
  area_id: primary area
dimensions: [title]
measures:
  areas: count()
""",
}
METRICS = "taken_per_sale: taken / sales\nsales_per_buyer: sales / buyers\n"

# what is hidden -> the edits that leave the package without it: (file, the text, what is left)
WITHOUT: dict[str, list[tuple[str, str, str]]] = {
    "taken": [
        ("sale_rows", "  taken: sum(amount) as usd\n", ""),
        ("metrics", "taken_per_sale: taken / sales\n", ""),
    ],
    "taken_per_sale": [("metrics", "taken_per_sale: taken / sales\n", "")],
    "medium": [("sale_rows", "[state, medium]", "[state]")],
    "buyer.grade": [("buyer_rows", "[land, grade]", "[land]")],
    "paid_at": [("sale_rows", "[sold_at, paid_at]", "[sold_at]")],
    "chief": [("branch_rows", "  chief_id: foreign buyer as chief\n", "")],
    "area": [
        ("graph", "area, ", ""),
        ("graph", "  buyer -> area: buyer_rows\n", ""),
        ("buyer_rows", "  area_id: foreign area\n", ""),
        ("area_rows", "keys:\n  area_id: primary area\ndimensions: [title]\n", ""),
    ],
}

# calls that write the name, and calls that only its absence changes
ASKED: list[dict[str, Any]] = [
    {"metrics": ["NAME"]},
    {"metrics": ["sales", "NAME"], "by": ["state"]},
    {"metrics": [{"x": "NAME / sales"}]},
    {"metrics": [{"NAME": "sales * 2"}]},
    {"metrics": [{"x": "avg(sales per NAME)"}]},
    {"metrics": ["sales"], "by": ["NAME"]},
    {"metrics": ["sales"], "by": ["buyer.NAME"]},
    {"metrics": ["sales"], "by": ["NAME.land"]},
    {"metrics": ["branches"], "by": ["NAME.land"]},
    {"metrics": ["sales"], "where": ["NAME = 'a'"]},
    {"metrics": ["sales"], "for": ["NAME with sales > 1"]},
    {"metrics": ["sales"], "for": ["buyer with NAME > 1"]},
    {"metrics": ["sales"], "by": ["state"], "order": ["NAME"]},
    {"by": ["NAME"]},
    {"by": ["buyer.NAME"]},
    {"metrics": ["sales"], "time": {"grain": "month", "now": NOW}},
    {"metrics": ["sales"], "time": {"grain": "month", "clock": "NAME", "now": NOW}},
    {"metrics": ["sales"], "time": {"grain": "month", "clock": "sold_at", "now": NOW}},
    {"metrics": ["sales"], "time": {"from": "2026-01", "to": "2026-02", "now": NOW}},
    {"metrics": ["sales"], "by": ["branch.town"]},
    {"metrics": ["sales"], "by": ["area.title"]},
    {"metrics": ["sales_per_buyer"]},
    {"metrics": ["branches"], "by": ["buyer.land"]},
]


@pytest.fixture(scope="module")
def written(tmp_path_factory, package_writer):
    """The package, and the same package without a name: `written()` and `written("taken")`."""
    made: dict[str | None, Any] = {}

    def package(name: str | None = None) -> Any:
        if name not in made:
            files = {**MODELS, "graph": GRAPH, "metrics": METRICS}
            for file, text, left in WITHOUT.get(name or "", []):
                assert text in files[file]
                files[file] = files[file].replace(text, left)
            made[name] = package_writer(
                tmp_path_factory.mktemp("written"),
                "duckdb",
                "main",
                graph=files.pop("graph"),
                metrics=files.pop("metrics"),
                models=files,
                name="counter",
            )
        return made[name]

    return package


@pytest.mark.parametrize("call", ASKED, ids=json.dumps)
@pytest.mark.parametrize("hidden", WITHOUT)
def test_a_reply_is_the_one_of_the_package_without_the_name(written, hidden, call):
    asked = _named(call, hidden.rpartition(".")[2])
    under = query(written(), asked, caller_view=_undefined(hidden), dry_run=True)
    without = query(written(hidden), asked, dry_run=True)
    # the revision is of the files, and only the caller under the view is told of the view
    apart = ("revision", "caller_view")
    assert _dump(under, *apart) == _dump(without, *apart)


@pytest.mark.parametrize("hidden", WITHOUT)
def test_the_listings_are_those_of_the_package_without_the_name(written, hidden):
    view = _undefined(hidden)
    last = hidden.rpartition(".")[2]
    for name in (last, f"buyer.{last}", f"{last}.land"):
        under = catalog(written(), name=name, caller_view=view)
        assert under.refusal == catalog(written(hidden), name=name).refusal
        page = values(written(), name, caller_view=view)
        assert page == values(written(hidden), name)
    assert [entry.name for entry in catalog(written(), caller_view=view).entries] == [
        entry.name for entry in catalog(written(hidden)).entries
    ]


# ---------------------------------------------------------------- what is answered
ANSWERED: dict[str, tuple[str, dict[str, Any]]] = {
    "beside_a_hidden_measure": ("revenue", {"metrics": ["orders"], "by": ["status"]}),
    "beside_a_hidden_clock": ("ordered_at", {"metrics": ["orders"]}),
    "through_a_hidden_entity": ("customer", {"metrics": ["orders"], "by": ["region.name"]}),
    "by_the_other_date": (
        "closed_at",
        {"metrics": ["returns"], "time": {"grain": "month", "clock": "requested_at", "now": NOW}},
    ),
    "a_listing": ("customer.tier", {"by": ["customer.country"]}),
}


@pytest.mark.parametrize(("hidden", "call"), ANSWERED.values(), ids=ANSWERED)
def test_a_call_the_view_answers_keeps_its_answer(shop, hidden, call):
    as_set, as_default, open_reply = (
        query(shop.package, call, caller_view=view, connection=shop.connection)
        for view in (_undefined(hidden), CallerView(hidden_names=frozenset({hidden})), None)
    )
    assert as_set.verdict == as_default.verdict == open_reply.verdict == "defined"
    assert as_set.rows == as_default.rows == open_reply.rows
    assert as_set.sql == as_default.sql


def test_an_answer_says_nothing_of_a_date_it_leaves_out(shop, package_writer, tmp_path):
    """With no time, a measure whose only clock is hidden is answered as one with no clock."""
    call = {"metrics": ["orders"]}
    result = query(shop.package, call, caller_view=_undefined("ordered_at"), dry_run=True)
    dateless = package_writer(
        tmp_path,
        "duckdb",
        "main",
        graph="entities: [order_line]\n",
        models={"orders": "table: orders\nmeasures:\n  orders: count()\n"},
        name="dateless",
    )
    other = query(dateless, call, dry_run=True)
    assert result.time is not None and other.time is not None
    assert result.time.measures == other.time.measures
    assert result.null_reasons == other.null_reasons


@pytest.mark.parametrize(
    ("hidden", "left"), [("closed_at", "requested_at"), ("requested_at", "closed_at")]
)
def test_a_measure_is_dated_by_the_one_date_left(shop, hidden, left):
    call = {"metrics": ["returns"], "time": {"grain": "month", "now": NOW}}
    assert query(shop.package, call, connection=shop.connection).verdict == "more_than_one_meaning"
    result = query(shop.package, call, caller_view=_undefined(hidden), connection=shop.connection)
    named = {**call, "time": {"grain": "month", "clock": left, "now": NOW}}
    assert result.verdict == "defined", result.message
    assert result.rows == query(shop.package, named, connection=shop.connection).rows
    assert result.time is not None
    assert [(m.clock, m.clock_set_by) for m in result.time.measures] == [(left, "only_clock")]
    assert hidden not in result.model_dump_json()


def test_an_entity_is_reached_by_the_one_way_left(shop):
    call = {"metrics": ["orders"], "by": ["store.city"]}
    assert query(shop.package, call, connection=shop.connection).verdict == "more_than_one_meaning"
    result = query(shop.package, call, caller_view=_undefined("promo"), connection=shop.connection)
    named = {**call, "by": ["customer.store.city"]}
    assert result.verdict == "defined", result.message
    assert result.rows == query(shop.package, named, connection=shop.connection).rows
    assert "promo" not in result.model_dump_json()


def test_a_column_is_not_named_by_a_hidden_entity(shop):
    """The long form of a member's column names the entity the members hang off; under the view
    the column is named as the call wrote it."""
    call = {"metrics": ["stores"], "by": ["any(customer).country"]}
    open_reply = query(shop.package, call, connection=shop.connection)
    assert open_reply.columns[0].name == "store.any(customer).country"
    result = query(shop.package, call, caller_view=_undefined("store"), connection=shop.connection)
    assert result.verdict == "defined"
    assert result.columns[0].name == "any(customer).country"
    assert result.rows == open_reply.rows


# ---------------------------------------------------------------- what only a hidden clock answers
BY_TIME: dict[str, dict[str, Any]] = {
    "a_grain": {"metrics": ["orders"], "time": {"grain": "month", "now": NOW}},
    "a_window": {"metrics": ["orders"], "time": {"from": "2026-01", "to": "2026-01", "now": NOW}},
    "a_filter_by_period": {
        "metrics": ["customers"],
        "for": ["customer with orders > 1"],
        "time": {"from": "2026-01", "to": "2026-01", "now": NOW},
    },
}


@pytest.mark.parametrize("call", BY_TIME.values(), ids=BY_TIME)
def test_a_call_only_a_hidden_clock_could_date_is_refused(shop, call):
    """A measure with no date counts all its rows whatever window is asked, so this one is never
    answered as if it had none."""
    result = query(
        shop.package, call, caller_view=_undefined("ordered_at"), connection=shop.connection
    )
    assert (result.verdict, result.reason) == ("not_available", "not_permitted"), result.message
    assert result.rows is None and result.sql is None
    assert "ordered_at" not in result.model_dump_json()


@pytest.mark.parametrize(
    "time", [{"grain": "month", "now": NOW}, {"from": "2026-01", "to": "2026-01", "now": NOW}]
)
def test_a_measure_whose_dates_are_all_hidden_is_refused_by_time(shop, time):
    view = _undefined("requested_at", "closed_at")
    call = {"metrics": ["returns"], "time": time}
    result = query(shop.package, call, caller_view=view, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", "not_permitted"), result.message
    assert not any(date in result.model_dump_json() for date in ("requested_at", "closed_at"))
    all_time = query(
        shop.package, {"metrics": ["returns"]}, caller_view=view, connection=shop.connection
    )
    assert all_time.rows == [[2]]


@pytest.mark.parametrize("formula", ["leavers", "leavers / visits", "avg(leavers per day)"])
def test_no_reply_names_the_hidden_clock_a_measure_pins(visits, formula):
    call = {"metrics": [{"x": formula}], "time": {"grain": "month", "clock": "seen_at", "now": NOW}}
    open_reply = query(visits, call, dry_run=True)
    assert "left_at" in open_reply.message
    result = query(visits, call, caller_view=_undefined("left_at"), dry_run=True)
    assert (result.verdict, result.reason) == ("not_available", "forbidden_by_rule")
    assert result.message == (
        "the call cannot be answered as written; catalog() lists the names you may use"
    )
    assert "left_at" not in result.model_dump_json() and "left_at" not in render_text(result)
    by_time = {**call, "time": {"grain": "month", "now": NOW}}
    result = query(visits, by_time, caller_view=_undefined("left_at"), dry_run=True)
    assert result.reason == "not_permitted" and "left_at" not in result.model_dump_json()


# ---------------------------------------------------------------- the row conditions
def test_a_row_condition_holds_with_the_setting(shop):
    rows = {"customer": RowCondition(where="customer = :c", params={"c": 10})}
    call = {"metrics": ["orders"], "by": ["status"]}
    for hidden in ("revenue", "customer", "promo"):
        results = [
            query(
                shop.package,
                call,
                caller_view=CallerView(
                    hidden_names=frozenset({hidden}), row_conditions=rows, hidden_as=hidden_as
                ),
                connection=shop.connection,
            )
            for hidden_as in ("not_permitted", "not_defined")
        ]
        assert [r.verdict for r in results] == ["defined", "defined"], results[1].message
        assert results[0].rows == results[1].rows == [["paid", 2]]


def test_a_table_the_condition_cannot_reach_is_refused_with_the_setting(shop):
    rows = {"customer": RowCondition(where="customer = :c", params={"c": 10})}
    view = _undefined("revenue", row_conditions=rows)
    result = query(
        shop.package, {"metrics": ["sensors"]}, caller_view=view, connection=shop.connection
    )
    assert result.not_permitted is not None and result.not_permitted.cause == "cannot_reach"
    assert result.rows is None


def test_a_condition_on_a_hidden_entity_still_stops_a_table_it_cannot_reach(shop):
    rows = {"customer": RowCondition(where="customer = :c", params={"c": 10})}
    view = _undefined("customer", row_conditions=rows)
    result = query(
        shop.package, {"metrics": ["sensors"]}, caller_view=view, connection=shop.connection
    )
    assert result.reason == "not_permitted" and result.rows is None
    assert "customer" not in result.model_dump_json(exclude={"caller_view"})
    # the same, asked of the package with the entity left out
    loaded = shop.package._loaded
    seen = edition(shop.package, hidden_names(loaded, view))._loaded
    assert "customer" not in seen.graph.entities
    call = parse_call(Call.model_validate({"metrics": ["sensors"]}))
    stopped = permit(seen, call, view)
    assert stopped is not None and stopped.names == ["sensors"]


def test_a_hidden_name_left_in_by_mistake_is_refused(shop, monkeypatch):
    """What an edition routes is checked against the view again, so it fails closed."""

    def nothing_left_out(package, hidden):
        loaded = package._loaded
        seen = package.model_copy()
        seen._loaded = dataclasses.replace(loaded, whole=loaded)
        return seen

    monkeypatch.setattr(_undefined_names, "edition", nothing_left_out)
    for call in ({"metrics": ["revenue"]}, {"metrics": ["orders"], "by": ["status"]}):
        view = _undefined("revenue", "status")
        result = query(shop.package, call, caller_view=view, connection=shop.connection)
        assert result.reason == "not_permitted" and result.rows is None


def test_values_answers_a_hidden_attribute_of_a_role_as_unused_under_a_condition(shop):
    """The tables of a hidden attribute are not looked up, so no condition is said to miss them."""
    rows = {"sensor": RowCondition(where="sensor = :s", params={"s": 1})}
    view = _undefined("manager.tier", row_conditions=rows)
    for name in ("manager.tier", f"manager.{UNUSED}"):
        page = values(shop.package, name, connection=shop.connection, caller_view=view)
        assert page.refusal is not None and page.refusal.code == "not_an_attribute", name
    listed = values(shop.package, "manager.country", connection=shop.connection, caller_view=view)
    assert listed.refusal is not None and listed.refusal.code == "not_permitted"


# ---------------------------------------------------------------- the setting itself
@pytest.mark.parametrize(
    "word", ["", "undefined", "not_define", "NOT_DEFINED", " not_defined", None, True, 1]
)
def test_any_other_word_is_refused(shop, word):
    with pytest.raises(ValidationError):
        CallerView(hidden_as=word)
    # a view built without the checks is checked again before anything is read
    unchecked = CallerView.model_construct(
        hidden_names=frozenset({"revenue"}),
        row_conditions={},
        shared="accept",
        sees_sql=True,
        hidden_as=word,
    )
    for asked in (
        lambda: query(shop.package, {"metrics": ["revenue"]}, caller_view=unchecked),
        lambda: values(shop.package, "status", caller_view=unchecked),
        lambda: catalog(shop.package, caller_view=unchecked),
    ):
        with pytest.raises((TypeError, ValueError)):
            asked()


def test_a_misspelled_setting_is_refused():
    with pytest.raises(ValidationError):
        CallerView(hidden_like="not_defined")


def test_a_view_that_does_not_set_it_is_written_as_before():
    assert CallerView().hidden_as == "not_permitted"
    assert list(CallerView().model_dump(mode="json")) == [
        "hidden_names",
        "row_conditions",
        "shared",
        "sees_sql",
    ]
    view = _undefined("revenue")
    assert view.model_dump(mode="json")["hidden_as"] == "not_defined"
    assert CallerView.model_validate_json(view.model_dump_json()) == view


def test_the_reply_does_not_say_how_hidden_names_are_answered(shop):
    call = {"metrics": ["orders"], "by": ["status"], "time": {"now": NOW}}
    replies = [
        query(shop.package, call, caller_view=view, dry_run=True)
        for view in (_undefined("revenue"), CallerView(hidden_names=frozenset({"revenue"})))
    ]
    assert replies[0].model_dump_json() == replies[1].model_dump_json()


def test_the_default_still_says_a_hidden_name_is_not_permitted(shop):
    for view in (
        CallerView(hidden_names=frozenset({"revenue"})),
        CallerView(hidden_names=frozenset({"revenue"}), hidden_as="not_permitted"),
    ):
        result = query(shop.package, {"metrics": ["revenue"]}, caller_view=view, dry_run=True)
        assert (result.reason, result.message) == (
            "not_permitted",
            "revenue is not available to you.",
        )
