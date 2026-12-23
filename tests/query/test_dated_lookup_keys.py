"""Compare a dated composite lookup and its unmatched counts with a direct join."""

from __future__ import annotations

import pytest

from semantic_rails import CallerView, RowCondition, query

GRAPH = "entities: [account, org]\n"
MODELS = {
    "postings": """\
table: postings
keys:
  branch + account_no: foreign account
  branch: foreign org
clocks: [booked_at]
measures:
  postings: count()
""",
    "orgs": "table: orgs\nkeys:\n  branch: primary org\ndimensions: [name]\n",
    "account_history": """\
table: account_history
keys:
  branch + account_no: unique account
valid: [started_at, ended_at]
dimensions: [tier]
""",
}
TABLES = {
    "orgs": ([("branch", "int"), ("name", "text")], [(1, "one"), (2, "two"), (3, "three")]),
    "postings": (
        [("entry", "int"), ("branch", "int"), ("account_no", "int"), ("booked_at", "timestamp")],
        [
            (1, 1, 10, "2026-01-31 00:00:00"),
            (2, 1, 10, "2026-02-01 00:00:00"),
            (3, 1, 11, "2026-03-01 00:00:00"),
            (4, 1, 11, "2026-03-02 00:00:00"),
            (5, 2, 11, "2026-03-01 00:00:00"),
            (6, 3, 11, "2026-03-01 00:00:00"),
            (7, 1, 10, "2024-12-31 00:00:00"),
            (8, 1, 12, "2026-03-01 00:00:00"),
        ],
    ),
    "account_history": (
        [
            ("branch", "int"),
            ("account_no", "int"),
            ("raw_no", "int"),
            ("started_at", "timestamp"),
            ("ended_at", "timestamp?"),
            ("tier", "text"),
        ],
        [
            (1, 10, 9, "2025-01-01 00:00:00", "2026-02-01 00:00:00", "silver"),
            (1, 10, 9, "2026-02-01 00:00:00", None, "gold"),
            (1, 11, 10, "2025-01-01 00:00:00", None, "silver"),
            (1, 11, 10, "2026-02-01 00:00:00", None, "gold"),
            (2, 11, 10, "2025-01-01 00:00:00", None, "silver"),
            (2, 11, 10, "2026-02-01 00:00:00", None, "gold"),
            (1, 12, 11, "2025-01-01 00:00:00", None, "silver"),
            (1, 12, 11, "2026-02-01 00:00:00", None, "gold"),
        ],
    ),
}
DERIVED = MODELS | {
    "account_history": MODELS["account_history"].replace(
        "branch + account_no", "branch + lookup_no"
    )
    + "derived:\n  lookup_no: raw_no + 1\n",
}


def _check(package, connection, run, schema, derived):
    key = "(h.raw_no + 1)" if derived else "h.account_no"
    matched = run(
        f"SELECT p.entry, p.branch, p.account_no, SUM(CASE WHEN h.branch > 0 THEN 1 ELSE 0 END), "
        f"SUM(CASE WHEN h.branch > 0 AND h.started_at <= p.booked_at "
        f"AND (h.ended_at IS NULL OR h.ended_at > p.booked_at) THEN 1 ELSE 0 END) "
        f"FROM {schema}.postings p LEFT JOIN {schema}.account_history h "
        f"ON h.branch = p.branch AND {key} = p.account_no "
        f"GROUP BY p.entry, p.branch, p.account_no"
    )
    expected = {"two_versions": [], "no_member": [], "no_version": []}
    for _, branch, number, versions, covers in matched:
        if covers > 1:
            expected["two_versions"].append((branch, number))
        elif versions == 0:
            expected["no_member"].append((branch, number))
        elif covers == 0:
            expected["no_version"].append((branch, number))
    assert sorted(expected["two_versions"]) == [(1, 11), (1, 11), (1, 12), (2, 11)]
    result = query(
        package, {"metrics": ["postings"], "by": ["account.tier"]}, connection=connection
    )
    assert result.verdict == "defined", result.message
    counts = {u.case: (u.rows, u.keys) for u in result.unmatched}
    for case, keys in expected.items():
        assert counts[case] == (len(keys), len(set(keys)))
    assert sorted(result.rows, key=lambda row: row[0] or "") == [
        [None, 2],
        ["gold", 5],
        ["silver", 5],
    ]

    view = CallerView(
        row_conditions={"org": RowCondition(where="name = :org", params={"org": "one"})}
    )
    scoped = query(
        package,
        {"metrics": ["postings"], "by": ["account.tier"]},
        connection=connection,
        caller_view=view,
    )
    if derived:  # a key that is computed joins no table under a row condition
        assert (scoped.verdict, scoped.reason) == ("not_available", "unsupported")
        return
    assert scoped.verdict == "defined", scoped.message
    assert sorted(scoped.rows, key=lambda row: row[0] or "") == [
        [None, 1],
        ["gold", 4],
        ["silver", 4],
    ]
    overlap = next(u for u in scoped.unmatched if u.case == "two_versions")
    assert (overlap.rows, overlap.keys) == (3, 2)


@pytest.mark.parametrize("derived", [False, True], ids=["physical", "derived"])
def test_dated_lookup_counts_duckdb(tmp_path, duckdb_built, derived):
    duckdb = pytest.importorskip("duckdb")
    built = duckdb_built(
        tmp_path, graph=GRAPH, models=DERIVED if derived else MODELS, tables=TABLES, name="ledger"
    )
    with duckdb.connect(built.connection["path"], read_only=True) as con:
        _check(
            built.package,
            built.connection,
            lambda sql: con.execute(sql).fetchall(),
            "ledger",
            derived,
        )


@pytest.fixture(scope="module")
def live_packages(live_warehouse):
    return {
        derived: live_warehouse.build(
            graph=GRAPH, models=models, tables={} if derived else TABLES, name="ledger"
        )
        for derived, models in ((False, MODELS), (True, DERIVED))
    }


@pytest.mark.parametrize("derived", [False, True], ids=["physical", "derived"])
def test_dated_lookup_counts_live(live_warehouse, live_packages, derived):
    _check(
        live_packages[derived],
        live_warehouse.connection,
        live_warehouse.run,
        live_warehouse.schema,
        derived,
    )


def test_label_lookup_requires_every_projected_key_part(tmp_path, duckdb_built):
    from dataclasses import replace

    from semantic_rails.seam import BoundView, verify_statement
    from semantic_rails.sql_ast import (
        SqlBinary,
        SqlCte,
        SqlField,
        SqlIdentifier,
        SqlJoin,
        SqlLiteral,
        SqlSelect,
        SqlTableRef,
        boolean_chain,
    )

    built = duckdb_built(tmp_path, graph=GRAPH, models=MODELS, tables={}, name="ledger")
    package = built.package._loaded
    view = BoundView(conditions=(), unconditioned=("account_history",), applied=())
    parts = ("branch", "account_no")
    keys = SqlSelect([SqlField(SqlLiteral(1), part) for part in parts])
    labels = SqlSelect(
        [SqlField(SqlIdentifier(["h", part]), part) for part in parts],
        from_table=SqlTableRef("ledger.account_history", "h"),
        distinct=True,
    )
    equalities = [
        SqlBinary(SqlIdentifier(["l", part]), "=", SqlIdentifier(["k", part])) for part in parts
    ]
    join = SqlJoin("LEFT", SqlTableRef("labels", "l"), boolean_chain("AND", equalities))
    statement = SqlSelect(
        [SqlField(SqlIdentifier(["l", "branch"]), "branch")],
        from_table=SqlTableRef("keys", "k"),
        joins=[join],
        ctes=[SqlCte("keys", keys), SqlCte("labels", labels)],
    )
    assert verify_statement(package, statement, view) is None
    for partial in (
        replace(statement, joins=[replace(join, on=equalities[0])]),
        replace(
            statement,
            ctes=[
                SqlCte("keys", keys),
                SqlCte(
                    "labels",
                    replace(
                        labels, select=[labels.select[0], SqlField(SqlLiteral(1), "account_no")]
                    ),
                ),
            ],
        ),
    ):
        refusal = verify_statement(package, partial, view)
        assert refusal is not None and refusal.cause == "unchecked_read"
