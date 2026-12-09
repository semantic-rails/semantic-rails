"""Owner inheritance through the public catalog, query, and package check."""

from __future__ import annotations

import pytest

from semantic_rails import (
    CallerView,
    PackageInvalid,
    catalog,
    check_package,
    load_package,
    query,
    render_text,
)


@pytest.fixture
def warehouse(tmp_path, duckdb_built):
    return duckdb_built(
        tmp_path,
        graph="entities: [shipment]\n",
        models={
            "shipments": """table: shipments
business_owner: logistics
technical_owner: shipping-data
keys:
  shipment_id: primary shipment
dimensions: [channel]
measures:
  shipped:
    is: count()
    label: Packages shipped
    technical_owner: analyst@example.org
""",
            "shipment_rates": """table: shipment_rates
technical_owner: pricing-data
keys:
  shipment_id: unique shipment
valid: [starts_on, ends_on]
dimensions: [tariff_code]
""",
            "refunds": """table: refunds
business_owner: logistics
technical_owner: refunds-data
dimensions: [channel]
measures:
  refunded: count()
""",
        },
        metrics="""shipping_total:
  is: shipped
  business_owner: fulfillment
net_shipments:
  is: shipping_total - refunded
  label: Net shipments
""",
        tables={
            "shipments": ([("shipment_id", "int"), ("channel", "text")], [(1, "web"), (1, "web")]),
            "refunds": ([("channel", "text")], [("store",)]),
            "shipment_rates": (
                [("shipment_id", "int"), ("starts_on", "date"), ("ends_on", "date")],
                [(1, "2025-01-01", "2025-06-01"), (1, "2025-03-01", "2025-12-01")],
            ),
        },
    )


def test_metric_consensus_is_per_role_and_uses_underlying_models(warehouse):
    package = warehouse.package
    entry = catalog(package, name="net_shipments").entries[0]
    assert entry.business_owner == "logistics"
    assert entry.technical_owner is None

    manifest = warehouse.folder / "package.yml"
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write("technical_owner: data-platform\n")
    package = load_package(warehouse.folder)
    assert package.revision != warehouse.package.revision

    entries = {(e.kind, e.name): e for e in catalog(package).entries}
    measure = entries["measure", "shipped"]
    assert (measure.business_owner, measure.technical_owner, measure.label) == (
        "logistics",
        "analyst@example.org",
        "Packages shipped",
    )
    metric = entries["metric", "net_shipments"]
    assert (metric.business_owner, metric.technical_owner, metric.label) == (
        "logistics",
        "data-platform",
        "Net shipments",
    )
    shared = entries["dimension", "channel"]
    assert (shared.business_owner, shared.technical_owner) == ("logistics", "data-platform")

    owned = [
        entry
        for entry in catalog(package, kind="measure").entries
        if (entry.business_owner, entry.technical_owner) == ("logistics", "analyst@example.org")
    ]
    assert owned == [measure]
    hidden = catalog(package, caller_view=CallerView(hidden_names={"shipped"}))
    assert [e for e in hidden.entries if e.technical_owner == "analyst@example.org"] == []

    result = query(package, {"metrics": ["net_shipments"]}, connection=warehouse.connection)
    assert result.verdict == "defined" and result.rows == [[1]]
    definitions = {d.name: (d.business_owner, d.technical_owner) for d in result.definitions_used}
    assert definitions["net_shipments"] == ("logistics", "data-platform")
    assert definitions["shipped"] == ("logistics", "analyst@example.org")
    assert definitions["refunded"] == ("logistics", "refunds-data")


def test_check_reports_the_technical_owner_of_the_model(warehouse):
    report = check_package(warehouse.package, only=["key_unique"], connection=warehouse.connection)
    (failure,) = [item for item in report.live.items if item.status == "fail"]
    assert failure.subject.file == "models/shipments.yml"
    assert failure.technical_owner == "shipping-data"

    path = warehouse.folder / "models" / "shipments.yml"
    with path.open("a", encoding="utf-8") as stream:
        stream.write("unknown_setting: true\n")
    static = check_package(warehouse.folder, live=False)
    failures = [
        f
        for f in static.static.findings
        if f.file == "models/shipments.yml" and f.severity == "error"
    ]
    assert failures and all(f.technical_owner == "shipping-data" for f in failures)


def test_schema_drift_and_overlaps_identify_the_dated_model(warehouse):
    report = check_package(
        warehouse.package,
        only=["columns_exist", "valid_overlaps"],
        models=["shipment_rates"],
        connection=warehouse.connection,
    )
    failures = {
        (item.check, item.subject.file, item.technical_owner)
        for item in report.live.items
        if item.status == "fail"
    }
    assert failures == {
        ("columns_exist", "models/shipment_rates.yml", "pricing-data"),
        ("valid_overlaps", "models/shipment_rates.yml", "pricing-data"),
    }


def test_a_label_is_a_line_of_the_catalogs_text_and_an_unset_key_is_not_written(warehouse):
    package = warehouse.package
    labelled = catalog(package, name="net_shipments")
    assert "net_shipments (metric)\n  label: Net shipments\n" in render_text(labelled)
    assert labelled.model_dump(mode="json")["entries"][0]["label"] == "Net shipments"
    # no technical owner reaches this metric and its formula's measure has no label: no such key
    assert "technical_owner" not in labelled.model_dump(mode="json")["entries"][0]
    plain = catalog(package, name="refunded")
    assert "label" not in render_text(plain)
    assert "label" not in plain.model_dump(mode="json")["entries"][0]
    used = query(package, {"metrics": ["net_shipments"]}, dry_run=True).model_dump(mode="json")
    assert all("technical_owner" not in d for d in used["definitions_used"] if d["kind"] == "link")


@pytest.mark.parametrize("key", ["business_owner", "technical_owner"])
def test_an_owner_longer_than_two_hundred_characters_does_not_load(warehouse, key):
    manifest = warehouse.folder / "package.yml"
    original = manifest.read_text(encoding="utf-8")
    manifest.write_text(original + f"{key}: {'x' * 200}\n", encoding="utf-8")
    assert getattr(catalog(load_package(warehouse.folder), name="refunded").entries[0], key)
    manifest.write_text(original + f"{key}: {'x' * 201}\n", encoding="utf-8")
    with pytest.raises(PackageInvalid) as refused:
        load_package(warehouse.folder)
    (finding,) = [f for f in refused.value.report.static.findings if f.severity == "error"]
    assert (finding.code, finding.file) == ("bad_value", "package.yml")
    assert "at most 200 characters" in finding.problem
