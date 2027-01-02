"""A caller whose view has `sees_sql: false` reads no definition's line, in any reply or text.

A line names the columns of its table and may hold a stored value. `catalog` leaves it out for such
a caller, so `query` does too: in `definitions_used` and `closest`, whatever the verdict.
"""

import json

import pytest

from semantic_rails import CallerView, catalog, query, render_text

MODELS = {
    "sales": """table: sales
keys: {id: primary sale}
clocks: [sold_on]
derived:
  size: cast(size_txt, 'integer')
dimensions: [size, channel]
measures:
  money: sum(net_cents) where kind_cd = 'S'
  sales_n: count()
  large_n: count() where size > 1
  web_n: count() where channel = 'web'
""",
}
METRICS = "money_each: money / sales_n\n"
TABLES = {
    "sales": (
        [
            ("id", "int"),
            ("sold_on", "date"),
            ("net_cents", "int"),
            ("kind_cd", "text"),
            ("size_txt", "text"),
            ("channel", "text"),
        ],
        [(1, "2026-01-05", 700, "S", "2", "web"), (2, "2026-01-06", 300, "R", "none", "shop")],
    )
}
NO_SQL = CallerView(sees_sql=False)
PHYSICAL = ("net_cents", "kind_cd", "'S'", "size_txt")
CALLS = {
    "answered": {"metrics": ["money", "money_each"]},
    "misspelled": {"metrics": ["mony"]},
    "misspelled_metric": {"metrics": ["money_eech"]},
    "misspelled_in_for": {"metrics": ["sales_n"], "for": ["sale with mony > 1"]},
    "failed": {"metrics": ["large_n", "money"]},
}


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    return duckdb_built(
        tmp_path_factory.mktemp("lines"),
        graph="entities: [sale]\n",
        models=MODELS,
        metrics=METRICS,
        tables=TABLES,
    )


def _asked(built, call, view, **more):
    return query(built.package, call, connection=built.connection, caller_view=view, **more)


def _said(reply) -> str:
    sections = ["definitions", "lineage", "sql"]
    texts = (render_text(reply), render_text(reply, include=sections))
    return "\n".join([json.dumps(reply.model_dump(mode="json"), default=str), *texts])


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("name", CALLS)
def test_no_reply_writes_a_column_or_a_value_of_a_line(built, name, dry_run):
    reply = _asked(built, CALLS[name], NO_SQL, dry_run=dry_run)
    said = _said(reply)
    assert [word for word in PHYSICAL if word in said] == []
    # The names stay: the definitions an answer used, and those a refusal offers.
    assert [d.name for d in (*reply.definitions_used, *reply.closest)]
    # Without a view the same call does write one, so the search above finds what it looks for.
    assert [word for word in PHYSICAL if word in _said(_asked(built, CALLS[name], None))]


def test_the_catalog_and_the_answer_agree(built):
    entry = catalog(built.package, name="money", caller_view=NO_SQL).entries[0]
    assert not entry.details
    used = _asked(built, {"metrics": ["money"]}, NO_SQL).definitions_used
    assert [(d.name, d.expr) for d in used] == [("money", None)]


def test_the_rows_and_the_withheld_paths_are_as_before(built):
    reply = _asked(built, CALLS["answered"], NO_SQL)
    assert reply.rows == _asked(built, CALLS["answered"], None).rows
    assert not [path for path in reply.null_reasons if "expr" in path]


def test_a_caller_who_sees_sql_keeps_the_lines_that_name_nothing_hidden(built):
    """The SQL is withheld here for the hidden column a statement reads, not by `sees_sql`."""
    view = CallerView(hidden_names=frozenset({"channel"}))
    reply = _asked(built, {"metrics": ["web_n", "sales_n"]}, view)
    assert reply.sql is None and reply.null_reasons["sql"] == "withheld_from_caller"
    assert [(d.name, d.expr) for d in reply.definitions_used] == [("sales_n", "count()")]
