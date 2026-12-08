"""The router: `route_call`.

The router's refusals: several plain ways (`more_than_one_meaning`); no way with readings by name,
and a table that cannot reach a grouping or a `for` entity (`no_route`, rule 8: never spread); no
way and nothing by name (`no_route`, empty `ways` and `by_name`); a grouping by a column of a table
whose rows have no entity (`unsupported`); an attribute of an entity no model holds; a table with
several clocks, unpinned and unnamed (`more_than_one_meaning`, one option per clock); a `time.clock`
other than the one a measure pins (`forbidden_by_rule`, `instead` the call with no clock); the three
call faults that need the package's names (`invalid_request` at `by[i]`/`where[i]`/`for[i]`,
`where[i]`, `time.clock`); and the order in which one refusal wins (`invalid_request`, then
`not_available`, then `more_than_one_meaning`).

And what a routed call states: which clock dates each measure and who set it (`only_clock`,
`measure_pin`, `call`, a borrowed clock); `window_applied` (false on a table with no clock, null
with no window); measures in order of first use, opened out of metrics and compositions and `for`
entries; a measure's own way never changed by the call, pinned by a prefix (`measure_prefix`); a
role route used (`owner`); rule 10's moments (row time, now, each period's closing day, a member's
time, a dated link; always empty on Pigeon); `routing` names no table outside `to_set_one`. Past
`any(x)`, a member table with two clocks is `not_available`, `unsupported`, naming the clocks, and
one with no clock reads the dated table as of now."""

from __future__ import annotations

import pytest

from semantic_rails.grammar import Arithmetic, DistinctCount, NameRef
from semantic_rails.refusal import ByName, Refusal, RoutingEntry, Way
from semantic_rails.routing import MomentRead, RoutedCall, route_call

UA = Way(send="user.account.plan", chain=["user", "account"], steps=["own key", "many to one"])
CA = Way(
    send="campaign.account.plan", chain=["campaign", "account"], steps=["own key", "many to one"]
)

ENTRY_61 = RoutingEntry(
    measure="emails_sent",
    entity="account",
    asked_by="account.plan",
    used="user.account",
    chosen_by="package_route",
    ways=[UA, CA],
    by_name=[],
    to_set_one=None,
)
ENTRY_62 = RoutingEntry(
    measure="sending_accounts",
    entity="account",
    asked_by="inside sending_accounts",
    used="user.account",
    chosen_by="package_route",
    ways=[
        Way(send=None, chain=["user", "account"], steps=["own key", "many to one"]),
        Way(send=None, chain=["campaign", "account"], steps=["own key", "many to one"]),
    ],
    by_name=[],
    to_set_one=None,
)
ENTRY_63 = RoutingEntry(
    measure="emails_sent",
    entity="account",
    asked_by="account.plan",
    used=None,
    chosen_by=None,
    ways=[UA, CA],
    by_name=[],
    to_set_one="graph.yml, under routes:  email_sends -> account: through user",
)
ENTRY_64 = RoutingEntry(
    measure="accounts",
    entity="user",
    asked_by="user.country",
    used=None,
    chosen_by=None,
    ways=[],
    by_name=[
        ByName(send="owner.country", kind="role", overlapping=False),
        ByName(send="billing.country", kind="role", overlapping=False),
        ByName(send="any(user).country", kind="any", overlapping=True),
    ],
    to_set_one="graph.yml, under routes:  accounts -> user: as owner",
)


def _as_collection(entries) -> list[str]:
    return sorted(e.model_dump_json() for e in entries)


def _routed(pkg, call) -> RoutedCall:
    got = route_call(pkg, call)
    assert isinstance(got, RoutedCall), got
    return got


def _refused(pkg, call) -> Refusal:
    got = route_call(pkg, call)
    assert isinstance(got, Refusal), got
    return got


def _q1(build, **kw):
    return build.time("2026-01", "2026-03", **kw)


def _measure(routed: RoutedCall, name: str):
    (m,) = [m for m in routed.measures if m.name == name]
    return m


# ----------------------------------------------------------------
def test_call_1_routing_is_the_drawn_entry(pigeon, build):
    got = _routed(pigeon, build.call(["emails_sent"], by=["account.plan"], time=_q1(build)))
    assert _as_collection(got.routing) == _as_collection([ENTRY_61])


def test_call_1_emails_sent_is_dated_by_its_only_clock_inside_the_window(pigeon, build):
    m = _measure(
        _routed(pigeon, build.call(["emails_sent"], by=["account.plan"], time=_q1(build))),
        "emails_sent",
    )
    assert (m.model, m.clock, m.clock_set_by, m.window_applied, m.moments) == (
        "email_sends",
        "sent_at",
        "only_clock",
        True,
        (),
    )


def test_call_1_the_measure_reads_account_plan_by_the_package_route(pigeon, build):
    m = _measure(
        _routed(pigeon, build.call(["emails_sent"], by=["account.plan"], time=_q1(build))),
        "emails_sent",
    )
    (reading,) = m.readings
    assert (
        reading.reference,
        reading.entity,
        reading.attribute,
        reading.chosen_by,
        reading.supplier,
    ) == ("account.plan", "account", "plan", "package_route", "accounts")


def test_a_routed_call_carries_the_call_it_routed(pigeon, build):
    call = build.call(["emails_sent"], by=["account.plan"], time=_q1(build))
    assert _routed(pigeon, call).call == call


def test_call_1_with_the_campaign_prefix_the_caller_chain_is_used(pigeon, build):
    got = _routed(
        pigeon, build.call(["emails_sent"], by=["campaign.account.plan"], time=_q1(build))
    )
    (entry,) = got.routing
    assert (entry.asked_by, entry.used, entry.chosen_by, entry.ways) == (
        "campaign.account.plan",
        "campaign.account",
        "caller_chain",
        [UA, CA],
    )


def test_two_ways_in_one_question_give_two_entries_and_name_both(pigeon, build):
    call = build.call(
        ["sending_accounts"], where=[build.eq("campaign.account.plan", "pro")], time=_q1(build)
    )
    got = _routed(pigeon, call)
    assert sorted(
        (e.measure, e.entity, e.asked_by, e.used, e.chosen_by) for e in got.routing
    ) == sorted(
        [
            (
                "sending_accounts",
                "account",
                "inside sending_accounts",
                "user.account",
                "package_route",
            ),
            (
                "sending_accounts",
                "account",
                "campaign.account.plan",
                "campaign.account",
                "caller_chain",
            ),
        ]
    )


def test_a_call_never_changes_the_way_a_measure_counts_its_own_entity(pigeon, build):
    got = _routed(
        pigeon, build.call(["sending_accounts"], by=["campaign.account.plan"], time=_q1(build))
    )
    (inside,) = [e for e in got.routing if e.asked_by == "inside sending_accounts"]
    assert (inside.used, inside.chosen_by) == ("user.account", "package_route")


def test_a_measure_that_pins_its_way_with_a_prefix_is_routed_by_it(pigeon_measure_prefix, build):
    got = _routed(pigeon_measure_prefix, build.call(["campaign_accounts"], time=_q1(build)))
    (entry,) = got.routing
    assert (entry.asked_by, entry.used, entry.chosen_by) == (
        "inside campaign_accounts",
        "campaign.account",
        "measure_prefix",
    )
    assert all(w.send is None for w in entry.ways)


# ----------------------------------------------------------------
def _call_62(build):
    return build.call(
        [
            "emails_sent",
            "sending_accounts",
            (
                "emails_per_account",
                Arithmetic("/", NameRef("emails_sent"), NameRef("sending_accounts")),
            ),
        ],
        time=build.time("2026-01", "2026-06", grain="month"),
    )


def test_call_2_routing_is_the_inside_entry_with_no_send(pigeon, build):
    assert _as_collection(_routed(pigeon, _call_62(build)).routing) == _as_collection([ENTRY_62])


def test_call_2_measures_come_once_each_in_order_of_first_use(pigeon, build):
    got = _routed(pigeon, _call_62(build))
    assert [m.name for m in got.measures] == ["emails_sent", "sending_accounts"]
    assert all(m.clock == "sent_at" and m.clock_set_by == "only_clock" for m in got.measures)


@pytest.mark.parametrize(
    "metric,measures",
    [
        ("delivery_rate", ["emails_delivered", "emails_sent"]),
        ("avg_account_balance", ["credit_balance"]),
        ("avg_daily_balance", ["credit_balance"]),
    ],
)
def test_a_metric_is_opened_to_the_measures_it_reads(pigeon, build, metric, measures):
    assert [
        m.name for m in _routed(pigeon, build.call([metric], time=_q1(build))).measures
    ] == measures


def test_a_for_entrys_measure_is_routed_with_the_calls(pigeon, build):
    entry = build.ForEntry("account", "users", ">", 0, build.eq("country", "US"), None)
    got = _routed(pigeon, build.call(["accounts"], for_=[entry]))
    assert [(m.name, m.model) for m in got.measures] == [
        ("accounts", "accounts"),
        ("users", "users"),
    ]
    assert any(e.asked_by == "for[0]" and e.entity == "account" for e in got.routing)


# ----------------------------------------------------------------
def test_call_3_without_the_route_two_ways_is_more_than_one_meaning(pigeon_no_routes, build):
    got = _refused(
        pigeon_no_routes, build.call(["emails_sent"], by=["account.plan"], time=_q1(build))
    )
    assert (got.verdict, got.reason, got.subject) == ("more_than_one_meaning", None, "account.plan")


def test_call_3_the_options_are_the_two_prefixes(pigeon_no_routes, build):
    got = _refused(
        pigeon_no_routes, build.call(["emails_sent"], by=["account.plan"], time=_q1(build))
    )
    assert sorted((o.send["by"][0], o.overlapping) for o in got.options) == [
        ("campaign.account.plan", False),
        ("user.account.plan", False),
    ]
    assert all(list(o.send) == ["by"] for o in got.options)


def test_call_3_routing_is_the_drawn_entry_with_the_line_to_set_one(pigeon_no_routes, build):
    got = _refused(
        pigeon_no_routes, build.call(["emails_sent"], by=["account.plan"], time=_q1(build))
    )
    assert _as_collection(got.routing) == _as_collection([ENTRY_63])


def test_without_the_route_a_measure_counting_account_asks_back(pigeon_no_routes, build):
    got = _refused(pigeon_no_routes, build.call(["sending_accounts"], time=_q1(build)))
    assert got.verdict == "more_than_one_meaning"
    (entry,) = [e for e in got.routing if e.asked_by == "inside sending_accounts"]
    assert (entry.used, entry.chosen_by, len(entry.ways)) == (None, None, 2)
    assert entry.to_set_one is not None


# ----------------------------------------------------------------
def test_call_4_accounts_by_user_country_is_no_route(pigeon, build):
    got = _refused(pigeon, build.call(["accounts"], by=["user.country"]))
    assert (got.verdict, got.reason, got.subject) == ("not_available", "no_route", "user.country")


def test_call_4_routing_lists_the_readings_by_name(pigeon, build):
    got = _refused(pigeon, build.call(["accounts"], by=["user.country"]))
    assert _as_collection(got.routing) == _as_collection([ENTRY_64])


def test_a_table_that_cannot_reach_a_grouping_is_never_spread_across_it(pigeon, build):
    got = _refused(pigeon, build.call(["sms_cost"], by=["user"]))
    assert (got.verdict, got.reason) == ("not_available", "no_route")
    (entry,) = got.routing
    assert (entry.measure, entry.entity, entry.used, entry.ways) == ("sms_cost", "user", None, [])
    assert [(b.send, b.kind, b.overlapping) for b in entry.by_name] == [
        ("owner", "role", False),
        ("billing", "role", False),
        ("any(user)", "any", True),
    ]


def test_a_for_entity_the_for_measures_table_cannot_reach_is_no_route(pigeon, build):
    entry = build.ForEntry("user", "sms_sent", ">", 0, None, None)
    got = _refused(pigeon, build.call(["emails_sent"], for_=[entry], time=_q1(build)))
    assert (got.verdict, got.reason) == ("not_available", "no_route")


def test_no_way_and_nothing_by_name_is_no_route_with_empty_ways_and_by_name(key_shapes, build):
    got = _refused(key_shapes, build.call(["payments"], by=["slot"]))
    assert (got.verdict, got.reason) == ("not_available", "no_route")
    (entry,) = got.routing
    assert (
        entry.measure,
        entry.entity,
        entry.asked_by,
        entry.used,
        entry.chosen_by,
        entry.ways,
        entry.by_name,
    ) == ("payments", "slot", "slot", None, None, [], [])


def test_measures_side_by_side_meet_on_an_entity_each_reaches(pigeon, build):
    got = _routed(pigeon, build.call(["emails_sent", "sms_sent"], by=["account"], time=_q1(build)))
    chains = {m.name: [h.name for h in m.readings[0].way.hops] for m in got.measures}
    assert chains == {"emails_sent": ["user", "account"], "sms_sent": ["account"]}


@pytest.mark.parametrize("measure,column", [("sms_sent", "status"), ("emails_sent", "segments")])
def test_grouping_by_a_column_of_a_table_whose_rows_have_no_entity_is_unsupported(
    pigeon, build, measure, column
):
    got = _refused(pigeon, build.call([measure], by=[column], time=_q1(build)))
    assert (got.verdict, got.reason) == ("not_available", "unsupported")
    assert len(got.instead) >= 1


def test_an_attribute_of_an_entity_no_model_holds_is_not_defined(pigeon_no_accounts, build):
    got = _refused(pigeon_no_accounts, build.call(["sms_sent"], by=["account.plan"]))
    assert (got.verdict, got.reason, got.subject) == (
        "not_available",
        "not_defined",
        "account.plan",
    )


def test_an_attribute_of_an_entity_no_model_holds_offers_its_key_or_a_member_table(
    pigeon_no_accounts, build
):
    got = _refused(pigeon_no_accounts, build.call(["sms_sent"], by=["account.plan"]))
    assert [i.send for i in got.instead] == [{"by": ["account"]}, None]
    assert got.closest == ()


def test_a_key_only_grouping_of_an_entity_with_no_table_is_routed(pigeon_no_accounts, build):
    got = _routed(
        pigeon_no_accounts, build.call(["sms_sent", "emails_sent"], by=["account"], time=_q1(build))
    )
    assert [m.name for m in got.measures] == ["sms_sent", "emails_sent"]


# ---------------------------------------------------------------- roles and any() in a call
def test_a_role_named_by_the_caller_is_used(pigeon, build):
    got = _routed(pigeon, build.call(["accounts"], by=["owner.country"]))
    (entry,) = [e for e in got.routing if e.entity == "user"]
    assert (entry.used, entry.chosen_by) == ("owner", "caller_chain")


def test_a_routes_line_ending_on_a_role_answers_a_plain_name(pigeon_role_routes, build):
    got = _routed(pigeon_role_routes, build.call(["accounts"], by=["user.country"]))
    (entry,) = [e for e in got.routing if e.entity == "user"]
    assert (entry.used, entry.chosen_by, entry.to_set_one) == ("owner", "package_route", None)


def test_an_any_grouping_is_routed_in_its_long_form_and_overlapping(pigeon, build):
    got = _routed(pigeon, build.call(["accounts"], by=["any(user).country"]))
    (reading,) = [r for m in got.measures for r in m.readings if r.reference == "any(user).country"]
    assert (reading.name, reading.overlapping) == ("account.any(user).country", True)


def test_the_any_short_form_from_a_table_holding_the_key_is_more_than_one_meaning(pigeon, build):
    got = _refused(pigeon, build.call(["emails_sent"], by=["any(user).country"], time=_q1(build)))
    assert got.verdict == "more_than_one_meaning"
    assert [(o.send, o.overlapping) for o in got.options] == [
        ({"by": ["user.country"]}, False),
        ({"by": ["account.any(user).country"]}, True),
    ]


# ---------------------------------------------------------------- call faults that need the package
def test_any_in_where_is_an_invalid_request_at_its_entry(pigeon, build):
    got = _refused(pigeon, build.call(["accounts"], where=[build.eq("any(user).country", "US")]))
    assert (got.verdict, got.reason) == ("invalid_request", None)
    assert [e.at for e in got.errors] == ["where[0]"]


@pytest.mark.parametrize(
    "at,call",
    [
        ("by[0]", lambda b: b.call(["emails_sent"], by=["campaigns.channel"])),
        (
            "where[0]",
            lambda b: b.call(["emails_sent"], where=[b.eq("campaigns.channel", "newsletter")]),
        ),
        ("by[1]", lambda b: b.call(["emails_sent"], by=["status", "email_sends.status"])),
        (
            "for[0]",
            lambda b: b.call(
                ["emails_sent"], for_=[b.ForEntry("campaigns", "emails_sent", ">", 0, None, None)]
            ),
        ),
    ],
)
def test_a_model_name_where_an_entity_is_due_is_an_invalid_request_at_its_entry(
    pigeon, build, at, call
):
    got = _refused(pigeon, call(build))
    assert got.verdict == "invalid_request"
    assert at in [e.at for e in got.errors]


def test_a_time_clock_no_measures_table_lists_is_an_invalid_request(pigeon, build):
    got = _refused(pigeon, build.call(["emails_sent"], time=_q1(build, clock="created_at")))
    assert got.verdict == "invalid_request"
    assert [e.at for e in got.errors] == ["time.clock"]


def test_invalid_request_wins_over_no_route(pigeon, build):
    call = build.call(
        ["accounts"], by=["user.country"], where=[build.eq("any(user).country", "US")]
    )
    assert _refused(pigeon, call).verdict == "invalid_request"


def test_not_available_wins_over_more_than_one_meaning(pigeon_no_routes, build):
    call = build.call(
        ["emails_sent", "sms_cost"], by=["account.plan", "user.country"], time=_q1(build)
    )
    got = _refused(pigeon_no_routes, call)
    assert (got.verdict, got.reason) == ("not_available", "no_route")


# ---------------------------------------------------------------- clocks
def test_a_table_with_two_clocks_unpinned_and_unnamed_asks_which_clock(two_clocks, build):
    got = _refused(two_clocks, build.call(["orders"], time=_q1(build)))
    assert got.verdict == "more_than_one_meaning"
    # Send is the part of the call to change.
    assert sorted(o.send["time"]["clock"] for o in got.options) == ["ordered_at", "paid_at"]
    assert all(list(o.send) == ["time"] for o in got.options)


def test_a_clock_named_by_the_call_dates_an_unpinned_measure(two_clocks, build):
    m = _measure(
        _routed(two_clocks, build.call(["orders"], time=_q1(build, clock="paid_at"))), "orders"
    )
    assert (m.clock, m.clock_set_by) == ("paid_at", "call")


@pytest.mark.parametrize("clock", [None, "paid_at"])
def test_a_measure_that_pins_its_clock_keeps_it(two_clocks, build, clock):
    m = _measure(
        _routed(two_clocks, build.call(["paid_orders"], time=_q1(build, clock=clock))),
        "paid_orders",
    )
    assert (m.clock, m.clock_set_by) == ("paid_at", "measure_pin")


@pytest.mark.parametrize("metrics", [["paid_orders"], ["orders", "paid_orders"]])
def test_a_call_clock_other_than_a_measures_pin_is_forbidden_by_rule(two_clocks, build, metrics):
    got = _refused(two_clocks, build.call(metrics, time=_q1(build, clock="ordered_at")))
    assert (got.verdict, got.reason) == ("not_available", "forbidden_by_rule")


def test_a_refused_clock_offers_the_call_with_no_clock(two_clocks, build):
    got = _refused(two_clocks, build.call(["paid_orders"], time=_q1(build, clock="ordered_at")))
    sends = [i.send for i in got.instead if i.send is not None]
    assert sends
    assert all("clock" not in (s.get("time") or {}) for s in sends)


def test_a_call_clock_naming_a_single_clock_tables_own_clock_changes_nothing(pigeon, build):
    m = _measure(
        _routed(pigeon, build.call(["emails_sent"], time=_q1(build, clock="sent_at"))),
        "emails_sent",
    )
    assert (m.clock, m.clock_set_by) == ("sent_at", "only_clock")


def test_a_borrowed_clock_dates_the_measure_of_the_table_that_lists_it(chain, build):
    m = _measure(_routed(chain, build.call(["items"], time=_q1(build))), "items")
    assert (m.clock, m.clock_set_by, m.window_applied) == ("order.ordered_at", "only_clock", True)


def test_a_measure_of_a_table_with_no_clock_is_not_windowed(pigeon_clockless_measure, build):
    got = _routed(
        pigeon_clockless_measure, build.call(["emails_sent", "campaigns"], time=_q1(build))
    )
    m = _measure(got, "campaigns")
    assert (m.clock, m.clock_set_by, m.window_applied) == (None, None, False)
    assert _measure(got, "emails_sent").window_applied is True


@pytest.mark.parametrize("measure", ["emails_sent", "accounts", "sms_cost"])
def test_with_no_window_window_applied_is_null(pigeon, build, measure):
    assert _measure(_routed(pigeon, build.call([measure])), measure).window_applied is None


# ---------------------------------------------------------------- rule 10: the moment of a dated read
def test_pigeon_has_no_dated_table_so_no_moment(pigeon, build):
    got = _routed(
        pigeon, build.call(["emails_sent", "accounts"], by=["account.plan"], time=_q1(build))
    )
    assert all(m.moments == () for m in got.measures)


@pytest.mark.parametrize("window", [False, True])
def test_a_dated_attribute_read_from_a_table_with_a_clock_is_read_at_row_time(dated, build, window):
    call = build.call(["orders"], by=["account.plan"], time=_q1(build) if window else None)
    m = _measure(_routed(dated, call), "orders")
    assert m.moments == (MomentRead("account.plan", "row_time", "ordered_at"),)
    assert m.readings[0].supplier == "account_plans"


def test_a_dated_attribute_read_from_the_entitys_own_table_is_read_as_of_now(dated, build):
    m = _measure(_routed(dated, build.call(["accounts"], by=["account.plan"])), "accounts")
    assert m.moments == (MomentRead("account.plan", "now", None),)


def test_a_dated_attribute_read_from_the_entitys_own_table_by_period_is_read_on_each_closing_day(
    dated, build
):
    call = build.call(
        ["accounts"], by=["account.plan"], time=build.time("2026-01", "2026-06", grain="month")
    )
    m = _measure(_routed(dated, call), "accounts")
    assert [x.moment for x in m.moments] == ["period_closing_day"]


def test_a_dated_attribute_read_from_a_table_with_no_clock_is_read_as_of_now(dated, build):
    m = _measure(_routed(dated, build.call(["tickets"], by=["account.plan"])), "tickets")
    assert m.moments == (MomentRead("account.plan", "now", None),)


def test_a_snapshot_measure_reads_a_dated_table_on_each_closing_day(dated, build):
    call = build.call(
        ["balance"], by=["account.plan"], time=build.time("2026-01", "2026-06", grain="month")
    )
    m = _measure(_routed(dated, call), "balance")
    assert [x.moment for x in m.moments] == ["period_closing_day"]


def test_after_any_the_members_clock_sets_the_moment(dated, build):
    m = _measure(
        _routed(dated, build.call(["customers"], by=["any(order).store.region"])), "customers"
    )
    assert [(x.moment, x.clock) for x in m.moments] == [("member_time", "ordered_at")]


def test_after_any_members_with_two_clocks_are_refused_naming_the_clocks(
    dated_members_with_two_clocks, build
):
    # "When the member table has more than one clock of its own, nothing in a call says which: the
    # call is refused as `not_available`, `unsupported`, naming the clocks. It is never the first
    # one."
    got = _refused(
        dated_members_with_two_clocks, build.call(["customers"], by=["any(order).store.region"])
    )
    assert (got.verdict, got.reason) == ("not_available", "unsupported")
    assert "ordered_at" in got.message and "shipped_at" in got.message


def test_after_any_members_with_no_clock_read_the_dated_table_as_of_now(
    dated_members_with_no_clock, build
):
    # "When the members have no clock, the lookup is as of now and the reply says so"
    m = _measure(
        _routed(
            dated_members_with_no_clock, build.call(["customers"], by=["any(order).store.region"])
        ),
        "customers",
    )
    assert [(x.moment, x.clock) for x in m.moments] == [("now", None)]


def test_a_dated_link_is_read_at_the_counted_rows_time(dated, build):
    m = _measure(_routed(dated, build.call(["emails"], by=["account"], time=_q1(build))), "emails")
    assert [(x.moment, x.clock) for x in m.moments] == [("row_time", "sent_at")]


# ---------------------------------------------------------------- a composed count_distinct
def _counting(build, measure: str, counted: str):
    """The call `{"metrics": [measure, {"n": "count_distinct(<counted>)"}]}`, parsed."""
    return build.call([measure, ("n", DistinctCount(build.ref(counted)))])


def _less_who_asked(routing, measure: str) -> list[dict]:
    """The entries, whole. A composed count's entry "reads as a `by` reference's does": `measure` is
    the listed measure that anchors the count, never the count's column, and `asked_by` the name
    inside `count_distinct(...)` as the call wrote it, which is the `by` entry as the grouped call
    wrote it. Each way's `send` is compared too: "a routing way's `send` stays text ... For a
    composed count it is the reference to write inside the brackets, in full", which is the
    reference `by` sends for that name."""
    assert {e.measure for e in routing} <= {measure}
    return sorted((e.model_dump(mode="json") for e in routing), key=repr)


def _composed_entries(option) -> list:
    """What an option's `send` holds. The list is returned whole, so a repeated metric fails the
    comparison."""
    send = option.send
    assert isinstance(send, dict) and list(send) == ["metrics"], send
    return list(send["metrics"])


@pytest.mark.parametrize(
    "counted, used, chosen_by",
    [
        (
            "account",
            "user.account",
            "package_route",
        ),  # no key of account in the email sends: the route
        ("user.account", "user.account", "caller_chain"),  # the same way, written in full
        ("campaign.account", "campaign.account", "caller_chain"),
    ],
)
def test_a_composed_count_of_a_name_the_table_holds_no_key_of_is_routed_as_by_routes_it(
    pigeon, build, counted, used, chosen_by
):
    # "A name reached by a plain way that needs no choice (the package's route, or the only way), and a
    # chain written in full, are looked up as `by` looks them up, with the same entry in `routing`"
    got = _routed(pigeon, _counting(build, "emails_sent", counted))
    (entry,) = [e for e in got.routing if e.entity == "account"]
    assert (entry.used, entry.chosen_by) == (used, chosen_by)
    grouped = _routed(pigeon, build.call(["emails_sent"], by=[counted]))
    assert _less_who_asked(got.routing, "emails_sent") == _less_who_asked(
        grouped.routing, "emails_sent"
    )


@pytest.mark.parametrize("counted", ["account", "user.account", "campaign.account"])
def test_a_composed_counts_routing_entry_names_the_anchoring_measure_and_the_name_as_written(
    pigeon, build, counted
):
    got = _routed(pigeon, _counting(build, "emails_sent", counted))
    (entry,) = [e for e in got.routing if e.entity == "account"]
    assert (entry.measure, entry.asked_by) == ("emails_sent", counted)
    assert "n" not in {e.measure for e in got.routing}
    assert entry.ways
    for way in entry.ways:
        assert way.send == ".".join(way.chain), (way.send, way.chain)


@pytest.mark.parametrize(
    "measure, counted",
    [
        ("emails_sent", "user"),
        ("emails_sent", "campaign"),
        ("sms_sent", "account"),
        ("users", "account"),
    ],
)
def test_a_composed_count_of_a_key_the_table_holds_is_routed_as_by_routes_it(
    pigeon, build, measure, counted
):
    # "`<x>` is resolved from that table exactly as the same name in `by` would be. A key the table
    # holds is read alone and joins nothing"
    got = _routed(pigeon, _counting(build, measure, counted))
    grouped = _routed(pigeon, build.call([measure], by=[counted]))
    assert _less_who_asked(got.routing, measure) == _less_who_asked(grouped.routing, measure)


@pytest.mark.parametrize(
    "measure, counted",
    [("sms_sent", "owner"), ("emails_sent", "owner"), ("emails_sent", "account.owner")],
)
def test_a_composed_count_of_a_role_of_a_reached_entity_gets_what_by_gets_for_the_same_name(
    pigeon, build, measure, counted
):
    # The same sentence, for a role the table holds no key of.
    got = route_call(pigeon, _counting(build, measure, counted))
    grouped = route_call(pigeon, build.call([measure], by=[counted]))
    assert type(got) is type(grouped)
    if isinstance(grouped, RoutedCall):
        assert _less_who_asked(got.routing, measure) == _less_who_asked(grouped.routing, measure)
    else:
        assert (got.verdict, got.reason) == (grouped.verdict, grouped.reason)


def test_a_composed_count_by_would_ask_back_about_is_asked_back_with_the_chain_written_in_full(
    pigeon_no_routes, build
):
    # "A name `by` would ask back about is asked back the same way (`more_than_one_meaning`), each option's
    # `send` being the composed entry with the chain written in full": the email sends reach account through
    # user and through campaign, and the package has no `routes` line
    got = _refused(pigeon_no_routes, _counting(build, "emails_sent", "account"))
    assert (got.verdict, got.reason) == ("more_than_one_meaning", None)
    entries = [_composed_entries(o) for o in got.options]
    assert sorted(entries, key=repr) == [
        [{"n": "count_distinct(campaign.account)"}],
        [{"n": "count_distinct(user.account)"}],
    ]
    assert [o.overlapping for o in got.options] == [False, False]


def test_the_options_of_a_composed_count_are_those_by_gives_in_its_order(pigeon_no_routes, build):
    grouped = _refused(pigeon_no_routes, build.call(["emails_sent"], by=["account"]))
    chains = [o.send["by"][0] for o in grouped.options]
    assert sorted(chains) == ["campaign.account", "user.account"]
    got = _refused(pigeon_no_routes, _counting(build, "emails_sent", "account"))
    assert [_composed_entries(o) for o in got.options] == [
        [{"n": f"count_distinct({chain})"}] for chain in chains
    ]


@pytest.mark.parametrize(
    "measure, counted", [("sms_sent", "user"), ("accounts", "user"), ("sms_cost", "campaign")]
)
def test_a_composed_count_by_would_refuse_is_refused_with_bys_verdict_and_reason(
    pigeon, build, measure, counted
):
    got = _refused(pigeon, _counting(build, measure, counted))
    grouped = _refused(pigeon, build.call([measure], by=[counted]))
    assert (
        (got.verdict, got.reason)
        == (grouped.verdict, grouped.reason)
        == ("not_available", "no_route")
    )


def test_a_composed_count_written_as_a_chain_is_not_asked_back_where_the_bare_name_is(
    pigeon_no_routes, build
):
    # rule 4: "the caller's own chain" chooses, in a composed count as in `by`
    got = _routed(pigeon_no_routes, _counting(build, "emails_sent", "campaign.account"))
    (entry,) = [e for e in got.routing if e.entity == "account"]
    assert (entry.used, entry.chosen_by) == ("campaign.account", "caller_chain")


# ---------------------------------------------------------------- the routing names no table
CALLS = [
    lambda b: b.call(["emails_sent"], by=["account.plan"], time=b.time("2026-01", "2026-03")),
    lambda b: b.call(
        ["emails_sent"], by=["campaign.account.plan"], time=b.time("2026-01", "2026-03")
    ),
    lambda b: b.call(
        ["sending_accounts"],
        where=[b.eq("campaign.account.plan", "pro")],
        time=b.time("2026-01", "2026-03"),
    ),
    lambda b: b.call(["accounts"], by=["user.country"]),
    lambda b: b.call(["accounts"], by=["owner.country"]),
    lambda b: b.call(["accounts"], by=["any(user).country"]),
    lambda b: b.call(["sms_cost"], by=["user"]),
    lambda b: b.call(["delivery_rate"], by=["campaign.channel"]),
    lambda b: b.call(
        ["accounts"], for_=[b.ForEntry("account", "users", ">", 0, b.eq("country", "US"), None)]
    ),
]


@pytest.mark.parametrize("make", CALLS)
def test_routing_names_entities_and_roles_and_never_a_table(pigeon, build, make):
    got = route_call(pigeon, make(build))
    assert isinstance(got, (RoutedCall, Refusal))
    names = {"account", "user", "campaign", "owner", "billing", "any(user)", "any(campaign)"}
    for entry in got.routing:
        for way in entry.ways:
            assert set(way.chain) <= names, way.chain
        assert entry.used is None or set(entry.used.split(".")) <= names


@pytest.mark.parametrize("make", CALLS)
def test_route_call_gives_equal_answers_on_equal_arguments(pigeon, build, make):
    assert route_call(pigeon, make(build)) == route_call(pigeon, make(build))
