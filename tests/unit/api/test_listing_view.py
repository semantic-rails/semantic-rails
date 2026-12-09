import pytest

from semantic_rails import CallerView, RowCondition, query


@pytest.mark.parametrize(
    ("call", "hidden", "written"),
    [
        ({"by": ["account.plan"], "order": ["sms_cost desc"]}, "sms_cost", "sms_cost"),
        ({"by": ["account.plan"], "order": ["delivery_rate"]}, "emails_sent", "delivery_rate"),
        ({"by": ["account.plan"], "order": ["owner.country"]}, "user.country", "owner.country"),
        ({"by": ["user"], "for": ["user with users > 0"]}, "users", "users"),
    ],
)
def test_listing_checks_its_unprojected_inputs_against_the_callers_view(pkg, call, hidden, written):
    view = CallerView(hidden_names=frozenset({hidden}))
    result = query(pkg, call, caller_view=view, dry_run=True)
    assert (result.reason, result.not_permitted.cause) == ("not_permitted", "hidden_name")
    assert result.not_permitted.names == [written]
    assert result.rows is None and result.sql is None


def test_ordering_by_a_measure_checks_its_row_scope_and_records_its_reads(pkg):
    call = {"by": ["account.plan"], "order": ["sms_cost desc"]}
    region = RowCondition(where="region = :r", params={"r": "EU"})
    allowed = query(
        pkg, call, caller_view=CallerView(row_conditions={"account": region}), dry_run=True
    )
    assert allowed.verdict == "defined", allowed.message
    assert [column.name for column in allowed.columns] == ["account.plan"]
    assert allowed.caller_view.row_conditions_applied == ["account"]
    assert "cost_usd" in allowed.tables_read["pigeon.sms_sends"]

    country = RowCondition(where="country = :c", params={"c": "US"})
    denied = query(
        pkg, call, caller_view=CallerView(row_conditions={"user": country}), dry_run=True
    )
    assert (denied.reason, denied.not_permitted.cause) == ("not_permitted", "cannot_reach")
    assert denied.not_permitted.names == ["sms_cost", "account.plan"]
    assert denied.sql is None

    # The sort measure can reach the caller's users, but the account listing cannot.
    listing_denied = query(
        pkg,
        {**call, "order": ["emails_sent"]},
        caller_view=CallerView(row_conditions={"user": country}),
        dry_run=True,
    )
    assert listing_denied.not_permitted.cause == "cannot_reach"
    assert listing_denied.not_permitted.names == ["account.plan"]


def test_internal_measure_and_unknown_sort_key_refuse_without_a_statement(
    pkg_with_internal_emails_sent,
):
    for name, verdict in (("emails_sent", "not_available"), ("unknown_sort", "invalid_request")):
        result = query(
            pkg_with_internal_emails_sent, {"by": ["account.plan"], "order": [name]}, dry_run=True
        )
        assert result.verdict == verdict and result.sql is None
        if name == "emails_sent":
            assert result.reason == "not_defined"


def test_a_sort_only_snapshot_metric_refused_by_its_clock_names_the_requested_metric(pkg):
    name = "avg_account_balance"
    call = {"by": ["account.plan"], "order": [name]}
    view = CallerView(hidden_names=frozenset({"balance_date"}))
    result = query(pkg, call, caller_view=view, dry_run=True)
    assert (result.reason, result.not_permitted.cause) == ("not_permitted", "hidden_name")
    assert result.not_permitted.names == [name]


def test_ordering_by_a_metric_with_a_cohort_reports_its_governed_filter(pkg_with_reading_metrics):
    name = "emails_from_sms_accounts"
    region = RowCondition(where="region = :r", params={"r": "EU"})
    view = CallerView(row_conditions={"account": region})
    base = {"by": ["account.plan"], "order": [name]}
    full = query(
        pkg_with_reading_metrics, {**base, "metrics": [name]}, caller_view=view, dry_run=True
    )
    sorted_only = query(pkg_with_reading_metrics, base, caller_view=view, dry_run=True)
    assert full.verdict == sorted_only.verdict == "defined", (full.message, sorted_only.message)
    assert full.for_ and full.for_ == sorted_only.for_
