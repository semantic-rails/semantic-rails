"""The typed result: the shape of QueryResult and its nested models (result.py).

- one verdict of six; reason one of six.
- every summary has its four keys.
- time keeps the call's own keys ("from" by its alias); now is a UTC moment dumped with a trailing
  Z; empty_periods' closed sets.
- an unmatched entry has ten keys, and its case one of eight (unknown and blank values: blank_key,
  no_member, no_version, two_versions, snapshot_missing).
- chosen_by's five values; a reading by name is a role or any().
- the caller_view echo holds the applied entities and sees_sql, nothing else.
- closest uses the catalog's seven kinds; instead's send may be null; not_permitted's four causes
  (the fail-closed refusal).
- null_reasons holds one of three reasons per path."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from semantic_rails.reports import MeasureEntry
from semantic_rails.result import (
    ColumnSummary,
    GroupColumn,
    MayBeAddedUp,
    OtherStatement,
    QueryResult,
    ResultTime,
    TimeColumn,
    Unmatched,
    ValueColumn,
    WarehouseError,
    withhold_from_caller,
)

REPLIES = [
    "6.1 defined",
    "6.2 composed",
    "6.3 more_than_one_meaning",
    "6.4 not_available no_route",
    "6.5 invalid_request",
    "6.6 failed",
    "6.6 failed timeout",
    "6.7 dry run",
    "6.1 withheld",
    "6.3 withheld",
    "6.6 withheld",
    "6.8 paging",
    "6.8 snapshot",
    "6.8 snapshot dry run",
    "2.6 moment",
    "2.7 for entry",
    "6.4 not_defined",
    "not_permitted",
    "orphans",
    "6.7 withheld dry run",
    "6.8 empty periods left out",
    "6.8 empty periods filled",
]


def ordered(value) -> str:
    """JSON text that keeps key order, so equal text means equal values in the same order."""
    return json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------- the whole reply
def test_the_reply_of_6_1_dumps_back_equal_key_for_key_and_in_order(ex):
    j = ex.reply_6_1()
    assert ordered(QueryResult.model_validate(j).model_dump(mode="json")) == ordered(j)


def test_the_reply_has_the_keys_of_the_reference_in_order_less_caveats(ex):
    dump = QueryResult.model_validate(ex.reply_6_1()).model_dump(mode="json")
    assert list(dump) == ex.TOP_KEYS
    assert len(ex.TOP_KEYS) == 36 and "caveats" not in ex.TOP_KEYS


@pytest.mark.parametrize("name", REPLIES)
def test_every_worked_reply_of_the_reference_validates_and_dumps_back_equal(query_reply, name):
    j = query_reply(name)
    r = QueryResult.model_validate(j)
    assert ordered(r.model_dump(mode="json")) == ordered(j)


@pytest.mark.parametrize(
    "key",
    [
        "verdict",
        "reason",
        "message",
        "subject",
        "computed",
        "package",
        "revision",
        "columns",
        "rows",
        "rows_total",
        "offset",
        "limit",
        "next_offset",
        "order",
        "column_summaries",
        "time",
        "for",
        "unmatched",
        "routing",
        "composed_columns",
        "options",
        "closest",
        "instead",
        "errors",
        "not_permitted",
        "warehouse_error",
        "definitions_used",
        "tables_read",
        "physical_lineage",
        "sql",
        "sql_also",
        "caller_view",
        "dry_run",
        "null_reasons",
    ],
)
def test_a_reply_missing_any_key_is_refused(ex, key):
    j = ex.reply_6_1()
    del j[key]
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_an_unknown_top_level_key_is_refused(ex):
    j = ex.reply_6_1()
    j["fix"] = "no reply has a top-level fix"
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize("python_name, key", [("for_", "for")])
def test_a_key_python_cannot_spell_is_read_by_its_alias_only(ex, python_name, key):
    j = ex.reply_6_1()
    j[python_name] = j.pop(key)
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_time_from_is_read_by_its_alias_only(ex):
    j = ex.reply_6_1()
    j["time"]["from_"] = j["time"].pop("from")
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_a_reply_cannot_be_changed_after_it_is_built(ex):
    r = QueryResult.model_validate(ex.reply_6_1())
    with pytest.raises(ValidationError):
        r.verdict = "composed"


def test_two_replies_built_from_the_same_json_are_equal(ex):
    assert QueryResult.model_validate(ex.reply_6_1()) == QueryResult.model_validate(ex.reply_6_1())


# ---------------------------------------------------------------- verdict and reason
@pytest.mark.parametrize(
    "verdict",
    ["defined", "composed", "more_than_one_meaning", "not_available", "invalid_request", "failed"],
)
def test_each_of_the_six_verdicts_is_accepted(ex, verdict):
    j = ex.reply_6_1()
    j["verdict"] = verdict
    assert QueryResult.model_validate(j).verdict == verdict


@pytest.mark.parametrize("verdict", ["ok", "error", "refused", "DEFINED", "ambiguous"])
def test_a_verdict_outside_the_six_is_refused(ex, verdict):
    j = ex.reply_6_1()
    j["verdict"] = verdict
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize(
    "reason",
    ["not_defined", "raw_column", "forbidden_by_rule", "unsupported", "no_route", "not_permitted"],
)
def test_each_of_the_six_reasons_is_accepted(ex, reason):
    j = ex.reply_6_4()
    j["reason"] = reason
    assert QueryResult.model_validate(j).reason == reason


@pytest.mark.parametrize("reason", ["RESULT_TOO_LARGE", "policy_denied", "ambiguous"])
def test_a_reason_outside_the_six_is_refused(ex, reason):
    j = ex.reply_6_4()
    j["reason"] = reason
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


# ---------------------------------------------------------------- columns
def test_a_time_column_dumps_exactly_name_kind_type_grain(ex):
    j = ex.reply_6_2()
    dump = QueryResult.model_validate(j).model_dump(mode="json")
    assert list(dump["columns"][0]) == ["name", "kind", "type", "grain"]
    assert isinstance(QueryResult.model_validate(j).columns[0], TimeColumn)


def test_a_group_column_dumps_exactly_name_kind_type(ex):
    r = QueryResult.model_validate(ex.reply_6_1())
    assert list(r.model_dump(mode="json")["columns"][0]) == ["name", "kind", "type"]
    assert isinstance(r.columns[0], GroupColumn)


def test_a_value_column_dumps_every_field_but_grain(ex):
    r = QueryResult.model_validate(ex.reply_6_1())
    assert list(r.model_dump(mode="json")["columns"][1]) == [
        "name",
        "kind",
        "basis",
        "definition",
        "type",
        "unit",
        "clock",
        "computed_over",
        "per",
        "may_be_added_up",
        "total",
        "read_on",
        "marks",
    ]
    assert isinstance(r.columns[1], ValueColumn)


@pytest.mark.parametrize(
    "column, extra",
    [
        (0, ("grain", "month")),
        (1, ("grain", "month")),
        (0, ("total", 4)),
        (0, ("basis", "defined")),
    ],
)
def test_a_field_of_another_kind_on_a_column_is_refused(ex, column, extra):
    j = ex.reply_6_1()
    j["columns"][column][extra[0]] = extra[1]
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_a_column_kind_outside_time_group_value_is_refused(ex):
    j = ex.reply_6_1()
    j["columns"][0]["kind"] = "dimension"
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize(
    "t", ["integer", "decimal", "float", "string", "boolean", "date", "timestamp"]
)
def test_each_column_type_of_the_closed_list_is_accepted(ex, t):
    j = ex.reply_6_1()
    j["columns"][0]["type"] = t
    assert QueryResult.model_validate(j).columns[0].type == t


@pytest.mark.parametrize("t", ["text", "bigint", "DOUBLE", "number"])
def test_a_column_type_outside_the_list_is_refused(ex, t):
    j = ex.reply_6_1()
    j["columns"][0]["type"] = t
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize("over", ["period", "window", "to_date", "all_time", "earlier_period"])
def test_each_computed_over_value_is_accepted(ex, over):
    j = ex.reply_6_1()
    j["columns"][1]["computed_over"] = over
    assert QueryResult.model_validate(j).columns[1].computed_over == over


def test_a_computed_over_outside_the_five_is_refused(ex):
    j = ex.reply_6_1()
    j["columns"][1]["computed_over"] = "row"
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize(
    "marks",
    [
        ["overlapping_groups"],
        ["window_not_applied"],
        ["snapshot"],
        ["overlapping_groups", "window_not_applied"],
    ],
)
def test_the_three_marks_are_accepted(ex, marks):
    j = ex.reply_6_1()
    j["columns"][1]["marks"] = marks
    assert QueryResult.model_validate(j).columns[1].marks == marks


def test_a_mark_outside_the_three_is_refused(ex):
    j = ex.reply_6_1()
    j["columns"][1]["marks"] = ["fanout"]
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_a_decimal_value_and_its_total_stay_strings(ex):
    j = ex.reply_snapshot()
    j["columns"][1]["total"] = "136863.53"  # A decimal total is a JSON string
    dump = QueryResult.model_validate(j).model_dump(mode="json")
    assert dump["rows"][0][1] == "136863.53"
    assert dump["columns"][1]["total"] == "136863.53"


def test_a_snapshot_column_carries_each_period_and_its_closing_day(ex):
    r = QueryResult.model_validate(ex.reply_snapshot())
    col = r.columns[1]
    assert col.marks == ["snapshot"]
    assert [d.day.isoformat() for d in col.read_on] == ex.CLOSING_DAYS_6_8
    assert col.read_on[0].period.isoformat() == "2026-01-05"
    assert col.may_be_added_up == MayBeAddedUp(across_groups=None, across_periods=False)


def test_a_per_statistic_column_states_its_members(ex):
    j = ex.reply_6_1()
    j["columns"][1]["per"] = {"of": "account", "members": None}  # A dry run
    dump = QueryResult.model_validate(j).model_dump(mode="json")
    assert dump["columns"][1]["per"] == {"of": "account", "members": None}


def test_the_overlapping_reading_keeps_its_true_total_beside_the_mark(ex):
    """Accounts by any(user).country, total 600 where the groups add to 977."""
    j = ex.reply_6_1()
    j["columns"][0]["name"] = "account.any(user).country"
    j["columns"][1].update(
        {
            "name": "accounts",
            "definition": "accounts",
            "clock": None,
            "may_be_added_up": {"across_groups": False, "across_periods": None},
            "total": 600,
            "marks": ["overlapping_groups"],
        }
    )
    r = QueryResult.model_validate(j)
    assert r.columns[1].total == 600
    assert r.columns[1].may_be_added_up.across_groups is False
    assert r.columns[1].marks == ["overlapping_groups"]


def test_may_be_added_up_is_the_one_form_in_the_result_and_the_catalog():
    assert ValueColumn.model_fields["may_be_added_up"].annotation is MayBeAddedUp
    assert MeasureEntry.model_fields["may_be_added_up"].annotation is MayBeAddedUp


# ---------------------------------------------------------------- summaries
def test_every_column_summary_has_its_four_keys(ex):
    dump = QueryResult.model_validate(ex.reply_paging()).model_dump(mode="json")
    for summary in dump["column_summaries"].values():
        assert list(summary) == ["values", "min", "max", "median"]


def test_a_column_summary_missing_a_key_is_refused():
    with pytest.raises(ValidationError):
        ColumnSummary.model_validate({"values": 4, "min": None, "max": None})


def test_a_decimal_summary_stays_a_string():
    s = ColumnSummary.model_validate(
        {"values": None, "min": "136863.53", "max": "136863.53", "median": "136863.53"}
    )
    assert s.model_dump(mode="json")["median"] == "136863.53"


# ---------------------------------------------------------------- time
def test_now_is_dumped_in_utc_with_a_trailing_z(ex):
    dump = QueryResult.model_validate(ex.reply_6_1()).model_dump(mode="json")
    assert dump["time"]["now"] == ex.NOW
    assert dump["time"]["now"].endswith("Z")


def test_time_echoes_the_call_keys_under_their_own_names(ex):
    dump = QueryResult.model_validate(ex.reply_6_1()).model_dump(mode="json")
    assert list(dump["time"])[:5] == ["from", "to", "grain", "clock", "fill"]
    assert (dump["time"]["from"], dump["time"]["to"]) == ("2026-01", "2026-03")


def test_time_without_now_is_refused(ex):
    j = ex.reply_6_1()
    del j["time"]["now"]
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_time_without_a_timezone_is_refused(ex):
    j = ex.reply_6_1()
    del j["time"]["timezone"]
    with pytest.raises(ValidationError):
        ResultTime.model_validate(j["time"])


@pytest.mark.parametrize(
    "field, bad", [("fill", "zeros"), ("set_by", "model"), ("set_by", "measure")]
)
def test_empty_periods_closed_sets(ex, field, bad):
    j = ex.reply_6_2()
    j["time"]["empty_periods"][field] = bad
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize("set_by", ["call", "package", "default"])
def test_empty_periods_set_by_the_call_the_package_or_the_default(ex, set_by):
    j = ex.reply_6_2()
    j["time"]["empty_periods"]["set_by"] = set_by
    assert QueryResult.model_validate(j).time.empty_periods.set_by == set_by


@pytest.mark.parametrize("moment", ["row_time", "now", "period_closing_day", "member_time"])
def test_each_moment_kind_is_accepted(ex, moment):
    j = ex.reply_moments()
    j["time"]["measures"][0]["moments"][0]["moment"] = moment
    assert QueryResult.model_validate(j).time.measures[0].moments[0].moment == moment


def test_a_moment_kind_outside_the_four_is_refused(ex):
    j = ex.reply_moments()
    j["time"]["measures"][0]["moments"][0]["moment"] = "valid_from"
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize("why", ["data_not_through", "window_cuts_it"])
def test_a_partial_period_says_why(ex, why):
    j = ex.reply_6_2()
    j["time"]["partial_periods"] = [{"period": "2026-06-01", "why": why}]
    assert QueryResult.model_validate(j).time.partial_periods[0].why == why


def test_data_through_from_is_last_row_only(ex):
    j = ex.reply_6_1()
    j["time"]["measures"][0]["data_through_from"] = "load_log"
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


# ---------------------------------------------------------------- unmatched
def test_an_unmatched_entry_dumps_its_ten_keys(ex):
    dump = QueryResult.model_validate(ex.reply_orphans()).model_dump(mode="json")
    for entry in dump["unmatched"]:
        assert list(entry) == [
            "measure",
            "step",
            "case",
            "rows",
            "keys",
            "filter",
            "period",
            "day",
            "of",
            "gaps",
        ]


@pytest.mark.parametrize(
    "case",
    [
        "blank_key",
        "no_member",
        "no_version",
        "two_versions",
        "no_any_member",
        "filter_untested",
        "blank_clock",
        "snapshot_missing",
    ],
)
def test_each_of_the_eight_unmatched_cases_is_accepted(case):
    u = Unmatched.model_validate(
        {
            "measure": "emails_sent",
            "step": "user",
            "case": case,
            "rows": 0,
            "keys": None,
            "filter": None,
            "period": None,
            "day": None,
            "of": None,
            "gaps": None,
        }
    )
    assert u.case == case


@pytest.mark.parametrize("case", ["orphan", "missing", "filters_untested", "blank"])
def test_an_unmatched_case_outside_the_eight_is_refused(case):
    with pytest.raises(ValidationError):
        Unmatched.model_validate(
            {
                "measure": "emails_sent",
                "step": "user",
                "case": case,
                "rows": 0,
                "keys": None,
                "filter": None,
                "period": None,
                "day": None,
                "of": None,
                "gaps": None,
            }
        )


def test_a_snapshot_missing_entry_holds_its_period_day_and_gap_setting(ex):
    r = QueryResult.model_validate(ex.reply_snapshot())
    first = r.unmatched[0]
    assert (first.case, first.step, first.rows) == ("snapshot_missing", "account", None)
    assert (first.period.isoformat(), first.day.isoformat(), first.gaps) == (
        "2026-01-05",
        "2026-01-11",
        "none",
    )


@pytest.mark.parametrize("gaps", ["none", "carry_forward"])
def test_the_gap_setting_is_none_or_carry_forward(gaps):
    u = Unmatched.model_validate(
        {
            "measure": "credit_balance",
            "step": "account",
            "case": "snapshot_missing",
            "rows": None,
            "keys": 0,
            "filter": None,
            "period": "2026-01-05",
            "day": "2026-01-11",
            "of": None,
            "gaps": gaps,
        }
    )
    assert u.gaps == gaps


def test_an_unmatched_entry_missing_a_key_is_refused():
    with pytest.raises(ValidationError):
        Unmatched.model_validate(
            {"measure": "emails_sent", "step": "user", "case": "no_member", "rows": 7, "keys": 1}
        )


# ---------------------------------------------------------------- sql_also, warehouse_error, null_reasons
@pytest.mark.parametrize("for_", ["rows_total", "total", "data_through", "unmatched"])
def test_each_sql_also_purpose_of_the_reference_is_accepted(for_):
    s = OtherStatement.model_validate({"for": for_, "sql": "SELECT ..."})
    assert s.model_dump(mode="json") == {"for": for_, "sql": "SELECT ..."}


def test_column_summaries_is_a_fifth_sql_also_purpose():
    s = OtherStatement.model_validate({"for": "column_summaries", "sql": "SELECT ..."})
    assert s.model_dump(mode="json") == {"for": "column_summaries", "sql": "SELECT ..."}


@pytest.mark.parametrize("for_", ["page", "answer", "summaries"])
def test_a_sql_also_purpose_outside_the_list_is_refused(for_):
    with pytest.raises(ValidationError):
        OtherStatement.model_validate({"for": for_, "sql": "SELECT ..."})


def test_a_sql_also_entry_is_read_by_its_alias_only():
    with pytest.raises(ValidationError):
        OtherStatement.model_validate({"for_": "total", "sql": "SELECT ..."})


@pytest.mark.parametrize("kind", ["warehouse_error", "timeout", "connection_failed"])
def test_a_warehouse_error_is_an_error_a_timeout_or_a_connection_that_failed(kind):
    # "`WarehouseError.kind` takes a third value, `connection_failed`"
    assert WarehouseError.model_validate({"kind": kind, "message": None, "code": None}).kind == kind


@pytest.mark.parametrize("kind", ["cost_guard", "row_limit", "result_too_large"])
def test_no_other_warehouse_error_kind_exists(kind):
    with pytest.raises(ValidationError):
        WarehouseError.model_validate({"kind": kind, "message": None, "code": None})


@pytest.mark.parametrize("why", ["dry_run", "withheld_from_caller", "failed"])
def test_each_null_reason_is_accepted(ex, why):
    j = ex.reply_6_1()
    j["null_reasons"] = {"rows": why}
    assert QueryResult.model_validate(j).null_reasons == {"rows": why}


@pytest.mark.parametrize("why", ["not_applicable", "hidden", "timeout"])
def test_a_null_reason_outside_the_three_is_refused(ex, why):
    j = ex.reply_6_1()
    j["null_reasons"] = {"rows": why}
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


# ---------------------------------------------------------------- a check not measured
@pytest.mark.parametrize(
    "check", ["unmatched", "rows_total", "data_through", "for", "total", "column_summaries"]
)
@pytest.mark.parametrize(
    "reason",
    ["warehouse_error", "timeout", "connection_failed", "memory_limit_exceeded", "out_of_time"],
)
def test_a_check_not_measured_is_one_of_six_with_one_of_five_reasons(ex, check, reason):
    j = {**ex.reply_6_1(), "not_measured": [{"check": check, "reason": reason}]}
    assert QueryResult.model_validate(j).model_dump(mode="json")["not_measured"] == [
        {"check": check, "reason": reason}
    ]


@pytest.mark.parametrize("entry", [("page", "timeout"), ("comparison_types", "timeout"),
                                   ("total", "skipped")])  # fmt: skip
def test_no_other_check_or_reason_exists(ex, entry):
    check, reason = entry
    j = {**ex.reply_6_1(), "not_measured": [{"check": check, "reason": reason}]}
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_a_reply_written_before_the_key_existed_reads_as_every_check_measured(ex):
    j = ex.reply_6_1()
    del j["not_measured"]
    assert QueryResult.model_validate(j).not_measured == []


def test_nested_models_are_frozen(ex):
    r = QueryResult.model_validate(ex.reply_6_1())
    with pytest.raises(ValidationError):
        r.time.timezone = "Europe/London"


def test_nested_models_refuse_unknown_keys(ex):
    j = ex.reply_6_1()
    j["routing"][0]["tables"] = ["email_sends"]
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_sql_remembered_is_a_key_only_when_a_statement_was_not_sent(ex):
    j = ex.reply_6_1()
    plain = QueryResult.model_validate(j)
    assert plain.sql_remembered == [] and "sql_remembered" not in plain.model_dump(mode="json")
    j["sql_remembered"] = [{"for": "unmatched", "sql": "SELECT 1"}]
    told = QueryResult.model_validate(j)
    assert told.model_dump(mode="json")["sql_remembered"] == j["sql_remembered"]
    withheld = withhold_from_caller(told)
    assert withheld == withhold_from_caller(plain)
    assert "sql_remembered" not in withheld.model_dump(mode="json")


# ---------------------------------------------------------------- python names
def test_a_key_python_cannot_spell_is_the_attribute_with_a_trailing_underscore(ex):
    j = ex.reply_for_entry()
    r = QueryResult.model_validate(j)
    assert r.for_[0].entity == "account"
    assert r.time.from_ == "2026-01"
    assert [s.for_ for s in r.sql_also] == [e["for"] for e in j["sql_also"]]


# ---------------------------------------------------------------- what a refusal carries
@pytest.mark.parametrize(
    "kind", ["measure", "metric", "dimension", "attribute", "entity", "role", "clock"]
)
def test_closest_kind_is_one_of_the_catalogs_seven(ex, kind):
    j = ex.reply_not_defined()
    j["closest"][0]["kind"] = kind
    assert QueryResult.model_validate(j).closest[0].kind == kind


@pytest.mark.parametrize("kind", ["model", "table", "link"])
def test_a_closest_kind_outside_the_seven_is_refused(ex, kind):
    j = ex.reply_not_defined()
    j["closest"][0]["kind"] = kind
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize(
    "cause", ["hidden_name", "cannot_reach", "no_single_way", "unchecked_read"]
)
def test_each_not_permitted_cause_of_the_reference_is_accepted(ex, cause):
    j = ex.reply_not_permitted()
    j["not_permitted"]["cause"] = cause
    assert QueryResult.model_validate(j).not_permitted.cause == cause


@pytest.mark.parametrize("cause", ["policy_denied", "row_filter", "hidden"])
def test_a_not_permitted_cause_outside_the_four_is_refused(ex, cause):
    j = ex.reply_not_permitted()
    j["not_permitted"]["cause"] = cause
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


def test_an_instead_entry_may_have_no_call_to_send(ex):
    """Send is null when the fix is a package change or another function."""
    j = ex.reply_not_defined()
    j["instead"] = [
        {"send": None, "means": "add a member table"},
        {"send": {"by": ["account"]}, "means": "group by the entity's key"},
    ]
    dump = QueryResult.model_validate(j).model_dump(mode="json")
    assert [i["send"] for i in dump["instead"]] == [None, {"by": ["account"]}]


@pytest.mark.parametrize(
    "chosen_by", ["own_key", "caller_chain", "package_route", "single_way", "measure_prefix", None]
)
def test_each_way_a_route_is_chosen_by_is_accepted(ex, chosen_by):
    j = ex.reply_6_1()
    j["routing"][0]["chosen_by"] = chosen_by
    assert QueryResult.model_validate(j).routing[0].chosen_by == chosen_by


def test_a_route_chosen_by_anything_else_is_refused(ex):
    j = ex.reply_6_1()
    j["routing"][0]["chosen_by"] = "home_table"
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)


@pytest.mark.parametrize("kind, ok", [("role", True), ("any", True), ("chain", False)])
def test_a_reading_by_name_is_a_role_or_any(ex, kind, ok):
    j = ex.reply_6_4()
    j["routing"][0]["by_name"][0]["kind"] = kind
    if ok:
        assert QueryResult.model_validate(j).routing[0].by_name[0].kind == kind
    else:
        with pytest.raises(ValidationError):
            QueryResult.model_validate(j)


# ---------------------------------------------------------------- no caveats; definitions; the caller's view
def test_a_query_result_has_no_caveats_field():
    assert "caveats" not in QueryResult.model_fields


@pytest.mark.parametrize(
    "value",
    [
        [],
        [{"on": "emails_sent", "kind": "measure", "applies_to": None, "text": "<the caveat line>"}],
    ],
    ids=["empty", "one entry"],
)
def test_a_reply_with_a_caveats_key_is_refused(ex, value):
    j = ex.reply_6_1()
    j["caveats"] = value
    with pytest.raises(ValidationError) as caught:
        QueryResult.model_validate(j)
    assert ("extra_forbidden", ("caveats",)) in [
        (e["type"], tuple(e["loc"])) for e in caught.value.errors()
    ]


def test_the_result_module_holds_no_caveat_model():
    import semantic_rails.result as result_module

    assert not hasattr(result_module, "Caveat")


@pytest.mark.parametrize(
    "kind, ok",
    [("measure", True), ("metric", True), ("link", True), ("dimension", False), ("model", False)],
)
def test_a_definition_used_is_a_measure_a_metric_or_a_link(ex, kind, ok):
    j = ex.reply_6_1()
    j["definitions_used"][0]["kind"] = kind
    if ok:
        assert QueryResult.model_validate(j).definitions_used[0].kind == kind
    else:
        with pytest.raises(ValidationError):
            QueryResult.model_validate(j)


def test_the_caller_view_echo_holds_the_entities_applied_and_sees_sql_only(ex):
    """No condition text, value, hidden name or table name is echoed."""
    j = ex.reply_6_1()
    j["caller_view"] = {"row_conditions_applied": ["account"], "sees_sql": True}
    assert QueryResult.model_validate(j).model_dump(mode="json")["caller_view"] == j["caller_view"]
    j["caller_view"]["hidden_names"] = ["sms_cost"]
    with pytest.raises(ValidationError):
        QueryResult.model_validate(j)
