"""The public API: `connection=` given an executor, on Pigeon's read-only DuckDB file (the smoke
tests).

Rules held:
- A run through the executor is `defined` with the rows, and is the same typed result the engine
  gives on a connection it opens itself for the same file.
- Every statement of the call went through `execute`, as text with a sequence of params; the engine closed
  nothing, so the test's connection still answers afterwards.
- Under a row condition, with `supports_parameters` true, the value is in `params` and in no statement's
  text, and the answer is the one the engine's own connection gives; with `supports_parameters` false the
  call is `unsupported` and nothing is sent.
- A composed `count_distinct(account)` beside the email sends' measures equals, in every row,
  Pigeon's own measure of that table, `sending_accounts: count_distinct(account)` ("It is what a
  measure line `count_distinct(<x>)` in that table's model would count ..., which is the test of
  every answer")."""

from __future__ import annotations

import pathlib

import pytest

from semantic_rails import (
    CallerView,
    RowCondition,
    check_package,
    export_contract,
    profile,
    query,
    values,
)

pytestmark = pytest.mark.smoke

DATA = pathlib.Path(__file__).resolve().parents[1] / "_data"
PIGEON_DB = DATA / "pigeon.duckdb"

NOW = "2026-07-01T00:00:00Z"
CALL_61 = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "now": NOW},
}
ROWS_61 = [["pro", 4]]
VALUES_14 = [("free", 1), ("pro", 2), ("starter", 1)]
PLAN = "pro"  # a value of account.plan


class DuckExecutor:
    """It records what it is sent, runs it, and returns each row as a mapping from the statement's own
    column names to its values."""

    def __init__(self, connection, *, supports_parameters=None):
        self.connection = connection
        self.calls: list[tuple[str, tuple]] = []
        if supports_parameters is not None:
            self.supports_parameters = supports_parameters

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        cursor = self.connection.execute(sql, list(params))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=False)) for row in cursor.fetchall()]


@pytest.fixture(scope="module")
def duck():
    """One read-only DuckDB connection for this file's tests; closed by the test session, never by the engine."""
    try:
        import duckdb
    except ImportError:
        pytest.fail("the smoke tests need duckdb")
    connection = duckdb.connect(str(PIGEON_DB), read_only=True)
    yield connection
    connection.close()


@pytest.fixture(scope="module")
def pkg(pigeon_load):
    return pigeon_load.package


def on_plan(**kw) -> CallerView:
    return CallerView(
        row_conditions={"account": RowCondition(where="plan = :plan", params={"plan": PLAN})}, **kw
    )


def still_open(connection) -> bool:
    return connection.execute("select 42").fetchone() == (42,)


# ---------------------------------------------------------------- query
def test_a_run_through_an_executor_answers_with_the_rows_of_the_reference(pkg, duck):
    executor = DuckExecutor(duck)
    out = query(pkg, CALL_61, connection=executor).model_dump(mode="json")
    assert (out["verdict"], out["reason"], out["warehouse_error"]) == ("defined", None, None)
    assert out["rows"] == ROWS_61
    assert [(r["entity"], r["used"], r["chosen_by"]) for r in out["routing"]] == [
        ("account", "user.account", "package_route")
    ]


def less_summaries_sql(reply: dict) -> dict:
    """The reply without the summaries' statement in `sql_also`: an executor is sent it, and the
    engine's own connection is not when the page's rows give the same summaries."""
    kept = [s for s in reply["sql_also"] if s["for"] != "column_summaries"]
    return {**reply, "sql_also": kept}


def test_a_run_through_an_executor_is_the_typed_result_of_the_engines_own_connection(pkg, duck):
    # "returns the same typed result"
    through = query(pkg, CALL_61, connection=DuckExecutor(duck)).model_dump(mode="json")
    own = query(pkg, CALL_61, connection={"path": str(PIGEON_DB)}).model_dump(mode="json")
    assert own["verdict"] == "defined" and own["column_summaries"]
    assert less_summaries_sql(through) == own


def test_every_statement_of_the_call_goes_through_execute_as_text_and_params(pkg, duck):
    # "Runs every statement of the call through `execute`": the answer and at least the column's
    # total, which is a statement of its own
    executor = DuckExecutor(duck)
    out = query(pkg, CALL_61, connection=executor)
    assert out.verdict == "defined"
    assert len(executor.calls) >= 2
    for sql, params in executor.calls:
        assert isinstance(sql, str) and sql.strip()
        assert params == ()  # no caller's condition, so nothing to bind


def test_the_engine_closes_nothing(pkg, duck):
    # "closes nothing": the test's own connection still answers after the call
    query(pkg, CALL_61, connection=DuckExecutor(duck))
    assert still_open(duck)


def test_two_calls_through_one_executor_give_equal_results(pkg, duck):
    executor = DuckExecutor(duck)
    first = query(pkg, CALL_61, connection=executor).model_dump(mode="json")
    second = query(pkg, CALL_61, connection=executor).model_dump(mode="json")
    assert first == second


def test_a_row_condition_binds_through_an_executor_that_supports_parameters(pkg, duck):
    # "Values go in `params`, in placeholder order, and are never in the SQL text"; and the answer is the
    # one the engine's own connection gives under the same view
    executor = DuckExecutor(duck, supports_parameters=True)
    through = query(pkg, CALL_61, connection=executor, caller_view=on_plan()).model_dump(
        mode="json"
    )
    own = query(
        pkg, CALL_61, connection={"path": str(PIGEON_DB)}, caller_view=on_plan()
    ).model_dump(mode="json")
    assert through["verdict"] == "defined"
    assert less_summaries_sql(through) == own
    assert [row[0] for row in through["rows"]] == [PLAN]  # only the caller's plan is left
    assert any(PLAN in params for _, params in executor.calls)
    assert through["caller_view"] == {"row_conditions_applied": ["account"], "sees_sql": True}


@pytest.mark.parametrize("supports", [None, False], ids=["absent", "false"])
def test_a_row_condition_is_unsupported_through_an_executor_that_binds_nothing(pkg, duck, supports):
    executor = DuckExecutor(duck, supports_parameters=supports)
    out = query(pkg, CALL_61, connection=executor, caller_view=on_plan())
    assert (out.verdict, out.reason, out.rows) == ("not_available", "unsupported", None)
    assert executor.calls == []


# ---------------------------------------------------------------- a composed count_distinct
BY_MONTH = {"from": "2026-01", "to": "2026-06", "grain": "month", "now": NOW}


@pytest.mark.parametrize("by", [[], ["campaign.channel"]], ids=["by month", "by month and channel"])
def test_a_composed_count_of_an_entity_reached_by_the_route_equals_the_measure_that_counts_it(
    pkg, duck, by
):
    # The email sends hold no key of account: it is reached through user, the package's route, by
    # the composed count as by the measure ("A measure's own entities")
    call = {
        "metrics": ["emails_sent", "sending_accounts", {"n": "count_distinct(account)"}],
        "by": by,
        "time": BY_MONTH,
    }
    out = query(pkg, call, connection=DuckExecutor(duck)).model_dump(mode="json")
    assert (out["verdict"], out["warehouse_error"]) == ("composed", None)
    names = [c["name"] for c in out["columns"]]
    measure, counted = names.index("sending_accounts"), names.index("n")
    assert out["rows"]
    assert [row[counted] for row in out["rows"]] == [row[measure] for row in out["rows"]]
    assert any(row[counted] for row in out["rows"])


# ---------------------------------------------------------------- the other four functions
def test_values_through_an_executor_lists_the_values_the_reference_draws(pkg, duck):
    executor = DuckExecutor(duck)
    page = values(pkg, "account.plan", connection=executor)
    assert (page.refusal, page.warehouse_error, page.count_of) == (None, None, "account")
    assert [(v.value, v.count) for v in page.values] == VALUES_14
    assert executor.calls and still_open(duck)


def test_profile_through_an_executor_counts_the_rows_the_reference_draws(pkg, duck):
    # profile(pkg, "credit_balances_daily") on Pigeon reads 219,000 rows
    executor = DuckExecutor(duck)
    report = profile(pkg, "credit_balances_daily", connection=executor)
    assert (report.status, report.warehouse_error, report.rows) == ("ok", None, 4)
    assert executor.calls and still_open(duck)


def test_a_live_check_through_an_executor_finds_no_failing_claim_on_pigeon(pkg, duck):
    # "Pigeon as it is": every claim holds
    executor = DuckExecutor(duck)
    report = check_package(pkg, connection=executor)
    assert (report.live.ran, report.live.reason, report.live.warehouse_error) == (True, None, None)
    assert report.live.items and report.summary.fail == 0
    assert executor.calls and still_open(duck)


def test_a_live_check_through_an_executor_takes_its_own_timeout_s(pkg, duck):
    executor = DuckExecutor(duck)
    report = check_package(pkg, connection=executor, timeout_s=300.0)
    assert (report.live.ran, report.live.reason, report.live.warehouse_error) == (True, None, None)
    assert report.live.items and (report.summary.fail, report.summary.stopped) == (0, 0)
    assert executor.calls and still_open(duck)


def test_profile_through_an_executor_takes_its_own_timeout_s(pkg, duck):
    executor = DuckExecutor(duck)
    report = profile(pkg, "credit_balances_daily", connection=executor, timeout_s=300.0)
    assert (report.status, report.warehouse_error, report.rows) == ("ok", None, 4)
    assert executor.calls and still_open(duck)


def test_export_contract_reads_the_column_types_through_an_executor(pkg, duck):
    # `data_type` is there when the catalog was read
    executor = DuckExecutor(duck)
    out = export_contract(pkg, connection=executor).model_dump(mode="json")
    columns = [c for r in out["semantic"]["packages"][0]["resources"] for c in r["columns"]]
    assert any("data_type" in c for c in columns)
    assert executor.calls and still_open(duck)
