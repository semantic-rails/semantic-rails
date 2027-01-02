"""`export_contract` uses only the measure's own plain ways, never shadowed indirect paths."""

from __future__ import annotations

from semantic_rails import export_contract
from semantic_rails.loader import load_package_texts

FILES = {
    "package.yml": "package: retail\nwarehouse: duckdb\nschema: main\n",
    "graph.yml": """\
entities: [sale, store, region]
links:
  sale -> store: sales
  sale -> region: sales
  store -> region: stores
""",
    "models/regions.yml": """\
table: regions
keys: {region_id: primary region}
dimensions: [region_name]
""",
    "models/stores.yml": """\
table: stores
keys: {store_id: primary store, home_region_id: foreign region}
dimensions: [store_name]
""",
    "models/sales.yml": """\
table: sales
keys: {sale_id: primary sale, store_id: foreign store, region_id: foreign region}
measures:
  regions_sold: count_distinct(region)
""",
}


def test_export_contract_excludes_shadowed_indirect_paths_from_count_distinct_required_by():
    loaded = load_package_texts(FILES, root="retail")
    assert loaded.package is not None, [f"{f.code}: {f.problem}" for f in loaded.findings]
    contract = export_contract(loaded.package, physical_types=False).model_dump(mode="json")

    required_by_measure = {
        (resource["semantic_model_id"], col["name"])
        for resource in contract["semantic"]["packages"][0]["resources"]
        for col in resource["columns"]
        if "measure:regions_sold" in col["required_by"]
    }
    assert required_by_measure == {("sales", "region_id")}
