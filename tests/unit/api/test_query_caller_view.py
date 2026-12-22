"""The public API: `query` with a caller's view, and withholding.

Rules held:
- A hidden name, alone or inside a composed column, gives `not_available`, `not_permitted`, cause
  `hidden_name`, entity null, `names` as the call wrote them. A hidden name the package does not
  define is ignored. A hidden name is never offered in `closest`.
- Hiding a name hides every metric that reads it, at any depth: a call that names such a metric is
  refused the same way, `names` holding the metric as the call wrote it and never the name that hid
  it; the reply is the one the call would get had the metric itself been listed in `hidden_names`;
  the metric is left out of `closest`. A metric that reads nothing hidden still answers. An
  `internal: true` helper is unchanged: a metric that reads it answers, and a call that names the
  helper is `not_defined`.
- Under a condition on user, every Pigeon measure whose table cannot reach user is refused, cause
  `cannot_reach`, entity `user`; a table read only for an attribute of visible rows does not refuse.
  Under a condition on account nothing is refused.
- `shared: true` only tightens: a shared table that cannot reach the filtered entity answers when
  the view accepts shared, and is refused `cannot_reach` with `shared="none"`.
- With no `routes` line, a condition on account cannot follow the email sends' two ways: cause
  `no_single_way`, entity `account`.
- `caller_view` echoes `row_conditions_applied` (sorted) and `sees_sql`; null with no view, and
  `{"row_conditions_applied": [], "sees_sql": true}` with an empty view.
- With `sees_sql=False` the table-naming fields (`sql`, `sql_also`, `tables_read`,
  `physical_lineage`, every `routing[].to_set_one`) are null with `withheld_from_caller`, whatever
  the verdict, a refusal that built no SQL included, so the reply tells such a caller nothing about
  whether SQL was built.
- `invalid_request` wins over `not_permitted`, which wins over the other `not_available` reasons.
- A row condition on a warehouse whose adapter cannot bind parameters is `not_available`,
  `unsupported`, refused before any statement is built, so nothing is compiled. PostgreSQL binds: a
  row condition answers there as on DuckDB, and the fail-closed refusal there is `not_permitted`.
- The order of the seam's checks is the same on every warehouse: the view is checked, then what the
  call may see is decided, then the view is bound. So on BigQuery, under a row condition, a fault
  in the view is `invalid_request`, a hidden name and a table that cannot reach the filtered entity
  are `not_permitted` as on DuckDB, and `unsupported` is only for a call that would otherwise have
  run.
- A condition's value binds by its own Python type: a string, an integer, a boolean, a `uuid.UUID`,
  or a list of one of them; a float, a `Decimal`, a date, a list of mixed types is a fault of the
  view at `caller_view.row_conditions.<entity>.params.<name>`. No value is in the reply."""

from __future__ import annotations

import json
import re
import uuid

import pytest

from semantic_rails import CallerView, RowCondition, query

WINDOW = {"from": "2026-01", "to": "2026-03", "now": "2026-07-01T00:00:00Z"}
ON_USER = CallerView(
    row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
)
ON_ACCOUNT = CallerView(
    row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})}
)
WITHHELD = ("sql", "sql_also", "tables_read", "physical_lineage")


def _dry(pkg, call, view):
    return query(pkg, call, caller_view=view, dry_run=True).model_dump(mode="json")


# ---------------------------------------------------------------- faults in the view itself
VIEW_FAULTS = [
    (
        "entity_not_in_graph",
        {"store": RowCondition(where="region = :region", params={"region": "West"})},
        "caller_view.row_conditions.store",
    ),
    (
        "reads_something_not_an_attribute",
        {"account": RowCondition(where="balance_usd = :b", params={"b": 1})},
        "caller_view.row_conditions.account.where",
    ),
    (
        "literal_value",
        {"account": RowCondition(where="region = 'EU'", params={})},
        "caller_view.row_conditions.account.where",
    ),
    (
        "not_in_the_grammar",
        {"account": RowCondition(where="region === :region", params={"region": "EU"})},
        "caller_view.row_conditions.account.where",
    ),
    (
        "parameter_used_and_not_passed",
        {"account": RowCondition(where="region = :region", params={})},
        "caller_view.row_conditions.account.params.region",
    ),
    (
        "parameter_passed_and_not_used",
        {"account": RowCondition(where="region = :region", params={"region": "EU", "spare": "x"})},
        "caller_view.row_conditions.account.params.spare",
    ),
    (
        "empty_list",
        {"account": RowCondition(where="region = :region", params={"region": []})},
        "caller_view.row_conditions.account.params.region",
    ),
    (
        "value_that_cannot_bind",
        {"account": RowCondition(where="region = :region", params={"region": 1.5})},
        "caller_view.row_conditions.account.params.region",
    ),
    (
        "list_of_mixed_types",
        {"account": RowCondition(where="region = :region", params={"region": ["EU", 7]})},
        "caller_view.row_conditions.account.params.region",
    ),
]


@pytest.mark.parametrize(
    "conditions, at", [(c, a) for _, c, a in VIEW_FAULTS], ids=[i for i, _, _ in VIEW_FAULTS]
)
def test_a_fault_in_the_view_is_invalid_request_under_caller_view(pkg, conditions, at):
    out = _dry(
        pkg, {"metrics": ["emails_sent"], "time": WINDOW}, CallerView(row_conditions=conditions)
    )
    assert out["verdict"] == "invalid_request"
    assert at in [e["at"] for e in out["errors"]]
    for e in out["errors"]:
        assert e["at"].startswith("caller_view.") and e["fix"]


def test_every_fault_in_the_view_is_listed(pkg):
    view = CallerView(
        row_conditions={
            "store": RowCondition(where="region = :region", params={"region": "West"}),
            "account": RowCondition(where="region = :region", params={}),
        }
    )
    ats = [e["at"] for e in _dry(pkg, {"metrics": ["emails_sent"], "time": WINDOW}, view)["errors"]]
    assert "caller_view.row_conditions.store" in ats
    assert "caller_view.row_conditions.account.params.region" in ats


# ---------------------------------------------------------------- hidden names
@pytest.mark.parametrize(
    "metrics, names",
    [
        (["sms_cost"], ["sms_cost"]),
        ([{"cost_per_sms": "sms_cost / sms_sent"}], ["sms_cost"]),
    ],
    ids=["by_its_name", "inside_a_composed_column"],
)
def test_a_hidden_name_is_not_permitted_with_cause_hidden_name(pkg, metrics, names):
    out = _dry(
        pkg, {"metrics": metrics, "time": WINDOW}, CallerView(hidden_names=frozenset({"sms_cost"}))
    )
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "hidden_name",
        "entity": None,
        "names": names,
    }
    assert out["not_permitted"]["fix"]
    assert out["rows"] is None


@pytest.mark.parametrize("hide", ["account.plan", "account"])
@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["accounts"], "by": ["plan"]},
        {"metrics": ["accounts"], "where": ["plan = 'pro'"]},
    ],
    ids=["by", "where"],
)
def test_the_bare_spelling_of_a_hidden_attribute_is_not_permitted(pkg, hide, call):
    out = _dry(pkg, call, CallerView(hidden_names=frozenset({hide})))
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "hidden_name",
        "entity": None,
        "names": ["plan"],
    }
    assert out["rows"] is None


def test_a_hidden_name_is_never_offered_as_a_closest_name(pkg):
    out = _dry(
        pkg,
        {"metrics": ["emails_sen"], "time": WINDOW},
        CallerView(hidden_names=frozenset({"emails_sent"})),
    )
    assert (out["verdict"], out["reason"]) == ("not_available", "not_defined")
    assert "emails_sent" not in [c["name"] for c in out["closest"]]


def test_a_hidden_attribute_in_by_is_not_permitted(pkg):
    out = _dry(
        pkg,
        {"metrics": ["emails_sent"], "by": ["account.region"], "time": WINDOW},
        CallerView(hidden_names=frozenset({"account.region"})),
    )
    assert (out["verdict"], out["reason"], out["not_permitted"]["cause"]) == (
        "not_available",
        "not_permitted",
        "hidden_name",
    )
    assert out["not_permitted"]["names"] == ["account.region"]


# ---------------------------------------------------------------- a hidden name hides what reads it
GRAIN = {"from": "2026-01", "to": "2026-03", "grain": "month", "now": "2026-07-01T00:00:00Z"}

# (the one name hidden, the metric the call names): on Pigeon with three more metrics (conftest.py)
READS = [
    ("emails_delivered", "delivery_rate"),  # a metric over a hidden measure
    ("emails_sent", "delivery_rate"),
    ("credit_balance", "avg_account_balance"),
    ("emails_sent", "delivery_rate_change"),  # a metric over a metric over a hidden measure
    ("delivery_rate", "delivery_rate_change"),  # a metric over a hidden metric
    ("account.region", "eu_emails"),  # a metric whose where reads a hidden attribute
    ("sms_sent", "emails_from_sms_accounts"),  # a metric whose for entry reads a hidden measure
    ("account", "avg_account_balance"),  # a hidden entity after per
    ("account", "emails_from_sms_accounts"),  # a hidden entity in a for entry
]


def _hide(*names: str) -> CallerView:
    return CallerView(hidden_names=frozenset(names))


def _names(name: str, text: str) -> bool:
    """The name on its own, not inside a longer name (account inside avg_account_balance) and not as a
    step of a chain (account inside account.region)."""
    return (
        re.search(rf"(?<![A-Za-z0-9_.]){re.escape(name)}(?![A-Za-z0-9_]|\.[A-Za-z0-9_])", text)
        is not None
    )


@pytest.mark.parametrize("hidden, metric", READS, ids=[f"{h} hides {m}" for h, m in READS])
def test_a_metric_that_reads_a_hidden_name_is_not_permitted_under_its_own_name(
    pkg_with_reading_metrics, hidden, metric
):
    out = _dry(pkg_with_reading_metrics, {"metrics": [metric], "time": GRAIN}, _hide(hidden))
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "hidden_name",
        "entity": None,
        "names": [metric],
    }
    assert (out["rows"], out["sql"]) == (None, None)
    # "never the name that hid it": not in names, not in the fix, not in the sentence
    assert out["not_permitted"]["fix"]
    for text in (out["not_permitted"]["fix"], out["message"]):
        assert not _names(hidden, text), text


def test_the_reply_about_a_metric_hidden_by_what_it_reads_names_the_hidden_name_nowhere(pkg):
    # "A refusal never names ... a hidden name the call did not write"
    out = _dry(pkg, {"metrics": ["delivery_rate"], "time": GRAIN}, _hide("emails_delivered"))
    assert out["not_permitted"]["names"] == ["delivery_rate"]
    assert "emails_delivered" not in json.dumps(out)


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["delivery_rate"], "time": GRAIN},
        {"metrics": ["delivery_rate_change", "sms_sent"], "time": GRAIN},
        {"metrics": [{"double_rate": "delivery_rate * 2"}], "time": GRAIN},
    ],
    ids=["by_its_name", "beside_another_measure", "inside_a_composed_column"],
)
def test_a_metric_hidden_by_what_it_reads_is_refused_exactly_as_if_it_were_named_in_hidden_names(
    pkg_with_reading_metrics, call
):
    # "A hidden metric is treated exactly as a name listed in hidden_names"
    by_reading = _dry(pkg_with_reading_metrics, call, _hide("emails_delivered"))
    by_name = _dry(
        pkg_with_reading_metrics,
        call,
        _hide("emails_delivered", "delivery_rate", "delivery_rate_change"),
    )
    assert by_reading["not_permitted"]["cause"] == "hidden_name"
    assert by_reading == by_name


def test_every_hidden_name_the_call_wrote_is_listed_in_call_order_a_metric_that_reads_one_included(
    pkg,
):
    out = _dry(
        pkg,
        {"metrics": ["sms_sent", "delivery_rate", "emails_sent"], "time": GRAIN},
        _hide("emails_sent"),
    )
    assert out["not_permitted"]["names"] == ["delivery_rate", "emails_sent"]


def test_a_metric_that_reads_a_hidden_name_inside_a_composed_column_is_named_not_what_hid_it(pkg):
    out = _dry(
        pkg,
        {"metrics": [{"double_rate": "delivery_rate * 2"}], "time": GRAIN},
        _hide("emails_sent"),
    )
    assert (out["reason"], out["not_permitted"]["cause"], out["not_permitted"]["names"]) == (
        "not_permitted",
        "hidden_name",
        ["delivery_rate"],
    )


@pytest.mark.parametrize(
    "hidden, metric",
    [
        ("sms_cost", "delivery_rate"),
        ("credit_balance", "delivery_rate"),
        ("account.region", "delivery_rate"),
        ("emails_delivered", "avg_account_balance"),
        ("emails_delivered", "eu_emails"),
        ("sms_cost", "delivery_rate_change"),
        ("credit_balance", "emails_from_sms_accounts"),
    ],
    ids=lambda v: v,
)
def test_a_metric_that_reads_nothing_hidden_still_answers(pkg_with_reading_metrics, hidden, metric):
    out = _dry(pkg_with_reading_metrics, {"metrics": [metric], "time": GRAIN}, _hide(hidden))
    assert out["verdict"] == "defined"
    assert out["not_permitted"] is None


def test_a_metric_that_reads_a_hidden_name_is_never_offered_as_a_closest_name(pkg):
    out = _dry(pkg, {"metrics": ["delivery_rat"], "time": GRAIN}, _hide("emails_sent"))
    assert (out["verdict"], out["reason"]) == ("not_available", "not_defined")
    offered = [c["name"] for c in out["closest"]]
    assert "delivery_rate" not in offered and "emails_sent" not in offered


@pytest.mark.parametrize(
    "view", [None, CallerView(), _hide("sms_cost")], ids=["no_view", "empty_view", "other_hidden"]
)
def test_a_metric_over_an_internal_helper_still_answers(pkg_with_internal_emails_sent, view):
    # "An internal: true helper is unchanged: it is not hidden, only unlisted"
    out = _dry(pkg_with_internal_emails_sent, {"metrics": ["delivery_rate"], "time": GRAIN}, view)
    assert out["verdict"] == "defined"


def test_a_call_that_names_an_internal_helper_is_not_defined_not_not_permitted(
    pkg_with_internal_emails_sent,
):
    # not_defined is "a name [that] has no definition in the package, or names an internal: true
    # helper"; a view that hides other names does not turn that into hidden_name
    out = _dry(
        pkg_with_internal_emails_sent,
        {"metrics": ["emails_sent"], "time": GRAIN},
        _hide("sms_cost"),
    )
    assert (out["verdict"], out["reason"], out["not_permitted"]) == (
        "not_available",
        "not_defined",
        None,
    )


# ---------------------------------------------------------------- the fail-closed rule
@pytest.mark.parametrize("measure", ["sms_cost", "accounts", "credit_balance", "sms_sent"])
def test_a_measure_whose_table_cannot_reach_the_filtered_user_is_refused(pkg, measure):
    out = _dry(pkg, {"metrics": [measure], "time": WINDOW}, ON_USER)
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "cannot_reach",
        "entity": "user",
        "names": [measure],
    }
    assert (out["rows"], out["sql"]) == (None, None)


@pytest.mark.parametrize("measure", ["emails_sent", "users"])
def test_a_measure_whose_table_reaches_the_filtered_user_answers_with_the_condition_applied(
    pkg, measure
):
    out = _dry(pkg, {"metrics": [measure], "time": WINDOW}, ON_USER)
    assert out["verdict"] == "defined"
    assert out["caller_view"] == {"row_conditions_applied": ["user"], "sees_sql": True}


def test_a_table_read_only_for_an_attribute_of_visible_rows_does_not_refuse(pkg):
    out = _dry(pkg, {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}, ON_USER)
    assert out["verdict"] == "defined"
    assert out["caller_view"]["row_conditions_applied"] == ["user"]


@pytest.mark.parametrize(
    "measure", ["accounts", "sms_cost", "emails_sent", "credit_balance", "users"]
)
def test_under_a_condition_on_account_every_pigeon_table_reaches_it(pkg, measure):
    out = _dry(pkg, {"metrics": [measure], "time": WINDOW}, ON_ACCOUNT)
    assert out["verdict"] == "defined"
    assert out["caller_view"] == {"row_conditions_applied": ["account"], "sees_sql": True}


def test_the_refusal_names_no_condition_value(pkg):
    out = _dry(
        pkg,
        {"metrics": ["sms_cost"], "time": WINDOW},
        CallerView(
            row_conditions={
                "user": RowCondition(
                    where="country = :country", params={"country": "Atlantis-7c1e"}
                )
            }
        ),
    )
    assert out["reason"] == "not_permitted"
    assert "Atlantis-7c1e" not in str(out)


@pytest.mark.parametrize("shared, verdict", [("accept", "defined"), ("none", "not_available")])
def test_shared_true_only_tightens(pkg_with_shared_sms_sends, shared, verdict):
    view = CallerView(row_conditions=ON_USER.row_conditions, shared=shared)
    out = _dry(pkg_with_shared_sms_sends, {"metrics": ["sms_sent"], "time": WINDOW}, view)
    assert out["verdict"] == verdict
    if verdict == "not_available":
        assert out["reason"] == "not_permitted"
        assert (out["not_permitted"]["cause"], out["not_permitted"]["entity"]) == (
            "cannot_reach",
            "user",
        )


def test_a_shared_table_is_not_marked_as_restricted_by_the_condition(pkg_with_shared_sms_sends):
    view = CallerView(row_conditions=ON_USER.row_conditions)
    out = _dry(pkg_with_shared_sms_sends, {"metrics": ["sms_sent"], "time": WINDOW}, view)
    assert out["caller_view"] == {"row_conditions_applied": [], "sees_sql": True}


def test_two_ways_and_no_routes_line_cannot_carry_a_condition(pkg_without_routes):
    out = _dry(pkg_without_routes, {"metrics": ["emails_sent"], "time": WINDOW}, ON_ACCOUNT)
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "no_single_way",
        "entity": "account",
        "names": ["emails_sent"],
    }


# ---------------------------------------------------------------- the echo
def test_with_no_view_the_echo_is_null(pkg):
    assert (
        query(pkg, {"metrics": ["emails_sent"], "time": WINDOW}, dry_run=True).caller_view is None
    )


def test_an_empty_view_is_echoed_with_nothing_applied(pkg):
    out = _dry(pkg, {"metrics": ["emails_sent"], "time": WINDOW}, CallerView())
    assert out["caller_view"] == {"row_conditions_applied": [], "sees_sql": True}
    assert out["verdict"] == "defined"


def test_an_empty_view_changes_nothing_but_the_echo(pkg):
    call = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}
    with_view = _dry(pkg, call, CallerView())
    without = query(pkg, call, dry_run=True).model_dump(mode="json")
    with_view.pop("caller_view"), without.pop("caller_view")
    assert with_view == without


# ---------------------------------------------------------------- withholding
def test_a_caller_who_may_not_see_sql_gets_the_table_naming_fields_null_and_withheld(pkg):
    out = _dry(
        pkg,
        {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW},
        CallerView(sees_sql=False),
    )
    assert out["verdict"] == "defined"
    for field in WITHHELD:
        assert out[field] is None, field
        assert out["null_reasons"][field] == "withheld_from_caller", field
    assert all(r["to_set_one"] is None for r in out["routing"])
    assert out["caller_view"] == {"row_conditions_applied": [], "sees_sql": False}


def test_the_ready_made_routes_line_is_withheld_from_a_caller_who_may_not_see_sql(pkg):
    out = _dry(pkg, {"metrics": ["accounts"], "by": ["user.country"]}, CallerView(sees_sql=False))
    assert (out["verdict"], out["reason"]) == ("not_available", "no_route")
    assert [r["to_set_one"] for r in out["routing"]] == [None]
    assert out["null_reasons"]["routing[].to_set_one"] == "withheld_from_caller"


def test_a_withheld_reply_names_no_table_outside_the_six_fields(pkg):
    out = _dry(
        pkg,
        {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW},
        CallerView(sees_sql=False),
    )
    for table in ("pigeon.", "email_sends", "sms_sends", "credit_balances_daily", "campaigns"):
        assert table not in str(out), table


# "With sees_sql false, the six table-naming fields are null and each is listed in null_reasons as
# withheld_from_caller, whatever the verdict, a refusal included. One rule for the withheld caller,
# so the reply tells it nothing about whether SQL was built."
NO_SQL = CallerView(sees_sql=False)
SIX_PATHS = {
    "sql",
    "sql_also",
    "tables_read",
    "physical_lineage",
    "routing[].to_set_one",
    "warehouse_error.message",
}
ANSWERED_61 = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}

# (id, the package fixture, the call, the view, the verdict and reason): replies that built no SQL
REFUSED_WITHOUT_SQL = [
    (
        "hidden_name",
        "pkg",
        {"metrics": ["sms_cost"], "time": WINDOW},
        CallerView(hidden_names=frozenset({"sms_cost"}), sees_sql=False),
        ("not_available", "not_permitted"),
    ),
    (
        "cannot_reach",
        "pkg",
        {"metrics": ["sms_cost"], "time": WINDOW},
        CallerView(row_conditions=ON_USER.row_conditions, sees_sql=False),
        ("not_available", "not_permitted"),
    ),
    (
        "no_route",
        "pkg",
        {"metrics": ["accounts"], "by": ["user.country"]},
        NO_SQL,
        ("not_available", "no_route"),
    ),
    (
        "not_defined",
        "pkg",
        {"metrics": ["hours_to_first_email"]},
        NO_SQL,
        ("not_available", "not_defined"),
    ),
    (
        "forbidden_by_rule",
        "pkg",
        {"metrics": [{"s": "sum(credit_balance)"}], "time": WINDOW},
        NO_SQL,
        ("not_available", "forbidden_by_rule"),
    ),
    (
        "more_than_one_meaning",
        "pkg_without_routes",
        ANSWERED_61,
        NO_SQL,
        ("more_than_one_meaning", None),
    ),
    (
        "invalid_request",
        "pkg",
        {"metrics": ["emails_sent"], "limit": 0},
        NO_SQL,
        ("invalid_request", None),
    ),
    (
        "cannot_bind_on_bigquery",
        "pkg_on_bigquery",
        {"metrics": ["sms_sent"], "by": ["account"]},
        CallerView(row_conditions=ON_ACCOUNT.row_conditions, sees_sql=False),
        ("not_available", "unsupported"),
    ),
]
REFUSED_IDS = [r[0] for r in REFUSED_WITHOUT_SQL]


def _withheld(out: dict) -> set[str]:
    return {path for path, why in out["null_reasons"].items() if why == "withheld_from_caller"}


@pytest.mark.parametrize(
    "fixture, call, view, expected", [r[1:] for r in REFUSED_WITHOUT_SQL], ids=REFUSED_IDS
)
def test_with_sees_sql_false_a_refusal_holds_the_table_naming_fields_null_and_withheld(
    request, fixture, call, view, expected
):
    out = _dry(request.getfixturevalue(fixture), call, view)
    assert (out["verdict"], out["reason"]) == expected
    for field in WITHHELD:  # sql_also is null too, never the empty list a caller who sees SQL gets
        assert out[field] is None, field
        assert out["null_reasons"][field] == "withheld_from_caller", field
    assert all(r["to_set_one"] is None for r in out["routing"])
    assert out["caller_view"]["sees_sql"] is False


@pytest.fixture(scope="module")
def answered_without_sql(pkg):
    out = _dry(pkg, ANSWERED_61, NO_SQL)
    assert out["verdict"] == "defined"
    return out


def test_with_sees_sql_false_an_answer_lists_each_of_the_six_paths_as_withheld(
    answered_without_sql,
):
    # Read to the letter: "the six table-naming fields are null and each is listed", so the two
    # paths under routing[] and warehouse_error are listed whether or not the reply holds an entry
    # for them
    assert _withheld(answered_without_sql) == SIX_PATHS


@pytest.mark.parametrize(
    "fixture, call, view, expected", [r[1:] for r in REFUSED_WITHOUT_SQL], ids=REFUSED_IDS
)
def test_with_sees_sql_false_a_refusal_lists_the_same_six_withheld_paths_as_an_answer(
    request, answered_without_sql, fixture, call, view, expected
):
    # "... whatever the verdict, a refusal included ... so the reply tells it nothing about whether SQL was
    # built": what is listed as withheld is the same on a reply that built SQL and on one that built none
    refused = _dry(request.getfixturevalue(fixture), call, view)
    assert _withheld(refused) == _withheld(answered_without_sql) == SIX_PATHS


def test_with_sees_sql_false_a_refusal_names_no_table(pkg):
    out = _dry(pkg, {"metrics": ["accounts"], "by": ["user.country"]}, NO_SQL)
    assert out["reason"] == "no_route"
    for table in ("pigeon.", "email_sends", "sms_sends", "credit_balances_daily", "campaigns"):
        assert table not in str(out), table


# ---------------------------------------------------------------- which verdict wins
def test_invalid_request_wins_over_not_permitted(pkg):
    out = _dry(
        pkg,
        {"metrics": ["sms_cost"], "time": WINDOW, "limit": 0},
        CallerView(hidden_names=frozenset({"sms_cost"})),
    )
    assert out["verdict"] == "invalid_request"
    assert [e["at"] for e in out["errors"]] == ["limit"]


def test_not_permitted_wins_over_no_route(pkg):
    out = _dry(
        pkg,
        {"metrics": ["sms_cost"], "by": ["user"]},
        CallerView(hidden_names=frozenset({"sms_cost"})),
    )
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")


# ---------------------------------------------------------------- a warehouse that cannot bind parameters
# (`pkg_on_bigquery`, Pigeon on BigQuery, is conftest.py's: the tests of `values` use it too)
def test_a_row_condition_on_a_warehouse_that_cannot_bind_parameters_is_unsupported_and_builds_nothing(
    pkg_on_bigquery,
):
    # Refused by the seam's bind_view, before any statement is built
    out = _dry(pkg_on_bigquery, {"metrics": ["sms_sent"], "by": ["account"]}, ON_ACCOUNT)
    assert (out["verdict"], out["reason"]) == ("not_available", "unsupported")
    assert (out["sql"], out["sql_also"], out["rows"]) == (None, [], None)


def test_a_view_without_a_row_condition_is_not_refused_on_a_warehouse_that_cannot_bind(
    pkg_on_bigquery,
):
    # A view with hidden names only, or sees_sql false only, carries no row condition
    out = _dry(
        pkg_on_bigquery,
        {"metrics": ["sms_sent"], "by": ["account"]},
        CallerView(hidden_names=frozenset({"sms_cost"})),
    )
    assert out["reason"] != "unsupported"


# ---------------------------------------------------------------- the order of the seam's checks
# "The order of the seam's checks is fixed, and it is the same on every warehouse: the view is
# checked (`check_view`), then what the call may see is decided (`permit`: a hidden name, a table
# that cannot reach a filtered entity), then the view is bound (`bind_view`, where a warehouse that
# binds nothing is refused as `unsupported`). So a call that is `not_permitted` is `not_permitted`
# on BigQuery too; `unsupported` is only for a call that would otherwise have run."
FAULT_AND_CONDITION = CallerView(
    row_conditions={
        "store": RowCondition(
            where="region = :region", params={"region": "West"}
        ),  # no such entity
        "account": RowCondition(where="region = :region", params={"region": "EU"}),
    }
)  # a sound condition
HIDDEN_AND_CONDITION = CallerView(
    hidden_names=frozenset({"sms_cost"}), row_conditions=ON_ACCOUNT.row_conditions
)
BINDS_NOTHING = "pkg_on_bigquery"


@pytest.mark.parametrize("measure", ["sms_cost", "accounts", "credit_balance", "sms_sent"])
def test_on_bigquery_a_table_that_cannot_reach_the_filtered_entity_is_not_permitted_not_unsupported(
    pkg_on_bigquery, measure
):
    # Under a condition on user these four are cannot_reach; the view carries a row condition, which
    # BigQuery cannot bind, and the call is refused before the view is bound
    out = _dry(pkg_on_bigquery, {"metrics": [measure], "time": WINDOW}, ON_USER)
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "cannot_reach",
        "entity": "user",
        "names": [measure],
    }
    assert (out["rows"], out["sql"]) == (None, None)


def test_on_bigquery_a_hidden_name_under_a_row_condition_is_not_permitted_not_unsupported(
    pkg_on_bigquery,
):
    # the SMS table reaches account, so only the hidden name stops the call: `permit` comes before `bind_view`
    out = _dry(pkg_on_bigquery, {"metrics": ["sms_cost"], "by": ["account"]}, HIDDEN_AND_CONDITION)
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert {k: out["not_permitted"][k] for k in ("cause", "entity", "names")} == {
        "cause": "hidden_name",
        "entity": None,
        "names": ["sms_cost"],
    }


@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["sms_sent"], "by": ["account"]},  # would otherwise be refused as unsupported
        {"metrics": ["sms_cost"], "time": WINDOW},
    ],
    ids=["a_call_that_would_have_run", "any_call"],
)
def test_on_bigquery_a_fault_in_the_view_is_invalid_request_before_anything_about_binding(
    pkg_on_bigquery, call
):
    # "A faulty `CallerView` is `invalid_request` on every warehouse; it is checked before anything
    # about binding"
    out = _dry(pkg_on_bigquery, call, FAULT_AND_CONDITION)
    assert (out["verdict"], out["reason"]) == ("invalid_request", None)
    assert "caller_view.row_conditions.store" in [e["at"] for e in out["errors"]]


def test_on_bigquery_a_fault_in_the_view_wins_over_a_hidden_name(pkg_on_bigquery):
    view = CallerView(
        hidden_names=frozenset({"sms_cost"}), row_conditions=FAULT_AND_CONDITION.row_conditions
    )
    out = _dry(pkg_on_bigquery, {"metrics": ["sms_cost"], "time": WINDOW}, view)
    assert out["verdict"] == "invalid_request"
    assert out["not_permitted"] is None


# (the view, the call): each is answered on DuckDB, where the condition binds
WOULD_HAVE_RUN = [
    (ON_ACCOUNT, {"metrics": ["sms_sent"], "by": ["account"]}),
    (ON_ACCOUNT, {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}),
    (ON_USER, {"metrics": ["emails_sent"], "time": WINDOW}),
    (ON_USER, {"metrics": ["users"]}),
]


@pytest.mark.parametrize(
    "view, call",
    WOULD_HAVE_RUN,
    ids=["sms_by_account", "emails_by_plan", "emails_under_user", "users_under_user"],
)
def test_on_bigquery_unsupported_is_for_a_call_that_would_otherwise_have_run(
    pkg, pkg_on_bigquery, view, call
):
    # "`unsupported` is only for a call that would otherwise have run": the same view and call answer on DuckDB
    assert _dry(pkg, call, view)["verdict"] == "defined"
    out = _dry(pkg_on_bigquery, call, view)
    assert (out["verdict"], out["reason"], out["not_permitted"]) == (
        "not_available",
        "unsupported",
        None,
    )
    assert (out["sql"], out["rows"]) == (None, None)


# (the view, the call): each is refused on DuckDB before anything is bound
STOPPED_BEFORE_BINDING = [
    ("a_fault_in_the_view", FAULT_AND_CONDITION, {"metrics": ["sms_sent"], "by": ["account"]}),
    ("a_hidden_name", HIDDEN_AND_CONDITION, {"metrics": ["sms_cost"], "by": ["account"]}),
    (
        "a_hidden_metric",
        CallerView(hidden_names=frozenset({"emails_sent"}), row_conditions=ON_USER.row_conditions),
        {"metrics": ["delivery_rate"], "time": WINDOW},
    ),
    ("cannot_reach", ON_USER, {"metrics": ["sms_cost"], "time": WINDOW}),
    (
        "cannot_reach_beside_a_table_that_reaches",
        ON_USER,
        {"metrics": ["emails_sent", "sms_sent"], "time": WINDOW},
    ),
]


@pytest.mark.parametrize(
    "warehouse", ["pkg_on_postgres", BINDS_NOTHING], ids=["postgres", "bigquery"]
)
@pytest.mark.parametrize(
    "view, call",
    [r[1:] for r in STOPPED_BEFORE_BINDING],
    ids=[r[0] for r in STOPPED_BEFORE_BINDING],
)
def test_a_call_stopped_before_the_view_is_bound_gets_the_same_refusal_on_every_warehouse(
    request, pkg, warehouse, view, call
):
    # "it is the same on every warehouse": the verdict, the reason, the object and the places of the faults
    # are DuckDB's, where the view binds, on PostgreSQL, where it binds too, and on BigQuery, where it cannot
    here = _dry(request.getfixturevalue(warehouse), call, view)
    on_duckdb = _dry(pkg, call, view)
    assert on_duckdb["verdict"] in ("invalid_request", "not_available")
    assert on_duckdb["reason"] in (None, "not_permitted")
    for field in ("verdict", "reason", "not_permitted"):
        assert here[field] == on_duckdb[field], field
    assert [e["at"] for e in here["errors"]] == [e["at"] for e in on_duckdb["errors"]]


# ---------------------------------------------------------------- PostgreSQL binds parameters
# So a row condition runs on PostgreSQL and is compared there with plain SQL, like on DuckDB.
@pytest.mark.parametrize(
    "view, call, applied",
    [
        (ON_ACCOUNT, {"metrics": ["sms_sent"], "by": ["account"]}, ["account"]),
        (
            ON_ACCOUNT,
            {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW},
            ["account"],
        ),
        (ON_USER, {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}, ["user"]),
    ],
    ids=["account_key_only", "account_lookup", "user_lookup"],
)
def test_a_row_condition_on_postgresql_answers_as_it_does_on_duckdb(
    pkg, pkg_on_postgres, view, call, applied
):
    on_duckdb, on_postgres = _dry(pkg, call, view), _dry(pkg_on_postgres, call, view)
    assert (on_postgres["verdict"], on_postgres["reason"]) == ("defined", None)
    assert isinstance(on_postgres["sql"], str) and on_postgres["sql"]
    assert on_postgres["caller_view"] == {"row_conditions_applied": applied, "sees_sql": True}
    for field in ("verdict", "reason", "not_permitted", "caller_view", "tables_read"):
        assert on_postgres[field] == on_duckdb[field], field


@pytest.mark.parametrize("measure", ["sms_cost", "accounts", "credit_balance", "sms_sent"])
def test_on_postgresql_the_fail_closed_refusal_is_not_permitted_never_unsupported(
    pkg_on_postgres, measure
):
    out = _dry(pkg_on_postgres, {"metrics": [measure], "time": WINDOW}, ON_USER)
    assert (out["verdict"], out["reason"]) == ("not_available", "not_permitted")
    assert (out["not_permitted"]["cause"], out["not_permitted"]["entity"]) == (
        "cannot_reach",
        "user",
    )


# ---------------------------------------------------------------- a value binds by its own type
# "The slot type is the value's own Python type: bool gives boolean (tested before int), int gives
# integer, uuid.UUID gives uuid, str gives string"; a list gives one slot per item. Pigeon declares
# no boolean and no UUID attribute, and a package holds no column types, so the account key stands
# for the column: what is held here is that each such value binds on DuckDB and on PostgreSQL, and
# that no value is anywhere in the reply, its SQL included.
TENANT, OTHER_TENANT = (
    uuid.UUID("3f2b8c1e-7a4d-4e9b-9c0a-5d6e7f8a9b0c"),
    uuid.UUID("a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"),
)
TYPED_VALUES = [
    ("string", "region = :v", "Atlantis-7c1e"),
    ("integer", "account_id = :v", 918273645),
    ("boolean", "account_id = :v", True),
    ("uuid", "account_id = :v", TENANT),
    ("list_of_strings", "region = :v", ["Atlantis-7c1e", "Lemuria-9d2f"]),
    ("list_of_integers", "account_id = :v", [918273645, 918273646, 918273647]),
    ("list_of_uuids", "account_id = :v", [TENANT, OTHER_TENANT]),
]


@pytest.mark.parametrize("fixture", ["pkg", "pkg_on_postgres"], ids=["duckdb", "postgres"])
@pytest.mark.parametrize(
    "where, value", [t[1:] for t in TYPED_VALUES], ids=[t[0] for t in TYPED_VALUES]
)
def test_a_condition_value_binds_by_its_own_type_and_is_nowhere_in_the_reply(
    request, fixture, where, value
):
    view = CallerView(row_conditions={"account": RowCondition(where=where, params={"v": value})})
    out = _dry(request.getfixturevalue(fixture), {"metrics": ["sms_sent"], "by": ["account"]}, view)
    assert (out["verdict"], out["reason"]) == ("defined", None)
    assert out["caller_view"] == {"row_conditions_applied": ["account"], "sees_sql": True}
    assert isinstance(out["sql"], str) and out["sql"]
    reply = json.dumps(out)
    for item in value if isinstance(value, list) else [value]:
        if not isinstance(item, bool):  # "True" may stand in a reply for other reasons
            assert str(item) not in reply, item


# ---------------------------------------------------------------- a column in a formula
def test_a_hidden_attribute_in_a_formula_is_not_permitted_as_in_by(pkg):
    """`user.country` written with its entity is one of the call's names wherever it stands."""
    view = CallerView(hidden_names=frozenset(["user.country"]))
    grouped = _dry(pkg, {"metrics": ["emails_sent"], "by": ["user.country"]}, view)
    for formula in ("max(user.country)", "emails_sent / user.country", "(user.country)"):
        reply = _dry(pkg, {"metrics": [{"x": formula}]}, view)
        assert (reply["verdict"], reply["reason"]) == ("not_available", "not_permitted")
        for field in ("message", "not_permitted", "closest", "instead"):
            assert reply[field] == grouped[field]


@pytest.mark.parametrize("shape", ["avg({})", "avg(sms_sends.{})", "sms_sent / sms_sends.{}"])
def test_a_column_in_a_formula_is_read_against_the_names_the_view_shows(pkg, shape):
    """`cost_usd` is shown by `sms_cost` alone. A view without that measure replies as for a name
    nothing defines; the whole package replies with the measure to use."""
    view = CallerView(hidden_names=frozenset(["sms_cost"]), sees_sql=False)
    real, made_up = (
        _dry(pkg, {"metrics": [{"x": shape.format(name)}]}, view)
        for name in ("cost_usd", "zzzz_zzz")
    )
    assert (real["verdict"], real["reason"]) == ("not_available", "not_defined")
    text = json.dumps(real)
    assert "sms_cost" not in text and "column of" not in text and "raw" not in text
    assert real["message"].replace("cost_usd", "zzzz_zzz") == made_up["message"]
    assert real["instead"] == made_up["instead"]
    seen = _dry(pkg, {"metrics": [{"x": shape.format("cost_usd")}]}, None)
    assert seen["reason"] == "raw_column" and "sms_cost" in json.dumps(seen["closest"])
