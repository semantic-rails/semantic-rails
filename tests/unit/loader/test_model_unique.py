"""Model row keys and entity side-table keys are separate declarations."""

import pytest

from semantic_rails import export_contract
from semantic_rails.contracts.producer import package_lineage


def records(source=""):
    return {
        "package.yml": "warehouse: duckdb\nschema: main\n",
        "graph.yml": "entities: [site, device]\n",
        "models/readings.yml": (
            "table: readings\n"
            + source
            + "keys:\n  site_id: foreign site\n  device_id: foreign device\n"
            "measures:\n  samples: count()\n"
        ),
    }


@pytest.mark.parametrize(
    "source, expected",
    [
        ("", ()),
        ("unique: [event_id]\n", ("event_id",)),
        ("unique:\n  - site_id\n  - device_id\n  - seq_no\n", ("site_id", "device_id", "seq_no")),
    ],
)
def test_model_row_key_never_adds_an_entity_or_a_link(load, source, expected):
    result = load(records(source))
    assert result.findings == ()
    model = result.loaded.models["readings"]
    assert model.unique == expected
    assert model.unique_line == (2 if source else None)
    assert [key.kind for key in model.keys] == ["foreign", "foreign"]
    assert not result.loaded.graph.links
    assert not any(
        e.unique_models or e.primary_model for e in result.loaded.graph.entities.values()
    )


def test_primary_entity_identifies_rows_but_a_side_table_key_does_not(load):
    files = records()
    files["models/sites.yml"] = "table: sites\nkeys:\n  id: primary site\n"
    files["models/prices.yml"] = "table: prices\nkeys:\n  id: unique site\n"
    package = load(files).loaded
    site = package.graph.entities["site"]
    assert site.primary_model == "sites" and site.unique_models == ("prices",)
    assert package.models["sites"].unique == package.models["prices"].unique == ()


def test_row_key_revision_and_lineage_follow_its_physical_columns(load):
    source = "unique: [clean_site, seq_no]\nderived:\n  clean_site: trim(raw_site)\n"
    a = load(records(source))
    b = load(records(source.replace("[clean_site, seq_no]", "\n  - clean_site\n  - seq_no")))
    assert a.loaded.sha256 == b.loaded.sha256
    swapped = load(records(source.replace("[clean_site, seq_no]", "[seq_no, clean_site]")))
    assert swapped.loaded.sha256 == a.loaded.sha256
    assert swapped.loaded.models["readings"].unique == ("seq_no", "clean_site")
    assert a.loaded.sha256 != load(records()).loaded.sha256
    assert a.loaded.sha256 != load(records(source.replace("seq_no", "position_no"))).loaded.sha256
    columns = package_lineage(a.loaded)["main.readings"]
    assert {"raw_site", "seq_no"} <= columns and "clean_site" not in columns
    contract = export_contract(a.package, physical_types=False).model_dump(mode="json")
    (resource,) = contract["semantic"]["packages"][0]["resources"]
    uses = {c["name"]: c["required_by"] for c in resource["columns"]}
    assert uses["raw_site"] == uses["seq_no"] == ["key:readings.unique"]


@pytest.mark.parametrize("value", ["a", "a + b", "[]", "[a, a]", "[a + b]", "[1]", ""])
def test_bad_model_row_key_is_reported_on_its_line(load, value):
    result = load(records(f"unique: {value}\n"))
    assert result.loaded is None
    assert any(f.file == "models/readings.yml" and f.line == 2 for f in result.findings)
