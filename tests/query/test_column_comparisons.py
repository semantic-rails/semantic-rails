"""Compare comparable warehouse columns in model, row and result conditions."""

import pytest

from semantic_rails import check_package, query

GRAPH = "entities: [contract, label]"
MODELS = {
    "contracts": """table: contracts
keys: {id: primary contract}
dimensions: [promised_at]
""",
    "shipments": """table: shipments
keys: {contract_id: foreign contract as agreement}
dimensions: [shipment, used, allowed, status, expected, shipped_at, due_at, band]
derived: {band: "if(used >= allowed, 'full', 'other')"}
measures:
  shipments: count()
  over_limit: count() where used > allowed
  credits: sum(used)
  capacity: sum(allowed)
""",
    "labels": """table: labels
keys: {label: primary label}
dimensions: [written, stored]
""",
}
TABLES = {
    "contracts": ([("id", "int"), ("promised_at", "date")], [(1, "2026-02-01")]),
    "labels": (
        [("label", "int"), ("written", "text"), ("stored", "text")],
        [(1, "a", "B"), (2, "B", "a"), (3, "a", "a")],
    ),
    "shipments": (
        [
            ("shipment", "int"),
            ("contract_id", "int"),
            ("used", "int?"),
            ("allowed", "int?"),
            ("status", "text?"),
            ("expected", "text?"),
            ("shipped_at", "timestamp?"),
            ("due_at", "timestamp?"),
        ],
        [
            (1, 1, 10, 5, "sent", "sent", "2026-02-01 12:00:00", "2026-02-01 00:00:00"),
            (2, 1, 5, 5, "sent", "held", "2026-02-01 00:00:00", "2026-02-01 00:00:00"),
            (3, 1, 3, None, "held", None, "2026-01-31 12:00:00", None),
            (4, 1, None, 4, None, "sent", None, None),
            (5, 1, None, None, None, None, None, None),
        ],
    ),
}


@pytest.fixture(scope="module")
def package(verifier_warehouse):
    return verifier_warehouse.build(graph=GRAPH, models=MODELS, tables=TABLES)


def test_compare_row_columns(verifier_warehouse, package):
    def listed(condition):
        reply = query(
            package,
            {"by": ["shipment"], "where": [condition]},
            connection=verifier_warehouse.connection,
        )
        assert reply.verdict == "defined", (condition, reply.message, reply.warehouse_error)
        return [r[0] for r in reply.rows]

    assert listed("used = allowed") == [2]
    reference = verifier_warehouse.run(
        f"SELECT shipment FROM {verifier_warehouse.schema}.shipments "
        "WHERE used <> allowed OR used IS NULL OR allowed IS NULL ORDER BY shipment"
    )
    assert listed("used != allowed") == [row[0] for row in reference] == [1, 3, 4, 5]
    assert listed("not (used > allowed)") == [2, 3, 4, 5]
    assert listed("status != expected") == [2, 3, 4, 5]
    assert listed("shipped_at > due_at") == [1]
    assert listed("shipped_at > agreement.promised_at") == [1]
    assert listed("agreement.promised_at <= agreement.promised_at") == [1, 2, 3, 4, 5]
    assert listed("band = 'full'") == [1, 2]

    reply = query(
        package,
        {"metrics": ["over_limit"], "where": ["shipped_at > agreement.promised_at"]},
        connection=verifier_warehouse.connection,
    )
    assert reply.rows == [[1]], (reply.message, reply.warehouse_error)


def test_compare_text_columns_by_code_point(verifier_warehouse, package):
    # "B" is before "a" by code point on every warehouse, whatever a database's own collation.
    for condition, kept in (
        ("written > stored", [1]),
        ("written < stored", [2]),
        ("not (written < stored)", [1, 3]),
    ):
        reply = query(
            package,
            {"by": ["label"], "where": [condition]},
            connection=verifier_warehouse.connection,
        )
        assert [r[0] for r in reply.rows] == kept, (condition, reply.message)


def test_compare_result_columns(verifier_warehouse, package):
    call = {"by": ["shipment"], "metrics": ["credits", "capacity"]}
    reply = query(
        package,
        {**call, "having": ["credits > capacity"]},
        connection=verifier_warehouse.connection,
    )
    assert [r[0] for r in reply.rows] == [1]
    ranked = {
        **call,
        "metrics": [*call["metrics"], {"r1": "rank(credits desc)"}, {"r2": "rank(capacity desc)"}],
    }
    reply = query(
        package, {**ranked, "having": ["r1 < r2"]}, connection=verifier_warehouse.connection
    )
    # Among the blanks, only shipment 3's credits have a better rank than its capacity.
    assert [r[0] for r in reply.rows] == [3]
    for mixed in ("r1 > credits", "credits < r1"):
        reply = query(
            package, {**ranked, "having": [mixed]}, connection=verifier_warehouse.connection
        )
        assert reply.verdict == "invalid_request" and reply.errors[0].at == "having[0]"


def test_check_comparison_columns(verifier_warehouse, package):
    models = {
        **MODELS,
        "shipments": MODELS["shipments"]
        .replace("used >= allowed", "used >= missing_limit")
        .replace("used > allowed", "used > missing_capacity"),
    }
    missing = verifier_warehouse.build(graph=GRAPH, models=models, tables={})
    checks = check_package(
        missing, only=["columns_exist"], connection=verifier_warehouse.connection
    ).live.items
    item = next(c for c in checks if c.subject.file == "models/shipments.yml")
    assert item.status == "fail"
    assert {col["column"] for col in item.counts["missing_columns"]} == {
        "missing_limit",
        "missing_capacity",
    }


def test_rhs_route_refusals(shop):
    call = {"metrics": ["orders"]}
    ambiguous = query(shop.package, {**call, "where": ["status = store.city"]}, dry_run=True)
    assert ambiguous.verdict == "more_than_one_meaning"
    assert [o.send["where"] for o in ambiguous.options] == [
        ["status = customer.store.city"],
        ["status = promo.store.city"],
    ]
    unreachable = query(shop.package, {**call, "where": ["status = sensor.kind"]}, dry_run=True)
    assert (unreachable.verdict, unreachable.reason) == ("not_available", "no_route")
