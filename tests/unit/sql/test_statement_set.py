"""The statements of a call: totals, data_through, the second count statement, the page, and dry runs.

- Every value column has its `total` from one ungrouped statement, except a column that needs a
  grain (`previous`, `rolling`, `ytd`, `qtd`, `mtd`, `running`) and a `share`, which are in none; a
  `per` statistic's column is in one (its members are counted there).
- With a window or a grain, every measure whose table has a clock has its `data_through` read by
  exactly one statement; with neither, no statement reads one.
- Counts the answer cannot take (a filter on a broken step's attribute, a chain inside a measure)
  are taken by a second statement, `unmatched`.
- The statement set is every statement a run could need, `rows_total` included; a dry run builds the
  same set.
- Result columns come time first, then `by` as written, then values as in `metrics`.
- Fill `zero` with a grain and no window is built, never accepted and ignored."""

from __future__ import annotations

import pytest

from semantic_rails.lineage import physical_lineage
from semantic_rails.sql_ast import SqlSelect, SqlSetQuery, StatementSet

GRAIN = {"from": "2026-01", "to": "2026-06", "grain": "month"}
WINDOW = {"from": "2026-01", "to": "2026-03"}

S2A = {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW}
S7 = {
    "metrics": [
        "emails_sent",
        "sending_accounts",
        {"emails_per_account": "emails_sent / sending_accounts"},
    ],
    "time": GRAIN,
}
S9 = {
    "metrics": ["emails_sent"],
    "by": ["account", "account.account_name"],
    "time": {"from": "2026-01", "to": "2026-06"},
}
S5A = {
    "metrics": ["credit_balance"],
    "time": {"from": "2026-01-05", "to": "2026-03-01", "grain": "week"},
}
S10A = {
    "metrics": ["emails_sent"],
    "where": ["account.plan = 'free'"],
    "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day"},
}
DELIVERY = {"metrics": ["delivery_rate"], "time": GRAIN}
AVG_BALANCE = {
    "metrics": ["avg_account_balance"],
    "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
}
COUNTRIES = {"metrics": ["users", {"countries": "count_distinct(country)"}]}
Q2 = {"metrics": ["sms_sent"], "by": ["account"]}
Q9 = {"metrics": ["sms_sent", "emails_sent"], "by": ["account"]}
S6A = {"metrics": ["accounts"], "by": ["owner.country"]}

# (call, its value columns, each of which has a total)
TOTALLED = {
    "S2a": (S2A, ["emails_sent"]),
    "S7 composed": (S7, ["emails_sent", "sending_accounts", "emails_per_account"]),
    "S9": (S9, ["emails_sent"]),
    "delivery_rate metric": (DELIVERY, ["delivery_rate"]),
    "avg_account_balance per statistic": (AVG_BALANCE, ["avg_account_balance"]),
    "S5a snapshot": (S5A, ["credit_balance"]),
    "count_distinct composed": (COUNTRIES, ["users", "countries"]),
    "Q9 side by side": (Q9, ["sms_sent", "emails_sent"]),
}

# a composed column whose total is null by rule, beside emails_sent, which has one
NO_TOTAL = {
    "previous": (
        {"metrics": ["emails_sent", {"earlier": "previous(emails_sent)"}], "time": GRAIN},
        "earlier",
    ),
    "rolling": (
        {"metrics": ["emails_sent", {"trailing": "rolling(emails_sent, 3 months)"}], "time": GRAIN},
        "trailing",
    ),
    "ytd": (
        {"metrics": ["emails_sent", {"to_date": "ytd(emails_sent)"}], "time": GRAIN},
        "to_date",
    ),
    "qtd": (
        {"metrics": ["emails_sent", {"to_date": "qtd(emails_sent)"}], "time": GRAIN},
        "to_date",
    ),
    "mtd": (
        {
            "metrics": ["emails_sent", {"to_date": "mtd(emails_sent)"}],
            "time": {"from": "2026-01-01", "to": "2026-01-31", "grain": "day"},
        },
        "to_date",
    ),
    "running": (
        {"metrics": ["emails_sent", {"so_far": "running(emails_sent)"}], "time": GRAIN},
        "so_far",
    ),
    "share": (
        {
            "metrics": ["emails_sent", {"part": "share(emails_sent)"}],
            "by": ["account.plan"],
            "time": WINDOW,
        },
        "part",
    ),
}

# (call, the measures it reads whose tables have a clock)
DATED = {
    "S2a window": (S2A, {"emails_sent"}),
    "S7 grain": (S7, {"emails_sent", "sending_accounts"}),
    "delivery_rate metric": (DELIVERY, {"emails_delivered", "emails_sent"}),
    "S5a snapshot": (S5A, {"credit_balance"}),
    "avg_account_balance": (AVG_BALANCE, {"credit_balance"}),
}

UNDATED = {"Q2": Q2, "Q9": Q9, "S6a": S6A, "count_distinct composed": COUNTRIES}


def holding(built, purpose):
    return [s for s in built.statements if purpose in s.purposes]


# ---------------------------------------------------------------- the shape of the set
@pytest.mark.parametrize("name", list(TOTALLED))
def test_every_statement_tree_is_a_query(sql_env, name):
    built = sql_env.build(TOTALLED[name][0])
    assert isinstance(built.answer, SqlSelect)
    assert built.statements
    assert all(isinstance(s.tree, (SqlSelect, SqlSetQuery)) for s in built.statements)
    assert all(s.purposes for s in built.statements)


@pytest.mark.parametrize("name", list(TOTALLED))
def test_there_is_one_column_name_per_field_of_the_answer(sql_env, name):
    built = sql_env.build(TOTALLED[name][0])
    assert len(built.column_names) == len(built.answer.select)


@pytest.mark.parametrize(
    "call, names",
    [
        (S2A, ("account.plan", "emails_sent")),
        (S7, ("month", "emails_sent", "sending_accounts", "emails_per_account")),
        ({"metrics": ["emails_sent"], "time": GRAIN, "dry_run": True}, ("month", "emails_sent")),
    ],
    ids=["6.1", "6.2", "6.7"],
)
def test_column_names_are_the_reply_columns_time_first_then_by_then_values(sql_env, call, names):
    assert sql_env.build(call).column_names == names


GROUPED = [n for n, (c, _) in TOTALLED.items() if c.get("by") or (c.get("time") or {}).get("grain")]


@pytest.mark.parametrize("name", GROUPED)
def test_a_grouped_call_has_a_rows_total_statement(sql_env, name):
    assert holding(sql_env.build(TOTALLED[name][0]), "rows_total")


@pytest.mark.parametrize("name", list(TOTALLED))
def test_a_statement_that_is_neither_a_total_nor_a_data_through_is_about_nothing(sql_env, name):
    for statement in sql_env.build(TOTALLED[name][0]).statements:
        if not statement.purposes & {"total", "data_through"}:
            assert statement.about == ()


# ---------------------------------------------------------------- totals
@pytest.mark.parametrize("name", list(TOTALLED))
def test_every_value_column_is_totalled_by_exactly_one_statement(sql_env, name):
    call, values = TOTALLED[name]
    totals = holding(sql_env.build(call), "total")
    for column in values:
        assert sum(column in s.about for s in totals) == 1, column


@pytest.mark.parametrize("name", list(TOTALLED))
def test_a_total_statement_is_about_value_columns_only(sql_env, name):
    call, values = TOTALLED[name]
    for statement in holding(sql_env.build(call), "total"):
        assert set(statement.about) <= set(values)


@pytest.mark.parametrize("name", list(NO_TOTAL))
def test_a_column_whose_total_is_null_by_rule_is_in_no_total_statement(sql_env, name):
    call, column = NO_TOTAL[name]
    totals = holding(sql_env.build(call), "total")
    assert not any(column in s.about for s in totals)
    assert sum("emails_sent" in s.about for s in totals) == 1


# ---------------------------------------------------------------- data_through
@pytest.mark.parametrize("name", list(DATED))
def test_with_a_window_or_a_grain_each_dated_measure_has_exactly_one_data_through_statement(
    sql_env, name
):
    call, measures = DATED[name]
    reads = holding(sql_env.build(call), "data_through")
    for measure in measures:
        assert sum(measure in s.about for s in reads) == 1, measure


@pytest.mark.parametrize("name", list(DATED))
def test_a_data_through_statement_is_about_measures_the_call_reads(sql_env, name):
    call, measures = DATED[name]
    for statement in holding(sql_env.build(call), "data_through"):
        assert statement.about
        assert set(statement.about) <= measures


@pytest.mark.parametrize("name", list(UNDATED))
def test_with_neither_a_window_nor_a_grain_no_statement_reads_data_through(sql_env, name):
    assert holding(sql_env.build(UNDATED[name]), "data_through") == []


# ---------------------------------------------------------------- the second count statement
def test_a_filter_on_a_looked_up_attribute_has_its_untested_rows_counted_by_a_second_statement(
    sql_env,
):
    assert holding(sql_env.build(S10A), "unmatched")


def test_a_chain_inside_a_measure_has_its_counts_taken_by_a_second_statement(sql_env):
    assert holding(sql_env.build(S7), "unmatched")


# ---------------------------------------------------------------- the counts of every lookup
EMAILS = "pigeon.email_sends"
# Each question, the package variant it is asked on, and what its count statements must read at the
# least: for every table looked up, the key that is looked up, beside the key the counted rows carry
# to it.
LOOKED_UP = {
    "Q1 sms_sent by account.plan": (
        {"metrics": ["sms_sent"], "by": ["account.plan"]},
        "pigeon",
        {"pigeon.sms_sends": {"account_id"}, "pigeon.accounts": {"account_id"}},
    ),
    "Q3 emails_sent by account.region": (
        {"metrics": ["emails_sent"], "by": ["account.region"]},
        "pigeon",
        {
            EMAILS: {"sender_user_id"},
            "pigeon.users": {"user_id", "account_id"},
            "pigeon.accounts": {"account_id"},
        },
    ),
    "Q6 emails_sent by account": (
        {"metrics": ["emails_sent"], "by": ["account"]},
        "pigeon",
        {EMAILS: {"sender_user_id"}, "pigeon.users": {"user_id"}},
    ),
    "Q10 emails_sent by campaign.account.plan": (
        {"metrics": ["emails_sent"], "by": ["campaign.account.plan"]},
        "pigeon",
        {
            EMAILS: {"campaign_id"},
            "pigeon.campaigns": {"campaign_id", "account_id"},
            "pigeon.accounts": {"account_id"},
        },
    ),
    "dated mapping by plan": (
        {"metrics": ["emails_sent"], "by": ["account.plan"]},
        "dated",
        {
            EMAILS: {"sender_user_id", "sent_at"},
            "pigeon.user_accounts": {"user_id", "account_id", "valid_from", "valid_to"},
            "pigeon.accounts": {"account_id"},
        },
    ),
    "dated mapping by account": (
        {"metrics": ["emails_sent"], "by": ["account"]},
        "dated",
        {
            EMAILS: {"sender_user_id", "sent_at"},
            "pigeon.user_accounts": {"user_id", "valid_from", "valid_to"},
        },
    ),
}
# A key-only read looks nothing up, so no count statement of it reads the account list ("A key-only
# read takes no no_member count"; Q6 and the dated demo "by account")
KEY_ONLY = {
    "Q2 sms_sent by account": ({"metrics": ["sms_sent"], "by": ["account"]}, "pigeon"),
    "Q6 emails_sent by account": ({"metrics": ["emails_sent"], "by": ["account"]}, "pigeon"),
    "dated mapping by account": ({"metrics": ["emails_sent"], "by": ["account"]}, "dated"),
}


def counted(built) -> dict[str, set[str]]:
    """What the call's count statements read, table by table, merged over them."""
    read: dict[str, set[str]] = {}
    for statement in holding(built, "unmatched"):
        for table, columns in physical_lineage(statement.tree).items():
            read.setdefault(table, set()).update(columns)
    return read


@pytest.mark.parametrize("name", list(LOOKED_UP))
def test_a_call_that_looks_a_table_up_is_built_with_its_count_statement(sql_env, name):
    call, variant, _ = LOOKED_UP[name]
    built = sql_env.build_raw(call, variant=variant)
    assert isinstance(built, StatementSet)
    assert holding(built, "unmatched")


@pytest.mark.parametrize("name", list(LOOKED_UP))
def test_the_count_statements_test_each_carried_key_against_the_table_looked_up(sql_env, name):
    call, variant, keys = LOOKED_UP[name]
    read = counted(sql_env.build(call, variant=variant))
    for table, columns in keys.items():
        assert columns <= read.get(table, set()), (table, sorted(read.get(table, set())))


@pytest.mark.parametrize("name", list(LOOKED_UP))
def test_no_count_statement_is_a_literal_that_reads_no_table(sql_env, name):
    # "Never the literal 0"
    call, variant, _ = LOOKED_UP[name]
    for statement in holding(sql_env.build(call, variant=variant), "unmatched"):
        assert physical_lineage(statement.tree), statement.purposes


@pytest.mark.parametrize("name", list(KEY_ONLY))
def test_a_key_only_read_has_no_count_statement_that_reads_the_account_list(sql_env, name):
    call, variant = KEY_ONLY[name]
    assert "pigeon.accounts" not in counted(sql_env.build(call, variant=variant))


def test_a_key_only_read_of_one_table_counts_on_that_table_alone(sql_env):
    # "none: key only"; its blank_key entry needs no other table
    assert set(counted(sql_env.build(Q2))) <= {"pigeon.sms_sends"}


@pytest.mark.parametrize(
    "call, table, column",
    [
        (
            {
                "metrics": ["emails_sent"],
                "by": ["account.region"],
                "where": ["status = 'delivered'"],
            },
            EMAILS,
            "status",
        ),
        ({"metrics": ["emails_sent"], "by": ["account.region"], "time": WINDOW}, EMAILS, "sent_at"),
        ({"metrics": ["emails_delivered"], "by": ["account.region"]}, EMAILS, "status"),
        (
            {
                "metrics": ["emails_sent"],
                "by": ["account.region"],
                "for": ["account with sms_sent > 1 over all time"],
            },
            "pigeon.sms_sends",
            "account_id",
        ),
    ],
    ids=["the_calls_row_filter", "the_window", "the_measures_own_where", "a_for_entry"],
)
def test_the_rows_counted_are_the_rows_the_measure_counts(sql_env, call, table, column):
    # "Its own where, the call's row filters on its table, the window ... all apply"; "for entries
    # applied"
    assert column in counted(sql_env.build(call)).get(table, set())


# ---------------------------------------------------------------- fill zero with no window
MONTHS_NO_WINDOW = {"metrics": ["emails_sent"], "time": {"grain": "month"}}
FILLED_NO_WINDOW = {"metrics": ["emails_sent"], "time": {"grain": "month", "fill": "zero"}}


def test_fill_zero_with_a_grain_and_no_window_is_built_and_is_not_the_unfilled_answer(sql_env):
    # It "fills from the first period that has a row up to data_through. A value the call sends is
    # never accepted and ignored"
    filled = sql_env.build_raw(FILLED_NO_WINDOW)
    assert isinstance(filled, StatementSet)
    assert filled.answer != sql_env.build(MONTHS_NO_WINDOW).answer


def test_fill_zero_with_a_grain_and_no_window_reads_data_through_for_its_measure(sql_env):
    # The fill stops at data_through, which one statement reads for every dated measure of a call
    # that has a grain
    reads = holding(sql_env.build(FILLED_NO_WINDOW), "data_through")
    assert sum("emails_sent" in s.about for s in reads) == 1


def test_a_package_default_of_zero_with_a_grain_and_no_window_is_built_as_the_calls_own_fill_is(
    sql_env,
):
    assert (
        sql_env.build(MONTHS_NO_WINDOW, variant="fill_zero").answer
        == sql_env.build(FILLED_NO_WINDOW, variant="fill_zero").answer
    )


# ---------------------------------------------------------------- dry run
@pytest.mark.parametrize(
    "call",
    [S2A, S7, S9, {"metrics": ["emails_sent"], "time": GRAIN}],
    ids=["S2a", "S7", "S9", "6.7"],
)
def test_a_dry_run_builds_the_same_statement_set(sql_env, call):
    assert sql_env.build(dict(call, dry_run=True)) == sql_env.build(call)


@pytest.mark.parametrize("call", [S2A, S9], ids=["S2a", "S9"])
def test_a_dry_run_set_holds_the_rows_total_statement(sql_env, call):
    assert holding(sql_env.build(dict(call, dry_run=True)), "rows_total")


# ---------------------------------------------------------------- refusals
# A row condition on a warehouse that cannot bind parameters is refused by the seam's bind_view,
# before any statement is built, so build_statements never sees it. The refusal is tested through
# query: tests/unit/api/test_query_caller_view.py.
