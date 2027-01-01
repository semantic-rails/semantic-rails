"""The public API: the call, the result, the caller's view and the Package as Pydantic models.

Rules held, each by building or inspecting a type only (no function body is needed):
- The call's ten keys and the six keys of `time` are the whole call; any other key, at any level,
  is refused with Pydantic's `extra_forbidden` at its place, the input the translator is given.
  `for_` is an unknown key: input is read by the alias only.
- The call is strict: `"limit": "50"` and `"dry_run": "yes"` are refused, never converted; a bare
  string where a list is due is refused; `limit` below 1 and `offset` below 0 are refused; `fill`
  and `grain` outside their closed lists are refused.
- A `Package` dumps six keys in order, refuses a `connection` key, keeps its findings as a tuple,
  and cannot be changed."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from semantic_rails import CallerView, Package, QueryResult, RowCondition
from semantic_rails.call import Call, CallTime

FULL_CALL = {
    "metrics": [
        "emails_sent",
        "sending_accounts",
        {"emails_per_account": "emails_sent / sending_accounts"},
    ],
    "by": ["account.plan"],
    "where": ["campaign.channel = 'newsletter'"],
    "for": ["account with sms_sent > 1 over window"],
    "having": ["emails_sent > 100"],
    "time": {
        "from": "2026-01",
        "to": "2026-06",
        "grain": "month",
        "clock": "sent_at",
        "fill": "zero",
        "now": "2026-07-01T00:00:00Z",
    },
    "order": ["emails_sent desc"],
    "limit": 50,
    "offset": 0,
    "dry_run": False,
}

WORKED_CALLS = {
    "6.1": {
        "metrics": ["emails_sent"],
        "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03"},
    },
    "6.2": {
        "metrics": [
            "emails_sent",
            "sending_accounts",
            {"emails_per_account": "emails_sent / sending_accounts"},
        ],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
    },
    "6.4": {"metrics": ["accounts"], "by": ["user.country"]},
    "6.7": {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
        "dry_run": True,
    },
}

CALL_KEYS = [
    "metrics",
    "by",
    "where",
    "for",
    "having",
    "time",
    "order",
    "limit",
    "offset",
    "dry_run",
]
TIME_KEYS = ["from", "to", "grain", "clock", "fill", "now"]

RESULT_KEYS = [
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
    "not_measured",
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
    "statement_sent",
    "null_reasons",
]

INVALID_REQUEST_REPLY = {
    "verdict": "invalid_request",
    "reason": None,
    "message": "the call could not be read",
    "subject": None,
    "computed": None,
    "package": "pigeon",
    "revision": "0123456789ab",
    "columns": [],
    "rows": None,
    "rows_total": None,
    "offset": 0,
    "limit": 50,
    "next_offset": None,
    "order": [],
    "column_summaries": None,
    "time": None,
    "for": [],
    "unmatched": None,
    "not_measured": [],
    "routing": [],
    "composed_columns": [],
    "options": [],
    "closest": [],
    "instead": [],
    "errors": [
        {
            "at": "time.through",
            "problem": "unknown key",
            "fix": 'write "to"; both ends are included',
        }
    ],
    "not_permitted": None,
    "warehouse_error": None,
    "definitions_used": [],
    "tables_read": None,
    "physical_lineage": None,
    "sql": None,
    "sql_also": [],
    "caller_view": None,
    "dry_run": False,
    "statement_sent": False,
    "null_reasons": {},
}

PACKAGE = {
    "name": "pigeon",
    "root": "pigeon",
    "revision": "0123456789ab",
    "warehouse": "duckdb",
    "timezone": "UTC",
    "findings": [],
}


def _refusal(call: dict) -> list[tuple[str, tuple]]:
    with pytest.raises(ValidationError) as info:
        Call.model_validate(call)
    return [(e["type"], tuple(e["loc"])) for e in info.value.errors()]


# ---------------------------------------------------------------- the call
def test_the_full_call_of_the_reference_validates():
    Call.model_validate(FULL_CALL)


@pytest.mark.parametrize("name", sorted(WORKED_CALLS))
def test_each_worked_call_of_the_reference_validates(name):
    Call.model_validate(WORKED_CALLS[name])


def test_a_call_dumps_its_ten_keys_in_order_with_from_and_for():
    out = Call.model_validate(FULL_CALL).model_dump(mode="json")
    assert list(out) == CALL_KEYS
    assert list(out["time"]) == TIME_KEYS
    assert out == FULL_CALL


def test_a_call_cannot_be_changed_once_built():
    call = Call.model_validate(WORKED_CALLS["6.1"])
    with pytest.raises(ValidationError):
        call.limit = 10


@pytest.mark.parametrize(
    "key",
    [
        "group_by",
        "select",
        "routes",
        "totals",
        "connection",
        "caller_view",
        "timeout_s",
        "query_tag",
        "for_",
    ],
)
def test_an_unknown_top_level_key_is_refused_at_its_name(key):
    call = {"metrics": ["emails_sent"], key: ["x"]}
    assert ("extra_forbidden", (key,)) in _refusal(call)


@pytest.mark.parametrize("key", ["through", "start", "end", "from_"])
def test_an_unknown_key_inside_time_is_refused_at_its_place(key):
    call = {"metrics": ["emails_sent"], "time": {"from": "2026-01", key: "2026-06"}}
    assert ("extra_forbidden", ("time", key)) in _refusal(call)


def test_the_old_end_key_of_the_reference_is_refused_at_time_through():
    call = {
        "metrics": ["emails_sent"],
        "time": {"from": "2026-01", "through": "2026-06", "grain": "month"},
    }
    assert [loc for _, loc in _refusal(call)] == [("time", "through")]


@pytest.mark.parametrize(
    "call, place",
    [
        ({"metrics": ["emails_sent"], "limit": "50"}, ("limit",)),
        ({"metrics": ["emails_sent"], "dry_run": "yes"}, ("dry_run",)),
        ({"metrics": ["emails_sent"], "limit": 0}, ("limit",)),
        ({"metrics": ["emails_sent"], "offset": -1}, ("offset",)),
        ({"metrics": ["emails_sent"], "where": "status = 'delivered'"}, ("where",)),
        ({"metrics": "emails_sent"}, ("metrics",)),
        (
            {
                "metrics": ["emails_sent"],
                "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "fill": "yes"},
            },
            ("time", "fill"),
        ),
        (
            {
                "metrics": ["emails_sent"],
                "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "fill": False},
            },
            ("time", "fill"),
        ),
        (
            {
                "metrics": ["emails_sent"],
                "time": {"from": "2026-01", "to": "2026-06", "grain": "fortnight"},
            },
            ("time", "grain"),
        ),
    ],
    ids=[
        "limit_as_text",
        "dry_run_as_text",
        "limit_below_one",
        "negative_offset",
        "bare_string_where",
        "bare_string_metrics",
        "fill_outside_its_list",
        "fill_false",
        "unknown_grain",
    ],
)
def test_a_value_of_the_wrong_type_or_outside_its_list_is_refused_at_its_key(call, place):
    places = [loc[: len(place)] for _, loc in _refusal(call)]
    assert place in places


def test_call_time_reads_from_by_its_alias():
    assert CallTime.model_validate({"from": "2026-01", "to": "2026-03"}).from_ == "2026-01"


# ---------------------------------------------------------------- the result
def test_query_result_has_the_references_keys_in_order_less_caveats():
    names = [f.alias or name for name, f in QueryResult.model_fields.items()]
    names.remove("sql_remembered")  # a key only when a statement was not sent
    assert names == RESULT_KEYS
    assert len(RESULT_KEYS) == 36 and "caveats" not in RESULT_KEYS


def test_the_references_invalid_request_reply_validates_and_dumps_back_equal():
    result = QueryResult.model_validate(INVALID_REQUEST_REPLY)
    out = result.model_dump(mode="json")
    assert list(out) == RESULT_KEYS
    assert out == INVALID_REQUEST_REPLY


@pytest.mark.parametrize("key", ["fix", "for_", "next_page", "result_id", "caveats"])
def test_a_result_refuses_an_unknown_key(key):
    with pytest.raises(ValidationError) as info:
        QueryResult.model_validate({**INVALID_REQUEST_REPLY, key: None})
    assert ("extra_forbidden", (key,)) in [
        (e["type"], tuple(e["loc"])) for e in info.value.errors()
    ]


@pytest.mark.parametrize(
    "field, value",
    [("verdict", "maybe"), ("reason", "too_big"), ("null_reasons", {"rows": "skipped"})],
)
def test_a_result_refuses_a_value_outside_its_closed_list(field, value):
    with pytest.raises(ValidationError):
        QueryResult.model_validate({**INVALID_REQUEST_REPLY, field: value})


def test_a_result_cannot_be_changed_once_built():
    result = QueryResult.model_validate(INVALID_REQUEST_REPLY)
    with pytest.raises(ValidationError):
        result.verdict = "defined"


# ---------------------------------------------------------------- the caller's view
def test_an_empty_view_hides_nothing_conditions_nothing_accepts_shared_and_sees_sql():
    view = CallerView()
    assert (view.hidden_names, dict(view.row_conditions), view.shared, view.sees_sql) == (
        frozenset(),
        {},
        "accept",
        True,
    )


def test_a_view_is_built_by_keyword_as_the_reference_draws_it():
    view = CallerView(
        row_conditions={"account": RowCondition(where="region = :region", params={"region": "EU"})}
    )
    assert view.row_conditions["account"].params == {"region": "EU"}


def test_a_view_is_built_from_a_plain_value():
    view = CallerView.model_validate(
        {
            "hidden_names": ["sms_cost"],
            "row_conditions": {
                "user": {"where": "country = :country", "params": {"country": "US"}}
            },
            "sees_sql": False,
        }
    )
    assert view.hidden_names == frozenset({"sms_cost"})
    assert view.row_conditions["user"].where == "country = :country"


@pytest.mark.parametrize(
    "model, value",
    [
        (CallerView, {"hidden": ["sms_cost"]}),
        (CallerView, {"sees_sql": True, "connection": {}}),
        (
            RowCondition,
            {"where": "region = :region", "params": {"region": "EU"}, "entity": "account"},
        ),
    ],
)
def test_a_view_refuses_an_unknown_key(model, value):
    with pytest.raises(ValidationError) as info:
        model.model_validate(value)
    assert "extra_forbidden" in [e["type"] for e in info.value.errors()]


def test_shared_takes_accept_or_none_only():
    with pytest.raises(ValidationError):
        CallerView(shared="tighten")


def test_a_row_condition_needs_its_where_and_its_params():
    with pytest.raises(ValidationError):
        RowCondition.model_validate({"where": "region = :region"})


def test_a_view_cannot_be_changed_once_built():
    view = CallerView()
    with pytest.raises(ValidationError):
        view.sees_sql = False


# CallerView has a field serializer that dumps hidden_names sorted.
def test_a_view_dumps_its_hidden_names_sorted():
    names = ["sms_cost", "account.region", "delivery_rate", "owner", "user"]
    view = CallerView(hidden_names=frozenset(names))
    assert view.model_dump(mode="json")["hidden_names"] == sorted(names)


# ---------------------------------------------------------------- the Package
def test_a_package_dumps_six_keys_in_order():
    out = Package.model_validate(PACKAGE).model_dump(mode="json")
    assert list(out) == ["name", "root", "revision", "warehouse", "timezone", "findings"]


def test_a_package_refuses_a_connection():
    with pytest.raises(ValidationError) as info:
        Package.model_validate({**PACKAGE, "connection": {"path": "pigeon.duckdb"}})
    assert ("extra_forbidden", ("connection",)) in [
        (e["type"], tuple(e["loc"])) for e in info.value.errors()
    ]


def test_a_package_keeps_its_findings_as_a_tuple():
    finding = {
        "code": "route_needed",
        "severity": "warning",
        "file": "graph.yml",
        "line": None,
        "problem": "p",
        "fix": "email_sends -> account: through user",
    }
    assert isinstance(Package.model_validate({**PACKAGE, "findings": [finding]}).findings, tuple)


def test_a_package_cannot_be_changed_once_built():
    package = Package.model_validate(PACKAGE)
    with pytest.raises(ValidationError):
        package.revision = "ffffffffffff"
