"""The order is in the statement, and paging is a statement over the answer.

- An order key's `collation` is `"C"` for a text key on PostgreSQL and null for every other key and
  on every other warehouse.
- The reply's `sql` has no LIMIT and no OFFSET; paging is `limit` and `offset` on the call, taken by
  the one statement that serves the page."""

from __future__ import annotations

import re

import pytest

from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import SqlOrder, SqlSelect, sql_nodes

WAREHOUSES = (
    "duckdb",
    "snowflake",
    "postgres",
    "bigquery",
    "databricks",
    "motherduck",
    "ducklake",
    "athena",
    "clickhouse",
)

S1 = {"metrics": ["emails_sent"], "time": {"from": "2026-01", "to": "2026-06", "grain": "month"}}
S2A = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03"},
}
S9 = {
    "metrics": ["emails_sent"],
    "by": ["account", "account.account_name"],
    "time": {"from": "2026-01", "to": "2026-06"},
}
BY_PLAN_BY_MONTH = {
    "metrics": ["emails_sent"],
    "by": ["account.plan"],
    "time": {"from": "2026-01", "to": "2026-03", "grain": "month"},
}
Q7 = {"metrics": ["sms_sent"], "by": ["any(user).country"]}
Q9 = {"metrics": ["sms_sent", "emails_sent"], "by": ["account"]}
S7 = {
    "metrics": [
        "emails_sent",
        "sending_accounts",
        {"emails_per_account": "emails_sent / sending_accounts"},
    ],
    "time": {"from": "2026-01", "to": "2026-06", "grain": "month"},
}
# On the package variant cast_keys (conftest.py): a derived dimension that is a cast to text, and
# one that is a cast to a type that is not text
BY_TEXT_CAST = {"metrics": ["sms_sent"], "by": ["segments_text"]}
BY_NUMBER_CAST = {"metrics": ["sms_sent"], "by": ["segments_number"]}

# (call, how many grouping columns it has: the period when it has a grain, then each by entry)
GROUPED = {
    "S1": (S1, 1),
    "S2a": (S2A, 1),
    "S9": (S9, 2),
    "by plan by month": (BY_PLAN_BY_MONTH, 2),
    "Q7 any()": (Q7, 1),
    "Q9": (Q9, 1),
    "S7": (S7, 1),
}


@pytest.mark.parametrize("name", list(GROUPED))
def test_a_grouped_answer_has_one_order_key_per_grouping_column(sql_env, name):
    call, keys = GROUPED[name]
    assert len(sql_env.build(call).answer.order_by) == keys


@pytest.mark.parametrize("warehouse", WAREHOUSES)
@pytest.mark.parametrize("name", list(GROUPED))
def test_every_order_key_puts_the_blank_group_last_on_every_warehouse(sql_env, name, warehouse):
    call, _ = GROUPED[name]
    order = sql_env.build(call, warehouse=warehouse).answer.order_by
    assert order
    assert all(key.nulls_last is True for key in order)


@pytest.mark.parametrize("name", list(GROUPED))
def test_every_order_key_of_every_statement_the_builder_writes_puts_blanks_last(sql_env, name):
    call, _ = GROUPED[name]
    built = sql_env.build(dict(call, limit=10, offset=20))
    for tree in [built.answer] + [s.tree for s in built.statements]:
        for node in sql_nodes(tree):
            if isinstance(node, SqlOrder):
                assert node.nulls_last is True


def test_on_postgres_an_order_key_known_to_be_text_has_collation_c(sql_env):
    order = sql_env.build(BY_TEXT_CAST, variant="cast_keys", warehouse="postgres").answer.order_by
    assert [key.collation for key in order] == ["C"]


def test_on_postgres_a_period_order_key_has_no_collation(sql_env):
    # "C" only for a text key; the period is not text
    order = sql_env.build(S1, warehouse="postgres").answer.order_by
    assert [key.collation for key in order] == [None]


def test_on_postgres_an_order_key_cast_to_a_type_that_is_not_text_has_no_collation(sql_env):
    # "A cast to a type that is not text" is a key known not to be text
    order = sql_env.build(BY_NUMBER_CAST, variant="cast_keys", warehouse="postgres").answer.order_by
    assert [key.collation for key in order] == [None]


@pytest.mark.parametrize("warehouse", [w for w in WAREHOUSES if w != "postgres"])
def test_off_postgres_no_order_key_has_a_collation(sql_env, warehouse):
    # Null elsewhere
    order = sql_env.build(BY_PLAN_BY_MONTH, warehouse=warehouse).answer.order_by
    assert order
    assert all(key.collation is None for key in order)


# ---------------------------------------------------------------- The rendered keys
def order_clause(sql: str) -> str:
    """What follows the statement's last ORDER BY, with every run of white space as one space, and without
    the semicolon a renderer may end a statement with."""
    flat = " ".join(sql.split())
    found = list(re.finditer(r"\bORDER\s+BY\b", flat, re.IGNORECASE))
    assert found, flat
    return flat[found[-1].end() :].strip().rstrip(";").strip()


def postgres_order(sql_env, call: dict, variant: str = "pigeon") -> str:
    answer = sql_env.build(call, variant=variant, warehouse="postgres").answer
    return order_clause(render_statement(answer, "postgres").sql)


# The `CASE` may stand in brackets, and the cast may be `<key>::text` or `CAST(<key> AS text)`
TWO_KEYS = re.compile(
    r"(?P<open>\(\s*)?CASE\s+WHEN\s+pg_typeof\(\s*(?P<key>.+?)\s*\)\s+IN\s*"
    r"\(\s*'text'::regtype\s*,\s*'character varying'::regtype\s*,\s*'character'::regtype\s*\)"
    r"\s+THEN\s+(?:(?P=key)::text|CAST\(\s*(?P=key)\s+AS\s+text\s*\))\s+END(?(open)\s*\)\s*|\s+)"
    r"COLLATE\s+\"C\"(?P<first>[^,]*),\s*(?P=key)(?P<second>[^,]*)",
    re.IGNORECASE,
)
_GUARD = "CASE WHEN pg_typeof(t.plan) IN ('text'::regtype, 'character varying'::regtype, 'character'::regtype)"
SPELLINGS_126 = {
    "no brackets, ::text": f'{_GUARD} THEN t.plan::text END COLLATE "C" ASC NULLS LAST, t.plan ASC NULLS LAST',
    "brackets, ::text": f'({_GUARD} THEN t.plan::text END) COLLATE "C" ASC NULLS LAST, t.plan ASC NULLS LAST',
    "no brackets, CAST": f'{_GUARD} THEN CAST(t.plan AS text) END COLLATE "C" ASC NULLS LAST, '
    "t.plan ASC NULLS LAST",
    "brackets, CAST": f'({_GUARD} THEN CAST(t.plan AS text) END) COLLATE "C" ASC NULLS LAST, '
    "t.plan ASC NULLS LAST",
}
NOT_THE_TWO_KEYS = {
    "another key cast": f'{_GUARD} THEN t.region::text END COLLATE "C" ASC NULLS LAST, t.plan ASC NULLS LAST',
    "another second key": f'{_GUARD} THEN t.plan::text END COLLATE "C" ASC NULLS LAST, t.region ASC NULLS LAST',
    "no collation": f"{_GUARD} THEN t.plan::text END ASC NULLS LAST, t.plan ASC NULLS LAST",
}


@pytest.mark.parametrize("spelling", list(SPELLINGS_126))
def test_the_two_keys_are_taken_in_each_spelling(spelling):
    # "With or without brackets round the `CASE`, and with `::text` or `CAST(<key> AS text)`: the
    # tests take each". No engine is read: this holds the pattern the tests below use
    found = TWO_KEYS.fullmatch(SPELLINGS_126[spelling])
    assert found and found["key"] == "t.plan"
    assert " ".join(found["first"].split()) == " ".join(found["second"].split()) == "ASC NULLS LAST"


@pytest.mark.parametrize("spelling", list(NOT_THE_TWO_KEYS))
def test_the_pattern_takes_no_other_spelling_of_the_two_keys(spelling):
    assert TWO_KEYS.search(NOT_THE_TWO_KEYS[spelling]) is None


def guards(clause: str) -> int:
    return len(re.findall(r"pg_typeof\s*\(", clause, re.IGNORECASE))


def collations(clause: str) -> int:
    return len(re.findall(r"COLLATE\s+\"C\"", clause, re.IGNORECASE))


def tail(text: str) -> str:
    return " ".join(text.upper().split())


def test_on_postgres_a_plain_column_key_is_written_as_the_two_type_safe_keys(sql_env):
    clause = postgres_order(sql_env, S2A)  # by account.plan, a column whose type no file states
    found = TWO_KEYS.search(clause)
    assert found, clause
    assert (guards(clause), collations(clause)) == (1, 1), clause
    assert "NULLS LAST" in tail(found["first"]) and "DESC" not in tail(found["first"])
    assert tail(found["first"]) == tail(
        found["second"]
    )  # the direction and NULLS LAST of the one key


def test_on_postgres_both_keys_take_the_direction_of_the_key_they_stand_for(sql_env):
    clause = postgres_order(sql_env, dict(S9, order=["account.account_name desc"]))
    found = TWO_KEYS.search(clause)  # the first key of the clause is the caller's own
    assert found, clause
    assert "DESC" in tail(found["first"]) and "NULLS LAST" in tail(found["first"])
    assert tail(found["first"]) == tail(found["second"])


def test_on_postgres_a_key_column_of_unknown_type_is_written_as_the_two_keys_too(sql_env):
    # "so ... an integer, date or boolean key sorts by its own order and never fails": the account key is an
    # integer in Pigeon's data, which no package file says, so it is guarded like the name beside it
    clause = postgres_order(sql_env, S9)  # by account, account.account_name
    assert (guards(clause), collations(clause)) == (2, 2), clause
    assert len(TWO_KEYS.findall(clause)) == 2, clause


def test_on_postgres_a_period_key_is_written_plain(sql_env):
    clause = postgres_order(sql_env, S1)
    assert (guards(clause), collations(clause)) == (0, 0), clause


def test_on_postgres_a_number_the_engine_computes_is_written_plain(sql_env):
    # the caller's order on the count, then the period, then account.plan: one key of unknown type
    clause = postgres_order(sql_env, dict(BY_PLAN_BY_MONTH, order=["emails_sent desc"]))
    assert (guards(clause), collations(clause)) == (1, 1), clause
    assert TWO_KEYS.search(clause), clause


def test_on_postgres_a_key_cast_to_text_is_written_with_collate_c_and_no_guard(sql_env):
    clause = postgres_order(sql_env, BY_TEXT_CAST, variant="cast_keys")
    assert (guards(clause), collations(clause)) == (0, 1), clause
    assert "NULLS LAST" in tail(clause)


def test_on_postgres_a_key_cast_to_a_type_that_is_not_text_is_written_plain(sql_env):
    clause = postgres_order(sql_env, BY_NUMBER_CAST, variant="cast_keys")
    assert (guards(clause), collations(clause)) == (0, 0), clause


@pytest.mark.parametrize("name", list(GROUPED))
def test_on_postgres_the_tree_keeps_one_order_key_per_grouping_column(sql_env, name):
    # "SqlOrder carries the mark; only the PostgreSQL rendering reads it": the two keys are written
    # by the renderer for the one key they stand for
    call, keys = GROUPED[name]
    assert len(sql_env.build(call, warehouse="postgres").answer.order_by) == keys


@pytest.mark.parametrize("warehouse", [w for w in WAREHOUSES if w != "postgres"])
def test_off_postgres_no_order_key_is_guarded_or_collated(sql_env, warehouse):
    # Only the PostgreSQL rendering reads the mark; the others need nothing added
    answer = sql_env.build(S9, warehouse=warehouse).answer
    sql = render_statement(answer, warehouse).sql
    assert (guards(sql), collations(sql)) == (0, 0)


@pytest.mark.parametrize("name", list(GROUPED))
def test_with_no_order_in_the_call_every_key_is_ascending(sql_env, name):
    call, _ = GROUPED[name]
    assert [key.direction.upper() for key in sql_env.build(call).answer.order_by] == [
        "ASC"
    ] * GROUPED[name][1]


def test_an_answer_with_no_grouping_column_has_no_order_key(sql_env):
    assert len(sql_env.build({"metrics": ["sms_sent"]}).answer.order_by) == 0


def test_a_callers_own_order_comes_first_with_the_grouping_columns_after_it(sql_env):
    call = dict(BY_PLAN_BY_MONTH, order=["emails_sent desc"])
    order = sql_env.build(call).answer.order_by
    assert len(order) == 3
    assert [key.direction.upper() for key in order] == ["DESC", "ASC", "ASC"]
    assert all(key.nulls_last is True for key in order)


@pytest.mark.parametrize("name", list(GROUPED))
def test_the_answer_has_no_limit_and_no_offset(sql_env, name):
    call, _ = GROUPED[name]
    answer = sql_env.build(dict(call, limit=10, offset=20)).answer
    assert isinstance(answer, SqlSelect)
    assert answer.limit is None
    assert answer.offset is None


@pytest.mark.parametrize("limit, offset", [(50, 50), (10, 20), (1, 489)])
def test_exactly_one_statement_takes_the_page_with_the_calls_limit_and_offset(
    sql_env, limit, offset
):
    built = sql_env.build(dict(S9, limit=limit, offset=offset))
    pages = [s for s in built.statements if "page" in s.purposes]
    assert len(pages) == 1
    tree = pages[0].tree
    assert isinstance(tree, SqlSelect)
    assert (tree.limit, tree.offset) == (limit, offset)


def test_the_page_statement_takes_the_default_limit_of_50(sql_env):
    built = sql_env.build(dict(S2A, offset=50))
    [page] = [s for s in built.statements if "page" in s.purposes]
    assert (page.tree.limit, page.tree.offset) == (50, 50)


def test_the_answer_is_the_same_tree_whatever_page_is_asked(sql_env):
    first = sql_env.build(dict(S9, offset=50)).answer
    second = sql_env.build(dict(S9, offset=100, limit=25)).answer
    assert first == second
