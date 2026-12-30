"""The public API: `connection=` given an executor.

- "Given an executor, the engine opens no driver and no connection of its own, runs every statement of the
  call through `execute` ..., closes nothing ... A dry run calls it never." So does a refusal decided before
  SQL is built, and a call that could not be read.
- "A row that lacks a column the statement names, or a return value that is not a sequence of mappings, is
  the verdict `failed` with a `warehouse_error`, never a crash and never a partial answer."
- "An exception out of `execute` is the verdict `failed` with `warehouse_error`: kind `timeout` for a
  `TimeoutError`, the general kind otherwise, and the exception's own text as the message (withheld when
  `sees_sql` is false). Nothing partial is returned." "A connection that is an executor
  never gives this kind [`connection_failed`]: the engine opens nothing there", so a `ConnectionError` out of
  `execute` is the general kind, on `query` and on `values`.
- "`timeout_s` or `query_tag` given together with an executor is `ArgumentInvalid` naming the argument, with
  the fix "set it in your executor": it is never accepted and ignored."
- "Anything that is neither a mapping nor has a callable `execute` is `ArgumentInvalid` naming `connection`."
- Which reads those two: "`query` never raises for an argument. So on `query` a `connection` that is
  neither a mapping nor an object with a callable `execute` is `invalid_request` with `errors[].at`
  `"connection"`, and `timeout_s` or `query_tag` given together with an executor is
  `invalid_request` at `"timeout_s"` or `"query_tag"`, with the fix "set it in your executor". On
  `values`, `check_package`, `profile` and `export_contract` the same faults raise
  `ArgumentInvalid`". And "`check_package` and `profile` keep their own `timeout_s` beside an
  executor ... It is never `ArgumentInvalid` there."
- "`check_package`'s bound is per item ... so after an item is stopped or fails ... the check ...
  goes on with the next item ... Through an executor there is nothing to reopen." An executor that
  raises on the first statement fails that item only: later statements are still sent to it, and the
  report holds more items than the one that failed."""

from __future__ import annotations

import dataclasses
import json
import sys
import types
from collections.abc import Sequence

import pytest

from semantic_rails import (
    ArgumentInvalid,
    CallerView,
    CheckReport,
    Profile,
    QueryResult,
    RowCondition,
    Values,
    check_package,
    export_contract,
    profile,
    query,
    values,
)
from semantic_rails._warehouse_errors import driver_kind
from semantic_rails.contracts.model import Contract

NOW = "2026-07-01T00:00:00Z"
CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "now": NOW},
}
CALL_67 = {
    "metrics": ["emails_sent"],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month", "now": NOW},
}
BOOM = "the-executors-own-text-4f1b7c"  # what a fake's exception says
SECRET_REGION = "region-value-9d2e41"  # a value of a caller's row condition


class Recording:
    """A small fake executor. It records every statement it is sent, then answers with `answer`: canned
    rows, or an exception to raise. It also counts calls of `close`, which the engine never makes."""

    def __init__(self, answer=(), *, supports_parameters=None):
        self.calls: list[tuple[str, object]] = []
        self.closed = 0
        self._answer = answer
        if supports_parameters is not None:  # absent unless given: "read as false when absent"
            self.supports_parameters = supports_parameters

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if isinstance(self._answer, BaseException):
            raise self._answer
        return self._answer

    def close(self):
        self.closed += 1


def failing(**kw) -> Recording:
    return Recording(RuntimeError(BOOM), **kw)


def on_account(value=SECRET_REGION, **kw) -> CallerView:
    return CallerView(
        row_conditions={
            "account": RowCondition(where="region = :region", params={"region": value})
        },
        **kw,
    )


# ---------------------------------------------------------------- when the executor is never called
def test_a_dry_run_never_calls_the_executor_and_gives_the_dry_run_it_gives_without_one(pkg):
    # "A dry run calls it never"
    fake = Recording()
    out = query(pkg, CALL_67, dry_run=True, connection=fake).model_dump(mode="json")
    assert (out["verdict"], out["dry_run"], out["warehouse_error"]) == ("defined", True, None)
    assert fake.calls == [] and fake.closed == 0
    assert out == query(pkg, CALL_67, dry_run=True).model_dump(mode="json")


def test_a_dry_run_under_a_row_condition_never_calls_the_executor(pkg):
    fake = Recording(supports_parameters=True)
    out = query(pkg, CALL_61, dry_run=True, connection=fake, caller_view=on_account())
    assert out.dry_run is True and out.warehouse_error is None
    assert fake.calls == []


@pytest.mark.parametrize(
    "call, verdict",
    [
        ({"metrics": ["accounts"], "by": ["user.country"]}, "not_available"),
        (
            {"metrics": ["emails_sent"], "time": {"from": "2026-01", "through": "2026-06"}},
            "invalid_request",
        ),  # 6.5
        ({"metrics": ["hours_to_first_email"]}, "not_available"),
    ],
    ids=["no_route", "invalid_request", "not_defined"],
)
def test_a_refusal_decided_before_sql_is_built_never_calls_the_executor(pkg, call, verdict):
    # Query talks to a warehouse "unless a dry run, or a refusal decided before SQL is built"
    fake = Recording()
    assert query(pkg, call, connection=fake).verdict == verdict
    assert fake.calls == []


# ---------------------------------------------------------------- a run goes through execute
def test_a_run_sends_its_statement_to_the_executor_as_text_and_a_sequence_of_params(pkg):
    # The engine opens nothing of its own (the unit guard), so the only way a statement leaves is
    # execute
    fake = failing()
    query(pkg, CALL_61, connection=fake)
    assert fake.calls
    sql, params = fake.calls[0]
    assert isinstance(sql, str) and sql.strip()
    assert isinstance(params, Sequence) and not isinstance(params, (str, bytes))
    assert len(params) == 0  # no caller's condition, so nothing to bind


def test_the_engine_closes_nothing(pkg):
    # "closes nothing"
    fake = failing()
    query(pkg, CALL_61, connection=fake)
    assert fake.closed == 0


def test_the_same_package_serves_a_call_with_an_executor_and_stays_unchanged(pkg):
    before = pkg.model_dump(mode="json")
    query(pkg, CALL_61, connection=failing())
    assert pkg.model_dump(mode="json") == before


# ---------------------------------------------------------------- an exception out of execute
@pytest.mark.parametrize(
    "error, kind",
    [
        (RuntimeError(BOOM), "warehouse_error"),
        (ValueError(BOOM), "warehouse_error"),
        (ConnectionError(BOOM), "warehouse_error"),
        (TimeoutError(BOOM), "timeout"),  # Never connection_failed
        (type("PoolTimeout", (TimeoutError,), {})(BOOM), "timeout"),
    ],
    ids=[
        "RuntimeError",
        "ValueError",
        "ConnectionError",
        "TimeoutError",
        "a subclass of TimeoutError",
    ],
)
def test_an_exception_out_of_execute_is_failed_with_its_kind_and_its_own_text(pkg, error, kind):
    # "kind `timeout` for a `TimeoutError`, the general kind otherwise, and the exception's own text as the
    # message"
    out = query(pkg, CALL_61, connection=Recording(error))
    assert isinstance(out, QueryResult)
    assert (out.verdict, out.reason) == ("failed", None)
    assert out.warehouse_error.kind == kind
    assert BOOM in out.warehouse_error.message


def test_a_failure_through_an_executor_returns_nothing_partial_and_keeps_what_was_compiled(pkg):
    # "Nothing partial is returned"; rows null with reason failed, the sql and the routing kept
    out = query(pkg, CALL_61, connection=failing()).model_dump(mode="json")
    assert (
        out["rows"],
        out["rows_total"],
        out["next_offset"],
        out["column_summaries"],
        out["unmatched"],
    ) == (None, None, None, None, None)
    assert out["null_reasons"]["rows"] == "failed"
    assert isinstance(out["sql"], str) and out["sql"]
    assert [(r["entity"], r["used"], r["chosen_by"]) for r in out["routing"]] == [
        ("account", "user.account", "package_route")
    ]


def test_with_sees_sql_false_the_executors_own_text_is_withheld(pkg):
    # "The exception's own text as the message (withheld when `sees_sql` is false)".
    out = query(
        pkg, CALL_61, connection=failing(), caller_view=CallerView(sees_sql=False)
    ).model_dump(mode="json")
    assert out["verdict"] == "failed"
    assert out["warehouse_error"]["message"] is None
    assert out["null_reasons"]["warehouse_error.message"] == "withheld_from_caller"
    assert BOOM not in json.dumps(out)


# ---------------------------------------------------------------- a return value the engine cannot read
MALFORMED = [
    None,
    42,
    "rows",
    {"emails_sent": 1},
    [1, 2],
    [("emails_sent", 1)],
    [["agency", 3921]],
    [None],
]
MALFORMED_IDS = [
    "None",
    "a number",
    "text",
    "one mapping, no sequence",
    "a list of numbers",
    "a list of pairs",
    "a list of lists",
    "a list holding None",
]


@pytest.mark.parametrize("answer", MALFORMED, ids=MALFORMED_IDS)
def test_a_return_value_that_is_not_a_sequence_of_mappings_is_failed_with_a_warehouse_error(
    pkg, answer
):
    # "a return value that is not a sequence of mappings, is the verdict `failed` with a `warehouse_error`,
    # never a crash and never a partial answer"
    out = query(pkg, CALL_61, connection=Recording(answer))
    assert isinstance(out, QueryResult)
    assert (out.verdict, out.rows, out.rows_total) == ("failed", None, None)
    assert out.warehouse_error is not None and out.warehouse_error.kind == "warehouse_error"


@pytest.mark.parametrize(
    "answer", [[{}], [{"no_such_column_7c1e": 1}]], ids=["an empty row", "another column"]
)
def test_a_row_that_lacks_a_column_the_statement_names_is_failed_with_a_warehouse_error(
    pkg, answer
):
    # "A row that lacks a column the statement names ... is the verdict `failed` with a `warehouse_error`"
    out = query(pkg, CALL_61, connection=Recording(answer))
    assert (out.verdict, out.rows, out.rows_total) == ("failed", None, None)
    assert out.warehouse_error is not None and out.warehouse_error.kind == "warehouse_error"


# ---------------------------------------------------------------- parameters
@pytest.mark.parametrize("package", ["pkg", "pkg_on_postgres"])
def test_a_condition_value_goes_in_params_and_never_in_the_sql_text(request, package):
    # "The SQL is rendered for the package's `warehouse:`, placeholders included ... Values go in `params`,
    # in placeholder order, and are never in the SQL text"
    fake = failing(supports_parameters=True)
    out = query(
        request.getfixturevalue(package), CALL_61, connection=fake, caller_view=on_account()
    )
    assert out.verdict == "failed"  # the fake raised: it was sent the statement
    sql, params = fake.calls[0]
    assert SECRET_REGION in list(params)
    assert SECRET_REGION not in sql
    assert SECRET_REGION not in json.dumps(out.model_dump(mode="json"))


def test_the_items_of_a_list_go_in_params_in_their_order(pkg):
    # A list is one placeholder per item; "in placeholder order"
    regions = ["region-a-51c2", "region-b-77e0", "region-c-0a9f"]
    fake = failing(supports_parameters=True)
    query(pkg, CALL_61, connection=fake, caller_view=on_account(regions))
    sql, params = fake.calls[0]
    sent = [p for p in params if p in regions]
    assert sent[:3] == regions and set(sent) == set(regions)
    assert len(sent) % 3 == 0 and all(sent[i : i + 3] == regions for i in range(0, len(sent), 3))
    assert not any(r in sql for r in regions)


@pytest.mark.parametrize("supports", [None, False], ids=["absent", "false"])
def test_without_supports_parameters_a_row_condition_is_unsupported_and_nothing_is_sent(
    pkg, supports
):
    # "An optional attribute `supports_parameters: bool`, read as false when absent"; "With
    # `supports_parameters` false a statement that has parameters is not sent: a row condition is
    # refused as `unsupported`, exactly as on a warehouse that binds nothing"
    fake = Recording(supports_parameters=supports)
    out = query(pkg, CALL_61, connection=fake, caller_view=on_account())
    assert (out.verdict, out.reason) == ("not_available", "unsupported")
    assert out.rows is None
    assert fake.calls == []
    assert SECRET_REGION not in json.dumps(out.model_dump(mode="json"))


@pytest.mark.parametrize(
    "view",
    [CallerView(), CallerView(sees_sql=False), CallerView(hidden_names=frozenset({"sms_cost"}))],
    ids=["a view that changes nothing", "sees_sql false", "a hidden name"],
)
def test_without_supports_parameters_a_view_with_no_row_condition_still_runs(pkg, view):
    # the refusal is for a statement that has parameters, and only a row condition gives it any
    fake = failing()
    out = query(pkg, CALL_61, connection=fake, caller_view=view)
    assert out.verdict == "failed" and fake.calls  # it was sent; the fake raised


def test_a_parameter_free_row_condition_still_runs_through_an_executor_without_binding(pkg):
    view = CallerView(row_conditions={"account": RowCondition(where="region is null", params={})})
    fake = Recording()
    result = query(pkg, {"metrics": ["accounts"]}, caller_view=view, connection=fake)
    assert result.verdict == "defined" and result.caller_view.row_conditions_applied == ["account"]
    assert fake.calls and all(not params for _, params in fake.calls)


# ---------------------------------------------------------------- the seam's order through an executor
# With `supports_parameters` false "a row condition is refused as `unsupported`, exactly as on a
# warehouse that binds nothing"; there the view is checked, then what the call may see is decided,
# then the view is bound, so "`unsupported` is only for a call that would otherwise have run".
ON_USER = CallerView(
    row_conditions={"user": RowCondition(where="country = :country", params={"country": "US"})}
)


@pytest.mark.parametrize(
    "call, view, cause, entity, names",
    [
        ({"metrics": ["sms_cost"]}, ON_USER, "cannot_reach", "user", ["sms_cost"]),
        (
            {"metrics": ["sms_cost"], "by": ["account"]},
            CallerView(
                hidden_names=frozenset({"sms_cost"}), row_conditions=on_account().row_conditions
            ),
            "hidden_name",
            None,
            ["sms_cost"],
        ),
    ],
    ids=["cannot_reach", "hidden_name"],
)
def test_through_an_executor_that_binds_nothing_a_call_that_is_not_permitted_is_not_permitted(
    pkg, call, view, cause, entity, names
):
    fake = Recording()  # no supports_parameters: read as false
    out = query(pkg, call, connection=fake, caller_view=view)
    assert (out.verdict, out.reason) == ("not_available", "not_permitted")
    assert (out.not_permitted.cause, out.not_permitted.entity, out.not_permitted.names) == (
        cause,
        entity,
        names,
    )
    assert fake.calls == []


def test_through_an_executor_that_binds_nothing_a_fault_in_the_view_is_invalid_request(pkg):
    view = CallerView(
        row_conditions={
            "store": RowCondition(where="region = :region", params={"region": "West"}),
            "account": RowCondition(where="region = :region", params={"region": SECRET_REGION}),
        }
    )
    fake = Recording()
    out = query(pkg, CALL_61, connection=fake, caller_view=view)
    assert out.verdict == "invalid_request"
    assert "caller_view.row_conditions.store" in [e.at for e in out.errors]
    assert fake.calls == []


# ---------------------------------------------------------------- timeout_s and query_tag with an executor
def _invalid_at(out, argument: str) -> list[str]:
    """`query` refused the call for `argument`, as it refuses every argument: it never raises for one.
    The verdict is `invalid_request` and an `errors[]` entry sits at the argument's own name.
    Returns the fixes written there."""
    assert isinstance(out, QueryResult)
    assert (out.verdict, out.reason) == ("invalid_request", None)
    assert out.rows is None and out.sql is None
    at = [e for e in out.errors if e.at == argument]
    assert at, [e.at for e in out.errors]
    return [e.fix for e in at]


@pytest.mark.parametrize("argument, value", [("timeout_s", 5.0), ("query_tag", "team:analytics")])
@pytest.mark.parametrize("dry_run", [False, True], ids=["a run", "a dry run"])
def test_timeout_s_or_query_tag_with_an_executor_is_refused_naming_it_and_is_never_ignored(
    pkg, argument, value, dry_run
):
    # "It is never accepted and ignored"; on `query` it "is `invalid_request` at `"timeout_s"` or
    # `"query_tag"`, with the fix "set it in your executor""
    fake = Recording()
    fixes = _invalid_at(
        query(pkg, CALL_61, connection=fake, dry_run=dry_run, **{argument: value}), argument
    )
    assert any("executor" in fix for fix in fixes), fixes
    assert fake.calls == []


def test_timeout_s_and_query_tag_with_an_executor_are_one_fault_each(pkg):
    # `errors` holds "every problem found"; the call itself has no fault
    fake = Recording()
    out = query(pkg, CALL_61, connection=fake, timeout_s=5.0, query_tag="team:analytics")
    assert sorted(e.at for e in out.errors) == ["query_tag", "timeout_s"]
    assert out.verdict == "invalid_request" and fake.calls == []


@pytest.mark.parametrize("argument, value", [("timeout_s", 5.0), ("query_tag", "team:analytics")])
def test_the_same_argument_with_a_map_of_options_is_still_taken(pkg, argument, value):
    out = query(
        pkg,
        CALL_67,
        dry_run=True,
        connection={"path": "/nonexistent/pigeon.duckdb"},
        **{argument: value},
    )
    assert (out.verdict, out.errors) == ("defined", [])


# "`check_package` and `profile` keep their own `timeout_s` beside an executor: it is their bound
# per check item and per call, not `query`'s ... It is never `ArgumentInvalid` there." What a call
# that outlasts the bound reports is not held here: it needs a statement that takes time, and the
# unit tests does not sleep.
def test_check_package_keeps_its_own_timeout_s_beside_an_executor(pkg):
    fake = failing()
    report = check_package(pkg, connection=fake, timeout_s=5.0)
    assert isinstance(report, CheckReport)
    assert fake.calls and fake.closed == 0  # the live checks went to the executor


def test_a_static_check_takes_timeout_s_beside_an_executor_too(pkg):
    fake = Recording()
    report = check_package(pkg, live=False, connection=fake, timeout_s=5.0)
    assert (report.live.ran, report.live.reason) == (False, "static")
    assert fake.calls == []


def test_profile_keeps_its_own_timeout_s_beside_an_executor(pkg):
    fake = failing()
    report = profile(pkg, "credit_balances_daily", connection=fake, timeout_s=5.0)
    assert isinstance(report, Profile)
    assert fake.calls and fake.closed == 0
    assert report.status == "failed"  # the fake raised; the bound itself refused nothing


# ---------------------------------------------------------------- what is neither a map nor an executor
class ExecuteIsNoMethod:
    execute = "SELECT 1"  # an attribute of that name that cannot be called


NOT_A_CONNECTION = {
    "a number": 42,
    "text": "duckdb:///pigeon.duckdb",
    "an object": object(),
    "a list of pairs": [("path", "pigeon.duckdb")],
    "execute that is no method": ExecuteIsNoMethod(),
}
TAKERS = {
    "values": lambda pkg, c: values(pkg, "account.plan", connection=c),
    "check_package": lambda pkg, c: check_package(pkg, live=False, connection=c),
    "profile": lambda pkg, c: profile(pkg, connection=c),
    "export_contract": lambda pkg, c: export_contract(pkg, physical_types=False, connection=c),
}


@pytest.mark.parametrize("function", sorted(TAKERS))
@pytest.mark.parametrize("given", list(NOT_A_CONNECTION))
def test_what_is_neither_a_map_nor_an_executor_raises_argument_invalid_naming_connection(
    pkg, function, given
):
    # "Anything that is neither a mapping nor has a callable `execute` is `ArgumentInvalid` naming
    # `connection`"; its findings have file and line null, and "`problem` names the
    # argument"
    with pytest.raises(ArgumentInvalid) as caught:
        TAKERS[function](pkg, NOT_A_CONNECTION[given])
    findings = caught.value.findings
    assert findings
    assert all((f.severity, f.file, f.line) == ("error", None, None) for f in findings)
    assert any("connection" in f.problem for f in findings)
    assert "duckdb:///pigeon.duckdb" not in json.dumps(
        [f.model_dump(mode="json") for f in findings]
    )


@pytest.mark.parametrize("given", list(NOT_A_CONNECTION))
@pytest.mark.parametrize("dry_run", [False, True], ids=["a run", "a dry run"])
def test_query_refuses_what_is_neither_a_map_nor_an_executor_at_connection(pkg, given, dry_run):
    # "On `query` a `connection` that is neither a mapping nor an object with a callable `execute`
    # is `invalid_request` with `errors[].at` `"connection"`": the verdict, never the exception
    out = query(pkg, CALL_61, connection=NOT_A_CONNECTION[given], dry_run=dry_run)
    assert all(fix for fix in _invalid_at(out, "connection"))
    assert "duckdb:///pigeon.duckdb" not in json.dumps(out.model_dump(mode="json"))


def test_a_read_only_mapping_is_still_a_map_of_options(pkg):
    # "`connection` is either a `Mapping` of connection options, as before, or ..."
    out = query(
        pkg,
        CALL_67,
        dry_run=True,
        connection=types.MappingProxyType({"path": "/nonexistent/p.duckdb"}),
    )
    assert (out.verdict, out.errors) == ("defined", [])


def test_a_map_with_a_key_named_execute_is_a_map_and_its_fault_is_the_unknown_key(pkg):
    with pytest.raises(ArgumentInvalid) as caught:
        values(pkg, "account.plan", connection={"execute": "x"})
    assert "unknown_key" in [f.code for f in caught.value.findings]


# ---------------------------------------------------------------- the other four functions
def test_values_runs_through_the_executor_and_a_failure_is_its_warehouse_error(pkg):
    # `warehouse_error` "when the warehouse refused the statement ...; then `values` is empty"
    fake = failing()
    page = values(pkg, "account.plan", connection=fake)
    assert isinstance(page, Values)
    assert fake.calls and fake.closed == 0
    assert page.values == [] and page.warehouse_error.kind == "warehouse_error"
    assert BOOM in page.warehouse_error.message


def test_values_through_an_executor_that_raises_connection_error_is_warehouse_error_never_connection_failed(
    pkg,
):
    # "A connection that is an executor never gives this kind: the engine opens nothing there"
    page = values(pkg, "account.plan", connection=Recording(ConnectionError(BOOM)))
    assert page.values == [] and page.warehouse_error.kind == "warehouse_error"


def test_values_ends_in_a_timeout_when_the_executor_raises_one(pkg):
    page = values(pkg, "account.plan", connection=Recording(TimeoutError(BOOM)))
    assert page.values == [] and page.warehouse_error.kind == "timeout"


def test_values_under_a_row_condition_sends_its_value_in_params_and_never_in_the_sql_text(pkg):
    # "Values go in `params`, in placeholder order, and are never in the SQL text"; "`values` under
    # a row condition behaves as `query` does". The attribute's own table is the account list, which
    # the condition on account restricts, so the statement holds the parameter
    fake = failing(supports_parameters=True)
    page = values(pkg, "account.plan", connection=fake, caller_view=on_account())
    assert (
        isinstance(page, Values) and page.values == []
    )  # the fake raised: it was sent the statement
    sql, params = fake.calls[0]
    assert SECRET_REGION in list(params)
    assert SECRET_REGION not in sql
    assert SECRET_REGION not in json.dumps(page.model_dump(mode="json"))


@pytest.mark.parametrize("supports", [None, False], ids=["absent", "false"])
def test_values_under_a_row_condition_sends_nothing_to_an_executor_that_binds_nothing(
    pkg, supports
):
    # "With `supports_parameters` false a statement that has parameters is not sent"; on a warehouse
    # that cannot bind, `values` under a row condition "is refused". And the caller's value is
    # nowhere in the page
    fake = Recording(supports_parameters=supports)
    page = values(pkg, "account.plan", connection=fake, caller_view=on_account())
    assert isinstance(page, Values)
    assert fake.calls == []
    assert (page.refusal.code, page.refusal.not_permitted) == ("unsupported", None)
    assert (page.values, page.total, page.warehouse_error) == ([], 0, None)
    assert SECRET_REGION not in json.dumps(page.model_dump(mode="json"))


def test_profile_runs_through_the_executor_and_a_failure_is_its_status_failed(pkg):
    # Status `failed`: "the warehouse refused a statement or could not be reached"
    fake = failing()
    report = profile(pkg, "credit_balances_daily", connection=fake)
    assert isinstance(report, Profile)
    assert fake.calls and fake.closed == 0
    assert report.status == "failed" and report.warehouse_error is not None


@pytest.mark.parametrize(
    "module", [types.ModuleType("duckdb"), None], ids=["half imported", "blocked"]
)
def test_a_failure_is_classified_while_another_thread_still_imports_duckdb(module):
    # Undo the patch before the unit guard restores the DuckDB module the query tests use.
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "duckdb", module)
        kind = driver_kind(RuntimeError("no such file"), "duckdb", "connection_failed")
    assert kind == "connection_failed"


def test_a_live_check_runs_through_the_executor_and_raises_nothing_when_it_fails(pkg):
    # check_package raises "nothing for anything in the package or the data"
    fake = failing()
    report = check_package(pkg, connection=fake)
    assert isinstance(report, CheckReport)
    assert fake.calls and fake.closed == 0
    assert report.summary.ok == 0  # no statement answered, so no claim was measured


def test_a_static_check_never_calls_the_executor(pkg):
    fake = Recording()
    report = check_package(pkg, live=False, connection=fake)
    assert (report.live.ran, report.live.reason) == (False, "static")
    assert fake.calls == []


def test_export_contract_without_physical_types_never_calls_the_executor(pkg):
    # export_contract talks to a warehouse "only for column types, when physical_types=True"
    fake = Recording()
    contract = export_contract(pkg, physical_types=False, connection=fake)
    assert isinstance(contract, Contract)
    assert fake.calls == []


def test_export_contract_reads_column_types_through_the_executor_and_raises_nothing_when_it_fails(
    pkg,
):
    # `ArgumentInvalid` for a malformed `connection`, "nothing else"
    fake = failing()
    contract = export_contract(pkg, connection=fake)
    assert isinstance(contract, Contract)
    assert fake.calls and fake.closed == 0
    assert contract.model_dump(mode="json")["contract_format_version"] == 1


# ----------------------------------------------------------------
class _FailsFirst(Recording):
    """Raises on the first statement it is sent, then answers with no rows."""

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if len(self.calls) == 1:
            raise RuntimeError(BOOM)
        return []


def test_check_package_goes_on_with_the_next_item_after_the_executor_raises_on_one(pkg):
    executor = _FailsFirst()
    report = check_package(pkg, connection=executor)
    assert isinstance(report, CheckReport)
    assert report.live.ran is True
    assert len(executor.calls) > 1
    assert len(report.live.items) > 1
    assert any(i.status == "failed" for i in report.live.items)
    assert executor.closed == 0


# ----------------------------------------------------------------
# A side statement that does not carry the view refuses the whole call. Step 4: "`bind_view`, when a
# view is given; `build_statements`; `verify_statement` on each statement"; "A statement that fails
# is never sent. The reply is `not_available`, reason `not_permitted`, cause `unchecked_read`";
# point 4 names "the `data_through` query and the counts of unmatched rows" among the statements the
# view applies to. tests/unit/seam/test_verify_statement.py holds the check on each such statement;
# this holds that `query` makes it on the side statements too and answers nothing.
SIDE_CALLS = {
    "data_through": {
        "metrics": ["credit_balance"],
        "time": {"from": "2026-01", "to": "2026-03", "grain": "month", "now": NOW},
    },
    "unmatched": {
        "metrics": ["sms_sent"],
        "by": ["account.plan"],
        "time": {"from": "2026-01", "to": "2026-03", "now": NOW},
    },
}


def _swap_in_the_bare_statement(monkeypatch, purpose: str) -> list:
    """Puts a `build_statements` in place that builds as the engine's does and then, when a view is given,
    swaps each statement whose `purposes` hold `purpose` for its twin built with no view (the same `purposes`
    and `about`). It is put in place of the engine's function under every name a module of the engine holds it
    by, so `query` meets it however it imports it; no private name is written here. Returns the list of
    statements swapped, filled as `query` runs."""
    from semantic_rails import compiler
    from semantic_rails.sql_ast import StatementSet

    original = compiler.build_statements
    swapped: list = []

    def swapping(package, routed, *, now, view=None):
        built = original(package, routed, now=now, view=view)
        if view is None or not isinstance(built, StatementSet):
            return built
        bare = original(package, routed, now=now, view=None)
        statements = []
        for statement in built.statements:
            if purpose in statement.purposes:
                twin = next(
                    (
                        s
                        for s in bare.statements
                        if s.purposes == statement.purposes and s.about == statement.about
                    ),
                    None,
                )
                if twin is not None and twin.tree != statement.tree:
                    swapped.append(statement.purposes)
                    statement = twin
            statements.append(statement)
        return dataclasses.replace(built, statements=tuple(statements))

    for name, module in list(sys.modules.items()):
        if name == "semantic_rails" or name.startswith("semantic_rails."):
            for attribute, value in list(vars(module).items()):
                if value is original:
                    monkeypatch.setattr(module, attribute, swapping)
    return swapped


@pytest.mark.parametrize("purpose", list(SIDE_CALLS))
def test_a_side_statement_built_without_the_view_makes_query_refuse_the_call_and_send_nothing(
    pkg, monkeypatch, purpose
):
    swapped = _swap_in_the_bare_statement(monkeypatch, purpose)
    fake = Recording(supports_parameters=True)
    out = query(pkg, SIDE_CALLS[purpose], caller_view=on_account("EU"), connection=fake)
    assert swapped, (
        "query built no statement for this purpose that differs from the one built with no view"
    )
    assert (out.verdict, out.reason) == ("not_available", "not_permitted"), (
        out.verdict,
        out.reason,
    )
    assert out.not_permitted.cause == "unchecked_read"
    assert out.rows is None
    assert fake.calls == []  # "A statement that fails is never sent"
