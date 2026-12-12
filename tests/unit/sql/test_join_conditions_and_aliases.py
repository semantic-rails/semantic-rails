"""The SQL tree and its renderer: ClickHouse's join conditions, table aliases, and a table named with
capitals on PostgreSQL.

Rules held:
- "The result columns of a route name an `any()` column in its long form": a StatementSet's
  `column_names`, whichever form the call wrote.
- "On PostgreSQL a `table:` written with capitals is quoted as written, as a column is."

Packages: Pigeon, Pigeon with the dated user-to-account mapping, Pigeon with a conversion, Pigeon with
`table: Accounts` (tests/unit/sql/conftest.py). No expected number is set here."""

from __future__ import annotations

import re
from typing import get_args

import pytest

from semantic_rails.renderer import render_statement
from semantic_rails.shapes import Warehouse
from semantic_rails.sql_ast import SqlTableRef, sql_nodes

WINDOW = {"from": "2026-01", "to": "2026-03"}
DATED_CALLS = {
    "emails by account.plan, dated": {
        "metrics": ["emails_sent"],
        "by": ["account.plan"],
        "time": WINDOW,
    },
    "emails by account, dated": {"metrics": ["emails_sent"], "by": ["account"], "time": WINDOW},
}
CONVERSION_CALLS = {
    "purchase_rate": {"metrics": ["purchase_rate"], "time": WINDOW},
    "match both keys": {
        "metrics": [{"rate": "conversion(signups, purchases per user + account, within 7 days)"}],
        "time": WINDOW,
    },
    "purchase_rate by month": {"metrics": ["purchase_rate"], "time": {**WINDOW, "grain": "month"}},
    "purchase_rate by user.country": {
        "metrics": ["purchase_rate"],
        "by": ["user.country"],
        "time": WINDOW,
    },
}
STOP = re.compile(
    r"(?<![\w\"])(LEFT|RIGHT|INNER|FULL|CROSS|ASOF|ANY|JOIN|WHERE|GROUP|ORDER|HAVING|SETTINGS|"
    r"UNION|QUALIFY|LIMIT|WINDOW)(?![\w\"])",
    re.I,
)


def _texts(built, warehouse: str) -> list[str]:
    return [
        render_statement(tree, warehouse).sql
        for tree in [built.answer] + [s.tree for s in built.statements]
    ]


def _on_clauses(sql: str) -> list[tuple[str, str]]:
    """(the join's words before ON, the ON condition) for each JOIN ... ON of the text, quoted text blanked."""
    plain = re.sub(r"'(?:[^']|'')*'", "''", sql)
    found = []
    for join in re.finditer(r"(?<![\w\"])JOIN(?![\w\"])", plain, re.I):
        before = plain[max(0, join.start() - 30) : join.start()]
        on = re.compile(r"(?<![\w\"])ON(?![\w\"])", re.I).search(plain, join.end())
        if on is None:
            continue
        depth, j = 0, on.end()
        while j < len(plain):
            c = plain[j]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    break
                depth -= 1
            elif (
                depth == 0
                and STOP.match(plain, j)
                and (j == 0 or not (plain[j - 1].isalnum() or plain[j - 1] in '_"'))
            ):
                break
            j += 1
        found.append((before, plain[on.end() : j]))
    return found


# A comparison that is not an equality, read as an operator and never as a character: `<`, `>`,
# `<=`, `>=`, `<>`, `!=`, `BETWEEN`, and ClickHouse's own functions for them. ClickHouse's null-safe
# equality `<=>` is an equality and is none of these: at its `<` the next character is `=` and then
# `>`, at its `>` the character before is `=`, so neither end starts an operator. A `->` (a lambda)
# is no comparison.
INEQUALITY = re.compile(
    r"(?<![<>=!\-])(?:<=|>=|<>|!=|<|>)(?![<>=])"
    r"|(?<![\w\"])BETWEEN(?![\w\"])"
    r"|(?<![\w\"])(?:less|greater|lessOrEquals|greaterOrEquals|notEquals)\s*\(",
    re.I,
)


def _inequalities(sql: str) -> list[str]:
    """Each ON condition, outside an ASOF join, that holds a comparison other than an equality. Quoted text
    is blanked first: a value (`'...'`), then a quoted name (`"..."`, `` `...` ``)."""
    plain = re.sub(r'"(?:[^"]|"")*"|`[^`]*`', '"x"', re.sub(r"'(?:[^']|'')*'", "''", sql))
    return [
        cond.strip()
        for before, cond in _on_clauses(plain)
        if "ASOF" not in before.upper() and INEQUALITY.search(cond)
    ]


# ----------------------------------------------------------------
@pytest.mark.parametrize("name", list(DATED_CALLS))
def test_on_clickhouse_a_dated_lookup_joins_with_no_inequality_between_two_tables(sql_env, name):
    texts = _texts(
        sql_env.build(DATED_CALLS[name], variant="dated", warehouse="clickhouse"), "clickhouse"
    )
    assert any(_on_clauses(t) for t in texts), "a dated lookup joins the mapping"
    assert [x for t in texts for x in _inequalities(t)] == []


# The reader above takes `<=>` for the equality it is, and still finds a real inequality between two
# tables in a JOIN ON. Hand-written texts, so this holds the reader and needs no engine.
@pytest.mark.parametrize(
    "sql, found",
    [
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k <=> m_1.k AND a_1.d <=> m_1.d", False),
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND a_1.d <= m_1.d", True),
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k <=> m_1.k AND a_1.d >= m_1.d", True),
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND a_1.d < m_1.d", True),
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND a_1.d <> m_1.d", True),
        (
            "SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND a_1.d BETWEEN m_1.f AND m_1.t",
            True,
        ),
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND less(a_1.d, m_1.d)", True),
        (
            "SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k <=> m_1.k WHERE a_1.d < '2026-01-01'",
            False,
        ),
        ("SELECT 1 FROM a AS a_1 LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND m_1.s = '<>'", False),
        (
            "SELECT 1 FROM a AS a_1 ASOF LEFT JOIN m AS m_1 ON a_1.k = m_1.k AND a_1.d >= m_1.d",
            False,
        ),
    ],
    ids=[
        "null_safe_equality",
        "less_or_equal",
        "greater_or_equal_beside_null_safe",
        "less",
        "not_equal",
        "between",
        "less_function",
        "inequality_in_where_only",
        "operator_inside_a_value",
        "asof",
    ],
)
def test_the_inequality_reader_takes_null_safe_equality_as_an_equality(sql, found):
    assert bool(_inequalities(sql)) is found, _on_clauses(sql)


@pytest.mark.parametrize("name", list(CONVERSION_CALLS))
def test_on_clickhouse_a_conversion_joins_with_no_inequality_between_two_tables(sql_env, name):
    texts = _texts(
        sql_env.build(CONVERSION_CALLS[name], variant="conversion", warehouse="clickhouse"),
        "clickhouse",
    )
    assert any(_on_clauses(t) for t in texts), "a conversion joins its converted events"
    assert [x for t in texts for x in _inequalities(t)] == []


@pytest.mark.parametrize("name", list(DATED_CALLS))
def test_on_clickhouse_a_dated_lookup_still_holds_join_use_nulls(sql_env, name):
    built = sql_env.build(DATED_CALLS[name], variant="dated", warehouse="clickhouse")
    for text in _texts(built, "clickhouse"):
        if _on_clauses(text):
            assert re.search(r"join_use_nulls\s*=\s*1", text), text


# ---------------------------------------------------------------- aliases
@pytest.mark.parametrize("warehouse", get_args(Warehouse))
def test_generated_aliases_leave_conversion_output_names_free(sql_env, warehouse):
    names = {"converted", "converted_2"}
    call = {"metrics": [{"converted": "purchase_rate"}, {"converted_2": "purchase_rate"}]}
    built = sql_env.build(call, variant="conversion", warehouse=warehouse)
    assert set(built.column_names) == names
    aliases = {n.alias for n in sql_nodes(built.answer) if isinstance(n, SqlTableRef)}
    assert names.isdisjoint(aliases)


ALIAS_CALLS = {
    "S2a by account.plan": (
        {"metrics": ["emails_sent"], "by": ["account.plan"], "time": WINDOW},
        "pigeon",
    ),
    "Q7 sms by any(user).country": (
        {"metrics": ["sms_sent"], "by": ["any(user).country"]},
        "pigeon",
    ),
    "S6a accounts by owner.country": ({"metrics": ["accounts"], "by": ["owner.country"]}, "pigeon"),
    "Q8 sms_cost for account": (
        {"metrics": ["sms_cost"], "for": ["account with (users where country = 'US') > 0"]},
        "pigeon",
    ),
    "dated by account.plan": (DATED_CALLS["emails by account.plan, dated"], "dated"),
    "conversion by user.country": (CONVERSION_CALLS["purchase_rate by user.country"], "conversion"),
}


@pytest.mark.parametrize("warehouse", ["duckdb", "postgres", "clickhouse"])
@pytest.mark.parametrize("name", list(ALIAS_CALLS))
def test_every_tables_alias_is_its_models_name_and_a_number(sql_env, name, warehouse):
    call, variant = ALIAS_CALLS[name]
    package = sql_env.package(variant, warehouse)
    models = {m.table.split(".")[-1]: model for model, m in package.models.items()}
    built = sql_env.build(call, variant=variant, warehouse=warehouse)
    refs = [
        n
        for tree in [built.answer] + [s.tree for s in built.statements]
        for n in sql_nodes(tree)
        if isinstance(n, SqlTableRef) and n.name.split(".")[-1].strip('"') in models
    ]
    assert refs
    for ref in refs:
        model = models[ref.name.split(".")[-1].strip('"')]
        assert re.fullmatch(rf"{re.escape(model)}_\d+", ref.alias), (ref.name, ref.alias)


# ---------------------------------------------------------------- Capitals on PostgreSQL
@pytest.mark.parametrize(
    "call",
    [{"metrics": ["accounts"]}, {"metrics": ["emails_sent"], "by": ["account.plan"]}],
    ids=["counted", "looked_up"],
)
def test_on_postgresql_a_table_written_with_capitals_is_quoted_as_written(sql_env, call):
    built = sql_env.build(call, variant="capital_table", warehouse="postgres")
    text = render_statement(built.answer, "postgres").sql
    assert '"Accounts"' in text
    assert not re.search(r"(?<![\"\w])Accounts(?![\"\w])", text)


# ---------------------------------------------------------------- An any() column's name
@pytest.mark.parametrize(
    "written",
    ["any(user).country", "account.any(user).country"],
    ids=["the short form", "the long form"],
)
def test_the_result_columns_of_a_route_name_an_any_column_in_its_long_form(sql_env, written):
    built = sql_env.build({"metrics": ["accounts"], "by": [written]})
    assert list(built.column_names) == ["account.any(user).country", "accounts"]
