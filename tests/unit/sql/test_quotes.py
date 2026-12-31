"""A name or a text never ends the quotes it stands in.

`_read` reads a statement from left to right by the rule of its warehouse: which quote opens a name
and which a text, whether two of them inside stand for one, whether a backslash takes the next
character with it, and whether a line break may stand inside. So the renderer's quoting and each
pass over the finished text are held to what the warehouse reads.

Rules held, on every warehouse, and on PostgreSQL also in a session where a backslash escapes in
every text:
- Each name and each text of up to four characters, of an n, the three quotes, a backslash and a
  line break, reads as itself.
- In a statement with a name or a text in every kind of place, words that try to end their quotes
  change nothing around them, and each reads as itself where it stands.

Not held here: `${...}`, which a Databricks cluster replaces before it reads a statement."""

from __future__ import annotations

from itertools import product

import pytest

from semantic_rails.dialects import supported_warehouses
from semantic_rails.renderer import render_statement
from semantic_rails.sql_ast import (
    SqlBinary,
    SqlCall,
    SqlCte,
    SqlField,
    SqlIdentifier,
    SqlIn,
    SqlJoin,
    SqlLike,
    SqlLiteral,
    SqlOrder,
    SqlSelect,
    SqlTableRef,
)

# Inside quotes: two of them stand for one, a backslash takes the next character with it, and no
# line break may stand there.
DOUBLED, BACKSLASH, ONE_LINE = "two quotes for one", "a backslash", "on one line"
BREAKS = {"n": "\n", "r": "\r"}  # behind a backslash: a line break as every warehouse reads it
# The quote of a name on each warehouse, and which of these hold in a name and in a text there.
READS = {
    "athena": ('"', {DOUBLED}, {DOUBLED}),
    "bigquery": ("`", {BACKSLASH}, {BACKSLASH, ONE_LINE}),
    "clickhouse": ('"', {DOUBLED, BACKSLASH}, {DOUBLED, BACKSLASH}),
    "databricks": ("`", {DOUBLED}, {BACKSLASH}),
    "duckdb": ('"', {DOUBLED}, {DOUBLED}),
    "ducklake": ('"', {DOUBLED}, {DOUBLED}),
    "motherduck": ('"', {DOUBLED}, {DOUBLED}),
    "postgres": ('"', {DOUBLED}, {DOUBLED}),
    "postgres with standard_conforming_strings off": ('"', {DOUBLED}, {DOUBLED, BACKSLASH}),
    "snowflake": ('"', {DOUBLED}, {DOUBLED, BACKSLASH}),
}
SHORT = ["".join(word) for length in range(5) for word in product("n'\"`\\\n", repeat=length)]

# Words that try to end their quotes; {} is the number of the place, so no two words are alike.
# The loader lets no double quote and no line break pass in a table's name.
IN_TABLES = ["{}'", "'{}", "{}\\", "{}\\'", "{}`", "`{}\\`", "{}' OR n --", "--{}", "/*{}"]
IN_TABLES += ["{}*/", "{}) / NULLIF(", "$${}", "?{}", "{}''", "\\{}\\\\", "E'{}", "{}; " + "x" * 70]
ELSEWHERE = [*IN_TABLES, '{}"', '"{}', '{}\\"', '{}""', '{}" AS "']
ELSEWHERE += ["{}\n", "x{}\n", "{}\r", "`\"'{}'\"`"]


def _read(tree: SqlSelect, warehouse: str) -> list[str]:
    """The statement as its warehouse cuts it: SQL, what the first quotes hold behind the quote that
    opened them, SQL again, and so on. An IndexError says that a quote is never closed."""
    name_quote, in_names, in_texts = READS[warehouse]
    rendered = render_statement(tree, warehouse.partition(" ")[0])
    sql, written, pieces, at = rendered.sql, dict(rendered.column_mapping), [""], 0
    while at < len(sql):
        quote, at = sql[at], at + 1
        if quote not in ("'", name_quote):
            pieces[-1] += quote
            continue
        holds, inside = in_texts if quote == "'" else in_names, ""
        if warehouse.startswith("postgres") and quote == "'" and pieces[-1].endswith("E"):
            pieces[-1], holds = pieces[-1][:-1], {DOUBLED, BACKSLASH}  # E'...' takes both
        while sql[at] != quote or (DOUBLED in holds and sql[at : at + 2] == quote * 2):
            escaped = BACKSLASH in holds and sql[at] == "\\"
            if escaped or sql[at] == quote:
                at += 1
            assert ONE_LINE not in holds or sql[at] not in "\n\r", "a line break between quotes"
            inside += BREAKS.get(sql[at], sql[at]) if escaped else sql[at]
            at += 1
        # A name that the warehouse can't hold stands in the text under another one.
        pieces += [quote + (inside if quote == "'" else written.get(inside, inside)), ""]
        at += 1
    return pieces


def test_each_warehouse_has_its_rules():
    assert {name.partition(" ")[0] for name in READS} == set(supported_warehouses())


@pytest.mark.parametrize("warehouse", READS)
def test_each_short_name_and_text_reads_as_itself(warehouse):
    names = [word for word in SHORT if word.strip("n")]  # a plain word needs no quotes
    items = [*map(SqlLiteral, SHORT), *(SqlIdentifier([name]) for name in names)]
    pieces = _read(SqlSelect([SqlField(SqlCall("COALESCE", items), "n")]), warehouse)
    quoted = ["'" + text for text in SHORT] + [READS[warehouse][0] + name for name in names]
    assert pieces[1::2][: len(quoted)] == quoted
    assert set(pieces[2 : 2 * len(quoted) : 2]) == {", "}


def _statement(words: list[str], tables: list[str]) -> SqlSelect:
    """A statement with a name or a text in every kind of place. A ratio is in it, whose NULLIF some
    warehouses' passes look for in the finished text."""
    inner, state, kind, answer, outer, side, paid, due, key, shown, rate, like, one, other = words
    schema, table, cte, joined = tables

    def total(name: str) -> SqlCall:
        return SqlCall("SUM", [SqlIdentifier([side, name])])

    first = SqlSelect(
        [SqlField(SqlIdentifier([inner, state]), answer)],
        SqlTableRef(f"{schema}.{table}", inner, (state, kind)),
        where=[
            SqlLike(SqlIdentifier([inner, state]), like),
            SqlIn(SqlIdentifier([inner, kind]), [SqlLiteral(one), SqlLiteral(other)]),
        ],
    )
    ratio = SqlBinary(total(paid), "/", SqlCall("NULLIF", [total(due), SqlLiteral(0)]))
    match = SqlBinary(SqlIdentifier([side, key]), "=", SqlIdentifier([outer, answer]))
    return SqlSelect(
        [SqlField(SqlIdentifier([outer, answer]), shown), SqlField(ratio, rate)],
        SqlTableRef(cte, outer),
        [SqlJoin("LEFT", SqlTableRef(joined, side), match)],
        ctes=[SqlCte(cte, first)],
        group_by=[SqlIdentifier([outer, answer])],
        order_by=[SqlOrder(SqlIdentifier([shown]), "ASC")],
    )


@pytest.mark.parametrize("warehouse", READS)
def test_words_that_try_to_end_their_quotes_stay_in_them(warehouse):
    harmless = [f" {n}" for n in range(18)]
    due = _read(_statement(harmless[:14], harmless[14:]), warehouse)
    read = due[1::2]
    for turn in range(len(ELSEWHERE)):  # so each form comes to each place
        words = [ELSEWHERE[(n + turn) % len(ELSEWHERE)].format(n) for n in range(14)]
        words += [IN_TABLES[(n + turn) % len(IN_TABLES)].format(n) for n in range(14, 18)]
        put = dict(zip(harmless, words, strict=True))
        due[1::2] = [piece[0] + put.get(piece[1:], piece[1:]) for piece in read]
        assert _read(_statement(words[:14], words[14:]), warehouse) == due
