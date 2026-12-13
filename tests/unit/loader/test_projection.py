"""Lookup projections operate on physical columns before any derived values."""

import pytest

from semantic_rails import export_contract, query
from semantic_rails._compatibility import compare_packages


def package(model):
    return {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [order]\n",
        "models/policy.yml": "table: sales\ndistinct: " + model + "\n",
    }


@pytest.mark.parametrize(
    "model",
    [
        "",
        "[]",
        "id",
        "[id, id]",
        "[id, ID]",
        "[id + fee]",
        "[id, 42]",
        "[id]\nmeasures: {total: count()}",
        "[id]\nvalid: [start_at, end_at]",
        "[id]\nclocks: [id]\nsnapshot: {every: id}",
        "[id]\nrollups: {daily: {grain: day, clock: id, date: id, measures: {n: n}}}",
        "[id]\nkeys: {id + other: primary order}",
        "[id]\nunique: [id, other]",
        "[id]\ndimensions: [other]",
        "[id]\nclocks: [other]",
        "[id]\nderived: {clean: 'trim(other)'}",
        "[id, clean]\nderived: {clean: 'trim(id)'}",
        "[id]\nderived: {current_at: 'now()'}",
    ],
)
def test_projection_must_be_a_complete_deterministic_lookup(load, model):
    got = load(package(model))
    assert got.loaded is None
    assert any(
        f.file == "models/policy.yml" and "distinct" in (f.problem + f.fix) for f in got.findings
    )


def test_projected_columns_decide_grain_even_when_not_exposed(load):
    model = (
        "[id, fee, source_id]\nkeys: {id: primary order}\n"
        "derived: {cost: 'fee * 2'}\ndimensions: [cost]"
    )
    got = load(package(model))
    assert not got.findings
    assert got.loaded.sha256 != load(package(model.replace(", source_id", ""))).loaded.sha256
    reordered = model.replace("[id, fee, source_id]", "[source_id, id, fee]")
    assert got.loaded.sha256 == load(package(reordered)).loaded.sha256
    contract = export_contract(got.package, physical_types=False)
    (resource,) = contract.semantic.packages[0].resources
    uses = {c.name: c.required_by for c in resource.columns}
    assert set(uses) == {"id", "fee", "source_id"}
    assert all("distinct:policy" in names for names in uses.values())


def test_projection_change_affects_route_even_when_exposed_columns_are_identical(load):
    files = package("[id, fee]\nkeys: {id: primary order}\ndimensions: [fee]")
    files["models/payments.yml"] = (
        "table: sales\nkeys: {id: foreign order}\nmeasures: {paid: 'sum(amount)'}\n"
    )
    before = load(files).package
    files["models/policy.yml"] = files["models/policy.yml"].replace("id, fee", "id, fee, source")
    after = load(files).package
    call = {"metrics": ["paid"], "by": ["order.fee"]}
    report, _ = compare_packages(before, after, [call])
    changes = {c["selector"]: c for c in report["changes"]}
    assert changes["call[0]"]["kind"] == "physical_route_changed"
    assert "SELECT DISTINCT" not in query(after, {"metrics": ["paid"]}, dry_run=True).sql
