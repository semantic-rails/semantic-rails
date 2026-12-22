"""`statement_sent` is true exactly when the warehouse was handed a statement of the call, and no
text says that nothing was run when one was."""

from __future__ import annotations

import re

import duckdb
import pytest

from semantic_rails import CallerView, RowCondition, query, render_text
from semantic_rails.dialects import CLICKHOUSE_OUT_OF_DAYS

GRAPH = "entities: [bike]\n"
MODELS = {
    "bikes": """table: bikes
keys: {bike_id: primary bike}
clocks: [bought_at]
dimensions: [frame_size, electric]
measures:
  bikes: count()
  last_bike: max(bike_id)
"""
}
TABLES = {
    "bikes": (
        [("bike_id", "int"), ("frame_size", "text?"), ("electric", "bool?"), ("bought_at", "timestamp")],
        [(1, "54", True, "2026-01-05 10:00:00"), (2, "58", False, "2026-02-05 10:00:00")],
    )
}  # fmt: skip
COUNT = {"metrics": ["bikes"]}
MONTHLY = {**COUNT, "time": {"from": "2026-01", "to": "2026-02", "grain": "month"}}
WRONG_LITERAL = {**COUNT, "where": ["frame_size < 56"]}
MIXED_TYPES = {**COUNT, "where": ["frame_size = electric"]}


class Executor:
    """Runs each statement on DuckDB and keeps its text; `fault` is raised in place of a run."""

    supports_parameters = True

    def __init__(self, path, fault=None):
        self.path, self.fault, self.sent = path, fault, []

    def execute(self, sql, params=()):
        self.sent.append(sql)
        if self.fault is not None:
            raise self.fault
        with duckdb.connect(self.path, read_only=True) as db:
            found = db.execute(re.sub(r"\$\d+", "?", sql), list(params))
            names = [column[0] for column in found.description]
            return [dict(zip(names, row, strict=True)) for row in found.fetchall()]


class Unbinding(Executor):
    supports_parameters = False


@pytest.fixture(scope="module")
def built(tmp_path_factory, duckdb_built):
    folder = tmp_path_factory.mktemp("sent")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, tables=TABLES)


def first_line(result) -> str:
    return render_text(result).splitlines()[0]


@pytest.mark.parametrize(
    ("call", "verdict", "sent"),
    [
        (COUNT, "defined", 1),
        ({"metrics": [{"twice": "bikes * 2"}]}, "composed", 1),
        ({"by": ["bike"]}, "defined", 1),
        (WRONG_LITERAL, "invalid_request", 2),
        (MIXED_TYPES, "not_available", 1),
        ({"metrics": ["scooters"]}, "not_available", 0),
        ({**COUNT, "limit": 0}, "invalid_request", 0),
        ({}, "invalid_request", 0),
    ],
    ids=["defined", "composed", "listing", "wrong_literal", "mixed_types", "no_name", "bad_limit", "empty"],
)  # fmt: skip
def test_a_reply_says_whether_a_statement_was_sent(built, call, verdict, sent):
    executor = Executor(built.connection["path"])
    result = query(built.package, call, connection=executor)
    assert result.verdict == verdict, (result.message, result.warehouse_error)
    assert result.statement_sent is bool(executor.sent) is bool(sent)
    assert len(executor.sent) >= sent
    assert ("nothing was run" in first_line(result)) == (not sent)
    if result.rows is None and sent:
        assert "sent to the warehouse" in first_line(result)

    dry = query(built.package, call, dry_run=True, connection=Executor(None, AssertionError()))
    assert dry.dry_run and dry.statement_sent is False


@pytest.mark.parametrize("call", [WRONG_LITERAL, MIXED_TYPES], ids=["wrong_literal", "mixed_types"])
def test_it_is_said_on_the_engines_own_connection_and_under_a_view(built, call):
    view = CallerView(
        hidden_names=frozenset({"last_bike"}),
        row_conditions={"bike": RowCondition(where="bike_id = :b", params={"b": 1})},
        sees_sql=False,
    )
    for options in ({}, {"caller_view": view}):
        result = query(built.package, call, connection=built.connection, **options)
        assert result.rows is None and result.statement_sent is True
        assert "nothing was run" not in render_text(result, verbose=True)
    assert "last_bike" not in result.model_dump_json()


def test_a_name_the_view_hides_is_refused_with_nothing_sent(built):
    view = CallerView(hidden_names=frozenset({"frame_size"}))
    executor = Executor(built.connection["path"])
    result = query(built.package, WRONG_LITERAL, connection=executor, caller_view=view)
    assert (result.reason, result.statement_sent) == ("not_permitted", False)
    assert executor.sent == []


def test_a_date_clickhouse_cannot_hold_is_refused_after_a_statement(package_writer, tmp_path):
    package = package_writer(tmp_path, "clickhouse", "shop", graph=GRAPH, models=MODELS)
    executor = Executor(None, RuntimeError(f"Code: 395. {CLICKHOUSE_OUT_OF_DAYS}"))
    result = query(package, MONTHLY, connection=executor)
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
    assert executor.sent and result.statement_sent is True
    assert "nothing was run" not in first_line(result)


def test_a_failed_call_says_whether_its_statement_went_out(built, tmp_path):
    executor = Executor(None, RuntimeError("page fault"))
    failed = query(built.package, COUNT, connection=executor)
    assert (failed.verdict, failed.statement_sent) == ("failed", True)
    missing = query(built.package, COUNT, connection={"path": str(tmp_path / "none.duckdb")})
    assert missing.warehouse_error.kind == "connection_failed"
    assert (missing.verdict, missing.statement_sent) == ("failed", False)


def test_a_row_condition_no_connection_can_bind_sends_nothing(built):
    view = CallerView(row_conditions={"bike": RowCondition(where="bike_id = :b", params={"b": 1})})
    executor = Unbinding(built.connection["path"])
    result = query(built.package, COUNT, connection=executor, caller_view=view)
    assert (result.reason, result.statement_sent) == ("unsupported", False)
    assert executor.sent == []
