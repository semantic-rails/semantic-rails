"""The public API: a dry run needs no warehouse, and opens no connection.

Rules held, on Pigeon, whose package.yml has no connection map:
- `query(pkg, call, dry_run=True)` gives the verdict a run would, `rows` null, `sql` filled,
  `dry_run` true, and `null_reasons` holding exactly the paths, each `dry_run`. The same with
  `"dry_run": true` in the call; either one true is a dry run, and the two spellings give equal
  replies.
- A dry run opens no connection even when a `connection` is given (the unit guard fails any
  warehouse import or socket), and the same Package serves calls with different connections.
- A `per` statistic column states what it ran over, with its member count null for `dry_run`.
- A composed `count_distinct(<dimension>)` that resolves against the call's other measures is
  `composed` and never added up across groups. So is a composed `count_distinct` of an entity or of
  a role whose key the one table of the call's other measures holds: it counts that key, the key
  alone, and reads no other table. A name that table holds no key of, and a chain written in full,
  are looked up as `by` looks them up: the reply is `composed`, with the routing entry, the tables
  and the unmatched statement of the call that groups by the same name beside the same measure.
- A column that groups by `any()` is named in its long form everywhere the reply names it, whichever
  form the call wrote.
- A call that looks a table up lists the statement that takes its unmatched counts in `sql_also`;
  `"fill": "zero"` with a grain and no window is accepted and stated, never accepted and ignored.
- Stateless: the same call gives equal replies in either order, with another call between; and dry
  runs made at once from several threads on one `Package` each give what they give alone (the first
  calls of a process are held in the smoke tests, tests/smoke/api/test_calls_at_once.py)."""

from __future__ import annotations

import threading

import pytest

from semantic_rails import query

NOW = "2026-07-01T00:00:00Z"
CALL_67 = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "now": NOW},
}
CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "now": NOW},
}
CALL_62 = {
    "metrics": [
        "emails_sent",
        "sending_accounts",
        {"emails_per_account": "emails_sent / sending_accounts"},
    ],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "now": NOW},
}

NULL_REASONS_67 = {
    p: "dry_run"
    for p in [
        "rows",
        "rows_total",
        "next_offset",
        "column_summaries",
        "columns[].total",
        "time.data_through",
        "time.partial_periods",
        "time.measures[].data_through",
        "time.measures[].data_through_from",
        "time.empty_periods.omitted",
        "time.empty_periods.filled",
        "unmatched",
    ]
}

# With no grain, empty_periods.omitted and .filled do not apply
NULL_REASONS_61 = {
    p: "dry_run"
    for p in [
        "rows",
        "rows_total",
        "next_offset",
        "column_summaries",
        "columns[].type",
        "columns[].total",
        "time.data_through",
        "time.partial_periods",
        "time.measures[].data_through",
        "time.measures[].data_through_from",
        "unmatched",
    ]
}

ENTRY_61 = {
    "measure": "emails_sent",
    "entity": "account",
    "asked_by": "account.plan",
    "used": "user.account",
    "chosen_by": "package_route",
    "ways": [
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
    ],
    "by_name": [],
    "to_set_one": None,
}

SQL_ALSO_ORDER = ["rows_total", "total", "data_through", "unmatched", "column_summaries"]


def _dry(pkg, call, **kw):
    return query(pkg, call, dry_run=True, **kw).model_dump(mode="json")


# ----------------------------------------------------------------
def test_a_dry_run_gives_the_verdict_a_run_would_with_no_rows_and_the_sql(pkg):
    out = _dry(pkg, CALL_67)
    assert (out["verdict"], out["reason"], out["dry_run"], out["rows"]) == (
        "defined",
        None,
        True,
        None,
    )
    assert isinstance(out["sql"], str) and out["sql"]
    assert out["warehouse_error"] is None


def test_a_dry_run_lists_exactly_the_null_reasons_of_the_reference(pkg):
    assert _dry(pkg, CALL_67)["null_reasons"] == NULL_REASONS_67


def test_a_dry_run_fills_tables_read_and_physical_lineage_of_the_reference(pkg):
    out = _dry(pkg, CALL_67)
    assert out["tables_read"] == {"pigeon.email_sends": ["sent_at"]}
    assert out["physical_lineage"] == {
        "month": {"pigeon.email_sends": ["sent_at"]},
        "emails_sent": {"pigeon.email_sends": ["sent_at"]},
    }


def test_a_dry_run_fills_the_window_and_routing_of_the_reference(pkg):
    out = _dry(pkg, CALL_67)
    assert out["routing"] == []
    assert (out["time"]["first_day"], out["time"]["last_day"]) == ("2026-01-01", "2026-06-30")
    assert out["time"]["now"] is not None
    assert out["time"]["empty_periods"]["fill"] == "none"
    assert out["time"]["empty_periods"]["set_by"] == "package"
    assert (out["time"]["empty_periods"]["omitted"], out["time"]["empty_periods"]["filled"]) == (
        None,
        None,
    )
    assert out["definitions_used"]


def test_the_dry_run_key_in_the_call_is_the_same_as_the_argument(pkg):
    by_key = query(pkg, {**CALL_67, "dry_run": True}).model_dump(mode="json")
    by_argument = _dry(pkg, CALL_67)
    assert by_key == by_argument


@pytest.mark.parametrize("key, argument", [(True, False), (False, True), (True, True)])
def test_either_spelling_true_is_a_dry_run(pkg, key, argument):
    out = query(pkg, {**CALL_67, "dry_run": key}, dry_run=argument).model_dump(mode="json")
    assert out["dry_run"] is True and out["rows"] is None
    assert out["null_reasons"] == NULL_REASONS_67


def test_sql_also_lists_what_a_run_would_need_in_order(pkg):
    out = _dry(pkg, CALL_67)
    fors = [s["for"] for s in out["sql_also"]]
    assert {"rows_total", "total", "data_through"} <= set(
        fors
    )  # a page count, the column's total, a window
    assert fors == sorted(fors, key=SQL_ALSO_ORDER.index)
    assert all(s["sql"] for s in out["sql_also"])


def test_a_dry_run_lists_the_column_summaries_statement(pkg):
    out = _dry(pkg, CALL_67)
    assert "column_summaries" in [s["for"] for s in out["sql_also"]]


# ---------------------------------------------------------------- no connection is opened
def test_a_dry_run_opens_no_connection_even_when_one_is_given(pkg):
    out = _dry(pkg, CALL_67, connection={"path": "/nonexistent/folder/pigeon.duckdb"})
    assert (out["verdict"], out["dry_run"]) == ("defined", True)
    assert out["warehouse_error"] is None


def test_the_same_package_serves_calls_with_different_connections(pkg):
    before = pkg.model_dump(mode="json")
    first = _dry(pkg, CALL_67, connection={"path": "/nonexistent/a.duckdb"})
    second = _dry(pkg, CALL_67, connection={"path": "/nonexistent/b.duckdb"})
    assert first == second
    assert pkg.model_dump(mode="json") == before


def test_a_refusal_decided_before_sql_needs_no_dry_run_and_no_connection(pkg):
    out = query(pkg, {"metrics": ["accounts"], "by": ["user.country"]}).model_dump(mode="json")
    assert (out["verdict"], out["reason"], out["dry_run"]) == ("not_available", "no_route", False)
    assert out["warehouse_error"] is None


def test_a_refusal_is_the_same_on_a_dry_run(pkg):
    call = {"metrics": ["accounts"], "by": ["user.country"]}
    run = query(pkg, call).model_dump(mode="json")
    dry = _dry(pkg, call)
    assert {
        k: dry[k]
        for k in ("verdict", "reason", "subject", "routing", "options", "closest", "instead")
    } == {
        k: run[k]
        for k in ("verdict", "reason", "subject", "routing", "options", "closest", "instead")
    }
    assert dry["dry_run"] is True


# ----------------------------------------------------------------
def test_the_first_call_dry_run_routes_account_through_the_package_route(pkg):
    assert _dry(pkg, CALL_61)["routing"] == [ENTRY_61]


def test_the_first_call_dry_run_states_its_columns(pkg):
    cols = _dry(pkg, CALL_61)["columns"]
    assert cols[0] == {"name": "account.plan", "kind": "group", "type": None}
    assert cols[1] == {
        "name": "emails_sent",
        "kind": "value",
        "basis": "defined",
        "definition": "emails_sent",
        "type": "integer",
        "unit": None,
        "clock": "sent_at",
        "computed_over": "window",
        "per": None,
        "may_be_added_up": {"across_groups": True, "across_periods": None},
        "total": None,
        "read_on": None,
        "marks": [],
    }
    assert len(cols) == 2


def test_the_first_call_dry_run_lists_its_null_reasons(pkg):
    assert _dry(pkg, CALL_61)["null_reasons"] == NULL_REASONS_61


def test_the_first_call_dry_run_states_what_was_computed_order_and_paging(pkg):
    out = _dry(pkg, CALL_61)
    assert (out["computed"], out["package"], out["order"], out["offset"], out["limit"]) == (
        "emails_sent by account.plan",
        "pigeon",
        ["account.plan asc"],
        0,
        50,
    )
    assert out["revision"] == pkg.revision


def test_the_first_call_dry_run_states_its_time_block(pkg):
    time = _dry(pkg, CALL_61)["time"]
    assert {
        k: time[k]
        for k in (
            "from",
            "to",
            "grain",
            "clock",
            "fill",
            "first_day",
            "last_day",
            "timezone",
            "data_through",
            "partial_periods",
        )
    } == {
        "from": "2026-01",
        "to": "2026-03",
        "grain": None,
        "clock": None,
        "fill": None,
        "first_day": "2026-01-01",
        "last_day": "2026-03-31",
        "timezone": "UTC",
        "data_through": None,
        "partial_periods": None,
    }
    assert (time["empty_periods"]["fill"], time["empty_periods"]["set_by"]) == ("none", "package")
    assert time["measures"] == [
        {
            "measure": "emails_sent",
            "clock": "sent_at",
            "clock_set_by": "only_clock",
            "window_applied": True,
            "data_through": None,
            "data_through_from": None,
            "moments": [],
        }
    ]
    assert time["now"].startswith("2026-07-01T00:00:00") and time["now"].endswith("Z")


def test_the_first_call_dry_run_lists_the_definitions_used(pkg):
    assert _dry(pkg, CALL_61)["definitions_used"] == [
        {
            "name": "emails_sent",
            "kind": "measure",
            "expr": "count()",
            "internal": False,
            "business_owner": None,
            "technical_owner": None,
        },
        {
            "name": "user -> account",
            "kind": "link",
            "expr": None,
            "internal": False,
            "business_owner": None,
            "technical_owner": None,
        },
    ]


def test_the_first_call_dry_run_reads_the_tables_of_the_reference(pkg):
    out = _dry(pkg, CALL_61)
    assert out["tables_read"] == {
        "pigeon.accounts": ["account_id", "plan"],
        "pigeon.email_sends": ["sender_user_id", "sent_at"],
        "pigeon.users": ["account_id", "user_id"],
    }
    # The group column also holds the window's clock
    assert out["physical_lineage"] == {
        "account.plan": {
            "pigeon.accounts": ["account_id", "plan"],
            "pigeon.email_sends": ["sender_user_id", "sent_at"],
            "pigeon.users": ["account_id", "user_id"],
        },
        "emails_sent": {
            "pigeon.accounts": ["account_id"],
            "pigeon.email_sends": ["sender_user_id", "sent_at"],
            "pigeon.users": ["account_id", "user_id"],
        },
    }


@pytest.mark.parametrize("call", [CALL_61, CALL_62, CALL_67], ids=["6.1", "6.2", "6.7"])
def test_the_union_of_physical_lineage_equals_tables_read(pkg, call):
    out = _dry(pkg, call)
    union: dict[str, set[str]] = {}
    for per_table in out["physical_lineage"].values():
        for table, cols in per_table.items():
            union.setdefault(table, set()).update(cols)
    assert {t: sorted(c) for t, c in union.items()} == out["tables_read"]
    assert list(out["physical_lineage"]) == [c["name"] for c in out["columns"]]


def test_a_prefix_chooses_the_way_as_the_callers_chain(pkg):
    out = _dry(
        pkg, {"metrics": ["emails_sent"], "by": ["campaign.account.plan"], "time": CALL_61["time"]}
    )
    assert [(r["asked_by"], r["used"], r["chosen_by"]) for r in out["routing"]] == [
        ("campaign.account.plan", "campaign.account", "caller_chain")
    ]


def test_two_ways_in_one_question_give_two_routing_entries(pkg):
    out = _dry(
        pkg,
        {
            "metrics": ["sending_accounts"],
            "where": ["campaign.account.plan = 'pro'"],
            "time": CALL_61["time"],
        },
    )
    assert out["verdict"] == "defined"
    assert sorted((r["asked_by"], r["used"], r["chosen_by"]) for r in out["routing"]) == sorted(
        [
            ("inside sending_accounts", "user.account", "package_route"),
            ("campaign.account.plan", "campaign.account", "caller_chain"),
        ]
    )


# ----------------------------------------------------------------
def test_the_6_2_dry_run_is_composed_with_its_composed_column(pkg):
    out = _dry(pkg, CALL_62)
    assert out["verdict"] == "composed"
    assert out["composed_columns"] == [
        {
            "name": "emails_per_account",
            "expr": "emails_sent / sending_accounts",
            "base_definitions": ["emails_sent", "sending_accounts"],
            "same_as_metric": None,
        }
    ]


def test_the_6_2_dry_run_states_how_each_column_may_be_added_up(pkg):
    cols = {c["name"]: c for c in _dry(pkg, CALL_62)["columns"]}
    assert list(cols) == ["month", "emails_sent", "sending_accounts", "emails_per_account"]
    assert {k: cols["month"][k] for k in ("kind", "type", "grain")} == {
        "kind": "time",
        "type": "date",
        "grain": "month",
    }
    assert [
        (cols[n]["basis"], cols[n]["computed_over"], cols[n]["may_be_added_up"])
        for n in ("emails_sent", "sending_accounts", "emails_per_account")
    ] == [
        ("defined", "period", {"across_groups": None, "across_periods": True}),
        ("defined", "period", {"across_groups": None, "across_periods": False}),
        ("composed", "period", {"across_groups": None, "across_periods": False}),
    ]


def test_the_6_2_dry_run_routes_inside_the_distinct_count(pkg):
    assert _dry(pkg, CALL_62)["routing"] == [
        {
            "measure": "sending_accounts",
            "entity": "account",
            "asked_by": "inside sending_accounts",
            "used": "user.account",
            "chosen_by": "package_route",
            "ways": [
                {"send": None, "chain": ["user", "account"], "steps": ["own key", "many to one"]},
                {
                    "send": None,
                    "chain": ["campaign", "account"],
                    "steps": ["own key", "many to one"],
                },
            ],
            "by_name": [],
            "to_set_one": None,
        }
    ]


def test_an_overlapping_reading_picked_by_name_is_marked_and_not_added_up_across_groups(pkg):
    out = _dry(pkg, {"metrics": ["accounts"], "by": ["any(user).country"]})
    assert out["verdict"] == "defined"
    assert out["columns"][0]["name"] == "account.any(user).country"
    value = out["columns"][1]
    assert value["may_be_added_up"]["across_groups"] is False
    assert value["marks"] == ["overlapping_groups"]


@pytest.mark.parametrize(
    "written",
    ["any(user).country", "account.any(user).country"],
    ids=["the short form", "the long form"],
)
def test_a_column_made_by_any_is_named_in_its_long_form_everywhere_the_reply_names_it(pkg, written):
    # "A group column made by `any()` is named in its long form everywhere": in `columns`, in
    # `order` and as a key of `physical_lineage`, whichever form the call wrote
    out = _dry(pkg, {"metrics": ["accounts"], "by": [written]})
    assert out["verdict"] == "defined"
    assert [c["name"] for c in out["columns"]] == ["account.any(user).country", "accounts"]
    assert out["order"] == ["account.any(user).country asc"]
    assert set(out["physical_lineage"]) == {"account.any(user).country", "accounts"}


def test_the_two_forms_of_an_any_column_give_one_reply_but_for_the_call_as_written(pkg):
    # The long form is the same reading written in full, so what the engine names is equal
    short = _dry(pkg, {"metrics": ["accounts"], "by": ["any(user).country"]})
    long = _dry(pkg, {"metrics": ["accounts"], "by": ["account.any(user).country"]})
    for field in ("columns", "order", "physical_lineage", "tables_read"):
        assert short[field] == long[field], field


def test_a_composed_distinct_count_of_a_dimension_is_composed_and_never_added_up(pkg):
    # Status resolves against the table of the call's other measure, emails_sent; with no grain the
    # answer has no periods axis, so across_periods is null
    out = _dry(
        pkg,
        {
            "metrics": ["emails_sent", {"statuses": "count_distinct(status)"}],
            "by": ["account.plan"],
            "time": CALL_61["time"],
        },
    )
    assert out["verdict"] == "composed"
    col = [c for c in out["columns"] if c["name"] == "statuses"][0]
    assert (col["basis"], col["definition"]) == ("composed", None)
    assert col["may_be_added_up"] == {"across_groups": False, "across_periods": None}
    assert out["composed_columns"][0]["base_definitions"] == ["status"]


COUNTED_KEYS = [
    ("sms_sent", "account", "pigeon.sms_sends", "account_id"),  # an entity, by a foreign key
    ("emails_sent", "user", "pigeon.email_sends", "sender_user_id"),
    ("emails_sent", "campaign", "pigeon.email_sends", "campaign_id"),
    ("users", "account", "pigeon.users", "account_id"),
    ("accounts", "owner", "pigeon.accounts", "owner_user_id"),  # a role
    ("accounts", "billing", "pigeon.accounts", "billing_user_id"),
]


@pytest.mark.parametrize(
    "measure, counted, table, column", COUNTED_KEYS, ids=[f"{m}+{c}" for m, c, _, _ in COUNTED_KEYS]
)
def test_a_composed_distinct_count_of_an_entity_or_a_role_is_composed_and_in_the_distinct_class(
    pkg, measure, counted, table, column
):
    # grouped by an attribute of account, which every one of these tables reaches by its own key or by the
    # package's route; with no grain the answer has no periods axis
    out = _dry(
        pkg, {"metrics": [measure, {"n": f"count_distinct({counted})"}], "by": ["account.plan"]}
    )
    assert (out["verdict"], out["reason"]) == ("composed", None)
    col = [c for c in out["columns"] if c["name"] == "n"][0]
    assert (col["basis"], col["definition"]) == ("composed", None)
    assert col["may_be_added_up"] == {"across_groups": False, "across_periods": None}
    assert [(c["name"], c["expr"]) for c in out["composed_columns"]] == [
        ("n", f"count_distinct({counted})")
    ]


@pytest.mark.parametrize(
    "measure, counted, table, column", COUNTED_KEYS, ids=[f"{m}+{c}" for m, c, _, _ in COUNTED_KEYS]
)
def test_a_composed_distinct_count_of_an_entity_or_a_role_reads_the_key_its_table_holds_and_no_other_table(
    pkg, measure, counted, table, column
):
    # "counts the key that table holds for it, the key alone, joining nothing"
    out = _dry(pkg, {"metrics": [measure, {"n": f"count_distinct({counted})"}]})
    assert out["verdict"] == "composed"
    assert list(out["tables_read"]) == [table]
    assert column in out["tables_read"][table]
    assert list(out["physical_lineage"]["n"]) == [table]
    assert column in out["physical_lineage"]["n"][table]


COUNTED_BY_A_WAY = [
    ("account", "user.account", "package_route"),  # no key of account in the email sends
    ("user.account", "user.account", "caller_chain"),  # the same way, written in full
    ("campaign.account", "campaign.account", "caller_chain"),
]


def _less_who_asked(routing: list[dict]) -> list[dict]:
    assert {entry["measure"] for entry in routing} <= {"emails_sent"}
    return list(routing)


@pytest.mark.parametrize(
    "counted, used, chosen_by", COUNTED_BY_A_WAY, ids=[c for c, _, _ in COUNTED_BY_A_WAY]
)
def test_a_composed_distinct_count_of_a_name_its_table_holds_no_key_of_is_composed_and_routed_as_by_routes_it(
    pkg, counted, used, chosen_by
):
    out = _dry(
        pkg,
        {"metrics": ["emails_sent", {"n": f"count_distinct({counted})"}], "time": CALL_61["time"]},
    )
    assert (out["verdict"], out["reason"]) == ("composed", None)
    (entry,) = [e for e in out["routing"] if e["entity"] == "account"]
    assert (entry["used"], entry["chosen_by"]) == (used, chosen_by)
    grouped = _dry(pkg, {"metrics": ["emails_sent"], "by": [counted], "time": CALL_61["time"]})
    assert grouped["verdict"] == "defined"
    assert _less_who_asked(out["routing"]) == _less_who_asked(grouped["routing"])


@pytest.mark.parametrize(
    "counted, used, chosen_by", COUNTED_BY_A_WAY, ids=[c for c, _, _ in COUNTED_BY_A_WAY]
)
def test_a_composed_distinct_count_looked_up_by_a_way_reads_the_tables_by_reads_and_takes_its_unmatched_counts(
    pkg, counted, used, chosen_by
):
    # "With ... the same unmatched counts": on a dry run the counts are null, and the statement that
    # takes them is listed in `sql_also`, as it is for the call that groups by the name
    out = _dry(pkg, {"metrics": ["emails_sent", {"n": f"count_distinct({counted})"}]})
    grouped = _dry(pkg, {"metrics": ["emails_sent"], "by": [counted]})
    assert set(out["tables_read"]) == set(grouped["tables_read"])
    assert len(out["tables_read"]) > 1  # the way is travelled: more than the email sends
    assert set(out["physical_lineage"]["n"]) == set(out["tables_read"])
    fors = [s["for"] for s in out["sql_also"]]
    assert "unmatched" in fors and "unmatched" in [s["for"] for s in grouped["sql_also"]]
    assert fors == sorted(fors, key=SQL_ALSO_ORDER.index)
    assert out["null_reasons"]["unmatched"] == "dry_run"


def test_a_composed_distinct_count_looked_up_by_a_way_is_in_the_distinct_class(pkg):
    # "The result column is in the distinct class", whatever way reaches what it counts
    out = _dry(
        pkg, {"metrics": ["emails_sent", {"n": "count_distinct(account)"}], "by": ["status"]}
    )
    col = [c for c in out["columns"] if c["name"] == "n"][0]
    assert (col["basis"], col["definition"]) == ("composed", None)
    assert col["may_be_added_up"] == {"across_groups": False, "across_periods": None}
    assert [(c["name"], c["expr"]) for c in out["composed_columns"]] == [
        ("n", "count_distinct(account)")
    ]


def test_a_composed_distinct_count_of_a_key_its_table_holds_still_joins_nothing(pkg):
    # "A key the table holds is read alone and joins nothing", beside one that is looked up
    out = _dry(
        pkg,
        {
            "metrics": [
                "emails_sent",
                {"u": "count_distinct(user)"},
                {"n": "count_distinct(account)"},
            ]
        },
    )
    assert out["verdict"] == "composed"
    assert list(out["physical_lineage"]["u"]) == ["pigeon.email_sends"]
    assert "sender_user_id" in out["physical_lineage"]["u"]["pigeon.email_sends"]
    assert len(out["physical_lineage"]["n"]) > 1


def test_a_composed_distinct_count_of_an_entity_may_not_be_added_up_across_periods(pkg):
    # The distinct class: never added up across groups or across periods
    out = _dry(
        pkg,
        {
            "metrics": ["sms_sent", {"n": "count_distinct(account)"}],
            "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "now": NOW},
        },
    )
    col = [c for c in out["columns"] if c["name"] == "n"][0]
    assert col["may_be_added_up"] == {"across_groups": None, "across_periods": False}


def test_a_per_statistic_column_states_what_it_ran_over_and_leaves_the_member_count_to_a_run(pkg):
    out = _dry(pkg, {"metrics": ["avg_account_balance"], "time": {**CALL_61["time"]}})
    col = [c for c in out["columns"] if c["name"] == "avg_account_balance"][0]
    assert col["per"] == {"of": "account", "members": None}
    assert out["null_reasons"]["columns[].per.members"] == "dry_run"


# ----------------------------------------------------------------
def test_a_snapshot_by_week_states_each_weeks_calendar_closing_day(pkg):
    out = _dry(
        pkg,
        {
            "metrics": ["credit_balance"],
            "time": {"from": "2026-01-05", "to": "2026-03-01", "grain": "week", "now": NOW},
        },
    )
    assert out["verdict"] == "defined"
    col = [c for c in out["columns"] if c["name"] == "credit_balance"][0]
    assert col["marks"] == ["snapshot"]
    assert col["may_be_added_up"] == {"across_groups": None, "across_periods": False}
    assert len(col["read_on"]) == 8
    assert col["read_on"][:2] == [
        {"period": "2026-01-05", "day": "2026-01-11"},
        {"period": "2026-01-12", "day": "2026-01-18"},
    ]
    assert col["read_on"][-1] == {"period": "2026-02-23", "day": "2026-03-01"}


@pytest.mark.parametrize("fill, set_by", [(None, "package"), ("zero", "call"), ("none", "call")])
def test_fill_and_who_set_it_are_stated_on_a_dry_run(pkg, fill, set_by):
    time = {"from": "2026-01-01", "to": "2026-01-31", "grain": "day", "now": NOW}
    if fill is not None:
        time["fill"] = fill
    out = _dry(pkg, {"metrics": ["emails_sent"], "where": ["account.plan = 'free'"], "time": time})
    assert out["time"]["empty_periods"]["fill"] == (fill or "none")
    assert out["time"]["empty_periods"]["set_by"] == set_by


def test_fill_zero_with_a_grain_and_no_window_is_answered_and_stated(pkg):
    # It fills from the first period that has a row up to data_through, so the call is not refused,
    # and the reply says what was done and who asked
    out = _dry(
        pkg, {"metrics": ["emails_sent"], "time": {"grain": "month", "fill": "zero", "now": NOW}}
    )
    assert (out["verdict"], out["reason"], out["errors"]) == ("defined", None, [])
    assert (out["time"]["grain"], out["time"]["fill"], out["time"]["from"], out["time"]["to"]) == (
        "month",
        "zero",
        None,
        None,
    )
    assert (out["time"]["empty_periods"]["fill"], out["time"]["empty_periods"]["set_by"]) == (
        "zero",
        "call",
    )
    assert "data_through" in [s["for"] for s in out["sql_also"]]


# The counts of unmatched rows are their own statement, listed in sql_also as unmatched; every table
# looked up for something other than the key it carries has its count
@pytest.mark.parametrize(
    "call",
    [
        {"metrics": ["sms_sent"], "by": ["account.plan"]},
        {"metrics": ["emails_sent"], "by": ["account.region"]},
        {"metrics": ["emails_sent"], "by": ["account"]},
        {"metrics": ["emails_sent"], "by": ["campaign.account.plan"]},
    ],
    ids=["Q1", "Q3", "Q6", "Q10"],
)
def test_a_call_that_looks_a_table_up_lists_its_unmatched_statement(pkg, call):
    out = _dry(pkg, call)
    assert out["verdict"] == "defined"
    fors = [s["for"] for s in out["sql_also"]]
    assert "unmatched" in fors
    assert fors == sorted(fors, key=SQL_ALSO_ORDER.index)


def test_limit_and_offset_are_echoed(pkg):
    out = _dry(pkg, {**CALL_61, "limit": 10, "offset": 20})
    assert (out["limit"], out["offset"]) == (10, 20)


# ---------------------------------------------------------------- stateless
def test_the_same_call_gives_equal_replies_in_either_order(pkg):
    other = {"metrics": ["sms_cost"], "time": CALL_61["time"]}
    first = (_dry(pkg, CALL_61), _dry(pkg, other))
    second = (_dry(pkg, other), _dry(pkg, CALL_61))
    assert first[0] == second[1] and first[1] == second[0]


def test_dry_runs_made_at_once_from_several_threads_each_give_what_they_give_alone(pkg):
    # "The eight public functions may be called from several threads of one process at once ... and
    # each call's result is what it would be alone"; a `Package` "is safe to share between threads
    # and callers". Four different calls, each made twice, all at the same moment. Every call sets
    # `time.now`: left out, the engine reads its own clock, and two replies to one call would differ
    # in `time.now` with nothing wrong
    calls = [
        CALL_61,
        CALL_67,
        CALL_62,
        {"metrics": ["accounts"], "by": ["any(user).country"], "time": {"now": NOW}},
    ] * 2
    alone = [_dry(pkg, call) for call in calls]
    barrier = threading.Barrier(len(calls))
    got: list = [None] * len(calls)

    def run(i: int) -> None:
        try:
            barrier.wait(timeout=10)
            got[i] = _dry(pkg, calls[i])
        except BaseException as error:  # a thread's failure is shown as what it raised
            got[i] = error

    workers = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    assert got == alone
