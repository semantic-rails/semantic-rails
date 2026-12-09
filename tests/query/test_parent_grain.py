"""A product can have several tags. Its quantity is counted once in its region total."""

import pytest

from semantic_rails import query

GRAPH = "entities: [product, tag]\nlinks:\n  product <-> tag: labels\n"
MODELS = {
    "products": """table: products
keys: {id: primary product}
derived: {positive: "if(qty > 0, true, false)"}
dimensions: [zone, style, eligible, included, made_on, positive]
measures:
  quantity: sum(qty)
  styles: count_distinct(style)
  products: count()
""",
    "tags": "table: tags\nkeys: {id: primary tag}\ndimensions: [label]\n",
    "labels": "table: labels\nkeys: {product_id: foreign product, tag_id: foreign tag}\n",
}
TABLES = {
    "products": (
        [
            ("id", "int"),
            ("zone", "text?"),
            ("style", "text"),
            ("qty", "int?"),
            ("eligible", "int"),
            ("included", "int"),
            ("made_on", "date?"),
        ],
        [
            (1, None, "x", 6, 1, 1, "2026-01-01"),
            (2, None, "x", 4, 1, 1, "2026-01-01"),
            (3, None, "y", 12, 1, 1, "2026-01-02"),
            (4, "zero", "x", 0, 1, 1, None),
            (5, None, "z", 500, 0, 1, None),
            (6, None, "z", 500, 1, 0, None),
            (7, "blank", "x", None, 1, 1, None),
        ],
    ),
    "tags": ([("id", "int"), ("label", "text")], [(1, "aa"), (2, "bb"), (3, "cc"), (4, "dd")]),
    "labels": (
        [("product_id", "int"), ("tag_id", "int")],
        [(1, 1), (1, 2), (1, 4), (2, 2), (3, 3), (4, 1), (5, 2), (6, 2), (7, 1)],
    ),
}
FILTERS = {"where": ["included = 1"], "for": ["product with (products where eligible = 1) > 0"]}


@pytest.fixture(scope="module")
def tagged(verifier_warehouse):
    warehouse = verifier_warehouse
    metrics = "qualifying:\n  is: quantity where included = 1\n  for: [product with (products where eligible = 1) > 0]\n"
    package = warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES, metrics=metrics)
    return warehouse, package


def test_independent_parent_reads(tagged):
    warehouse, package = tagged
    call = {
        **FILTERS,
        "by": ["zone", "any(tag).label"],
        "metrics": [
            "quantity",
            {"regional": "at(quantity, zone)"},
            {"all_styles": "at(styles)"},
            {"zone_styles": "at(count_distinct(style), zone)"},
            {"share": "quantity / at(quantity, zone)"},
        ],
    }
    result = query(package, call, connection=warehouse.connection)
    assert result.verdict == "composed", result.message
    facts = f"{warehouse.schema}.products"
    totals = dict(
        warehouse.run(
            f"SELECT zone, sum(qty) FROM {facts} WHERE eligible = 1 AND included = 1 GROUP BY zone"
        )
    )
    styles = warehouse.run(
        f"SELECT count(DISTINCT style) FROM {facts} WHERE eligible = 1 AND included = 1"
    )[0][0]
    assert totals[None] == 22
    assert styles == 2
    assert sorted((label, amount) for zone, label, amount, *_ in result.rows if zone is None) == [
        ("aa", 6),
        ("bb", 10),
        ("cc", 12),
        ("dd", 6),
    ]
    for zone, _, quantity, total, count, zone_styles, share in result.rows:
        assert zone_styles == (2 if zone is None else 1)
        assert count == styles
        if zone == "blank":
            assert quantity is None and total is None and share is None
        else:
            assert total == totals[zone]
            assert share == (pytest.approx(quantity / total) if total else None)

    # Two typed keys, including a missing date. The parent is a package metric with its
    # own row condition and cohort; neither may be dropped when the keys change.
    rows = query(
        package,
        {
            "by": ["made_on", "positive", "style"],
            "metrics": [{"amount": "at(qualifying, made_on, positive)"}, "products"],
        },
        connection=warehouse.connection,
    )
    assert rows.verdict == "composed", rows.message
    assert {str(day): amount for day, positive, _, amount, _ in rows.rows if positive and day} == {
        "2026-01-01": 10,
        "2026-01-02": 12,
    }
    assert {
        amount for day, positive, _, amount, _ in rows.rows if day is None and not positive
    } == {0}
    assert {amount for day, positive, _, amount, _ in rows.rows if day is None and positive} == {
        None
    }


def test_rank_after_having_parent_before_paging(tagged):
    warehouse, package = tagged
    result = query(
        package,
        {
            **FILTERS,
            "by": ["any(tag).label"],
            "order": ["quantity desc"],
            "having": ["quantity < 12"],
            "limit": 2,
            "offset": 1,
            "metrics": [
                "quantity",
                {"parent": "at(quantity)"},
                {"position": "rank(quantity desc)"},
                {"dense": "dense_rank(quantity desc)"},
            ],
        },
        connection=warehouse.connection,
    )
    assert result.verdict == "composed", result.message
    assert result.rows == [["aa", 6, 22, 2, 2], ["dd", 6, 22, 2, 2]]
    result = query(
        package,
        {
            **FILTERS,
            "by": ["any(tag).label"],
            "order": ["quantity desc"],
            "having": ["quantity < 12"],
            "limit": 1,
            "metrics": [
                "quantity",
                {"position": "rank(quantity asc)"},
                {"dense": "dense_rank(quantity asc)"},
            ],
        },
        connection=warehouse.connection,
    )
    assert result.rows == [["bb", 10, 3, 2]]


def test_parent_measure_needs_only_the_parent_keys(shop):
    result = query(
        shop.package,
        {
            "by": ["customer", "status"],
            "metrics": ["orders", {"members": "at(customers, customer)"}],
        },
        connection=shop.connection,
    )
    assert result.verdict == "composed", result.message
    assert result.rows == [
        [10, "paid", 2, 1],
        [11, "paid", 1, 1],
        [12, "void", 1, 1],
        [13, "paid", 1, 1],
    ]


def test_filtered_parent_only_column_uses_the_calls_period_cohorts(shop):
    result = query(
        shop.package,
        {
            "metrics": [{"paid": "at(orders where status = 'paid')"}],
            "time": {"grain": "month"},
            "for": ["customer with orders = 1"],
        },
        connection=shop.connection,
    )
    assert result.verdict == "composed", result.message
    assert [row[1] for row in result.rows] == [4, 4]


def test_unrelated_local_columns_do_not_form_a_shared_parent(shop):
    result = query(
        shop.package,
        {
            "by": ["channel", "status"],
            "metrics": ["orders", {"regional": "at(promos, channel)"}],
        },
        dry_run=True,
    )
    assert (result.verdict, result.reason) == ("not_available", "unsupported")


def test_having_cannot_read_a_rank(shop):
    result = query(
        shop.package,
        {
            "by": ["status"],
            "metrics": [{"position": "rank(orders desc)"}],
            "having": ["position = 1"],
        },
        dry_run=True,
    )
    assert (result.verdict, result.reason) == ("not_available", "unsupported")
