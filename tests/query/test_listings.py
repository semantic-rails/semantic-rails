"""Listings: a call with `by` and no metric lists the distinct values of its `by` entries.

A listing is read from one anchor model: the one model, among the home models of the call's
references, from which every `by` and `where` reference is read along to-one links. Its reply is
`defined`, its SQL is a `SELECT DISTINCT`, and its rows are exactly the group keys of a count of
the anchor's rows grouped and filtered the same way, under any caller's view.
"""

from __future__ import annotations

from typing import Any

import pytest

from semantic_rails import (
    CallerView,
    RowCondition,
    catalog,
    export_contract,
    load_package,
    query,
    render_text,
)

LISTINGS = {
    "one_model": ({"by": ["customer.tier"]}, [["basic"], ["gold"], [None]]),
    "two_models_anchor_on_the_finer": (
        {"by": ["customer.tier", "region.name"]},
        [["basic", "North"], ["basic", "South"], ["gold", "North"], [None, None]],
    ),
    "two_hops_from_the_fact": (
        {"by": ["status", "region.name"]},
        [["paid", "North"], ["paid", "South"], ["paid", None], ["void", "North"]],
    ),
    "bare_entity_from_its_own_table": (
        {"by": ["customer"]},
        [[10], [11], [12], [13], [14]],
    ),
    "bare_role": ({"by": ["manager"]}, [[10], [11]]),
    "two_roles_to_one_entity": (
        {"by": ["manager.tier", "founder.tier"]},
        [["basic", "gold"], ["gold", "basic"]],
    ),
    "where_on_a_reached_model": (
        {"by": ["customer.tier"], "where": ["region.name = 'South'"]},
        [["basic"]],
    ),
    "where_on_the_anchor": (
        {"by": ["customer"], "where": ["customer.country = 'PE'"]},
        [[11], [12]],
    ),
    "order_asc": (
        {"by": ["customer.tier"], "order": ["customer.tier asc"]},
        [["basic"], ["gold"], [None]],
    ),
    "order_desc_keeps_the_blank_last": (
        {"by": ["customer.tier"], "order": ["customer.tier desc"]},
        [["gold"], ["basic"], [None]],
    ),
}


@pytest.mark.parametrize(("call", "rows"), list(LISTINGS.values()), ids=list(LISTINGS))
def test_a_listing_is_defined_with_one_group_column_per_by_entry(shop, call, rows):
    """The rows are the distinct values, every key ascending unless order says otherwise, a
    blank group last; the columns are the `by` entries as written, and nothing is composed."""
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason) == ("defined", None), result.message
    assert result.rows == rows
    assert [(c.name, c.kind) for c in result.columns] == [(b, "group") for b in call["by"]]
    assert result.computed == "distinct " + ", ".join(call["by"])
    assert result.composed_columns == []


@pytest.mark.parametrize(
    ("limit", "offset", "rows", "next_offset"),
    [(2, 0, [[14], [13]], 2), (2, 1, [[13], [12]], 3), (2, 4, [[10]], None)],
)
def test_a_listing_pages_like_a_grouped_answer(shop, limit, offset, rows, next_offset):
    """limit and offset page the listing; rows_total counts every distinct row."""
    call = {"by": ["customer"], "order": ["customer desc"], "limit": limit, "offset": offset}
    result = query(shop.package, call, connection=shop.connection)
    assert result.verdict == "defined", result.message
    assert (result.rows, result.rows_total, result.next_offset) == (rows, 5, next_offset)
    assert (result.limit, result.offset) == (limit, offset)


def test_the_sql_of_a_listing_is_a_select_distinct(shop):
    result = query(shop.package, {"by": ["customer.tier", "region.name"]}, dry_run=True)
    assert result.verdict == "defined", result.message
    assert result.sql is not None and "SELECT DISTINCT" in result.sql


BOTH_EMPTY = ("metrics", "a call names a metric, or a by entry to list")
BOTH_EMPTY_FIX = (
    'name a measure or metric in "metrics", or list with "by" alone: '
    '{"by": ["<entity>.<attribute>"]}'
)


@pytest.mark.parametrize(
    "call", [{}, {"metrics": []}, {"by": []}, {"metrics": [], "by": [], "where": []}]
)
def test_a_call_with_neither_metric_nor_by_is_invalid_at_metrics(shop, call):
    result = query(shop.package, call, connection=shop.connection)
    assert result.verdict == "invalid_request"
    assert [(e.at, e.problem, e.fix) for e in result.errors] == [(*BOTH_EMPTY, BOTH_EMPTY_FIX)]


def test_the_empty_call_fault_is_reported_beside_the_others(shop):
    result = query(shop.package, {"metrics": [], "limit": 0}, connection=shop.connection)
    assert result.verdict == "invalid_request"
    assert sorted(e.at for e in result.errors) == ["limit", "metrics"]


def test_models_that_do_not_meet_are_no_route(shop):
    """sensors and customers are linked to nothing in common: no anchor reads both."""
    call = {"by": ["sensor.kind", "customer.tier"]}
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", "no_route")
    assert result.rows is None


def test_two_governed_ways_ask_back_and_each_option_answers(shop):
    """Orders reach a store through the customer and through the promo, with no default."""
    call = {"by": ["store.city", "status"]}
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason) == ("more_than_one_meaning", None)
    assert result.subject == "store.city"
    sends = [option.send for option in result.options]
    assert sends == [
        {"by": ["customer.store.city", "status"]},
        {"by": ["promo.store.city", "status"]},
    ]
    assert result.routing and {entry.measure for entry in result.routing} == {""}
    answers = {
        "customer.store.city": [["Lima", "paid"], ["Lima", "void"], ["Oslo", "paid"]],
        "promo.store.city": [["Lima", "paid"], ["Oslo", "paid"], ["Oslo", "void"], [None, "paid"]],
    }
    for send in sends:
        answered = query(shop.package, {**call, **send}, connection=shop.connection)
        assert answered.verdict == "defined", answered.message
        assert answered.rows == answers[send["by"][0]]


def test_a_name_two_models_hold_is_not_guessed(shop):
    """channel is a dimension of orders and of promos: each could list it."""
    result = query(shop.package, {"by": ["channel"]}, connection=shop.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "channel",
    )
    assert result.message == (
        "channel can be listed from more than one set of rows; name a metric to say which rows "
        "are meant."
    )
    assert [(i.send, i.means) for i in result.instead] == [
        (None, "name a metric in metrics, and keep by")
    ]


NO_CLOCK = {
    "time": (
        {"time": {"from": "2026-01", "to": "2026-02"}},
        "time",
        "a listing with no metric takes no time block: it has no window, and where narrows its "
        "rows.",
        "name a metric in metrics to use time",
    ),
    "having": (
        {"having": ["customer.tier = 'gold'"]},
        "having",
        "a listing with no metric has no value to test: write the condition in where.",
        "write the condition in where",
    ),
    "any": (
        {"by": ["customer.tier", "any(customer).tier"]},
        "any(customer).tier",
        "a listing with no metric does not read any().",
        "name a metric in metrics to group by any()",
    ),
}


@pytest.mark.parametrize(("extra", "subject", "message", "means"), NO_CLOCK.values(), ids=NO_CLOCK)
def test_what_needs_a_metric_is_refused_in_a_listing(shop, extra, subject, message, means):
    call = {"by": ["customer.tier"], **extra}
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        subject,
    )
    assert result.message == message
    assert [(i.send, i.means) for i in result.instead] == [(None, means)]


def test_a_refused_listing_computes_only_its_by_entries(shop):
    """A listing never has a period column, so a grain it was refused for is not named."""
    call = {"by": ["status"], "time": {"grain": "month"}}
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.subject) == ("not_available", "time")
    assert result.computed == "distinct status"


# Which candidates count: a candidate is possible when every reference reads from it, or fails
# from it only because it is reached more than one way.
def test_a_candidate_that_cannot_read_a_reference_does_not_count(shop):
    """customers cannot read status; orders reads both, so it is the anchor."""
    call = {"by": ["customer.tier", "status"]}
    listing = query(shop.package, call, connection=shop.connection)
    grouped = query(shop.package, {"metrics": ["orders"], **call}, connection=shop.connection)
    assert listing.verdict == "defined", listing.message
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]


def test_the_one_possible_candidate_asks_back_when_it_reads_by_more_than_one_way(shop):
    """stores cannot read status; orders reaches store two ways: its question is the reply."""
    result = query(shop.package, {"by": ["store.city", "status"]}, connection=shop.connection)
    assert (result.verdict, result.subject) == ("more_than_one_meaning", "store.city")
    assert result.options


MORE_THAN_ONE_SET = {
    "both_in_by": ({"by": ["store.city", "channel"]}, "store.city, channel"),
    "one_in_where": ({"by": ["store.city"], "where": ["channel = 'web'"]}, "store.city"),
}


@pytest.mark.parametrize(("call", "entries"), MORE_THAN_ONE_SET.values(), ids=MORE_THAN_ONE_SET)
def test_a_candidate_that_asks_back_still_counts_as_another_set_of_rows(shop, call, entries):
    """promos reads every reference; orders could once a way is picked. Nothing in the call says
    which rows are meant, so neither is picked."""
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "store.city",
    )
    assert result.message == (
        f"{entries} can be listed from more than one set of rows; name a metric to say which "
        "rows are meant."
    )
    assert result.rows is None


def test_the_text_of_a_listing_that_asks_back_speaks_of_rows(shop):
    """A listing's ways give different rows; a metric's give different numbers."""
    call = {"by": ["store.city", "status"]}
    listing = render_text(query(shop.package, call, connection=shop.connection))
    grouped = render_text(query(shop.package, {"metrics": ["orders"], **call}, dry_run=True))
    assert "These are different questions and give different rows." in listing
    assert "different numbers" not in listing
    assert "These are different questions and give different numbers." in grouped


# Dated reads. A listing is dated as a measure of its anchor that pins no clock is in a call with
# no time: by the anchor's only clock, else by none. customer.level comes from a dated table.
def test_a_listing_reads_a_dated_attribute_at_the_anchors_only_clock(shop):
    """Each order reads the level its customer had when it was ordered, as the count does, and
    the reply says so."""
    call = {"by": ["customer.level", "status"]}
    listing = query(shop.package, call, connection=shop.connection)
    grouped = query(shop.package, {"metrics": ["orders"], **call}, connection=shop.connection)
    assert listing.verdict == "defined", listing.message
    assert listing.rows == [
        ["bronze", "void"],
        ["gold", "paid"],
        ["silver", "paid"],
        [None, "paid"],
    ]
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    assert listing.time is not None and grouped.time is not None
    [listed] = listing.time.measures
    [counted] = grouped.time.measures
    assert (listed.measure, listed.clock, listed.clock_set_by) == ("", "ordered_at", "only_clock")
    assert listed.data_through is None
    assert listed.moments == counted.moments
    assert [(m.reads, m.moment, m.text) for m in listed.moments] == [
        ("customer.level", "row_time", "as of each row's ordered_at")
    ]
    text = render_text(listing)
    assert "\ncustomer.level read as of each row's ordered_at.\n" in text
    assert "The rows listed are dated by ordered_at." in text


def test_a_where_on_a_dated_attribute_keeps_the_rows_the_count_keeps(shop):
    """Order 3 was placed while its customer was bronze; today no customer with an order is."""
    call = {"by": ["status"], "where": ["customer.level = 'bronze'"]}
    listing = query(shop.package, call, connection=shop.connection)
    grouped = query(shop.package, {"metrics": ["orders"], **call}, connection=shop.connection)
    assert listing.verdict == "defined", listing.message
    assert listing.rows == [["void"]]
    assert grouped.rows == [["void", 1]]


def test_the_sql_of_a_dated_listing_joins_as_the_count_joins(shop):
    """The dated table is joined at the row's clock, in the same words as the count's join."""
    call = {"by": ["customer.level", "status"]}
    listing = query(shop.package, call, dry_run=True)
    grouped = query(shop.package, {"metrics": ["orders"], **call}, dry_run=True)
    assert listing.sql is not None and grouped.sql is not None

    def join(sql: str) -> str:
        return next(line for line in sql.splitlines() if "JOIN shop.customer_levels" in line)

    assert join(listing.sql) == join(grouped.sql)
    assert "valid_from <= orders_1.ordered_at" in join(listing.sql)


def test_a_listing_from_an_anchor_with_no_clock_reads_as_of_now_and_says_so(shop):
    call = {"by": ["customer.level"]}
    listing = query(shop.package, call, connection=shop.connection)
    grouped = query(shop.package, {"metrics": ["customers"], **call}, connection=shop.connection)
    assert listing.verdict == "defined", listing.message
    assert listing.rows == [["bronze"], ["gold"], ["silver"], [None]]
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    assert listing.time is not None and grouped.time is not None
    [listed] = listing.time.measures
    assert (listed.measure, listed.clock, listed.clock_set_by) == ("", None, None)
    assert listed.moments == grouped.time.measures[0].moments
    assert [(m.reads, m.moment) for m in listed.moments] == [("customer.level", "now")]
    text = render_text(listing)
    assert "\ncustomer.level read as of now.\n" in text
    assert "The rows listed" not in text


def test_a_listing_that_reads_no_dated_table_says_no_moment(shop):
    result = query(shop.package, {"by": ["customer.tier", "status"]}, connection=shop.connection)
    assert result.verdict == "defined", result.message
    assert result.time is not None and result.time.measures == []
    assert " read as of " not in render_text(result)


def test_a_dated_read_from_an_anchor_with_two_clocks_is_refused(shop):
    """returns can be dated by either of its clocks, and the level read depends on which."""
    result = query(shop.package, {"by": ["customer.level", "reason"]}, connection=shop.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "customer.level",
    )
    assert result.message == (
        "customer.level is read from a dated table, and the rows listed can be dated by "
        "requested_at or closed_at; nothing in a listing says which."
    )
    assert [(i.send, i.means) for i in result.instead] == [
        (None, "name a metric in metrics and a clock in time.clock")
    ]
    assert result.rows is None


def test_an_anchor_with_two_clocks_lists_when_nothing_it_reads_is_dated(shop):
    call = {"by": ["customer.tier", "reason"]}
    listing = query(shop.package, call, connection=shop.connection)
    grouped = query(
        shop.package,
        {"metrics": ["returns"], **call, "time": {"clock": "requested_at"}},
        connection=shop.connection,
    )
    assert listing.verdict == "defined", listing.message
    assert listing.rows == [["gold", "damaged"], ["gold", "late"]]
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    assert listing.time is not None and listing.time.measures == []


# What a reply the warehouse did not fill leaves null: a listing has no value column, so no total
# and no unmatched rows, and its own time.measures entry has no data_through.
LISTING_NULLS = ["rows", "rows_total", "next_offset", "column_summaries", "columns[].type"]
DATED_LISTING = {"by": ["customer.level", "status"]}
UNDATED_LISTING = {"by": ["customer.tier", "status"]}


@pytest.mark.parametrize("call", [DATED_LISTING, UNDATED_LISTING], ids=["dated", "undated"])
def test_a_dry_run_of_a_listing_gives_reasons_only_for_what_a_run_fills(shop, call):
    dry = query(shop.package, call, dry_run=True)
    ran = query(shop.package, call, connection=shop.connection)
    assert (dry.verdict, ran.verdict) == ("defined", "defined"), (dry.message, ran.message)
    assert dry.null_reasons == dict.fromkeys(LISTING_NULLS, "dry_run")
    assert ran.null_reasons == {}
    assert ran.rows is not None and ran.rows_total is not None
    assert ran.column_summaries is not None
    assert all(column.type is not None for column in ran.columns)
    assert ran.time is not None and dry.time is not None
    assert ran.time.measures == dry.time.measures
    assert dry.unmatched == ran.unmatched == []


def test_a_dated_listing_names_its_clock_and_no_data_through(shop):
    dry = query(shop.package, DATED_LISTING, dry_run=True)
    assert dry.time is not None
    [listed] = dry.time.measures
    assert (listed.measure, listed.clock, listed.data_through) == ("", "ordered_at", None)
    assert "time.measures[].data_through" not in dry.null_reasons
    assert "unmatched" not in dry.null_reasons


def test_a_failed_listing_gives_reasons_only_for_what_a_run_fills(shop, tmp_path):
    """The warehouse holds none of the tables, so the statement fails."""
    empty = {"path": str(tmp_path / "empty.duckdb")}
    result = query(shop.package, DATED_LISTING, connection=empty)
    assert result.verdict == "failed", result.message
    assert result.null_reasons == dict.fromkeys(LISTING_NULLS, "failed")
    assert result.unmatched == []


def test_a_metric_call_beside_a_listing_keeps_every_reason(shop):
    """The same by entries with a count: a value column's total, the measure's data_through and
    the unmatched rows are filled by a run, so a dry run names them."""
    dry = query(shop.package, {"metrics": ["orders"], **DATED_LISTING}, dry_run=True)
    assert dry.verdict == "defined", dry.message
    assert dry.null_reasons == {
        "rows": "dry_run",
        "rows_total": "dry_run",
        "next_offset": "dry_run",
        "column_summaries": "dry_run",
        "columns[].type": "dry_run",
        "columns[].total": "dry_run",
        "time.measures[].data_through": "dry_run",
        "time.measures[].data_through_from": "dry_run",
        "unmatched": "dry_run",
    }


def test_an_unknown_name_in_a_listing_is_not_defined(shop):
    result = query(shop.package, {"by": ["colour"]}, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", "not_defined")


def test_a_disallowed_name_in_a_listing_is_not_defined_and_points_at_the_entity(shop):
    result = query(shop.package, {"by": ["cust_no"]}, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", "not_defined")
    assert result.closest[0].name == "customer"


# Names no model is the home of are read from every model in turn, so a name some model holds gets
# that model's refusal whatever the models are called.
NO_HOME = {
    "key_column_of_another_model": ({"by": ["manager_id"]}, "raw_column"),
    "clock_of_another_model": ({"by": ["ordered_at"]}, "unsupported"),
}


@pytest.mark.parametrize(("call", "reason"), NO_HOME.values(), ids=NO_HOME)
def test_a_name_with_no_home_gets_the_refusal_of_the_model_that_holds_it(shop, call, reason):
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason) == ("not_available", reason)


def test_an_entity_no_table_lists_is_refused_whichever_model_carries_its_key(tmp_path):
    """vendor has no table of its own; only zeta, not the first model by name, carries its key."""
    files = {
        "package.yml": "package: parts\nwarehouse: duckdb\nschema: parts\ntimezone: UTC\n",
        "graph.yml": "entities: [vendor, item]\n",
        "models/alpha.yml": "table: alpha\nkeys:\n  a_id: primary item\ndimensions: [color]\n"
        "measures:\n  alphas: count()\n",
        "models/zeta.yml": "table: zeta\nkeys:\n  z_id: foreign item\n  vendor_id: foreign vendor\n"
        "dimensions: [size]\nmeasures:\n  zetas: count()\n",
    }
    for relative, text in files.items():
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text(text, encoding="utf-8")
    result = query(load_package(tmp_path), {"by": ["vendor"]}, dry_run=True)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "vendor",
    )
    assert result.message == (
        "no table lists the members of vendor; name a metric to list the vendor values it counts."
    )
    assert [(i.send, i.means) for i in result.instead] == [
        (None, "name a measure in metrics, and the entity in by")
    ]


def test_a_refused_listing_names_each_by_entry(shop):
    view = VIEWS["unreachable_sensor"]
    call = {"by": ["customer.tier", "customer.country"]}
    result = query(shop.package, call, caller_view=view, connection=shop.connection)
    assert result.not_permitted is not None
    assert result.not_permitted.names == ["customer.tier", "customer.country"]


def test_a_listing_whose_rows_reach_a_hidden_entity_says_the_listing_is_not_available(shop):
    """The rows cannot reach the filtered entity, which is hidden: the listing is named, never
    the entity; a metric call keeps its own words."""
    view = CallerView(
        row_conditions=_rows("sensor: kind = :kind", kind="temp"),
        hidden_names=frozenset({"sensor"}),
    )
    call = {"by": ["customer.tier", "customer.country"]}
    listing = query(shop.package, call, caller_view=view, connection=shop.connection)
    assert (listing.verdict, listing.reason) == ("not_available", "not_permitted")
    assert (
        listing.message == "A listing by customer.tier, customer.country is not available to you."
    )
    assert listing.not_permitted is not None
    assert listing.not_permitted.model_dump() == {
        "cause": "hidden_name",
        "entity": None,
        "names": ["customer.tier", "customer.country"],
        "fix": "List other entries, or ask for a metric.",
    }
    grouped = query(
        shop.package,
        {"metrics": ["customers"], **call},
        caller_view=view,
        connection=shop.connection,
    )
    assert grouped.message == "customers is not available to you."
    assert grouped.not_permitted is not None
    assert grouped.not_permitted.fix == "Ask without customers."


# A listing with no anchor under a view: each possible candidate is judged as an anchor would be.
ASKED_BACK_UNDER_A_VIEW = {
    "unreachable_sensor": ("not_permitted", "cannot_reach"),
    "one_store": ("not_permitted", "no_single_way"),
    "hidden_status": ("not_permitted", "hidden_name"),
}


@pytest.mark.parametrize(
    ("name", "refused"), ASKED_BACK_UNDER_A_VIEW.items(), ids=list(ASKED_BACK_UNDER_A_VIEW)
)
def test_a_listing_is_refused_when_the_view_refuses_its_only_possible_rows(shop, name, refused):
    """With no view the call asks back about the way to store; the view refuses the orders the
    question is about, so the listing is refused as the count is, and offers no way."""
    view = VIEWS[name]
    call = {"by": ["store.city", "status"]}
    listing = query(shop.package, call, caller_view=view, connection=shop.connection)
    grouped = query(
        shop.package, {"metrics": ["orders"], **call}, caller_view=view, connection=shop.connection
    )
    assert listing.not_permitted is not None and grouped.not_permitted is not None
    assert (listing.reason, listing.not_permitted.cause) == refused
    assert (grouped.reason, grouped.not_permitted.cause) == refused
    assert listing.not_permitted.entity == grouped.not_permitted.entity
    assert listing.options == []


@pytest.mark.parametrize(
    ("by", "promos_named", "cause", "entity"),
    [
        (["channel"], "promos", "no_single_way", "store"),
        (["channel"], "bonuses", "cannot_reach", "customer"),
        (["promo", "channel"], "promos", "no_single_way", "store"),
    ],
)
def test_when_the_view_refuses_every_candidate_the_first_by_name_is_the_reply(
    shop_for, tmp_path, by, promos_named, cause, entity
):
    """channel can be listed from orders and from promos. Under a row condition on customer and
    one on store, orders reaches store two ways and promos cannot reach customer: the reply
    carries the cause of the model first by name, whichever model that is, and in whatever order
    the call writes its entries (promo, written first, is read from promos)."""
    package = shop_for(tmp_path / "shop", "duckdb", "shop", renamed={"promos": promos_named})
    rows = {**_rows("customer: tier = :tier", tier="gold"), **_rows("store: city = :c", c="Oslo")}
    result = query(package, {"by": by}, caller_view=CallerView(row_conditions=rows))
    assert (result.verdict, result.reason) == ("not_available", "not_permitted")
    assert result.not_permitted is not None
    assert (result.not_permitted.cause, result.not_permitted.entity) == (cause, entity)
    assert result.options == []


def test_a_listing_still_asks_back_when_the_view_lets_its_rows_through(shop):
    view = VIEWS["region_north"]
    call = {"by": ["store.city", "status"]}
    listing = query(shop.package, call, caller_view=view, connection=shop.connection)
    assert (listing.verdict, listing.subject) == ("more_than_one_meaning", "store.city")
    assert listing.options


# The oracle: a listing reads exactly the group keys of a count of its anchor's rows.
ORACLE = {
    "one_model": ({"by": ["customer.tier"]}, "customers"),
    "two_models": ({"by": ["customer.tier", "region.name"]}, "customers"),
    "bare_entity": ({"by": ["customer"]}, "customers"),
    "where": ({"by": ["customer.tier"], "where": ["region.name = 'South'"]}, "customers"),
    "two_hops": ({"by": ["status", "region.name"]}, "orders"),
    "roles": ({"by": ["manager.tier", "founder.tier"]}, "stores"),
    "store": ({"by": ["store.city"]}, "stores"),
    "dated_at_the_row_clock": ({"by": ["customer.level", "status"]}, "orders"),
    "where_on_a_dated_attribute": (
        {"by": ["status"], "where": ["customer.level = 'bronze'"]},
        "orders",
    ),
    "dated_as_of_now": ({"by": ["customer.level"]}, "customers"),
}


def _rows(where: str, **params: Any) -> dict[str, RowCondition]:
    entity, condition = where.split(": ")
    return {entity: RowCondition(where=condition, params=params)}


VIEWS = {
    "no_view": None,
    "region_north": CallerView(row_conditions=_rows("region: name = :name", name="North")),
    "gold_customers": CallerView(row_conditions=_rows("customer: tier = :tier", tier="gold")),
    "one_store": CallerView(row_conditions=_rows("store: city = :city", city="Oslo")),
    "unreachable_sensor": CallerView(row_conditions=_rows("sensor: kind = :kind", kind="temp")),
    "hidden_tier": CallerView(hidden_names=frozenset({"customer.tier"})),
    "hidden_status": CallerView(hidden_names=frozenset({"status"})),
}


@pytest.mark.parametrize("view", VIEWS.values(), ids=VIEWS)
@pytest.mark.parametrize(("call", "count"), ORACLE.values(), ids=ORACLE)
def test_a_listing_reads_the_group_keys_of_a_count_of_its_anchor(shop, call, count, view):
    """Under a view a listing is held to what the count is held to: the same rows, or the same
    refusal (verdict, reason and cause)."""
    listing = query(shop.package, call, caller_view=view, connection=shop.connection)
    grouped = query(
        shop.package, {"metrics": [count], **call}, caller_view=view, connection=shop.connection
    )
    if grouped.verdict != "defined":
        assert (listing.verdict, listing.reason) == (grouped.verdict, grouped.reason)
        assert grouped.not_permitted is not None and listing.not_permitted is not None
        assert listing.not_permitted.cause == grouped.not_permitted.cause
        assert listing.not_permitted.entity == grouped.not_permitted.entity
        return
    assert listing.verdict == "defined", listing.message
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    assert [c.name for c in listing.columns] == [c.name for c in grouped.columns[:-1]]
    assert listing.time is not None and grouped.time is not None
    assert [m.moments for m in listing.time.measures] == [
        m.moments for m in grouped.time.measures if m.moments
    ]


# A where read through a link with no row to read: order 5's customer, 13, has no region.
NO_ROW_TO_READ = {
    "equals": "region.name = 'North'",
    "is_null": "region.name is null",
    "the_other_side_of_an_or_is_true": "region.name = 'South' or status = 'paid'",
}


@pytest.mark.parametrize("where", NO_ROW_TO_READ.values(), ids=NO_ROW_TO_READ)
def test_a_row_whose_where_has_no_row_to_read_is_left_out_as_the_count_leaves_it(shop, where):
    """The order is left out of the listing, which reports nothing unmatched; the count of the
    same orders keeps the same groups and reports the order under unmatched."""
    call = {"by": ["customer", "status"], "where": [where]}
    listing = query(shop.package, call, connection=shop.connection)
    grouped = query(shop.package, {"metrics": ["orders"], **call}, connection=shop.connection)
    assert listing.verdict == "defined", listing.message
    hand = (
        "SELECT DISTINCT o.customer_id, o.status FROM shop.orders o "
        "JOIN shop.customers c ON c.customer_id = o.customer_id "
        "JOIN shop.regions r ON r.region_id = c.region_id "
        f"WHERE {where.replace('region.name', 'r.name')} ORDER BY 1, 2"
    )
    assert listing.rows == _hand(shop.connection, hand)
    assert [13, "paid"] not in listing.rows
    assert listing.unmatched == []
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    untested = [u for u in grouped.unmatched or [] if u.case == "filter_untested"]
    assert [(u.step, u.rows, u.filter) for u in untested] == [("customer.region", 1, where)]


def test_under_a_view_a_dated_listing_reads_what_the_count_reads(shop):
    """The anchor's clock dates the listing's rows under the caller's view as the count's: the
    statements read the same tables, joined and filtered the same way."""
    view = VIEWS["region_north"]
    call = {"by": ["customer.level", "status"]}
    listing = query(shop.package, call, caller_view=view, dry_run=True)
    grouped = query(shop.package, {"metrics": ["orders"], **call}, caller_view=view, dry_run=True)
    assert listing.sql is not None and grouped.sql is not None

    def read(sql: str) -> list[str]:
        """The FROM, joins and WHERE of the first select over the anchor."""
        lines = sql.splitlines()
        start = next(i for i, line in enumerate(lines) if line.startswith("FROM shop.orders"))
        end = next(i for i in range(start, len(lines)) if lines[i].startswith(("GROUP BY", ")")))
        return lines[start:end]

    assert read(listing.sql) == read(grouped.sql)
    assert any("valid_from <= orders_1.ordered_at" in line for line in read(listing.sql))


def test_a_hidden_clock_is_not_said_to_be_no_clock(shop):
    """The view hides the clock that dates the listing's rows: the text says nothing of a clock,
    rather than that the rows have none."""
    view = CallerView(hidden_names=frozenset({"ordered_at"}))
    result = query(
        shop.package,
        {"by": ["customer.level", "status"]},
        caller_view=view,
        connection=shop.connection,
    )
    assert result.verdict == "defined", result.message
    assert result.time is not None
    assert [(m.measure, m.clock) for m in result.time.measures] == [("", None)]
    text = render_text(result)
    assert "The rows listed" not in text
    assert "ordered_at" not in text


def _write(folder: Any, schema: str, files: dict[str, str], tables: list[str]) -> dict[str, Any]:
    """Writes a package folder and its DuckDB file under `folder`, and loads it: the package
    files by relative path, and the statements that create and fill the tables in `schema`."""
    duckdb = pytest.importorskip("duckdb")
    database = folder / "data.duckdb"
    con = duckdb.connect(str(database))
    try:
        con.execute(f"CREATE SCHEMA {schema}")
        for statement in tables:
            con.execute(statement)
    finally:
        con.close()
    for relative, text in files.items():
        path = folder / schema / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return {"package": load_package(folder / schema), "connection": {"path": str(database)}}


def test_a_borrowed_clock_no_entry_reads_is_not_joined(tmp_path):
    """order_items borrows its clock from orders, and nothing listed is dated by it: the listing
    reads no column of orders, so it does not join orders. Under a row condition on product its
    rows are the count's keys."""
    files = {
        "package.yml": "package: lines\nwarehouse: duckdb\nschema: lines\ntimezone: UTC\n",
        "graph.yml": "entities: [order, product]\n",
        "models/orders.yml": "table: orders\nkeys:\n  order_id: primary order\n"
        "clocks: [ordered_at]\nmeasures:\n  orders: count()\n",
        "models/products.yml": "table: products\nkeys:\n  product_id: primary product\n"
        "dimensions: [category]\nmeasures:\n  products: count()\n",
        "models/order_items.yml": "table: order_items\nkeys:\n  order_id: foreign order\n"
        "  product_id: foreign product\nclocks: [order.ordered_at]\ndimensions: [qty_band]\n"
        "measures:\n  items: count()\n",
    }
    tables = [
        "CREATE TABLE lines.orders (order_id INTEGER, ordered_at TIMESTAMP)",
        "INSERT INTO lines.orders VALUES (1, '2026-01-05 10:00:00'), (2, '2026-01-06 10:00:00'), "
        "(3, '2026-02-01 10:00:00')",
        "CREATE TABLE lines.products (product_id INTEGER, category VARCHAR)",
        "INSERT INTO lines.products VALUES (1000, 'toys'), (1001, 'tools')",
        "CREATE TABLE lines.order_items (order_id INTEGER, product_id INTEGER, qty_band VARCHAR)",
        "INSERT INTO lines.order_items VALUES (1, 1000, 'one'), (1, 1001, 'few'), "
        "(2, 1000, 'one'), (3, 1001, 'many'), (99, 1000, 'orphan')",
    ]
    lines = _write(tmp_path, "lines", files, tables)
    view = CallerView(row_conditions=_rows("product: category = :c", c="toys"))
    for call in ({"by": ["qty_band"]}, {"by": ["order", "qty_band"]}):
        listing = query(**lines, call=call, caller_view=view)
        grouped = query(**lines, call={"metrics": ["items"], **call}, caller_view=view)
        assert listing.verdict == "defined", (listing.verdict, listing.message)
        assert grouped.rows is not None
        assert listing.rows == [row[:-1] for row in grouped.rows]
        assert listing.time is not None and listing.time.measures == []
        dry = query(lines["package"], call, caller_view=view, dry_run=True)
        assert dry.sql is not None and "lines.orders" not in dry.sql
    assert query(**lines, call={"by": ["qty_band"]}, caller_view=view).rows == [["one"], ["orphan"]]


SNAPSHOT_FILES = {
    "package.yml": "package: stock\nwarehouse: duckdb\nschema: stock\ntimezone: UTC\n",
    "graph.yml": "entities: [store]\n",
    "models/stores.yml": "table: stores\nkeys:\n  store_id: primary store\n"
    "dimensions: [city]\nmeasures:\n  stores: count()\n",
    "models/store_tiers.yml": "table: store_tiers\nkeys:\n  store_id: unique store\n"
    "valid: [valid_from, valid_to]\ndimensions: [tier]\n",
    "models/store_days.yml": "table: store_days\nkeys:\n  store_id: foreign store\n"
    "clocks: [stock_day]\nsnapshot: {of: store, every: stock_day}\ndimensions: [band]\n"
    "measures:\n  stock: last(units)\n",
    "models/store_counts.yml": "table: store_counts\nkeys:\n  store_id: foreign store\n"
    "clocks: [count_day, counted_at]\nsnapshot: {of: store, every: count_day}\n"
    "dimensions: [size]\nmeasures:\n  counted: last(units)\n",
}

# store 1 was gold until February, then silver; store 2 is always bronze
SNAPSHOT_TABLES = [
    "CREATE TABLE stock.stores (store_id INTEGER, city VARCHAR)",
    "INSERT INTO stock.stores VALUES (1, 'Oslo'), (2, 'Lima')",
    "CREATE TABLE stock.store_tiers (store_id INTEGER, valid_from TIMESTAMP, valid_to TIMESTAMP, "
    "tier VARCHAR)",
    "INSERT INTO stock.store_tiers VALUES (1, '2020-01-01', '2026-02-01', 'gold'), "
    "(1, '2026-02-01', NULL, 'silver'), (2, NULL, NULL, 'bronze')",
    "CREATE TABLE stock.store_days (store_id INTEGER, stock_day DATE, band VARCHAR, units INTEGER)",
    "INSERT INTO stock.store_days VALUES (1, '2026-01-31', 'low', 5), "
    "(1, '2026-02-28', 'high', 50), (2, '2026-01-31', 'low', 3)",
    "CREATE TABLE stock.store_counts (store_id INTEGER, count_day DATE, counted_at TIMESTAMP, "
    "size VARCHAR, units INTEGER)",
    "INSERT INTO stock.store_counts VALUES (1, '2026-01-31', '2026-02-03 09:00:00', 'small', 5), "
    "(1, '2026-02-28', '2026-03-02 09:00:00', 'large', 50)",
]


def test_a_listing_of_a_snapshot_reads_a_dated_table_at_each_rows_day(tmp_path):
    """A listing reads every day of a snapshot, not a period's closing day: store 1's January row
    reads the tier it had in January, and the reply says each row's day."""
    stock = _write(tmp_path, "stock", SNAPSHOT_FILES, SNAPSHOT_TABLES)
    result = query(**stock, call={"by": ["band", "store.tier"]})
    assert result.verdict == "defined", result.message
    assert result.rows == [["high", "silver"], ["low", "bronze"], ["low", "gold"]]
    assert result.time is not None
    [listed] = result.time.measures
    assert (listed.measure, listed.clock, listed.clock_set_by) == ("", "stock_day", "only_clock")
    assert [(m.reads, m.moment, m.clock) for m in listed.moments] == [
        ("store.tier", "row_time", "stock_day")
    ]
    assert "\nstore.tier read as of each row's stock_day.\n" in render_text(result)


def test_a_dated_read_from_a_snapshot_with_two_clocks_is_refused(tmp_path):
    """Each clock dates the tier read differently, and nothing in a listing says which."""
    stock = _write(tmp_path, "stock", SNAPSHOT_FILES, SNAPSHOT_TABLES)
    result = query(**stock, call={"by": ["size", "store.tier"]})
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "store.tier",
    )
    assert result.message == (
        "store.tier is read from a dated table, and the rows listed can be dated by count_day or "
        "counted_at; nothing in a listing says which."
    )
    plain = query(**stock, call={"by": ["size"]})
    assert plain.verdict == "defined", plain.message
    assert plain.rows == [["large"], ["small"]]


# A dated anchor: each of its rows is one version over time.
OWN_VERSIONS = {
    "by": {"by": ["level", "customer.level"]},
    "where": {"by": ["level", "customer"], "where": ["customer.level = 'silver'"]},
}


@pytest.mark.parametrize("call", OWN_VERSIONS.values(), ids=OWN_VERSIONS)
def test_a_dated_anchor_does_not_read_its_entity_back_from_its_own_rows(shop, call):
    """customer_levels lists levels: customer.level read from its own rows would be each row's
    own version, not the level as of now, so the listing is refused."""
    result = query(shop.package, call, connection=shop.connection)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "customer.level",
    )
    assert result.message == (
        "customer.level would be read from each listed row's own version, not as of now; write "
        "level for what each listed row holds."
    )
    assert [(i.send, i.means) for i in result.instead] == [
        (None, "write level, read from each listed row")
    ]
    assert result.rows is None


LINKED_LEVELS_FILES = {
    "package.yml": "package: levels\nwarehouse: duckdb\nschema: levels\ntimezone: UTC\n",
    "graph.yml": "entities: [customer, store]\nlinks:\n  customer -> store: customer_levels\n",
    "models/customers.yml": "table: customers\nkeys:\n  customer_id: primary customer\n"
    "dimensions: [segment]\nmeasures:\n  customers: count()\n",
    "models/stores.yml": "table: stores\nkeys:\n  store_id: primary store\n"
    "dimensions: [city]\nmeasures:\n  stores: count()\n",
    "models/customer_levels.yml": "table: customer_levels\nkeys:\n  customer_id: unique customer\n"
    "  store_id: foreign store\n  referrer_id: foreign customer as referrer\n"
    "valid: [valid_from, valid_to]\ndimensions: [level, note]\n",
}

# customer 10 moved from store 1 to store 2 in February, and changed referrer and level with it
LINKED_LEVELS_TABLES = [
    "CREATE TABLE levels.customers (customer_id INTEGER, segment VARCHAR)",
    "INSERT INTO levels.customers VALUES (10, 'retail'), (11, 'retail'), (12, 'wholesale')",
    "CREATE TABLE levels.stores (store_id INTEGER, city VARCHAR)",
    "INSERT INTO levels.stores VALUES (1, 'Oslo'), (2, 'Lima')",
    "CREATE TABLE levels.customer_levels (customer_id INTEGER, store_id INTEGER, "
    "referrer_id INTEGER, valid_from TIMESTAMP, valid_to TIMESTAMP, level VARCHAR, note VARCHAR)",
    "INSERT INTO levels.customer_levels VALUES "
    "(10, 1, 11, '2025-01-01', '2026-02-01', 'silver', 'a'), "
    "(10, 2, 12, '2026-02-01', NULL, 'gold', 'b'), "
    "(11, 1, 10, '2025-01-01', NULL, 'silver', 'c'), "
    "(12, 2, 10, '2025-01-01', NULL, 'bronze', 'd')",
]

# an entry read back from the listed rows, the name of what each row holds, and its rows
HELD_BY_THE_ROWS = {
    "an_attribute": (
        "customer.level",
        "level",
        [["a", "silver"], ["b", "gold"], ["c", "silver"], ["d", "bronze"]],
    ),
    "past_a_link_the_rows_hold": (
        "customer.store.city",
        "store.city",
        [["a", "Oslo"], ["b", "Lima"], ["c", "Oslo"], ["d", "Lima"]],
    ),
    "past_a_role_the_rows_hold": (
        "customer.referrer.segment",
        "referrer.segment",
        [["a", "retail"], ["b", "wholesale"], ["c", "retail"], ["d", "retail"]],
    ),
    # the referrer's level is another customer's row, looked up as of now
    "a_dated_attribute_past_a_role": (
        "customer.referrer.level",
        "referrer.level",
        [["a", "silver"], ["b", "bronze"], ["c", "gold"], ["d", "gold"]],
    ),
}


@pytest.mark.parametrize(("entry", "held", "rows"), HELD_BY_THE_ROWS.values(), ids=HELD_BY_THE_ROWS)
def test_the_own_version_refusal_names_what_each_listed_row_holds(tmp_path, entry, held, rows):
    """customer_levels holds a link to store and the role referrer. An entry that steps from its
    rows into customer and on is refused, naming the chain each row holds, and that name lists."""
    levels = _write(tmp_path, "levels", LINKED_LEVELS_FILES, LINKED_LEVELS_TABLES)
    for call in ({"by": ["note", entry]}, {"by": ["note"], "where": [f"{entry} is not null"]}):
        result = query(**levels, call=call)
        assert (result.verdict, result.reason, result.subject) == (
            "not_available",
            "unsupported",
            entry,
        )
        assert result.message == (
            f"{entry} would be read from each listed row's own version, not as of now; write "
            f"{held} for what each listed row holds."
        )
        assert [(i.send, i.means) for i in result.instead] == [
            (None, f"write {held}, read from each listed row")
        ]
    listing = query(**levels, call={"by": ["note", held]})
    assert listing.verdict == "defined", listing.message
    assert listing.rows == rows
    kept = query(**levels, call={"by": ["note"], "where": [f"{held} is not null"]})
    assert kept.verdict == "defined", kept.message
    assert kept.rows == [[row[0]] for row in rows]


def _hand(connection: dict[str, Any], sql: str) -> list[list[Any]]:
    """The rows of a statement written by hand, read from the same DuckDB file."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(connection["path"])
    try:
        return [list(row) for row in con.execute(sql).fetchall()]
    finally:
        con.close()


# an entry that ends on an entity the listed row holds, the name each row holds it by, and its
# column in customer_levels
ENTITY_HELD_BY_THE_ROWS = {
    "past_a_link": ("customer.store", "store", "store_id"),
    "past_a_role": ("customer.referrer", "referrer", "referrer_id"),
}


@pytest.mark.parametrize(
    ("entry", "held", "column"), ENTITY_HELD_BY_THE_ROWS.values(), ids=ENTITY_HELD_BY_THE_ROWS
)
def test_an_entry_ending_on_an_entity_the_rows_hold_is_refused_naming_that_entity(
    tmp_path, entry, held, column
):
    """An entry with no attribute that steps from the listed rows into customer and on to an
    entity is refused, naming the entity each row holds; that name lists each row's own key."""
    levels = _write(tmp_path, "levels", LINKED_LEVELS_FILES, LINKED_LEVELS_TABLES)
    for call in ({"by": ["note", entry]}, {"by": ["note"], "where": [f"{entry} is not null"]}):
        result = query(**levels, call=call)
        assert (result.verdict, result.reason, result.subject) == (
            "not_available",
            "unsupported",
            entry,
        )
        assert result.message == (
            f"{entry} would be read from each listed row's own version, not as of now; write "
            f"{held} for what each listed row holds."
        )
        assert [(i.send, i.means) for i in result.instead] == [
            (None, f"write {held}, read from each listed row")
        ]
    listing = query(**levels, call={"by": ["note", held]})
    assert listing.verdict == "defined", listing.message
    hand = f"SELECT DISTINCT note, {column} FROM levels.customer_levels ORDER BY 1, 2"
    assert listing.rows == _hand(levels["connection"], hand)


def test_the_own_version_refusal_does_not_depend_on_the_order_of_the_key_lines(tmp_path):
    """customer_levels writes its key of store before its key of customer: the entries that read
    customer back from its rows are refused as before, and the names each row holds list."""
    model = LINKED_LEVELS_FILES["models/customer_levels.yml"]
    reordered = model.replace(
        "  customer_id: unique customer\n  store_id: foreign store\n",
        "  store_id: foreign store\n  customer_id: unique customer\n",
    )
    assert reordered != model
    files = {**LINKED_LEVELS_FILES, "models/customer_levels.yml": reordered}
    levels = _write(tmp_path, "levels", files, LINKED_LEVELS_TABLES)
    for entry, held in (("customer.level", "level"), ("customer.store.city", "store.city")):
        result = query(**levels, call={"by": ["note", entry]})
        assert (result.verdict, result.reason, result.subject) == (
            "not_available",
            "unsupported",
            entry,
        )
        assert result.message == (
            f"{entry} would be read from each listed row's own version, not as of now; write "
            f"{held} for what each listed row holds."
        )
        listing = query(**levels, call={"by": ["note", held]})
        assert listing.verdict == "defined", listing.message
    hand = (
        "SELECT DISTINCT l.note, s.city FROM levels.customer_levels l "
        "JOIN levels.stores s ON s.store_id = l.store_id ORDER BY 1, 2"
    )
    assert query(**levels, call={"by": ["note", "store.city"]}).rows == _hand(
        levels["connection"], hand
    )


DATED_ANCHOR = {
    "own_column": ({"by": ["level"]}, [["bronze"], ["gold"], ["silver"]]),
    "an_undated_attribute": (
        {"by": ["level", "customer.tier"]},
        [
            ["bronze", "basic"],
            ["bronze", "gold"],
            ["gold", "gold"],
            ["silver", "basic"],
            ["silver", "gold"],
        ],
    ),
    "from_the_entitys_own_table": (
        {"by": ["customer"], "where": ["customer.level = 'gold'"]},
        [[10]],
    ),
    # the level of another customer, the manager of the store, is looked up as of now
    "another_members_level_through_a_role": (
        {"by": ["level", "customer.store.manager.level"]},
        [
            ["bronze", "gold"],
            ["bronze", "silver"],
            ["gold", "gold"],
            ["silver", "gold"],
            ["silver", "silver"],
        ],
    ),
    "another_members_level_in_where": (
        {"by": ["level", "customer"], "where": ["customer.store.manager.level = 'gold'"]},
        [["bronze", 14], ["gold", 10], ["silver", 10]],
    ),
}


@pytest.mark.parametrize(("call", "rows"), DATED_ANCHOR.values(), ids=DATED_ANCHOR)
def test_a_dated_anchor_lists_its_own_columns_and_what_it_looks_up(shop, call, rows):
    result = query(shop.package, call, connection=shop.connection)
    assert result.verdict == "defined", result.message
    assert result.rows == rows


def test_a_member_looked_up_through_a_role_is_read_as_of_now_and_said(shop):
    """From the table of customer levels, the manager's level is another customer's row: it is
    looked up as of now, and the reply says so."""
    result = query(
        shop.package,
        {"by": ["level", "customer.store.manager.level"]},
        connection=shop.connection,
    )
    assert result.verdict == "defined", result.message
    assert result.time is not None
    [listed] = result.time.measures
    assert [(m.reads, m.moment) for m in listed.moments] == [
        ("customer.store.manager.level", "now")
    ]
    assert "\ncustomer.store.manager.level read as of now.\n" in render_text(result)


def test_an_anchor_with_two_clocks_says_no_clock_when_it_reads_as_of_now(tmp_path):
    """stores can be dated by either clock; its own tier, from a dated table, is read as of now,
    and the text says nothing of the rows' clock."""
    files = {
        "package.yml": "package: towns\nwarehouse: duckdb\nschema: towns\ntimezone: UTC\n",
        "graph.yml": "entities: [store]\n",
        "models/stores.yml": "table: stores\nkeys:\n  store_id: primary store\n"
        "clocks: [opened_at, closed_at]\ndimensions: [city]\nmeasures:\n  stores: count()\n",
        "models/store_tiers.yml": "table: store_tiers\nkeys:\n  store_id: unique store\n"
        "valid: [valid_from, valid_to]\ndimensions: [tier]\n",
    }
    tables = [
        "CREATE TABLE towns.stores (store_id INTEGER, opened_at TIMESTAMP, closed_at TIMESTAMP, "
        "city VARCHAR)",
        "INSERT INTO towns.stores VALUES (1, '2020-01-01', NULL, 'Oslo'), "
        "(2, '2021-01-01', NULL, 'Lima')",
        "CREATE TABLE towns.store_tiers (store_id INTEGER, valid_from TIMESTAMP, "
        "valid_to TIMESTAMP, tier VARCHAR)",
        "INSERT INTO towns.store_tiers VALUES (1, '2020-01-01', '2026-02-01', 'gold'), "
        "(1, '2026-02-01', NULL, 'silver'), (2, NULL, NULL, 'bronze')",
    ]
    towns = _write(tmp_path, "towns", files, tables)
    result = query(**towns, call={"by": ["city", "store.tier"]})
    assert result.verdict == "defined", result.message
    assert result.rows == [["Lima", "bronze"], ["Oslo", "silver"]]
    assert result.time is not None
    [listed] = result.time.measures
    assert (listed.measure, listed.clock, listed.clock_set_by) == ("", None, None)
    text = render_text(result)
    assert "\nstore.tier read as of now.\n" in text
    assert "The rows listed" not in text


def test_a_view_through_a_dated_table_keeps_a_borrowed_clock_nothing_listed_reads(tmp_path):
    """region is listed only by a dated table, and shelf_checks borrows its clock from products.
    Nothing listed is dated, but the caller's condition on region is read at each row's clock, so
    the listing keeps the clock and reads the count's keys."""
    files = {
        "package.yml": "package: shelves\nwarehouse: duckdb\nschema: shelves\ntimezone: UTC\n",
        "graph.yml": "entities: [product, region]\n",
        "models/products.yml": "table: products\nkeys:\n  product_id: primary product\n"
        "clocks: [listed_at]\ndimensions: [category]\nmeasures:\n  products: count()\n",
        "models/region_ranks.yml": "table: region_ranks\nkeys:\n  region_id: unique region\n"
        "valid: [valid_from, valid_to]\ndimensions: [rank]\n",
        "models/shelf_checks.yml": "table: shelf_checks\nkeys:\n  product_id: foreign product\n"
        "  region_id: foreign region\nclocks: [product.listed_at]\ndimensions: [result]\n"
        "measures:\n  checks: count()\n",
    }
    # region 1 is ranked from 2020, region 3 from mid-January 2026
    tables = [
        "CREATE TABLE shelves.products (product_id INTEGER, category VARCHAR, listed_at TIMESTAMP)",
        "INSERT INTO shelves.products VALUES (1000, 'toys', '2019-01-01'), "
        "(1001, 'tools', '2026-01-20'), (1002, 'food', '2026-03-01')",
        "CREATE TABLE shelves.region_ranks (region_id INTEGER, valid_from TIMESTAMP, "
        "valid_to TIMESTAMP, rank VARCHAR)",
        "INSERT INTO shelves.region_ranks VALUES (1, '2020-01-01', '2026-02-01', 'A'), "
        "(1, '2026-02-01', NULL, 'B'), (2, NULL, NULL, 'C'), (3, '2026-01-15', NULL, 'A')",
        "CREATE TABLE shelves.shelf_checks (product_id INTEGER, region_id INTEGER, result VARCHAR)",
        "INSERT INTO shelves.shelf_checks VALUES (1000, 1, 'ok-old'), (1001, 1, 'ok-jan'), "
        "(1002, 1, 'ok-mar'), (1000, 3, 'east-old'), (1001, 3, 'east-jan'), (1002, 2, 'west-mar')",
    ]
    shelves = _write(tmp_path, "shelves", files, tables)
    view = CallerView(row_conditions=_rows("region: region = :r", r=[1, 3]))
    call = {"by": ["result"]}
    listing = query(**shelves, call=call, caller_view=view)
    grouped = query(**shelves, call={"metrics": ["checks"], **call}, caller_view=view)
    assert listing.verdict == "defined", (listing.verdict, listing.message)
    assert grouped.rows is not None
    assert listing.rows == [row[:-1] for row in grouped.rows]
    assert listing.rows == [["east-jan"], ["ok-jan"], ["ok-mar"]]


def test_a_view_on_the_dated_anchors_own_entity_reads_no_borrowed_clock(tmp_path):
    """region_ranks lists the members of region and borrows its clock from stores. The caller's
    condition on region is tested on the row at hand, and the one on product through products,
    so nothing reads the clock: the listing does not join stores, and lists the count's keys."""
    files = {
        "package.yml": "package: ranks\nwarehouse: duckdb\nschema: ranks\ntimezone: UTC\n",
        "graph.yml": "entities: [region, store, product]\n",
        "models/stores.yml": "table: stores\nkeys:\n  store_id: primary store\n"
        "clocks: [opened_at]\ndimensions: [city]\nmeasures:\n  stores: count()\n",
        "models/products.yml": "table: products\nkeys:\n  product_id: primary product\n"
        "dimensions: [category]\nmeasures:\n  products: count()\n",
        "models/region_ranks.yml": "table: region_ranks\nkeys:\n  region_id: unique region\n"
        "  store_id: foreign store\n  product_id: foreign product\nvalid: [valid_from, valid_to]\n"
        "clocks: [store.opened_at]\ndimensions: [rank]\nmeasures:\n  ranked: count()\n",
    }
    tables = [
        "CREATE TABLE ranks.stores (store_id INTEGER, opened_at TIMESTAMP, city VARCHAR)",
        "INSERT INTO ranks.stores VALUES (1, '2019-06-01', 'Oslo'), (2, '2026-01-20', 'Lima'), "
        "(3, NULL, 'Reno')",
        "CREATE TABLE ranks.products (product_id INTEGER, category VARCHAR)",
        "INSERT INTO ranks.products VALUES (100, 'toys'), (101, 'tools')",
        "CREATE TABLE ranks.region_ranks (region_id INTEGER, store_id INTEGER, product_id INTEGER, "
        "valid_from TIMESTAMP, valid_to TIMESTAMP, rank VARCHAR)",
        "INSERT INTO ranks.region_ranks VALUES (1, 1, 100, '2020-01-01', '2026-02-01', 'A'), "
        "(1, 2, 101, '2026-02-01', NULL, 'B'), (2, 2, 100, NULL, NULL, 'C'), "
        "(3, 3, 100, '2026-01-15', NULL, 'D'), (4, NULL, NULL, '2026-01-15', NULL, 'E')",
    ]
    ranks = _write(tmp_path, "ranks", files, tables)
    view = CallerView(
        row_conditions={
            **_rows("region: region = :r", r=[1, 3]),
            **_rows("product: category = :c", c="toys"),
        }
    )
    for call in (
        {"by": ["rank"]},
        {"by": ["rank", "region"]},
        {"by": ["rank"], "where": ["product.category = 'toys'"]},
    ):
        listing = query(**ranks, call=call, caller_view=view)
        grouped = query(**ranks, call={"metrics": ["ranked"], **call}, caller_view=view)
        assert listing.verdict == "defined", (listing.verdict, listing.message)
        assert grouped.rows is not None
        assert listing.rows == [row[:-1] for row in grouped.rows]
        dry = query(ranks["package"], call, caller_view=view, dry_run=True)
        assert dry.sql is not None and "ranks.stores" not in dry.sql
    assert query(**ranks, call={"by": ["rank"]}, caller_view=view).rows == [["A"], ["D"]]


def _state(package: Any) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """What a caller can read of a package: its revision, its catalog and its contract."""
    contract = export_contract(package, physical_types=False)
    return repr(package), catalog(package).model_dump(), contract.model_dump()


def test_listings_leave_the_package_as_it_was(shop):
    """Routing a listing reads the package only: what it shows is the same after the calls,
    and the same as the files on disk give when loaded again."""
    before = _state(shop.package)
    for call, _ in LISTINGS.values():
        query(shop.package, call, connection=shop.connection)
    query(shop.package, {"by": ["store.city", "status"]}, connection=shop.connection)
    query(shop.package, {"by": ["channel"]}, connection=shop.connection)
    query(shop.package, {"by": ["customer.level", "reason"]}, connection=shop.connection)
    assert _state(shop.package) == before
    assert _state(load_package(shop.folder)) == before


@pytest.mark.parametrize(
    "call",
    [
        {"by": ["status"], "metrics": ["orders"], "distinct": False},
        {"by": ["channel"], "distinct": False},
        {"by": ["any(customer).tier"], "distinct": False},
        {"by": ["status", "customer.level"], "distinct": False},
        {"by": ["status"], "time": {"grain": "month"}, "order": ["orders"]},
        {"by": ["status"], "having": ["status is not null"], "order": ["orders"]},
        {"by": ["status"], "distinct": False, "order": ["orders desc"]},
        {"by": ["status"], "distinct": False, "order": ["store.city desc"]},
        {"by": ["sensor"], "for": ["customer with orders > 1"]},
        {"by": ["status"], "for": ["store with stores > 0"]},
        {"by": ["status"], "order": ["store.city desc"]},
        {"metrics": ["orders"], "by": ["status"], "order": ["sensor.kind"]},
    ],
)
def test_listing_and_sort_require_governed_rows(shop, call):
    result = query(shop.package, call, dry_run=True)
    assert result.verdict in {"not_available", "more_than_one_meaning"}
    assert result.sql is None


@pytest.mark.parametrize(
    ("name", "call"),
    [
        ("revenue", {"by": ["status"], "order": ["revenue desc"]}),
        ("customer.tier", {"by": ["status"], "order": ["customer.tier"]}),
    ],
)
def test_unprojected_order_respects_hidden_names(shop, name, call):
    result = query(
        shop.package, call, caller_view=CallerView(hidden_names=frozenset({name})), dry_run=True
    )
    assert result.reason == "not_permitted"


def test_observations_refuse_a_membership_predicate_at_the_grammar(shop):
    result = query(
        shop.package,
        {"by": ["status"], "distinct": False, "where": ["any(customer).tier is null"]},
        dry_run=True,
    )
    assert result.verdict == "invalid_request"
    assert result.errors[0].at == "where[0]"
    assert result.sql is None
