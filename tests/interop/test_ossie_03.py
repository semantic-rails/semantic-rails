"""Offline core interchange tests at a single unreleased revision."""

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from semantic_rails import load_package
from semantic_rails.interop.ossie import export_ossie, import_ossie

FIXTURES = Path(__file__).parent / "fixtures" / "7cc85d154536725ca60d2760f281cf222e5b77de"
SCHEMA = json.loads((FIXTURES / "ossie-schema.json").read_text())


def _load(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return load_package(root)


def _example(name="minimal"):
    return yaml.safe_load((FIXTURES / f"{name}.yaml").read_text())


def _export(package):
    doc, warnings = export_ossie(package)
    Draft202012Validator(SCHEMA).validate(doc)
    assert warnings
    return yaml.safe_load(yaml.safe_dump(doc, sort_keys=False)), warnings


def _dataset(doc, name):
    return next(d for d in doc["datasets"] if d["name"] == name)


@pytest.mark.parametrize(
    "name", ["minimal", "renamed_fields", "people.semantic_model", "dataset_sources"]
)
def test_upstream_models(tmp_path, name):
    original = _example(name)
    Draft202012Validator(SCHEMA).validate(original)
    files, warnings = import_ossie(original)
    pkg = _load(tmp_path, files)
    doc, _ = _export(pkg)
    assert export_ossie(pkg, original=original)[0] == original
    if name == "minimal":
        metric = _dataset(doc, "orders")["metrics"][0]
        assert metric["expression"] == {"sql": "COUNT(order_id)"}
    elif name == "renamed_fields":
        orders = yaml.safe_load(files["models/orders.yml"])
        assert orders["derived"]["customer_id"] == "o_custkey"
        assert orders["derived"]["total_usd"] == "total_cents / 100.0"
        assert orders["measures"]["total_revenue"]["is"] == "sum(total_usd)"
        assert orders["measures"]["customer_count"]["is"] == "count_distinct(customers)"
        assert orders["clocks"] == ["order_date"]
        assert orders["keys"]["customer_id"] == "foreign customers"
        assert doc["relationships"][0]["from_columns"] == ["customer_id"]
        assert doc["relationships"][0]["to_columns"] == ["id"]
        assert len(_dataset(doc, "orders")["metrics"]) == 4
    elif name == "people.semantic_model":
        assert _dataset(doc, "employee_exit")["primary_key"] == ["EMPLOYEE_ID", "EXIT_DATE"]
    else:
        assert any(w.code == "unsupported_source" and w.path == "eu_customers" for w in warnings)
        assert set(files) == {
            "package.yml",
            "graph.yml",
            "models/customers.yml",
            "models/refunds.yml",
        }


def test_package_declarations_and_governance(tmp_path):
    source = {
        "package.yml": """package: shop
warehouse: duckdb
schema: sales
business_owner: sales_ops
technical_owner: analytics
connection: {path: local.duckdb}
# local comment
""",
        "graph.yml": "entities: [customer, sale, visit]",
        "models/customers.yml": "table: customers\nkeys: {id: primary customer}\n",
        "models/fees.yml": """table: sales
distinct: [buyer_id, fee]
keys: {buyer_id: unique customer}
dimensions: [fee]
""",
        "models/history.yml": """table: history
keys: {customer_id: unique customer}
valid: [starts_at, ends_at]
dimensions: [tier]
""",
        "models/balances.yml": """table: balances
keys: {customer_id: foreign customer}
clocks: [observed_at]
snapshot: {of: customer, every: observed_at, gaps: carry_forward}
measures: {balance: last(amount)}
""",
        "models/visits.yml": """table: visits
keys: {visit_id: primary visit, visitor_id: foreign customer}
clocks: [arrived_at]
measures: {visits: count()}
""",
        "models/sales.yml": """table: sales
technical_owner: sales_data
as_of: 2026-01-01
keys: {sale_id: primary sale, buyer_id: foreign customer}
unique: [shop_id, receipt_id]
clocks: [paid_at]
measures:
  sales_count: count()
  paid: {is: sum(amount), business_owner: finance, label: Paid amount, tags: [cash]}
  fee_level: {is: sum(fee), allow: []}
""",
        "metrics/sales.yml": """conversion_rate: conversion(visits, sales_count per customer, within 7 days)
weekly_paid: rolling(paid, 7 days)
paid_share: share(paid)
revenue: {is: paid, label: Revenue, technical_owner: finance_data}
""",
    }
    original = _load(tmp_path / "before", source)
    doc, warnings = _export(original)
    ext = doc["nonportable_extensions"][0]
    assert ext["vendor_name"] == "SEMANTIC_RAILS"
    assert "local." not in json.dumps(doc) and "local comment" not in json.dumps(doc)
    assert any(w.code == "excluded" and w.detail == "connection" for w in warnings)
    assert {
        "distinct",
        "unique",
        "clocks",
        "valid",
        "snapshot",
        "Conversion",
        "TimeFunction",
        "Share",
    } <= {w.detail for w in warnings}
    assert ext["data"]["governance"]["fee_level"]["class"] == "non_additive"
    assert ext["data"]["governance"]["balance"]["across_periods"] is False
    assert "unique_keys" not in _dataset(doc, "fees")
    assert "unique_keys" not in _dataset(doc, "history")
    assert "metrics" not in _dataset(doc, "balances")
    sales = _dataset(doc, "sales")
    assert sales["unique_keys"] == [["shop_id", "receipt_id"]]
    assert {f["name"] for f in sales["fields"] if f.get("dimension", {}).get("is_time")} == {
        "paid_at"
    }
    assert any(
        r["from"] == "sales" and r["to"] == "customers" and r["cardinality"] == "ManyToOne"
        for r in doc["relationships"]
    )
    metrics = {m["name"]: m for m in sales["metrics"]}
    assert set(metrics) == {"paid", "sales_count"}
    assert metrics["paid"]["display_name"] == "Paid amount"
    assert metrics["paid"]["ai_context"] == {"tags": ["cash"]}
    assert doc["metrics"][0]["expression"]["sql"] == "AGG(sales.paid)"
    files, _ = import_ossie(doc)
    assert "connection" not in files["package.yml"]
    for name, text in files.items():
        if name != "package.yml":
            expected = json.loads(json.dumps(yaml.safe_load(source[name]), default=str))
            assert yaml.safe_load(text) == expected
    restored = _load(tmp_path / "after", files)
    assert restored.revision == original.revision
    assert _export(restored)[0] == doc


@pytest.mark.parametrize(
    ("engine", "portable", "expected"),
    [
        ("duckdb", True, "native_id"),
        ("postgres", True, "portable_id"),
        ("postgres", False, "ansi_id"),
    ],
)
def test_dialect_order(engine, portable, expected):
    doc = _example()
    expr = {
        "nonportable_dialects": [
            {"dialect": "ANSI_SQL", "expression": "ansi_id"},
            {"dialect": "OSSIE_SQL_2026", "expression": "opaque_id"},
            {"dialect": "DUCKDB", "expression": "native_id"},
        ]
    }
    if portable:
        expr["sql"] = "portable_id"
    doc["datasets"][0]["fields"][0]["expression"] = expr
    files, warnings = import_ossie(doc, warehouse=engine)
    assert yaml.safe_load(files["models/orders.yml"])["derived"]["order_id"] == expected
    assert any(w.code == "dialect" for w in warnings)


def test_foreign_metadata_and_unsupported_expression(tmp_path):
    doc = _example()
    doc["ai_context"] = {"synonyms": ["purchases"]}
    doc["metrics"][0]["expression"]["sql"] = "SUM(orders.order_id) + 7"
    doc["datasets"][0]["nonportable_extensions"] = [{"vendor_name": "OTHER", "data": {"x": [1, 2]}}]
    files, warnings = import_ossie(doc)
    assert {"unsupported_metric", "retain_original"} <= {w.code for w in warnings}
    assert {"ai_context", "nonportable_extensions"} <= {w.detail for w in warnings}
    assert "measures" not in yaml.safe_load(files["models/orders.yml"])
    assert export_ossie(_load(tmp_path, files), original=doc)[0] == doc
    files["models/orders.yml"] += "measures: {events: count()}\n"
    with pytest.raises(ValueError, match="differs"):
        export_ossie(_load(tmp_path, files), original=doc)


@pytest.mark.parametrize("change", ["path", "connection", "edit", "governance", "schema"])
def test_reject_conflicts_and_unsafe_inputs(tmp_path, change):
    files, _ = import_ossie(_example())
    doc, _ = _export(_load(tmp_path, files))
    data = doc["nonportable_extensions"][0]["data"]
    if change == "path":
        data["definitions"]["models/../../outside.yml"] = {}
    elif change == "connection":
        data["definitions"]["package.yml"]["connection"] = {"path": "local.duckdb"}
    elif change == "edit":
        doc["datasets"][0]["source"] = "different"
    elif change == "governance":
        data["governance"] = {}
    else:
        doc["custom_extensions"] = []
    with pytest.raises(ValueError):
        import_ossie(doc)


def test_schema_pin_and_stale_package(tmp_path):
    files, _ = import_ossie(_example())
    pkg = _load(tmp_path, files)
    with pytest.raises(ValueError, match="schema revision"):
        export_ossie(pkg, schema_path=tmp_path / "package.yml")
    (tmp_path / "models/orders.yml").write_text("table: changed\n")
    with pytest.raises(ValueError, match="changed"):
        export_ossie(pkg)


def test_dictionary_order_is_not_semantic(tmp_path):
    pkg = _load(
        tmp_path / "initial",
        {
            "package.yml": "package: store\nwarehouse: duckdb\nschema: main",
            "graph.yml": "entities: [region, customer]",
            "models/sales.yml": """table: sales
keys: {region_id: foreign region, buyer: foreign customer}
measures: {total: sum(price), purchases: count()}
""",
            "models/customers.yml": "table: customers\nkeys: {id: primary customer}",
            "models/regions.yml": "table: regions\nkeys: {id: primary region}",
        },
    )
    doc, _ = export_ossie(pkg)
    files, _ = import_ossie(yaml.safe_load(yaml.safe_dump(doc, sort_keys=True)))
    assert _load(tmp_path / "restored", files).revision == pkg.revision


def test_core_without_extension_and_scoped_metrics(tmp_path):
    doc = _example()
    orders = doc["datasets"][0]
    orders["unique_keys"] = [["order_id"]]
    orders["metrics"] = [{"name": "revenue", "expression": {"sql": "SUM(source.amount)"}}]
    doc["metrics"] = [
        {
            "name": "gross",
            "display_name": "Gross revenue",
            "expression": {"sql": "AGG(orders.revenue)"},
        }
    ]
    files, _ = import_ossie(doc)
    assert yaml.safe_load(files["metrics/aliases.yml"])["gross"] == {
        "is": "revenue",
        "label": "Gross revenue",
    }
    assert yaml.safe_load(files["models/orders.yml"])["unique"] == ["order_id"]
    projected, _ = _export(_load(tmp_path, files))
    del projected["nonportable_extensions"]
    Draft202012Validator(SCHEMA).validate(projected)
    assert projected["metrics"] == doc["metrics"]
    assert projected["datasets"][0]["metrics"] == orders["metrics"]


@pytest.mark.parametrize("cardinality", ["OneToMany", "OneToOne"])
def test_relationship_direction_and_cardinality(cardinality):
    doc = _example("renamed_fields")
    rel = doc["relationships"][0]
    rel["cardinality"] = cardinality
    if cardinality == "OneToMany":
        rel["from"], rel["to"] = rel["to"], rel["from"]
        rel["from_columns"], rel["to_columns"] = rel["to_columns"], rel["from_columns"]
    files, _ = import_ossie(doc)
    kind = "unique" if cardinality == "OneToOne" else "foreign"
    assert yaml.safe_load(files["models/orders.yml"])["keys"]["customer_id"] == f"{kind} customers"


@pytest.mark.parametrize("sql", ["current_date", "null", "unknown_function(order_id)"])
def test_unmapped_field_does_not_become_a_raw_column(sql):
    doc = _example()
    doc["datasets"][0]["fields"][0]["expression"]["sql"] = sql
    files, warnings = import_ossie(doc)
    assert {"unsupported_field", "unsupported_key", "unsupported_metric"} <= {
        w.code for w in warnings
    }
    assert "order_id" not in files["models/orders.yml"]
