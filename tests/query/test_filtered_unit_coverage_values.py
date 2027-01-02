"""Regression tests for metric unit inheritance, out-of-coverage empty: zero, entity values(),
DuckDB missing-table error text, and unit display in render_text."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import pytest

from semantic_rails import (
    CallerView,
    RowCondition,
    check_package,
    load_package,
    query,
    render_text,
    values,
)

GRAPH = """\
entities: [account, plan, subscription, owner_tag]
links:
  account -> plan: accounts
  subscription -> account: subscriptions
"""

MODELS = {
    "plans": """\
table: plans
keys: {plan_id: primary plan}
dimensions: [billing_cycle, label]
""",
    "accounts": """\
table: accounts
keys:
  account_id: primary account
  plan_id: foreign plan
  manager_id: foreign account as manager
dimensions: [tier, region]
measures:
  accounts: count()
""",
    "subscriptions": """\
table: subscriptions
keys:
  subscription_id: primary subscription
  account_id: foreign account
  plan_id: foreign plan
clocks: [started_on]
dimensions: [status]
measures:
  subscriptions: count()
  succeeded: count() where status = 'active'
  billed_all: sum(billed_usd) as usd
""",
    "fct_account_day": """\
table: fct_account_day
keys: {account_id: foreign account}
clocks: [snap_day]
snapshot: {of: account, every: snap_day}
measures:
  mrr_all: {is: last(mrr_usd) as usd, empty: zero}
  mrr_churned: {is: "last(churned_usd) as usd", empty: zero}
""",
}

METRICS = """\
mrr_paid: mrr_all where account.tier = 'paid'
mrr_paid_annual: mrr_paid where plan.billing_cycle = 'annual'
mrr_paid_eur: mrr_paid where account.tier = 'paid' as eur
arr_paid: 12 * mrr_paid as usd
arr_paid_unlabelled: 12 * mrr_paid
net_mrr: mrr_paid - mrr_churned
paid_mrr_share: mrr_paid / mrr_all
avg_paid_mrr: avg(mrr_paid per account)
billed_paid: billed_all where account.tier = 'paid'
rolling_billed_paid: rolling(billed_paid, 2 days)
success_rate: succeeded / subscriptions as percent
success_ratio: succeeded / subscriptions as ratio
success_raw: succeeded / subscriptions
"""

TABLES = {
    "plans": (
        [("plan_id", "text"), ("billing_cycle", "text"), ("label", "text")],
        [("free", "monthly", "Free"), ("pro", "annual", "Pro"), ("team", "monthly", "Team")],
    ),
    "accounts": (
        [
            ("account_id", "int"),
            ("plan_id", "text"),
            ("manager_id", "int?"),
            ("tier", "text"),
            ("region", "text"),
        ],
        [
            (1, "pro", None, "paid", "US"),
            (2, "team", 1, "paid", "EU"),
            (3, "free", 1, "free", "US"),
        ],
    ),
    "subscriptions": (
        [
            ("subscription_id", "int"),
            ("account_id", "int"),
            ("plan_id", "text"),
            ("started_on", "date"),
            ("status", "text"),
            ("billed_usd", "int"),
        ],
        [
            *[(i, 1, "pro", "2026-10-01", "active", 100) for i in range(1, 12)],
            (12, 2, "team", "2026-10-02", "canceled", 50),
        ],
    ),
    "fct_account_day": (
        [("account_id", "int"), ("snap_day", "date"), ("mrr_usd", "int"), ("churned_usd", "int")],
        [
            (1, "2026-10-03", 1000, 100),
            (2, "2026-10-03", 500, 50),
            (1, "2026-10-04", 1200, 200),
            (2, "2026-10-04", 600, 100),
            (3, "2026-10-04", 0, 0),
        ],
    ),
}


def _num(value):
    try:
        return Decimal(value) if isinstance(value, str) else value
    except InvalidOperation:
        return value


@pytest.fixture(scope="module")
def saas_pkg(verifier_warehouse):
    return verifier_warehouse.build(
        graph=GRAPH,
        models=MODELS,
        metrics=METRICS,
        tables=TABLES,
    )


# ---------------------------------------------------------------- 1. Filtered metric unit
def test_filtered_and_derived_metrics_inherit_base_unit(verifier_warehouse, saas_pkg):
    call = {
        "metrics": [
            "mrr_all",
            "mrr_paid",
            "mrr_paid_annual",
            "mrr_paid_eur",
            "arr_paid",
            "arr_paid_unlabelled",
            "net_mrr",
            "paid_mrr_share",
            "avg_paid_mrr",
        ],
        "time": {"from": "2026-10", "to": "2026-10", "now": "2026-12-31T00:00:00Z"},
    }
    expected_units = {
        "mrr_all": "usd",
        "mrr_paid": "usd",
        "mrr_paid_annual": "usd",
        "mrr_paid_eur": "eur",
        "arr_paid": "usd",
        "arr_paid_unlabelled": None,
        "net_mrr": "usd",
        "paid_mrr_share": None,
        "avg_paid_mrr": "usd",
    }
    for dry_run in (True, False):
        reply = query(saas_pkg, call, connection=verifier_warehouse.connection, dry_run=dry_run)
        assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
        units = {c.name: c.unit for c in reply.columns}
        assert units == expected_units

    # Executed values match plain SQL and render_text shows the inherited units in headers.
    reply = query(saas_pkg, call, connection=verifier_warehouse.connection)
    assert [_num(v) for v in reply.rows[0][:7]] == [1800, 1800, 1200, 1800, 21600, 21600, 1500]
    text = render_text(reply)
    assert "mrr_paid (usd)" in text
    assert "mrr_paid_annual (usd)" in text
    assert "mrr_paid_eur (eur)" in text
    assert "arr_paid (usd)" in text
    assert "net_mrr (usd)" in text
    assert "avg_paid_mrr (usd)" in text
    assert "paid_mrr_share (" not in text
    # Authored definition expression does not invent `as usd` when omitted from YAML.
    defs = {d.name: d.expr for d in reply.definitions_used}
    assert defs["mrr_paid"] == "mrr_all where account.tier = 'paid'"
    assert defs["mrr_paid_eur"] == "mrr_paid where account.tier = 'paid' as eur"

    # Rolling time function over a filtered metric also inherits the base unit.
    rolling = query(
        saas_pkg,
        {
            "metrics": ["rolling_billed_paid"],
            "time": {"from": "2026-10-01", "to": "2026-10-02", "grain": "day"},
        },
        connection=verifier_warehouse.connection,
    )
    assert rolling.verdict == "defined", (rolling.message, rolling.warehouse_error)
    assert rolling.columns[1].unit == "usd"
    assert "rolling_billed_paid (usd)" in render_text(rolling)


# ---------------------------------------------------------------- 2. Out-of-coverage empty: zero
def test_empty_zero_does_not_fabricate_zero_after_data_through_or_as_of(
    verifier_warehouse, saas_pkg
):
    dec = {"from": "2026-12", "to": "2026-12", "now": "2027-01-01T00:00:00Z"}
    reply = query(
        saas_pkg,
        {"metrics": ["mrr_all", "mrr_paid", "arr_paid"], "time": dec},
        connection=verifier_warehouse.connection,
    )
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
    assert reply.rows == [[None, None, None]]
    assert "The window lies after the data's last day (2026-10-04)" in render_text(reply)

    # Row-level security: a caller whose visible rows end earlier than the table's max day
    # must not see fabricated 0 after their own visible coverage.
    eu_only = CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "EU"})}
    )
    after_for_eu = query(
        saas_pkg,
        {"metrics": ["mrr_all"], "time": dec},
        caller_view=eu_only,
        connection=verifier_warehouse.connection,
    )
    assert after_for_eu.verdict == "defined", (after_for_eu.message, after_for_eu.warehouse_error)
    assert after_for_eu.rows == [[None]]

    # In-coverage empty filter still yields 0 under empty: zero.
    empty_in_cov = query(
        saas_pkg,
        {
            "metrics": ["mrr_all", "mrr_paid"],
            "where": ["account.region = 'APAC'"],
            "time": {"from": "2026-10", "to": "2026-10", "now": "2027-01-01T00:00:00Z"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_num(v) for v in row] for row in empty_in_cov.rows] == [[0, 0]]

    # Static as_of coverage: in-coverage empty window -> 0; window after as_of -> blank;
    # replay now clipping as_of -> blank past replay day.
    declared = verifier_warehouse.build(
        name="declared_empty",
        graph="entities: [account]",
        models={
            "fct": """\
table: fct_decl
as_of: 2026-10-06
keys: {account_id: foreign account}
clocks: [snap_day]
snapshot: {of: account, every: snap_day}
measures:
  mrr: {is: last(mrr_usd) as usd, empty: zero}
"""
        },
        tables={
            "fct_decl": (
                [("account_id", "int"), ("snap_day", "date"), ("mrr_usd", "int")],
                [(1, "2026-10-04", 100)],
            )
        },
    )
    in_decl = query(
        declared,
        {
            "metrics": ["mrr"],
            "time": {"from": "2026-10-05", "to": "2026-10-06", "now": "2026-10-10"},
        },
        connection=verifier_warehouse.connection,
    )
    assert [[_num(v) for v in row] for row in in_decl.rows] == [[0]]
    past_decl = query(
        declared,
        {
            "metrics": ["mrr"],
            "time": {"from": "2026-10-07", "to": "2026-10-31", "now": "2026-10-10"},
        },
        connection=verifier_warehouse.connection,
    )
    assert past_decl.rows == [[None]]
    clipped_by_now = query(
        declared,
        {
            "metrics": ["mrr"],
            "time": {"from": "2026-10-06", "to": "2026-10-06", "now": "2026-10-05"},
        },
        connection=verifier_warehouse.connection,
    )
    assert clipped_by_now.rows == [[None]]


# ---------------------------------------------------------------- 3. values() accepts entities
def test_values_accepts_entities_roles_and_entity_chains(verifier_warehouse, saas_pkg):
    # Matches query(by=["plan"]).
    by_plan = query(saas_pkg, {"by": ["plan"]}, connection=verifier_warehouse.connection)
    page = values(saas_pkg, "plan", connection=verifier_warehouse.connection)
    assert page.refusal is None and page.warehouse_error is None
    assert page.count_of == "plan"
    assert [v.value for v in page.values] == [row[0] for row in by_plan.rows]
    assert [v.count for v in page.values] == [1, 1, 1]
    assert page.total == 3

    # Search and paging work on entity names.
    searched = values(saas_pkg, "plan", search="pr", connection=verifier_warehouse.connection)
    assert [(v.value, v.count) for v in searched.values] == [("pro", 1)]
    paged = values(saas_pkg, "plan", limit=1, offset=1, connection=verifier_warehouse.connection)
    assert [(v.value, v.count) for v in paged.values] == [("pro", 1)]
    assert paged.total == 3

    # Bare role (`manager` on accounts) and chain ending in entity (`account.plan` is entity key).
    managers = values(saas_pkg, "manager", connection=verifier_warehouse.connection)
    assert managers.refusal is None and managers.warehouse_error is None
    assert managers.count_of == "account"
    assert [(v.value, v.count) for v in managers.values] == [(1, 2)]

    acct_plans = values(saas_pkg, "account.plan", connection=verifier_warehouse.connection)
    assert acct_plans.refusal is None and acct_plans.warehouse_error is None
    assert acct_plans.count_of == "account"
    assert [(v.value, v.count) for v in acct_plans.values] == [("free", 1), ("pro", 1), ("team", 1)]

    # Entity with no member table is refused cleanly.
    no_table = values(saas_pkg, "owner_tag", connection=verifier_warehouse.connection)
    assert no_table.refusal is not None and no_table.refusal.code == "not_an_attribute"
    assert "no table that lists its members" in no_table.refusal.message

    # CallerView row conditions and hidden names are enforced on entity values().
    us_only = CallerView(
        row_conditions={"account": RowCondition(where="region = :r", params={"r": "US"})}
    )
    visible_accounts = values(
        saas_pkg, "account", caller_view=us_only, connection=verifier_warehouse.connection
    )
    assert visible_accounts.refusal is None and visible_accounts.warehouse_error is None
    assert [(v.value, v.count) for v in visible_accounts.values] == [(1, 1), (3, 1)]

    # plans cannot reach account (and is not shared: true) -> not_permitted.
    blocked = values(
        saas_pkg, "plan", caller_view=us_only, connection=verifier_warehouse.connection
    )
    assert blocked.refusal is not None and blocked.refusal.code == "not_permitted"
    assert blocked.refusal.not_permitted is not None
    assert (blocked.refusal.not_permitted.cause, blocked.refusal.not_permitted.entity) == (
        "cannot_reach",
        "account",
    )

    hidden_plan = values(
        saas_pkg,
        "plan",
        caller_view=CallerView(hidden_names=frozenset({"plan"})),
        connection=verifier_warehouse.connection,
    )
    assert hidden_plan.refusal is not None and hidden_plan.refusal.code == "not_permitted"

    hidden_undef = values(
        saas_pkg,
        "plan",
        caller_view=CallerView(hidden_names=frozenset({"plan"}), hidden_as="not_defined"),
        connection=verifier_warehouse.connection,
    )
    assert hidden_undef.refusal is not None and hidden_undef.refusal.code == "not_an_attribute"
    assert "plan" not in hidden_undef.refusal.fix


@pytest.mark.parametrize("extra_role_table", [False, True])
def test_values_bare_dimension_and_derived_take_precedence_over_role(
    verifier_warehouse, extra_role_table
):
    """A bare name listed as a dimension (or derived column) on one table must not be shadowed by
    a foreign-key role of the same name on one or more other tables, including under CallerView."""
    tag = "two_roles" if extra_role_table else "one_role"
    models = {
        "dim_accounts": f"""\
table: role_dim_accounts_{tag}
keys:
  id: primary person
dimensions: [owner]
derived: {{handler: owner}}
measures: {{dim_accounts_n: count()}}
""",
        "role_deals": f"""\
table: role_dim_deals_{tag}
keys:
  id: primary deal
  owner_id: foreign person as owner
  handler_id: foreign person as handler
measures: {{role_deals_n: count()}}
""",
    }
    tables = {
        f"role_dim_accounts_{tag}": (
            [("id", "int"), ("owner", "text")],
            [(1, "ann"), (2, "bob")],
        ),
        f"role_dim_deals_{tag}": (
            [("id", "int"), ("owner_id", "int"), ("handler_id", "int")],
            [(10, 7, 9)],
        ),
    }
    if extra_role_table:
        models["role_tasks"] = f"""\
table: role_dim_tasks_{tag}
keys:
  id: primary task
  owner_id: foreign person as owner
measures: {{role_tasks_n: count()}}
"""
        tables[f"role_dim_tasks_{tag}"] = (
            [("id", "int"), ("owner_id", "int")],
            [(20, 8)],
        )
    pkg = verifier_warehouse.build(
        name=f"role_precedence_{tag}",
        graph="entities: [person, deal, task]",
        models=models,
        tables=tables,
    )
    # Dimension takes precedence over role (whether 1 or 2 tables hold the role).
    page = values(pkg, "owner", connection=verifier_warehouse.connection)
    by = query(
        pkg,
        {"metrics": ["dim_accounts_n"], "by": ["owner"]},
        connection=verifier_warehouse.connection,
    )
    assert page.refusal is None and page.warehouse_error is None
    assert [(v.value, v.count) for v in page.values] == [("ann", 1), ("bob", 1)]
    assert by.rows == [["ann", 1], ["bob", 1]]

    # Derived-only column (not listed under dimensions:) is still refused rather than falling
    # through to the role `handler` on role_deals.
    derived_page = values(pkg, "handler", connection=verifier_warehouse.connection)
    assert derived_page.refusal is not None and derived_page.refusal.code == "not_an_attribute"

    # CallerView parity: _value_tables inspects dim_accounts (not role_deals).
    # 1. Condition on person: dim_accounts reaches person by own key -> allowed & filtered
    #    (even though role_deals only holds person via a role key and cannot reach person).
    only_ann = CallerView(
        row_conditions={"person": RowCondition(where="id = :pid", params={"pid": 1})}
    )
    scoped = values(pkg, "owner", caller_view=only_ann, connection=verifier_warehouse.connection)
    assert scoped.refusal is None and scoped.warehouse_error is None
    assert [(v.value, v.count) for v in scoped.values] == [("ann", 1)]

    # 2. Condition on deal: dim_accounts cannot reach deal -> refused with cannot_reach
    #    (even though role_deals holds deal as primary key).
    on_deal = CallerView(
        row_conditions={"deal": RowCondition(where="id = :did", params={"did": 10})}
    )
    blocked = values(pkg, "owner", caller_view=on_deal, connection=verifier_warehouse.connection)
    assert blocked.refusal is not None and blocked.refusal.code == "not_permitted"
    assert blocked.refusal.not_permitted is not None
    assert (blocked.refusal.not_permitted.cause, blocked.refusal.not_permitted.entity) == (
        "cannot_reach",
        "deal",
    )


# ---------------------------------------------------------------- 4a. Missing table error text
@pytest.mark.parametrize("verifier_warehouse", ["duckdb"], indirect=True)
def test_missing_duckdb_table_omits_unrelated_did_you_mean_suggestion(verifier_warehouse):
    built = verifier_warehouse.build(
        name="missing_tbl",
        graph="entities: [account]",
        models={
            "missing_accounts": (
                "table: missing_accounts\nkeys: {account_id: primary account}\ndimensions: [tier]\n"
            ),
            "fct_missing_day": """\
table: fct_missing_day
keys: {account_id: foreign account}
clocks: [snap_day]
measures: {rows_count: count()}
""",
        },
        tables={
            "missing_accounts": ([("account_id", "int"), ("tier", "text")], [(1, "paid")]),
            "fct_missing_record": (
                [("account_id", "int"), ("snap_day", "date")],
                [(1, "2026-10-01")],
            ),
        },
    )
    reloaded = load_package(built.root)
    result = query(reloaded, {"metrics": ["rows_count"]}, connection=verifier_warehouse.connection)
    assert result.verdict == "failed" and result.warehouse_error is not None
    assert "fct_missing_day" in result.warehouse_error.message
    assert "does not exist" in result.warehouse_error.message
    assert "Did you mean" not in result.warehouse_error.message
    assert "fct_missing_record" not in result.warehouse_error.message
    text = render_text(result)
    assert "Did you mean" not in text
    assert "fct_missing_record" not in text

    report = check_package(reloaded, connection=verifier_warehouse.connection)
    checked = render_text(report)
    assert "Did you mean" not in checked
    assert "fct_missing_record" not in checked


# ---------------------------------------------------------------- 4b. Rate / unit text rendering
def test_rate_metrics_preserve_precision_and_display_declared_units(verifier_warehouse, saas_pkg):
    reply = query(
        saas_pkg,
        {"metrics": ["success_rate", "success_ratio", "success_raw"]},
        connection=verifier_warehouse.connection,
    )
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
    assert [c.unit for c in reply.columns] == ["percent", "ratio", None]
    for value in reply.rows[0]:
        assert value == pytest.approx(11 / 12)
    text = render_text(reply)
    assert "success_rate (percent)" in text
    assert "success_ratio (ratio)" in text
    assert "success_raw (" not in text
    assert "0.9166666666666666" in text
