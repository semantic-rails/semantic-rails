"""What each statement is for, in the warehouse's own query history.

On a connection the engine opens, every statement ends with a constant comment that names its
purpose. The reply holds the text without it, and an embedder's executor is sent that text."""

from __future__ import annotations

import re

import pytest

from semantic_rails import (
    CallerView,
    RowCondition,
    check_package,
    export,
    profile,
    query,
    render_text,
    values,
)
from semantic_rails.db import DuckDBAdapter

MARK = re.compile(r"\n/\* semantic-rails: ([a-z_]+) \*/\Z")
CALL = {
    "metrics": ["orders", "revenue"],
    "by": ["customer.tier"],
    "for": ["customer with orders > 0"],
    "time": {"from": "2026-01", "to": "2026-03", "grain": "month", "now": "2026-04-01"},
    "limit": 2,
}


@pytest.fixture
def sent(monkeypatch) -> list[str]:
    """The text of every statement a DuckDB connection of the engine is sent."""
    texts: list[str] = []
    send = DuckDBAdapter.query_prepared

    def recorded(self, prepared, **options):
        texts.append(prepared.sql)
        return send(self, prepared, **options)

    monkeypatch.setattr(DuckDBAdapter, "query_prepared", recorded)
    return texts


def purposes(texts: list[str]) -> list[str]:
    found = [MARK.search(text) for text in texts]
    assert all(found) and all(text.count("/*") == 1 for text in texts)
    return [mark[1] for mark in found if mark]


def unlimited(sql: str) -> str:
    """The page as the reply's `sql` holds it: without the row limit."""
    return sql.removesuffix("\nLIMIT 2")


def test_a_call_marks_each_statement_with_its_purpose_in_the_reply(shop, sent):
    result = query(shop.package, CALL, connection=shop.connection)
    assert result.verdict == "defined", result.message
    also = [(s.for_, s.sql) for s in result.sql_also]
    assert sorted(
        zip(purposes(sent), (unlimited(MARK.sub("", s)) for s in sent), strict=True)
    ) == sorted([("answer", result.sql), *also])
    assert {word for word, _ in also} == {
        "rows_total",
        "total",
        "data_through",
        "unmatched",
        "column_summaries",
    }


def test_the_same_call_sends_the_same_text_whoever_asks(shop, sent):
    # a result cache compares the whole text, so no id, time or caller may be in it
    query(shop.package, CALL, connection=shop.connection)
    once = list(sent)
    sent.clear()
    view = CallerView(hidden_names=frozenset({"region"}), sees_sql=False)
    query(shop.package, CALL, connection=shop.connection, caller_view=view)
    assert sent == once


def test_a_statement_with_bound_values_is_marked_and_runs(shop, sent):
    view = CallerView(
        row_conditions={"customer": RowCondition(where="tier = :tier", params={"tier": "gold"})}
    )
    result = query(shop.package, CALL, connection=shop.connection, caller_view=view)
    assert result.rows and "?" in result.sql
    # the types the call relies on, then the values it computes, are read before the answer
    assert purposes(sent)[:3] == ["comparison_types", "computed_values", "answer"]
    sent.clear()
    page = values(shop.package, "customer.level", connection=shop.connection, caller_view=view)
    assert page.values
    assert purposes(sent) == ["comparison_types", "values"]


def test_the_type_check_values_and_the_export_are_marked(shop, sent, tmp_path):
    compared = {"metrics": ["orders"], "where": ["status != channel"]}
    query(shop.package, compared, connection=shop.connection)
    assert purposes(sent)[:2] == ["comparison_types", "answer"]
    sent.clear()
    assert values(shop.package, "customer.tier", connection=shop.connection).values
    assert set(purposes(sent)) == {"values"}
    sent.clear()
    done = export(shop.package, CALL, tmp_path / "rows.csv", connection=shop.connection)
    assert done.verdict == "defined" and "/*" not in done.sql
    assert purposes(sent) == ["export"]


def test_profile_and_check_are_marked_and_their_replies_hold_the_text_without_it(shop, sent):
    report = profile(shop.package, "orders", connection=shop.connection)
    assert set(purposes(sent)) == {"profile"} and "semantic-rails:" not in report.model_dump_json()
    sent.clear()
    checked = check_package(shop.package, connection=shop.connection)
    assert checked.live.ran and set(purposes(sent)) == {"profile"}
    assert "semantic-rails:" not in checked.model_dump_json()


def test_an_executor_is_sent_exactly_the_replys_text(shop):
    import duckdb

    db, texts = duckdb.connect(shop.connection["path"], read_only=True), []

    class Executor:
        def execute(self, sql, params=()):
            texts.append(unlimited(sql))
            cursor = db.execute(sql, list(params))
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    result = query(shop.package, CALL, connection=Executor())
    assert sorted(texts) == sorted([result.sql, *(s.sql for s in result.sql_also)])


def test_the_text_prints_each_statement_when_the_sql_is_asked_for(shop):
    result = query(shop.package, CALL, connection=shop.connection)
    assert "SQL" not in render_text(result)
    text = render_text(result, include=["sql"])
    for statement in result.sql_also:
        assert f"\n\nSQL ({statement.for_}):\n{statement.sql}\n\n" in text
    assert text.count("\nSQL (") == len(result.sql_also) and "/*" not in text
    # a dry run lists what a run could send, the row count included
    dry = query(shop.package, CALL, dry_run=True)
    assert "SQL (" not in render_text(dry)
    assert render_text(dry, include=["sql"]).count("\nSQL (") == len(dry.sql_also)

    hidden = query(shop.package, CALL, dry_run=True, caller_view=CallerView(sees_sql=False))
    assert "SQL" not in render_text(hidden, include=["sql"], verbose=True)
