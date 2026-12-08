"""permit: may a call go on under a caller's view; if not, the one NotPermitted.

- `entity` is null for hidden_name and unchecked_read, the filtered entity otherwise; `names` are
  the names the call wrote that are concerned, in the order the call wrote them; one object, the
  first cause in the order hidden_name, cannot_reach, no_single_way. The fix for cannot_reach on
  Pigeon is written out in full there.
- Any of five kinds may be hidden (measure, metric, attribute, entity, role); a hidden name the
  package does not define is ignored; a hidden name inside a composition, `for` or a metric is
  found.
- A hidden name is hidden in every spelling; hiding `account.plan` or `account` hides the bare
  `plan` a call may write beside a measure of the accounts table.
- When a hidden entity or role stops a name the call wrote (`user.country`, `owner.country`),
  `names` holds that name as the call wrote it, not the bare hidden name.
- No single way without a plain routes line, and through a dated link; a routes line ending in a
  role also gives no_single_way.
- Accounts, sms_sends and credit_balances_daily have no plain way to campaign.
- The fix templates for hidden_name and both no_single_way cases, filled on Pigeon (a
  NotPermitted.fix is a fixed template with names filled, not a free sentence).
- Permit reads the parsed call, so a hidden name is refused even where the router would have refused
  the call for another reason; none of the five functions raises for anything in a view.
- "The order of the seam's checks is fixed, and it is the same on every warehouse: the view is
  checked (`check_view`), then what the call may see is decided (`permit`: a hidden name, a table
  that cannot reach a filtered entity), then the view is bound (`bind_view`, where a warehouse that
  binds nothing is refused as `unsupported`)." So `permit` gives the decision it gives on DuckDB on
  a package whose warehouse binds parameters (PostgreSQL) and on one whose warehouse binds none
  (ClickHouse): it never leaves a refusal to `bind_view`, and never refuses what only `bind_view`
  refuses."""

from __future__ import annotations

import pytest

from semantic_rails.caller_view import CallerView, RowCondition
from semantic_rails.refusal import NotPermitted
from semantic_rails.seam import permit

PIGEON_MEASURES = [
    "accounts",
    "users",
    "emails_sent",
    "emails_delivered",
    "sending_accounts",
    "sms_sent",
    "sms_cost",
    "credit_balance",
]
PIGEON_METRICS = ["avg_account_balance", "avg_daily_balance", "delivery_rate"]


def hidden(*names: str, **kw) -> CallerView:
    return CallerView(hidden_names=frozenset(names), **kw)


def with_user_condition(**kw) -> CallerView:
    return CallerView(
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})},
        **kw,
    )


def with_both_conditions(**kw) -> CallerView:
    return CallerView(
        row_conditions={
            "account": RowCondition(where="region = :region", params={"region": "EU"}),
            "user": RowCondition(where="country = :country", params={"country": "US"}),
        },
        **kw,
    )


def summary(np: NotPermitted | None):
    return None if np is None else (np.cause, np.entity, list(np.names))


# ------------------------------------------------------------------ nothing to refuse


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_an_empty_view_permits_every_pigeon_name(pigeon, parsed, name):
    assert permit(pigeon, parsed({"metrics": [name]}), CallerView()) is None


@pytest.mark.parametrize("name", PIGEON_MEASURES + PIGEON_METRICS)
def test_a_condition_on_account_permits_every_pigeon_name(pigeon, parsed, account_view, name):
    """Every Pigeon table reaches account."""
    assert permit(pigeon, parsed({"metrics": [name]}), account_view) is None


def test_a_view_with_only_sees_sql_false_permits_the_call(pigeon, parsed):
    assert (
        permit(
            pigeon,
            parsed({"metrics": ["sms_cost"], "by": ["account.plan"]}),
            CallerView(sees_sql=False),
        )
        is None
    )


# ------------------------------------------------------------------ fail closed: condition on user


@pytest.mark.parametrize(
    "name", ["users", "emails_sent", "emails_delivered", "sending_accounts", "delivery_rate"]
)
def test_a_condition_on_user_permits_a_name_whose_table_reaches_user(
    pigeon, parsed, user_view, name
):
    assert permit(pigeon, parsed({"metrics": [name]}), user_view) is None


@pytest.mark.parametrize("name", ["sms_cost", "accounts", "credit_balance", "sms_sent"])
def test_a_condition_on_user_refuses_a_measure_whose_table_cannot_reach_user(
    pigeon, parsed, user_view, name
):
    out = permit(pigeon, parsed({"metrics": [name]}), user_view)
    assert isinstance(out, NotPermitted)
    assert summary(out) == ("cannot_reach", "user", [name])


@pytest.mark.parametrize("name", ["avg_account_balance", "avg_daily_balance"])
def test_a_condition_on_user_refuses_a_metric_built_on_a_table_that_cannot_reach_user(
    pigeon, parsed, user_view, name
):
    assert summary(permit(pigeon, parsed({"metrics": [name]}), user_view)) == (
        "cannot_reach",
        "user",
        [name],
    )


def test_the_cannot_reach_fix_on_pigeon_is_the_references_template_filled(
    pigeon, parsed, user_view
):
    out = permit(pigeon, parsed({"metrics": ["sms_cost"]}), user_view)
    assert out.fix == (
        "Ask about a measure whose rows reach user (the catalog lists them), or ask the package "
        "author to link the model that holds sms_cost to user, or to mark it shared: true if it "
        "holds no user's rows."
    )


@pytest.mark.parametrize(
    "by",
    [["account.plan"], ["campaign.channel"], ["account.plan", "campaign.channel"]],
    ids=["account_plan", "campaign_channel", "both"],
)
def test_a_table_read_only_for_attributes_of_visible_rows_does_not_refuse(
    pigeon, parsed, user_view, by
):
    """emails_sent by account.plan answers under a condition on user."""
    assert permit(pigeon, parsed({"metrics": ["emails_sent"], "by": by}), user_view) is None


def test_names_list_every_refused_name_in_the_order_the_call_wrote_them(pigeon, parsed, user_view):
    out = permit(pigeon, parsed({"metrics": ["sms_sent", "emails_sent", "sms_cost"]}), user_view)
    assert summary(out) == ("cannot_reach", "user", ["sms_sent", "sms_cost"])


def test_a_measure_inside_a_for_entry_must_reach(pigeon, parsed, user_view):
    out = permit(
        pigeon,
        parsed({"metrics": ["emails_sent"], "for": ["account with sms_sent > 1"]}),
        user_view,
    )
    assert summary(out) == ("cannot_reach", "user", ["sms_sent"])


def test_a_measure_inside_a_composed_column_must_reach(pigeon, parsed, user_view):
    call = {"metrics": [{"cost_per_sms": "sms_cost / sms_sent"}]}
    out = permit(pigeon, parsed(call), user_view)
    assert summary(out) == ("cannot_reach", "user", ["sms_cost", "sms_sent"])


def test_a_composed_column_over_reaching_measures_is_permitted(pigeon, parsed, user_view):
    call = {"metrics": [{"bounce_share": "emails_sent where status = 'bounced'"}]}
    assert permit(pigeon, parsed(call), user_view) is None


def test_the_table_a_composed_count_distinct_counts_must_reach(pigeon, parsed, user_view):
    """The table that lists the dimension a composed count_distinct counts is queried. account.plan is
    the dimension plan of the table that holds account as primary, and that table cannot reach user.
    Read as a lookup of visible rows it would pass."""
    out = permit(
        pigeon,
        parsed({"metrics": ["emails_sent", {"plans": "count_distinct(account.plan)"}]}),
        user_view,
    )
    assert out is not None
    assert (out.cause, out.entity) == ("cannot_reach", "user")
    assert "emails_sent" not in out.names


def test_a_composed_count_distinct_of_a_dimension_whose_table_reaches_is_permitted(
    pigeon, parsed, user_view
):
    call = {"metrics": ["emails_sent", {"countries": "count_distinct(user.country)"}]}
    assert permit(pigeon, parsed(call), user_view) is None


def test_the_counted_measure_of_the_reference_call_cannot_reach_user(pigeon, parsed, user_view):
    """Accounts by user.country: the router refuses it (no_route), but permit reads the parsed call and
    the accounts table cannot reach user, so not_permitted wins."""
    out = permit(pigeon, parsed({"metrics": ["accounts"], "by": ["user.country"]}), user_view)
    assert summary(out) == ("cannot_reach", "user", ["accounts"])


@pytest.mark.parametrize("name", ["sms_cost", "accounts", "credit_balance"])
def test_a_condition_on_campaign_refuses_a_measure_whose_table_has_no_plain_way_to_campaign(
    pigeon, parsed, name
):
    """Accounts, sms_sends and credit_balances_daily have no plain way to campaign."""
    view = CallerView(
        row_conditions={
            "campaign": RowCondition(where="channel = :channel", params={"channel": "email"})
        }
    )
    assert summary(permit(pigeon, parsed({"metrics": [name]}), view)) == (
        "cannot_reach",
        "campaign",
        [name],
    )


def test_a_condition_on_campaign_permits_emails_sent_by_its_own_key(pigeon, parsed):
    view = CallerView(
        row_conditions={
            "campaign": RowCondition(where="channel = :channel", params={"channel": "email"})
        }
    )
    assert permit(pigeon, parsed({"metrics": ["emails_sent"]}), view) is None


def test_with_conditions_on_two_entities_a_table_must_reach_both(pigeon, parsed):
    assert summary(permit(pigeon, parsed({"metrics": ["sms_cost"]}), with_both_conditions())) == (
        "cannot_reach",
        "user",
        ["sms_cost"],
    )


def test_with_conditions_on_two_entities_a_table_that_reaches_both_is_permitted(pigeon, parsed):
    assert (
        permit(
            pigeon,
            parsed({"metrics": ["emails_sent"], "by": ["account.plan"]}),
            with_both_conditions(),
        )
        is None
    )


# ------------------------------------------------------------------ shared only tightens


def test_a_shared_table_that_cannot_reach_passes_when_the_view_accepts_shared(
    pigeon_sms_shared, parsed
):
    assert (
        permit(
            pigeon_sms_shared,
            parsed({"metrics": ["sms_cost"]}),
            with_user_condition(shared="accept"),
        )
        is None
    )


def test_a_shared_table_that_cannot_reach_is_refused_when_the_view_says_none(
    pigeon_sms_shared, parsed
):
    out = permit(
        pigeon_sms_shared, parsed({"metrics": ["sms_cost"]}), with_user_condition(shared="none")
    )
    assert summary(out) == ("cannot_reach", "user", ["sms_cost"])


def test_shared_accept_does_not_lift_a_table_the_package_does_not_mark(pigeon_sms_shared, parsed):
    out = permit(
        pigeon_sms_shared,
        parsed({"metrics": ["credit_balance"]}),
        with_user_condition(shared="accept"),
    )
    assert summary(out) == ("cannot_reach", "user", ["credit_balance"])


# ------------------------------------------------------------------ no single way


def test_without_the_routes_line_a_condition_on_account_gives_no_single_way(
    pigeon_no_routes, parsed, account_view
):
    out = permit(pigeon_no_routes, parsed({"metrics": ["emails_sent"]}), account_view)
    assert summary(out) == ("no_single_way", "account", ["emails_sent"])


@pytest.mark.parametrize("name", ["accounts", "users", "sms_sent", "sms_cost", "credit_balance"])
def test_without_the_routes_line_a_table_with_one_way_is_still_permitted(
    pigeon_no_routes, parsed, account_view, name
):
    assert permit(pigeon_no_routes, parsed({"metrics": [name]}), account_view) is None


def test_without_the_routes_line_a_condition_on_user_permits_emails_sent(
    pigeon_no_routes, parsed, user_view
):
    assert permit(pigeon_no_routes, parsed({"metrics": ["emails_sent"]}), user_view) is None


def test_no_single_way_names_every_concerned_name_in_call_order(
    pigeon_no_routes, parsed, account_view
):
    out = permit(
        pigeon_no_routes,
        parsed({"metrics": ["emails_delivered", "sms_sent", "emails_sent"]}),
        account_view,
    )
    assert summary(out) == ("no_single_way", "account", ["emails_delivered", "emails_sent"])


def test_the_no_single_way_fix_asks_for_a_routes_line(pigeon_no_routes, parsed, account_view):
    """The fix for several ways, filled on Pigeon; it names no model."""
    out = permit(pigeon_no_routes, parsed({"metrics": ["emails_sent"]}), account_view)
    assert (
        out.fix
        == "Ask the package author to add a routes line for the model that holds emails_sent."
    )


def test_cannot_reach_comes_before_no_single_way(pigeon_no_routes, parsed):
    out = permit(
        pigeon_no_routes, parsed({"metrics": ["emails_sent", "sms_cost"]}), with_both_conditions()
    )
    assert summary(out) == ("cannot_reach", "user", ["sms_cost"])


def test_a_routes_line_ending_in_a_role_gives_no_single_way(pigeon_owner_route, parsed, user_view):
    # A routes line that ends in a role gives the cause no_single_way
    out = permit(pigeon_owner_route, parsed({"metrics": ["accounts"]}), user_view)
    assert summary(out) == ("no_single_way", "user", ["accounts"])


def test_a_way_through_a_dated_link_gives_no_single_way(pigeon_users_dated, parsed, account_view):
    """The package's route for email_sends crosses the dated link user -> account; the condition never
    falls back to the other way, through campaign, which would change which rows are visible."""
    out = permit(pigeon_users_dated, parsed({"metrics": ["emails_sent"]}), account_view)
    assert summary(out) == ("no_single_way", "account", ["emails_sent"])


def test_the_dated_link_fix_asks_for_a_plain_single_column_link(
    pigeon_users_dated, parsed, account_view
):
    """The fix for a dated link or a key of several columns, filled on Pigeon."""
    out = permit(pigeon_users_dated, parsed({"metrics": ["emails_sent"]}), account_view)
    assert out.fix == (
        "Ask the package author for a plain single-column link from the model that holds "
        "emails_sent to account."
    )


# ------------------------------------------------------------------ hidden names come first


@pytest.mark.parametrize(
    "hide, call, names",
    [
        ("sms_cost", {"metrics": ["sms_cost"]}, ["sms_cost"]),
        ("delivery_rate", {"metrics": ["delivery_rate"]}, ["delivery_rate"]),
        ("sms_cost", {"metrics": [{"cost_per_sms": "sms_cost / sms_sent"}]}, ["sms_cost"]),
        (
            "sms_sent",
            {"metrics": ["emails_sent"], "for": ["account with sms_sent > 1"]},
            ["sms_sent"],
        ),
        ("account.region", {"metrics": ["sms_sent"], "by": ["account.region"]}, ["account.region"]),
    ],
    ids=["measure", "metric", "inside_composition", "inside_for", "attribute_in_by"],
)
def test_a_hidden_name_the_call_writes_is_refused(pigeon, parsed, hide, call, names):
    out = permit(pigeon, parsed(call), hidden(hide))
    assert isinstance(out, NotPermitted)
    assert summary(out) == ("hidden_name", None, names)


# `names` holds the name as the call wrote it, never the hidden name that stopped it: hiding the
# entity `user` stops `user.country`, and `names` is `["user.country"]`.
@pytest.mark.parametrize(
    "hide, call, names",
    [
        (
            "account.region",
            {"metrics": ["sms_sent"], "where": ["account.region = 'EU'"]},
            ["account.region"],
        ),
        ("user", {"metrics": ["emails_sent"], "by": ["user.country"]}, ["user.country"]),
        ("owner", {"metrics": ["accounts"], "by": ["owner.country"]}, ["owner.country"]),
        (
            "account",
            {"metrics": ["emails_sent"], "for": ["account with sms_sent > 1"]},
            ["account"],
        ),
    ],
    ids=["attribute_in_where", "entity", "role", "entity_of_a_for_entry"],
)
def test_each_kind_of_hidden_name_is_found_where_the_call_writes_it(
    pigeon, parsed, hide, call, names
):
    assert summary(permit(pigeon, parsed(call), hidden(hide))) == ("hidden_name", None, names)


# "A hidden name is hidden in every spelling. When a caller's view hides `account.plan`, or hides
# the entity `account`, the bare `plan` of the table `accounts` (the spelling a call may use beside
# a measure of that table) is hidden too: `check_view` and `permit` treat it as the hidden name, a
# call that writes it is `not_permitted`". `names` hold the name as the call wrote it.
@pytest.mark.parametrize("hide", ["account.plan", "account"])
@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["accounts"], "by": ["plan"]},
        {"metrics": ["accounts"], "where": ["plan = 'pro'"]},
    ],
    ids=["by", "where"],
)
def test_the_bare_spelling_of_a_hidden_attribute_is_hidden_too(pigeon, parsed, hide, call):
    assert summary(permit(pigeon, parsed(call), hidden(hide))) == ("hidden_name", None, ["plan"])


def test_hiding_another_attribute_leaves_the_bare_plan_permitted(pigeon, parsed):
    assert (
        permit(pigeon, parsed({"metrics": ["accounts"], "by": ["plan"]}), hidden("account.region"))
        is None
    )


def test_the_hidden_name_fix_asks_without_the_names(pigeon, parsed):
    """ "Ask without <names>.", <names> the hidden names the call wrote."""
    out = permit(pigeon, parsed({"metrics": ["sms_cost", "emails_sent"]}), hidden("sms_cost"))
    assert out.fix == "Ask without sms_cost."


def test_hiding_a_measure_hides_the_metric_built_from_it(pigeon, parsed):
    out = permit(
        pigeon, parsed({"metrics": ["delivery_rate"]}), hidden("emails_delivered", "emails_sent")
    )
    assert summary(out) == ("hidden_name", None, ["delivery_rate"])


# (the one name hidden, the metric the call names), on Pigeon with three more metrics (conftest.py)
READS = [
    ("emails_delivered", "delivery_rate"),  # a metric over a hidden measure
    ("emails_sent", "delivery_rate"),
    ("credit_balance", "avg_account_balance"),
    ("credit_balance", "avg_daily_balance"),
    ("emails_sent", "delivery_rate_change"),  # a metric over a metric over a hidden measure
    ("emails_delivered", "delivery_rate_change"),
    ("delivery_rate", "delivery_rate_change"),  # a metric over a hidden metric
    ("account.region", "eu_emails"),  # a metric whose where reads a hidden attribute
    ("sms_sent", "emails_from_sms_accounts"),  # a metric whose for entry reads a hidden measure
    ("account", "avg_account_balance"),  # a hidden entity after per
    ("account", "emails_from_sms_accounts"),  # a hidden entity in a for entry
]


@pytest.mark.parametrize("hide, metric", READS, ids=[f"{h} hides {m}" for h, m in READS])
def test_a_metric_that_reads_a_hidden_name_is_refused_under_its_own_name(
    pigeon_reading_metrics, parsed, hide, metric
):
    """Names hold the metric as the call wrote it, never the name that hid it."""
    out = permit(pigeon_reading_metrics, parsed({"metrics": [metric]}), hidden(hide))
    assert isinstance(out, NotPermitted)
    assert summary(out) == ("hidden_name", None, [metric])
    assert out.fix == f"Ask without {metric}."


@pytest.mark.parametrize(
    "hide, metric",
    [
        ("sms_cost", "delivery_rate"),
        ("credit_balance", "delivery_rate"),
        ("account.region", "delivery_rate"),
        ("emails_delivered", "avg_account_balance"),
        ("emails_delivered", "eu_emails"),
        ("sms_cost", "delivery_rate_change"),
        ("credit_balance", "emails_from_sms_accounts"),
        ("user.country", "eu_emails"),
        ("campaign", "avg_account_balance"),
    ],
    ids=lambda v: v,
)
def test_a_metric_that_reads_nothing_hidden_is_permitted(
    pigeon_reading_metrics, parsed, hide, metric
):
    assert permit(pigeon_reading_metrics, parsed({"metrics": [metric]}), hidden(hide)) is None


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["delivery_rate"]},
        {"metrics": ["sms_sent", "delivery_rate_change"]},
        {"metrics": [{"double_rate": "delivery_rate * 2"}]},
    ],
    ids=["by_its_name", "beside_another_measure", "inside_a_composition"],
)
def test_a_metric_hidden_by_what_it_reads_is_refused_exactly_as_one_named_in_hidden_names(
    pigeon_reading_metrics, parsed, call
):
    """ "A hidden metric is treated exactly as a name listed in hidden_names"."""
    by_reading = permit(pigeon_reading_metrics, parsed(call), hidden("emails_delivered"))
    by_name = permit(
        pigeon_reading_metrics,
        parsed(call),
        hidden("emails_delivered", "delivery_rate", "delivery_rate_change"),
    )
    assert isinstance(by_reading, NotPermitted) and by_reading.cause == "hidden_name"
    assert by_reading == by_name


def test_a_metric_that_reads_a_hidden_name_inside_a_composition_is_named_not_what_hid_it(
    pigeon, parsed
):
    out = permit(
        pigeon, parsed({"metrics": [{"double_rate": "delivery_rate * 2"}]}), hidden("emails_sent")
    )
    assert summary(out) == ("hidden_name", None, ["delivery_rate"])


def test_a_metric_that_reads_a_hidden_name_is_listed_among_the_hidden_names_in_call_order(
    pigeon, parsed
):
    out = permit(
        pigeon,
        parsed({"metrics": ["sms_sent", "delivery_rate", "emails_sent", "sms_cost"]}),
        hidden("emails_sent", "sms_cost"),
    )
    assert summary(out) == ("hidden_name", None, ["delivery_rate", "emails_sent", "sms_cost"])


def test_a_metric_hidden_by_what_it_reads_wins_over_a_table_that_cannot_reach(pigeon, parsed):
    view = hidden(
        "emails_delivered",
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})},
    )
    out = permit(pigeon, parsed({"metrics": ["sms_sent", "delivery_rate"]}), view)
    assert summary(out) == ("hidden_name", None, ["delivery_rate"])


@pytest.mark.parametrize(
    "view",
    [CallerView(), hidden("sms_cost"), hidden("account.region", "credit_balance")],
    ids=["empty_view", "another_measure_hidden", "other_names_hidden"],
)
def test_a_metric_over_an_internal_helper_is_permitted(pigeon_internal_emails_sent, parsed, view):
    """ "An internal: true helper is unchanged: it is not hidden, only unlisted"."""
    assert permit(pigeon_internal_emails_sent, parsed({"metrics": ["delivery_rate"]}), view) is None


def test_a_hidden_name_the_package_does_not_define_is_ignored(pigeon, parsed):
    assert (
        permit(pigeon, parsed({"metrics": ["emails_sent"]}), hidden("revenue", "customer.tier"))
        is None
    )


def test_names_hold_only_hidden_names_the_call_wrote(pigeon, parsed):
    out = permit(
        pigeon,
        parsed({"metrics": ["sms_cost", "sms_sent"]}),
        hidden("sms_cost", "emails_delivered", "delivery_rate"),
    )
    assert summary(out) == ("hidden_name", None, ["sms_cost"])


def test_every_hidden_name_the_call_wrote_is_listed_in_call_order(pigeon, parsed):
    out = permit(
        pigeon,
        parsed({"metrics": ["sms_sent", "emails_sent", "sms_cost"]}),
        hidden("sms_cost", "sms_sent"),
    )
    assert summary(out) == ("hidden_name", None, ["sms_sent", "sms_cost"])


def test_a_hidden_name_wins_over_a_table_that_cannot_reach(pigeon, parsed):
    view = hidden(
        "emails_sent",
        row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})},
    )
    out = permit(pigeon, parsed({"metrics": ["sms_sent", "emails_sent"]}), view)
    assert summary(out) == ("hidden_name", None, ["emails_sent"])


def test_a_hidden_name_wins_over_no_single_way(pigeon_no_routes, parsed):
    view = hidden(
        "emails_delivered",
        row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})},
    )
    out = permit(pigeon_no_routes, parsed({"metrics": ["emails_sent", "emails_delivered"]}), view)
    assert summary(out) == ("hidden_name", None, ["emails_delivered"])


def test_a_hidden_name_is_refused_where_the_router_would_ask_back(pigeon_no_routes, parsed):
    """sending_accounts asks back without the routes line; permit needs no way."""
    out = permit(
        pigeon_no_routes, parsed({"metrics": ["sending_accounts"]}), hidden("sending_accounts")
    )
    assert summary(out) == ("hidden_name", None, ["sending_accounts"])


# ------------------------------------------------------------------ never raises, same answer twice


@pytest.mark.parametrize(
    "odd",
    [
        CallerView(row_conditions={"customer": RowCondition(where="x = :x", params={"x": 1})}),
        CallerView(row_conditions={"account": RowCondition(where="((( garbage", params={})}),
        CallerView(
            row_conditions={
                "accounts": RowCondition(where="region = :region", params={"region": "EU"})
            }
        ),
    ],
    ids=["unknown_entity", "unparsable_condition", "model_name_as_entity"],
)
def test_permit_does_not_raise_for_a_view_that_check_view_would_fault(pigeon, parsed, odd):
    out = permit(pigeon, parsed({"metrics": ["emails_sent"]}), odd)
    assert out is None or isinstance(out, NotPermitted)


def test_the_same_call_and_view_give_the_same_answer_twice(pigeon, parsed, user_view):
    call = parsed({"metrics": ["sms_sent", "emails_sent", "sms_cost"]})
    assert permit(pigeon, call, user_view) == permit(pigeon, call, user_view)


# ------------------------------------------------------------------ the same on every warehouse
# (the call, the view): two that `permit` refuses on DuckDB, a hidden name and a table that cannot reach, each
# under a row condition, which ClickHouse cannot bind; and two it permits
ON_EVERY_WAREHOUSE = [
    (
        "a_hidden_name",
        {"metrics": ["sms_cost"], "by": ["account"]},
        CallerView(
            hidden_names=frozenset({"sms_cost"}),
            row_conditions={
                "account": RowCondition(where="region = :region", params={"region": "EU"})
            },
        ),
    ),
    ("cannot_reach", {"metrics": ["sms_cost"]}, with_user_condition()),
    (
        "cannot_reach_beside_a_table_that_reaches",
        {"metrics": ["emails_sent", "sms_sent"]},
        with_user_condition(),
    ),
    ("permitted", {"metrics": ["emails_sent"], "by": ["account.plan"]}, with_user_condition()),
    ("permitted_with_no_condition", {"metrics": ["sms_cost"]}, hidden("delivery_rate")),
]


@pytest.mark.parametrize(
    "warehouse", ["pigeon_postgres", "pigeon_clickhouse"], ids=["postgres", "clickhouse"]
)
@pytest.mark.parametrize(
    "call, view",
    [row[1:] for row in ON_EVERY_WAREHOUSE],
    ids=[row[0] for row in ON_EVERY_WAREHOUSE],
)
def test_permit_decides_the_same_on_every_warehouse(request, pigeon, parsed, warehouse, call, view):
    here = permit(request.getfixturevalue(warehouse), parsed(call), view)
    assert here == permit(pigeon, parsed(call), view)


def test_on_clickhouse_permit_refuses_what_it_refuses_on_duckdb_before_anything_is_bound(
    pigeon_clickhouse, parsed, user_view
):
    for name in ("sms_cost", "accounts", "credit_balance", "sms_sent"):
        assert summary(permit(pigeon_clickhouse, parsed({"metrics": [name]}), user_view)) == (
            "cannot_reach",
            "user",
            [name],
        )


def test_on_clickhouse_permit_does_not_refuse_a_row_condition_for_the_warehouse(
    pigeon_clickhouse, parsed, account_view, user_view
):
    # "`unsupported` is only for a call that would otherwise have run": that refusal is `bind_view`'s
    # (tests/unit/seam/test_bind_view.py), and a call that may go on is permitted here
    assert (
        permit(
            pigeon_clickhouse, parsed({"metrics": ["sms_sent"], "by": ["account"]}), account_view
        )
        is None
    )
    assert permit(pigeon_clickhouse, parsed({"metrics": ["emails_sent"]}), user_view) is None
