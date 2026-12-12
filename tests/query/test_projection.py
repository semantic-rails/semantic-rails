"""Raw facts and a lookup may read the same physical table at different grains."""

import pytest

from semantic_rails import CallerView, RowCondition, check_package, query, values


def build(tmp_path, duckdb_built, extra=(), *, separate=False):
    return duckdb_built(
        tmp_path,
        graph="entities: [order, store]\nlinks:\n  order -> store:\n",
        models={
            "orders": (
                "table: sales\ndistinct: [id, store_id, fee, tag]\n"
                "keys:\n  id: primary order\n  store_id: unique store\n"
                "derived: {cost: 'fee * 2'}\ndimensions: [cost, tag]\n"
            ),
            "payments": (
                f"table: {'payments' if separate else 'sales'}\nkeys: {{id: foreign order}}\n"
                "measures: {paid: 'sum(amount)'}\n"
            ),
        },
        tables={
            "sales": (
                [
                    ("id", "int?"),
                    ("store_id", "int"),
                    ("fee", "int"),
                    ("tag", "text"),
                    ("amount", "int"),
                ],
                [(1, 11, 2, "open", 10), (1, 11, 2, "open", 10), (2, 12, 2, "open", 7), *extra],
            ),
            **(
                {"payments": ([("id", "int"), ("amount", "int")], [(1, 10), (2, 7)])}
                if separate
                else {}
            ),
        },
    )


def test_projected_lookup_preserves_facts_and_governs_listings_and_values(tmp_path, duckdb_built):
    built = build(tmp_path, duckdb_built)
    options = dict(connection=built.connection)
    call = {"metrics": ["paid"], "by": ["order.cost"]}
    result = query(built.package, call, **options)
    assert result.rows == [[4, 27]], result.message
    groups = query(built.package, {"metrics": ["paid"], "by": ["store"]}, **options)
    assert dict(groups.rows) == {11: 20, 12: 7}
    assert set(result.tables_read["shop.sales"]) == {"id", "store_id", "fee", "tag", "amount"}
    assert "tag" in result.physical_lineage["order.cost"]["shop.sales"]
    assert query(built.package, {"by": ["order", "order.cost"]}, **options).rows == [[1, 4], [2, 4]]
    page = values(built.package, "order.cost", **options)
    assert [(v.value, v.count) for v in page.values] == [(4, 2)]
    view = CallerView(hidden_names=frozenset(["tag"]))
    hidden = query(built.package, call, caller_view=view, **options)
    assert hidden.rows == result.rows
    assert hidden.sql is hidden.tables_read is hidden.physical_lineage is None
    assert "tag" not in hidden.model_dump_json()
    assert values(built.package, "order.tag", caller_view=view, **options).refusal is not None
    checks = check_package(built.package, only=["key_unique", "key_orphans"], **options)
    assert [(i.status, i.counts["rows"]) for i in checks.live.items] == [
        ("ok", 2),
        ("ok", 2),
        ("ok", 3),
    ]


@pytest.mark.parametrize(
    "extra,expected",
    [
        ((1, 13, 2, "open", 8), ("fail", "ok")),
        ((3, 11, 2, "open", 8), ("ok", "fail")),
        ((1, 11, 2, "closed", 8), ("fail", "fail")),
        ((None, 13, 2, "open", 8), ("warn", "ok")),
    ],
)
def test_conflicts_survive_in_either_direction(tmp_path, duckdb_built, extra, expected):
    built = build(tmp_path, duckdb_built, [extra])
    checks = check_package(built.package, only=["key_unique"], connection=built.connection)
    assert tuple(i.status for i in checks.live.items) == expected
    for item in checks.live.items:
        assert item.counts["rows"] == 3
        assert list(item.tables_read.values()) == [["fee", "id", "store_id", "tag"]]


def test_sibling_with_same_key_does_not_authorize_a_hidden_tuple(tmp_path, duckdb_built):
    built = build(tmp_path, duckdb_built, [(1, 11, 9, "closed", 8)], separate=True)
    view = CallerView(
        row_conditions={"order": RowCondition(where="tag = :t", params={"t": "open"})}
    )
    result = query(
        built.package,
        {"metrics": ["paid"], "by": ["order.cost"]},
        caller_view=view,
        connection=built.connection,
    )
    assert result.rows == [[4, 17]], result.message
    assert not any(u.rows for u in result.unmatched)
    page = values(built.package, "order.cost", caller_view=view, connection=built.connection)
    assert [(v.value, v.count) for v in page.values] == [(4, 2)]
