"""Compare comparable warehouse columns in model, row and result conditions."""

import pytest

from semantic_rails import check_package, export, query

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
    assert reply.verdict == "defined", (reply.message, reply.warehouse_error)
    assert [r[0] for r in reply.rows] == [1]
    ranked = {
        **call,
        "metrics": [*call["metrics"], {"r1": "rank(credits desc)"}, {"r2": "rank(capacity desc)"}],
    }
    reply = query(
        package, {**ranked, "having": ["r1 < r2"]}, connection=verifier_warehouse.connection
    )
    assert reply.verdict == "composed", (reply.message, reply.warehouse_error)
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


def test_missing_rhs_suggests_quoted_literal(shop):
    result = query(shop.package, {"metrics": ["orders"], "where": ["status = trial"]}, dry_run=True)
    assert result.reason == "not_defined"
    assert any("'trial'" in hint.means for hint in result.instead)


def test_snapshot_and_for_column_conditions(verifier_warehouse):
    wh = verifier_warehouse
    package = wh.build(
        graph="entities: [member]",
        models={
            "levels": """table: levels
keys: {member_id: foreign member}
snapshot: {of: member, every: collected}
clocks: [collected]
dimensions: [used, quota]
measures:
  closing: last(used)
  excess: last(used) where used > quota
"""
        },
        tables={
            "levels": (
                [("member_id", "int"), ("collected", "date"), ("used", "int"), ("quota", "int")],
                [(1, "2026-01-01", 12, 10), (1, "2026-01-02", 2, 10), (2, "2026-01-02", 7, 6)],
            )
        },
    )
    call = {"metrics": ["excess"], "time": {"from": "2026-01", "to": "2026-01"}}
    assert query(package, call, connection=wh.connection).rows == [[7]]
    cohort = {
        **call,
        "metrics": ["closing"],
        "for": ["member with (closing where used > quota) > 0 over window"],
    }
    assert query(package, cohort, connection=wh.connection).rows == [[7]]


def test_comparison_types_and_order(verifier_warehouse, tmp_path):
    wh = verifier_warehouse
    model = """table: changes
dimensions: [row_id, state, approved, observed, cutoff, local_day, tag, written, expected]
derived: {local_day: "date_trunc('day', observed)", tag: "concat(state, '-')"}
measures: {changes: count()}
"""
    package = wh.build(
        graph="entities: []",
        models={"changes": model},
        timezone="America/Denver",
        tables={
            "changes": (
                [
                    ("row_id", "int"),
                    ("state", "text"),
                    ("approved", "bool"),
                    ("observed", "timestamp"),
                    ("cutoff", "date"),
                    ("written", "priority"),
                    ("expected", "priority"),
                ],
                [
                    (1, "true", True, "2026-02-01 01:00:00", "2026-02-01", "z", "a"),
                    (2, "trial", False, "2026-02-01 12:00:00", "2026-02-01", "a", "z"),
                ],
            )
        },
    )

    def kept(condition):
        result = query(package, {"by": ["row_id"], "where": [condition]}, connection=wh.connection)
        assert result.verdict == "defined", (result.message, result.warehouse_error)
        return result.rows

    assert kept("written < expected") == [[2]]
    assert kept("observed > cutoff") == [[1], [2]]
    assert kept("local_day < cutoff") == [[1]]
    # Two operands the package itself types are refused before any statement is sent.
    known = query(package, {"metrics": ["changes"], "where": ["tag < local_day"]}, dry_run=True)
    assert known.reason == "unsupported" and "text and time" in known.message
    for call in (
        {"metrics": ["changes"], "where": ["state = approved"]},
        {"metrics": ["changes"], "by": ["state", "approved"], "having": ["state = approved"]},
    ):
        refused = query(package, call, connection=wh.connection)
        assert (refused.verdict, refused.reason) == ("not_available", "unsupported"), (
            refused.warehouse_error
        )
        assert "text and boolean" in refused.message
        path = tmp_path / "changes.csv"
        report = export(package, call, path, connection=wh.connection)
        assert (report.verdict, report.reason) == ("not_available", "unsupported")
        assert "text and boolean" in report.message and not path.exists()
    bad = wh.build(
        graph="entities: []",
        tables={},
        models={
            "changes": model.replace("changes: count()", "changes: count() where state = approved")
        },
    )
    conditional = wh.build(
        graph="entities: []",
        tables={},
        models={
            "changes": model.replace(
                "changes: count()", 'changes: "sum(if(state = approved, 1, 0))"'
            )
        },
    )
    result = query(conditional, {"metrics": ["changes"]}, connection=wh.connection)
    assert result.reason == "unsupported" and "text and boolean" in result.message
    extrema = wh.build(
        graph="entities: []",
        tables={},
        models={
            "changes": model.replace(
                "changes: count()",
                """first_day: "min(date_trunc('day', observed))", last_seen: "max(coalesce(observed, observed))" """.strip(),
            )
        },
    )
    for metric in ("first_day", "last_seen"):
        result = query(
            extrema,
            {"metrics": [metric], "by": ["approved"], "having": [f"{metric} = approved"]},
            connection=wh.connection,
        )
        assert result.reason == "unsupported" and "time and boolean" in result.message
        assert result.warehouse_error is None
    check = check_package(bad, only=["columns_exist"], connection=wh.connection)
    assert check.live.items[0].status == "fail"
    assert "state with approved" in check.live.items[0].message
    assert "compatible" in check.live.items[0].fix


def test_scoped_comparison_lookup(verifier_warehouse):
    from semantic_rails import CallerView, RowCondition

    wh = verifier_warehouse
    package = wh.build(
        graph="entities: [org, product]",
        models={
            "purchases": """table: purchases
keys: {org_id: foreign org, product_id: foreign product}
dimensions: [billed_currency]
measures: {purchases: count()}
""",
            "orgs": "table: orgs\nkeys: {id: primary org}",
            "products": "table: products\nkeys: {id: primary product}\ndimensions: [currency]",
        },
        tables={
            "orgs": ([("id", "int")], [(1,), (2,)]),
            "products": ([("id", "int"), ("currency", "text")], [(1, "usd")]),
            "purchases": (
                [("org_id", "int"), ("product_id", "int"), ("billed_currency", "text")],
                [(1, 1, "usd"), (2, 1, "usd")],
            ),
        },
    )
    view = CallerView(row_conditions={"org": RowCondition(where="id = :org", params={"org": 1})})
    call = {"metrics": ["purchases"], "where": ["billed_currency = product.currency"]}
    result = query(package, call, caller_view=view, connection=wh.connection)
    assert result.verdict == "defined", (result.message, result.warehouse_error, result.errors)
    assert result.rows == [[1]]


def test_enum_time_and_snapshot_results(tmp_path, duckdb_built):
    import duckdb

    built = duckdb_built(
        tmp_path,
        graph="entities: [account]",
        tables={},
        models={
            "readings": """table: readings
clocks: [observed]
keys: {id: foreign account}
snapshot: {of: account, every: observed}
derived: {late: "date_add('hour', 1, pickup)"}
dimensions: [cutoff, cutoff_ok, status, enabled]
measures:
  enabled_accounts: last(enabled)
  capacity: last(amount)
  observed_amount: last(amount) where late < cutoff
""",
            "events": """table: readings
dimensions: [cutoff, status, enabled, observed]
measures:
  last_pickup: max(date_add('hour', 1, pickup))
  records: count()
""",
        },
    )
    with duckdb.connect(built.connection["path"]) as db:
        db.execute("""
            CREATE TYPE status_label AS ENUM ('false', 'true');
            CREATE TABLE shop.readings AS SELECT 1 AS id, DATE '2025-01-01' AS observed,
                TIME '08:00:00' AS pickup, TIME '10:00:00' AS cutoff, 0 AS cutoff_ok, 0 AS amount,
                true AS enabled, 'true'::status_label AS status;
        """)

    def read(metrics, **call):
        return query(built.package, {"metrics": metrics, **call}, connection=built.connection)

    checked = check_package(built.package, only=["columns_exist"], connection=built.connection)
    assert all(item.status == "ok" for item in checked.live.items), checked.live.items
    snap = read(
        ["enabled_accounts", "capacity"], by=["cutoff_ok"], having=["enabled_accounts > capacity"]
    )
    assert snap.rows == [[0, 1, 0]], (snap.message, snap.warehouse_error)
    shifted = read(["last_pickup"], by=["cutoff"], having=["last_pickup < cutoff"])
    assert shifted.rows == [["10:00:00", "09:00:00"]], (shifted.message, shifted.warehouse_error)
    for column, family in (("enabled", "boolean"), ("observed", "time")):
        mismatch = read(["last_pickup"], by=[column], having=[f"last_pickup < {column}"])
        assert mismatch.reason == "unsupported" and mismatch.warehouse_error is None
        assert f"time-of-day and {family}" in mismatch.message
    mismatch = read(["records"], where=["status = enabled"])
    assert mismatch.reason == "unsupported" and "text and boolean" in mismatch.message
