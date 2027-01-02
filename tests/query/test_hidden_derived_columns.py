"""A view that hides a `derived:` column also withholds what a statement says of the columns it is
computed from: a visible measure may read the hidden column in its own line.

The SQL, the tables read, the lineage and the warehouse's message are withheld, as they are when
the hidden name is a column of the table. The numbers are the same as with no view.
"""

import json

import pytest

from semantic_rails import CallerView, catalog, export, query, render_text

GRAPH = "entities: [sale, customer]\n"
MODELS = {
    "sales": """table: sales
keys: {id: primary sale, customer_id: foreign customer}
derived:
  kind: if(kind_cd = 'o', 'open', 'closed')
  state: if(kind_cd = 'o', 1, 0)
  size: cast(size_txt, 'integer')
  total: price * qty
dimensions: [kind, price]
measures:
  sales_n: count()
  money: sum(cents)
  open_n: count() where kind = 'open'
  opened_n: count() where state = 1
  large_n: count() where size > 1
  sold: sum(total)
  units: sum(qty)
""",
    "customers": """table: customers
keys: {id: primary customer}
derived: {tier: tier_cd}
dimensions: [tier, city]
measures: {customers_n: count(), gold_n: count() where tier = 'gold'}
""",
}
TABLES = {
    "sales": (
        [
            ("id", "int"),
            ("customer_id", "int"),
            ("cents", "int"),
            ("kind_cd", "text"),
            ("size_txt", "text"),
            ("price", "int"),
            ("qty", "int"),
        ],
        [(1, 1, 700, "o", "2", 5, 3), (2, 2, 300, "c", "private words", 2, 4)],
    ),
    "customers": (
        [("id", "int"), ("tier_cd", "text"), ("city", "text")],
        [(1, "gold", "Rome"), (2, "tin", "Oslo")],
    ),
}
WITHHELD = ("sql", "sql_also", "tables_read", "physical_lineage")
# a visible measure, a hidden name, and the column behind it
READS = [
    ("open_n", "kind", "kind_cd"),
    ("opened_n", "state", "kind_cd"),
    ("opened_n", "kind", "kind_cd"),  # another derived column of the same source
    ("gold_n", "customer.tier", "tier_cd"),
]


@pytest.fixture(scope="module")
def built(duckdb_built, tmp_path_factory):
    folder = tmp_path_factory.mktemp("derived")
    return duckdb_built(folder, graph=GRAPH, models=MODELS, tables=TABLES)


def _hides(name, hidden_as="not_permitted"):
    return CallerView(hidden_names=frozenset({name}), hidden_as=hidden_as)


def _asked(built, metric, view, **more):
    call = {"metrics": [metric]}
    return query(built.package, call, connection=built.connection, caller_view=view, **more)


def _said(reply) -> str:
    text = render_text(reply, include=["definitions", "lineage", "sql"])
    return text + json.dumps(reply.model_dump(mode="json"), default=str)


@pytest.mark.parametrize("hidden_as", ["not_permitted", "not_defined"])
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("metric, name, column", READS)
def test_the_column_behind_a_hidden_one_is_not_shown(
    built, metric, name, column, dry_run, hidden_as
):
    open_reply = _asked(built, metric, None, dry_run=dry_run)
    assert column in _said(open_reply)
    reply = _asked(built, metric, _hides(name, hidden_as), dry_run=dry_run)
    assert reply.verdict == open_reply.verdict == "defined"
    assert reply.rows == open_reply.rows
    for field in WITHHELD:
        assert getattr(reply, field) is None, field
        assert reply.null_reasons[field] == "withheld_from_caller", field
    assert column not in _said(reply)


def test_a_failed_cast_in_a_hidden_column_quotes_no_stored_value(built):
    open_reply = _asked(built, "large_n", None)
    assert open_reply.verdict == "failed" and "private words" in _said(open_reply)
    reply = _asked(built, "large_n", _hides("size"))
    assert reply.verdict == "failed" and reply.warehouse_error.message is None
    assert reply.null_reasons["warehouse_error.message"] == "withheld_from_caller"
    assert "private words" not in _said(reply) and "size_txt" not in _said(reply)


@pytest.mark.parametrize("metric, name, column", READS)
def test_the_catalog_and_an_export_do_not_show_it(built, metric, name, column, tmp_path):
    entries = catalog(built.package, caller_view=_hides(name), tables_read=True).entries
    entry = next(e for e in entries if e.name == metric)
    assert entry.tables_read is None
    report = export(
        built.package,
        {"metrics": [metric]},
        tmp_path / "out.csv",
        connection=built.connection,
        caller_view=_hides(name),
    )
    assert report.verdict == "defined", report.message
    assert column not in json.dumps(report.model_dump(mode="json"), default=str)


@pytest.mark.parametrize("metric", ["sales_n", "money", "customers_n"])
@pytest.mark.parametrize("name", ["kind", "size", "customer.tier"])
def test_a_statement_that_reads_none_of_it_keeps_its_sql(built, metric, name):
    reply = _asked(built, metric, _hides(name))
    assert reply.sql == _asked(built, metric, None).sql
    assert reply.tables_read is not None


def test_a_column_computed_with_a_hidden_one_is_not_hidden_itself(built):
    """Hiding `price` hides `total: price * qty`, and leaves what reads `qty` alone."""
    view = _hides("price")
    assert _asked(built, "units", view).sql == _asked(built, "units", None).sql
    assert _asked(built, "units", view).tables_read is not None
    sold = _asked(built, "sold", view)
    assert sold.rows == [[23]] and sold.sql is None and sold.tables_read is None
