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
    # No row qualifies there: the parent reads 0, as the metric beside the same keys does.
    assert {amount for day, positive, _, amount, _ in rows.rows if day is None and positive} == {0}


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


def test_having_keeps_the_first_two_ranks(shop):
    result = query(
        shop.package,
        {
            "by": ["customer"],
            "metrics": [{"position": "rank(orders desc)"}],
            "having": ["position <= 2"],
            "show": ["position", "customer"],
        },
        connection=shop.connection,
    )
    assert result.rows == [[1, 10], [2, 11], [2, 12], [2, 13]]
    assert [c.name for c in result.columns] == ["position", "customer"]


def test_show_pages_by_unselected_metric_at_time_grain(shop):
    result = query(
        shop.package,
        {
            "by": ["status"],
            "metrics": ["orders"],
            "time": {"from": "2026-01", "to": "2026-02", "grain": "month"},
            "order": ["revenue desc"],
            "show": ["orders", "month"],
            "limit": 1,
            "offset": 1,
        },
        connection=shop.connection,
    )
    assert result.rows == [[2, "2026-02-01"]]
    assert (result.rows_total, result.next_offset) == (3, 2)
    assert [col.type for col in result.columns] == ["integer", "date"]


def test_mixed_or_refuses_with_staging_hint(shop):
    call = {"by": ["customer"], "metrics": ["orders", {"r": "dense_rank(orders desc)"}]}
    for mixed in ("r = 1 or orders > 2", "not (r = 1 and orders = 1)"):
        result = query(shop.package, {**call, "having": [mixed]}, dry_run=True)
        assert result.verdict == "invalid_request"
        assert result.errors[0].at == "having[0]"
        assert "distinct having entries" in result.errors[0].fix
    # An `and` inside one entry is staged as separate entries are: orders first, then the rank.
    apart, joined = (
        query(shop.package, {**call, "having": having}, connection=shop.connection).rows
        for having in (["orders = 1", "r = 1"], ["r = 1 and orders = 1"])
    )
    assert apart == joined == [[11, 1, 1], [12, 1, 1], [13, 1, 1]]


def test_show_keeps_observations_and_true_grain_info(shop):
    from semantic_rails import CallerView

    call = {"by": ["customer", "status"], "distinct": False, "order": ["customer desc"]}
    result = query(shop.package, {**call, "show": ["status"]}, connection=shop.connection)
    assert result.rows == [["paid"], ["void"], ["paid"], ["paid"], ["paid"]]
    assert result.rows_total == 5
    assert result.computed == "observations of customer, status"
    assert set(result.physical_lineage) == {"customer", "status"}
    assert result.column_summaries["status"].values == 2
    distinct = query(
        shop.package, {**call, "distinct": True, "show": ["status"]}, connection=shop.connection
    )
    assert distinct.rows == [["paid"], ["void"], ["paid"], ["paid"]]
    denied = query(
        shop.package, {**call, "show": ["status"]}, caller_view=CallerView(hidden_names={"status"})
    )
    assert (denied.verdict, denied.reason) == ("not_available", "not_permitted")


def test_parent_only_detail_anchor(verifier_warehouse):
    from semantic_rails import CallerView, RowCondition

    warehouse = verifier_warehouse
    package = warehouse.build(
        graph="entities: [depot, customer, carrier]\n",
        models={
            "depots": "table: depots\nkeys: {id: primary depot}\ndimensions: [region, name]\nmeasures: {depot_rows: count()}",
            "carriers": "table: carriers\nkeys: {id: primary carrier}",
            "shipments": "table: shipments\nkeys: {depot_id: foreign depot, customer_id: foreign customer, carrier_id: foreign carrier}\ndimensions: [service_level]",
            "requests": "table: requests\nkeys: {depot_id: foreign depot, customer_id: foreign customer}",
        },
        tables={
            "depots": (
                [("id", "int"), ("region", "text"), ("name", "text")],
                [(1, "North", "A"), (2, "North", "B"), (3, "North", "C")],
            ),
            "carriers": ([("id", "int")], [(1,), (2,)]),
            "shipments": (
                [
                    ("depot_id", "int"),
                    ("customer_id", "int"),
                    ("carrier_id", "int"),
                    ("service_level", "text"),
                ],
                [(1, 9, 1, "air"), (2, 9, 2, "air")],
            ),
            "requests": ([("depot_id", "int"), ("customer_id", "int")], [(2, 9), (2, 7)]),
        },
    )
    call = {
        "by": ["depot.region", "depot.name", "service_level"],
        "metrics": [{"customers_in_region": "at(count_distinct(customer), depot.region)"}],
    }

    def ask(**changes):
        return query(package, {**call, **changes}, connection=warehouse.connection)

    rows = [["North", "A", "air", 1], ["North", "B", "air", 1]]
    result = ask()
    assert result.verdict == "composed", result.message
    assert result.rows == rows
    assert ask(order=["carrier desc"]).rows == rows[::-1]
    # The parent measure's own model cannot supply service_level.
    assert ask(metrics=[{"total": "at(depot_rows, depot.region)"}]).rows == [
        [*row[:-1], 3] for row in rows
    ]
    # Without service_level the listing of the same by reads the depots' own table: all three
    # depots, which a parent measure of that table counts and no customer is reached from.
    reduced = {"by": ["depot.region", "depot.name"]}
    total = {"metrics": [{"total": "at(depot_rows, depot.region)"}]}
    unreached = ask(**reduced)
    assert (unreached.reason, unreached.subject) == ("no_route", "customer")
    assert unreached.options == [] and unreached.sql is None
    listed = [["North", name, 3] for name in "ABC"]
    assert ask(**reduced, **total).rows == listed
    assert (
        ask(**reduced, **total, order=["depot_rows desc", "depot.name desc"]).rows == listed[::-1]
    )
    assert ask(from_model="shipments").errors[0].at == "from_model"  # no key names a model
    # The detail rows are read under the caller's view as a listing's are.
    scope = RowCondition(where="carrier = :c", params={"c": 1})

    def under(view, **changes):
        return query(
            package, {**call, **changes}, caller_view=view, connection=warehouse.connection
        )

    carrier = CallerView(row_conditions={"carrier": scope})
    assert under(carrier).rows == rows[:1]
    assert under(carrier, **reduced, **total).not_permitted.cause == "cannot_reach"
    hidden = under(CallerView(hidden_names=frozenset({"service_level"})))
    assert (hidden.reason, hidden.not_permitted.names) == ("not_permitted", ["service_level"])
    unseen = under(CallerView(sees_sql=False))
    assert unseen.rows == rows and unseen.sql is None
