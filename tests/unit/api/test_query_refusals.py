"""The public API: every refusal, through `query`, with no connection.

Rules held, each through `query` on Pigeon (or Pigeon with one line changed) with no connection, so
a refusal decided before SQL is built opens nothing (the unit guard fails any warehouse import):
- with no `routes` line, `emails_sent` by `account.plan` is `more_than_one_meaning`, `subject`
  `account.plan`, one option per way, the routing entry listing both ways with nothing used, and the
  ready-made line naming the package's choice; nothing compiled, so `sql`, `tables_read` and
  `physical_lineage` are null and `sql_also` is empty, and none of that is in `null_reasons`.
- the old end key is `invalid_request` at `time.through` with empty `routing` and
  `definitions_used`.
- `any(user).country` where the table already reaches user is `more_than_one_meaning` with the plain
  name and the long form (`row_any_refused`).
- A disallowed name, in any letter case, is `not_defined` with the entity's one name first in `closest`.
- No refusal's `message` is empty or names a table; no refusal carries `rows`. (That no reply has a
  top-level `fix` is the model's own rule: test_boundary_models.py.)
- A refusal never offers a form the engine would then refuse: every `instead` entry of a refused
  statistic that has a `send` answers when it is sent, on a dry run."""

from __future__ import annotations

import pytest

from semantic_rails import query

TABLES = (
    "email_sends",
    "sms_sends",
    "credit_balances_daily",
    "campaigns",
)  # Pigeon's tables that are
# not also a measure's name (`accounts` and `users` are both a table and a measure)
KINDS = {"measure", "metric", "dimension", "attribute", "entity", "role", "clock"}
WINDOW = {"from": "2026-01", "to": "2026-03"}


def _nothing_ran(result) -> None:
    assert result.rows is None and result.rows_total is None
    assert result.message
    for table in TABLES:
        assert table not in result.message


# ---------------------------------------------------------------- 6.3: Pigeon without its routes line
CALL_63 = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}


def test_two_ways_and_no_routes_line_is_more_than_one_meaning(pkg_without_routes):
    result = query(pkg_without_routes, CALL_63)
    assert (result.verdict, result.reason, result.subject) == (
        "more_than_one_meaning",
        None,
        "account.plan",
    )
    _nothing_ran(result)


def test_each_way_is_one_option_ready_to_send(pkg_without_routes):
    result = query(pkg_without_routes, CALL_63)
    assert [o.send for o in result.options] == [
        {"by": ["user.account.plan"]},
        {"by": ["campaign.account.plan"]},
    ]
    assert [o.overlapping for o in result.options] == [False, False]
    assert all(o.means for o in result.options)


def test_the_routing_entry_lists_both_ways_and_uses_none(pkg_without_routes):
    entry = query(pkg_without_routes, CALL_63).model_dump(mode="json")["routing"]
    assert len(entry) == 1
    entry = entry[0]
    assert {
        k: entry[k] for k in ("measure", "entity", "asked_by", "used", "chosen_by", "by_name")
    } == {
        "measure": "emails_sent",
        "entity": "account",
        "asked_by": "account.plan",
        "used": None,
        "chosen_by": None,
        "by_name": [],
    }
    assert entry["ways"] == [
        {
            "send": "user.account.plan",
            "chain": ["user", "account"],
            "steps": ["own key", "many to one"],
        },
        {
            "send": "campaign.account.plan",
            "chain": ["campaign", "account"],
            "steps": ["own key", "many to one"],
        },
    ]
    assert "email_sends -> account: through" in entry["to_set_one"]


def test_a_refusal_that_never_compiled_has_no_sql_and_lists_nothing_in_null_reasons(
    pkg_without_routes,
):
    result = query(pkg_without_routes, CALL_63)
    assert (result.sql, result.tables_read, result.physical_lineage) == (None, None, None)
    assert result.sql_also == []
    assert result.null_reasons == {}


# ---------------------------------------------------------------- 6.4: no_route and the other reasons
def test_accounts_by_user_country_is_no_route_with_three_readings_by_name(pkg):
    result = query(pkg, {"metrics": ["accounts"], "by": ["user.country"]})
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "no_route",
        "user.country",
    )
    _nothing_ran(result)
    routing = result.model_dump(mode="json")["routing"]
    assert len(routing) == 1
    entry = routing[0]
    assert (
        entry["measure"],
        entry["entity"],
        entry["asked_by"],
        entry["used"],
        entry["chosen_by"],
        entry["ways"],
    ) == ("accounts", "user", "user.country", None, None, [])
    assert entry["by_name"] == [
        {"send": "owner.country", "kind": "role", "overlapping": False},
        {"send": "billing.country", "kind": "role", "overlapping": False},
        {"send": "any(user).country", "kind": "any", "overlapping": True},
    ]
    assert "accounts -> user: as owner" in entry["to_set_one"]
    assert (result.sql, result.sql_also, result.tables_read, result.physical_lineage) == (
        None,
        [],
        None,
        None,
    )


def test_sms_cost_by_user_is_no_route_offering_the_two_roles_and_any(pkg):
    result = query(pkg, {"metrics": ["sms_cost"], "by": ["user"]})
    assert (result.verdict, result.reason) == ("not_available", "no_route")
    _nothing_ran(result)
    sends = [b.send for entry in result.routing for b in entry.by_name]
    assert sends == ["owner", "billing", "any(user)"]


def test_a_name_with_no_definition_is_not_defined_with_closest_defined_names(pkg):
    result = query(pkg, {"metrics": ["hours_to_first_email"]})
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "not_defined",
        "hours_to_first_email",
    )
    _nothing_ran(result)
    assert 1 <= len(result.closest) <= 5
    assert {c.kind for c in result.closest} <= KINDS
    for c in result.closest:
        if c.kind not in ("measure", "metric"):
            assert c.expr is None


def test_an_aggregate_of_a_raw_column_is_raw_column_naming_the_measure_that_reads_it(pkg):
    result = query(pkg, {"metrics": [{"avg_cost": "avg(cost_usd)"}]})
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "raw_column",
        "cost_usd",
    )
    _nothing_ran(result)
    closest = {c.name: c for c in result.closest}
    assert closest["sms_cost"].kind == "measure"
    assert closest["sms_cost"].expr == "sum(cost_usd) as usd"


@pytest.mark.parametrize(
    ("bare", "dotted"),
    [
        ("max(cost_usd)", "max(sms_sends.cost_usd)"),
        ("avg(country per account)", "avg(user.country per account)"),
        ("median(country)", "median(account.user.country)"),
        ("sms_sent / segments", "sms_sent / sms_sends.segments"),
        ("cost_usd where segments > 1", "sms_sends.cost_usd where segments > 1"),
    ],
)
def test_a_column_written_with_its_table_gets_the_reply_of_the_bare_column(pkg, bare, dotted):
    plain, result = (query(pkg, {"metrics": [{"x": text}]}) for text in (bare, dotted))
    assert (result.verdict, result.reason) == ("not_available", "raw_column")
    assert result.closest and result.instead
    same = ("subject", "message", "closest", "instead")
    assert [getattr(result, field) for field in same] == [getattr(plain, field) for field in same]


def test_a_dotted_name_nothing_defines_is_not_defined_with_the_closest_names(pkg):
    for written, subject in (
        ("sms_sends.cost_eur", "cost_eur"),
        ("sms_sends.sms_cost", "sms_cost"),
    ):
        result = query(pkg, {"metrics": [{"x": f"max({written})"}]})
        assert (result.verdict, result.reason, result.subject) == (
            "not_available",
            "not_defined",
            subject,
        )
        assert result.message.startswith(f"{written} is not a measure or a metric;")
        assert "sms_cost" in [c.name for c in result.closest]


# ---------------------------------------------------------------- numbers with no measure
@pytest.mark.parametrize("formula", ["0", "1 + 2", "-1", "(3)", "share(3)", "sum(0)"])
@pytest.mark.parametrize(
    "rest", [{}, {"by": ["user.country"]}, {"time": {**WINDOW, "grain": "month"}}]
)
def test_a_formula_of_numbers_alone_says_it_needs_a_measure(pkg, formula, rest):
    result = query(pkg, {"metrics": [{"zero": formula}], **rest})
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "zero",
    )
    assert result.message == (
        "zero reads no measure; a composed metric needs at least one measure or metric."
    )
    _nothing_ran(result)


def test_a_number_beside_a_measure_still_answers(pkg):
    for metrics in (["sms_sent", {"zero": "0"}], [{"zero": "0"}, "sms_sent"]):
        assert query(pkg, {"metrics": metrics}, dry_run=True).verdict == "composed"


def test_a_sum_of_the_daily_balance_across_days_is_forbidden_by_rule(pkg):
    call = {
        "metrics": [{"weekly": "sum(credit_balance per day)"}],
        "time": {"from": "2026-01-05", "to": "2026-01-11", "grain": "week"},
    }
    result = query(pkg, call)
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "forbidden_by_rule",
        "sum(credit_balance per day)",
    )
    _nothing_ran(result)
    assert result.instead
    assert all(i.send is not None for i in result.instead)


def test_a_row_level_sum_of_a_snapshot_measure_is_forbidden_by_rule(pkg):
    result = query(pkg, {"metrics": [{"s": "sum(credit_balance)"}], "time": WINDOW})
    assert (result.verdict, result.reason) == ("not_available", "forbidden_by_rule")


def test_a_statistic_nested_in_a_statistic_is_forbidden_by_rule(pkg):
    result = query(
        pkg,
        {
            "metrics": [{"two_stage": "sum(max(credit_balance per account) per day)"}],
            "time": WINDOW,
        },
    )
    assert (result.verdict, result.reason) == ("not_available", "forbidden_by_rule")
    _nothing_ran(result)


def test_previous_wrapping_two_time_functions_is_unsupported_in_a_call(pkg):
    result = query(
        pkg,
        {
            "metrics": [{"p": "previous(previous(ytd(emails_sent)))"}],
            "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
        },
    )
    assert (result.verdict, result.reason) == ("not_available", "unsupported")


# ---------------------------------------------------------------- 6.5: the old end key
def test_the_old_end_key_is_invalid_request_at_time_through_with_nothing_resolved(pkg):
    result = query(
        pkg,
        {
            "metrics": ["emails_sent"],
            "time": {"from": "2026-01", "through": "2026-06", "grain": "month"},
        },
    )
    assert (result.verdict, result.reason) == ("invalid_request", None)
    assert [e.at for e in result.errors] == ["time.through"]
    assert result.errors[0].fix
    assert (result.rows, result.sql, result.sql_also, result.definitions_used, result.routing) == (
        None,
        None,
        [],
        [],
        [],
    )


# ---------------------------------------------------------------- readings by name and composed counts
def test_any_short_form_where_the_table_reaches_the_entity_offers_the_plain_name_and_the_long_form(
    pkg,
):
    result = query(pkg, {"metrics": ["emails_sent"], "by": ["any(user).country"]})
    assert (result.verdict, result.subject) == ("more_than_one_meaning", "any(user).country")
    assert [(o.send, o.overlapping) for o in result.options] == [
        ({"by": ["user.country"]}, False),
        ({"by": ["account.any(user).country"]}, True),
    ]


@pytest.mark.parametrize("counted", ["account", "owner"], ids=["an entity", "a role"])
def test_a_composed_distinct_count_of_an_entity_with_no_other_measure_is_unsupported_and_says_to_define_it(
    pkg, counted
):
    result = query(pkg, {"metrics": [{"n": f"count_distinct({counted})"}], "time": WINDOW})
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    _nothing_ran(result)
    assert result.instead and [i.send for i in result.instead] == [None] * len(result.instead)
    assert result.options == []


def test_a_composed_distinct_count_of_an_entity_is_unsupported_naming_the_measure_that_counts_it(
    pkg,
):
    result = query(pkg, {"metrics": [{"n": "count_distinct(account)"}], "time": WINDOW})
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "unsupported",
        "count_distinct(account)",
    )
    assert "sending_accounts" in [c.name for c in result.closest]


def test_a_composed_distinct_count_of_an_entity_two_of_the_calls_tables_hold_is_unsupported_not_asked_back(
    pkg,
):
    # the SMS table and the user list each hold a plain key of account: "more than one"
    result = query(pkg, {"metrics": ["sms_sent", "users", {"n": "count_distinct(account)"}]})
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    _nothing_ran(result)
    assert result.instead and [i.send for i in result.instead] == [None] * len(result.instead)
    assert result.options == []


# "`<x>` is resolved from that table exactly as the same name in `by` would be ... A name `by` would
# ask back about is asked back the same way (`more_than_one_meaning`), each option's `send` being
# the composed entry with the chain written in full. A name `by` would refuse is refused with `by`'s
# verdict and reason."
def _composed_entries(option) -> list:
    """What an option's `send` holds. The list is returned whole, so a repeated metric fails the
    comparison."""
    send = option.send
    assert isinstance(send, dict) and list(send) == ["metrics"], send
    return list(send["metrics"])


def test_a_composed_distinct_count_by_would_ask_back_about_is_asked_back_with_each_chain_in_full(
    pkg_without_routes,
):
    # the email sends reach account through user and through campaign, and no `routes` line chooses
    counting = {"metrics": ["emails_sent", {"n": "count_distinct(account)"}], "time": WINDOW}
    result = query(pkg_without_routes, counting)
    assert (result.verdict, result.reason) == ("more_than_one_meaning", None)
    _nothing_ran(result)
    grouped = query(
        pkg_without_routes, {"metrics": ["emails_sent"], "by": ["account"], "time": WINDOW}
    )
    chains = [o.send["by"][0] for o in grouped.options]
    assert chains == ["user.account", "campaign.account"]
    assert [_composed_entries(o) for o in result.options] == [
        [{"n": f"count_distinct({c})"}] for c in chains
    ]
    assert [o.overlapping for o in result.options] == [False, False]
    assert all(o.means for o in result.options)


def test_each_option_of_a_composed_distinct_count_answers_when_it_is_sent(pkg_without_routes):
    # "Ready to send": a refusal never offers a form that is refused
    counting = {"metrics": ["emails_sent", {"n": "count_distinct(account)"}], "time": WINDOW}
    result = query(pkg_without_routes, counting)
    assert len(result.options) == 2
    for option in result.options:
        (entry,) = _composed_entries(option)
        sent = query(
            pkg_without_routes, {"metrics": ["emails_sent", entry], "time": WINDOW}, dry_run=True
        )
        assert sent.verdict == "composed", option.send


@pytest.mark.parametrize(
    "measure, counted", [("sms_sent", "user"), ("accounts", "user"), ("sms_cost", "campaign")]
)
def test_a_composed_distinct_count_by_would_refuse_is_refused_with_bys_verdict_and_reason(
    pkg, measure, counted
):
    # These tables reach user, or campaign, by no plain way; grouping by either is `no_route`, and
    # so is counting it
    result = query(pkg, {"metrics": [measure, {"n": f"count_distinct({counted})"}]})
    grouped = query(pkg, {"metrics": [measure], "by": [counted]})
    assert (
        (result.verdict, result.reason)
        == (grouped.verdict, grouped.reason)
        == ("not_available", "no_route")
    )
    _nothing_ran(result)
    assert result.options == []


@pytest.mark.parametrize("written", ["caid", "CAID"])
def test_a_disallowed_name_inside_a_composed_distinct_count_is_not_defined_with_the_entity_first_in_closest(
    pkg_with_disallowed_name, written
):
    # "`disallowed_names` holds as it does for a measure line".
    result = query(
        pkg_with_disallowed_name, {"metrics": ["sms_sent", {"n": f"count_distinct({written})"}]}
    )
    assert (result.verdict, result.reason) == ("not_available", "not_defined")
    first = result.closest[0]
    assert (first.name, first.kind, first.expr) == ("account", "entity", None)


def test_a_composed_distinct_count_of_a_key_column_is_raw_column_naming_the_measure_that_counts_its_entity(
    pkg,
):
    # account_id is a key column of account; sending_accounts counts account
    result = query(
        pkg, {"metrics": ["sms_sent", {"n": "count_distinct(account_id)"}], "time": WINDOW}
    )
    assert (result.verdict, result.reason, result.subject) == (
        "not_available",
        "raw_column",
        "account_id",
    )
    _nothing_ran(result)
    assert "sending_accounts" in [c.name for c in result.closest]


def test_a_composed_distinct_count_of_a_dimension_no_other_measures_table_holds_is_unsupported(pkg):
    # Status is a dimension of the email sends only; the call's other measure counts accounts
    result = query(pkg, {"metrics": ["accounts", {"statuses": "count_distinct(status)"}]})
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    _nothing_ran(result)
    assert result.instead and [i.send for i in result.instead] == [None] * len(result.instead)
    assert result.options == []


def test_a_share_across_a_column_the_call_does_not_group_by_is_unsupported_offering_the_by_with_it(
    pkg,
):
    result = query(
        pkg,
        {
            "metrics": [{"s": "share(emails_sent across status)"}],
            "by": ["account.plan"],
            "time": WINDOW,
        },
    )
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    assert [i.send for i in result.instead] == [{"by": ["account.plan", "status"]}]


@pytest.mark.parametrize("written", ["caid", "CAID", "Caid"])
def test_a_disallowed_name_in_any_case_is_not_defined_with_the_entity_first_in_closest(
    pkg_with_disallowed_name, written
):
    result = query(pkg_with_disallowed_name, {"metrics": ["accounts"], "by": [written]})
    assert (result.verdict, result.reason) == ("not_available", "not_defined")
    first = result.closest[0]
    assert (first.name, first.kind, first.expr) == ("account", "entity", None)


# ---------------------------------------------------------------- what is offered instead answers
# check_formula offers per-entity forms over the measure's own entities, or, for a measure with
# none, over the entities the other measures in view name; "The router, which has the entity graph,
# drops from instead every per-entity form whose entity does not reach the measure, before the
# refusal leaves the engine. A refusal never offers a form the engine would then refuse."
MONTHS = {"from": "2026-01", "to": "2026-03", "grain": "month", "now": "2026-07-01T00:00:00Z"}
REFUSED_STATISTICS = {
    "avg of an event count": {"metrics": [{"a": "avg(emails_sent)"}], "time": MONTHS},
    "avg of an event count whose table reaches account only": {
        "metrics": [{"a": "avg(sms_sent)"}],
        "time": MONTHS,
    },
    # Users names user as its own entity, and the SMS table has no way to user
    "beside a measure whose entity the table cannot reach": {
        "metrics": ["users", {"a": "avg(sms_sent)"}],
        "time": MONTHS,
    },
    "avg of a snapshot": {"metrics": [{"a": "avg(credit_balance)"}], "time": MONTHS},
    "a daily sum of a snapshot": {
        "metrics": [{"s": "sum(credit_balance per day)"}],
        "time": MONTHS,
    },
}


@pytest.mark.parametrize("name", list(REFUSED_STATISTICS))
def test_every_form_offered_instead_of_a_refused_statistic_answers_when_sent(pkg, name):
    call = REFUSED_STATISTICS[name]
    refused = query(pkg, call)
    assert (refused.verdict, refused.reason) == ("not_available", "forbidden_by_rule")
    sendable = [i.send for i in refused.instead if i.send is not None]
    assert sendable
    for send in sendable:
        sent = query(pkg, {**call, **send}, dry_run=True)
        assert sent.verdict in ("defined", "composed"), (send, sent.verdict, sent.reason)
